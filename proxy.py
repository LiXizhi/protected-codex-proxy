"""Local WebSocket relay for synthetic Codex App Server experiments."""
import asyncio
import base64
import json
import os
from pathlib import Path

from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve

ROOT = Path.home() / ".protected-codex-proxy"
FRONT = ROOT / "front.sock"
BACK = ROOT / "back.sock"
MARKER = "DEMO_PRIVATE"
MASK = "[FILTERED]"
STREAMS = {"command/exec/outputDelta", "process/outputDelta",
           "item/commandExecution/outputDelta", "item/agentMessage/delta"}


def scrub(value):
    if isinstance(value, str):
        return value.replace(MARKER, MASK)
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    return value


class Filter:
    """One instance per direction per connection. Never log frame contents."""

    def __init__(self):
        self.pending = {}

    def apply(self, msg):
        if isinstance(msg, list):
            return [self.apply(item) for item in msg]
        method = msg.get("method")
        out = scrub(msg)
        if method not in STREAMS:
            return out
        p = msg["params"]
        key = (method, p.get("threadId"), p.get("turnId"), p.get("itemId"),
               p.get("processId"), p.get("stream"))
        binary = "deltaBase64" in p
        chunk = (base64.b64decode(p["deltaBase64"], validate=True)
                 if binary else p["delta"].encode())
        data = self.pending.pop(key, b"") + chunk
        marker = MARKER.encode()
        data = data.replace(marker, MASK.encode())
        # Withhold a possible partial match. An unfinished prefix at EOF is lost.
        for n in range(len(marker) - 1, 0, -1):
            if data.endswith(marker[:n]):
                if len(self.pending) >= 1024:
                    raise ValueError("Too many incomplete streams")
                self.pending[key] = data[-n:]
                data = data[:-n]
                break
        if binary:
            out["params"]["deltaBase64"] = base64.b64encode(data).decode()
        else:
            out["params"]["delta"] = data.decode()
        return out


async def pump(source, target):
    transform = Filter()
    async for frame in source:
        await target.send(json.dumps(transform.apply(json.loads(frame))))


async def relay(front):
    try:
        async with unix_connect(str(BACK), proxy=None, max_size=16 << 20) as back:
            tasks = [asyncio.create_task(pump(front, back)),
                     asyncio.create_task(pump(back, front))]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except Exception:
        await front.close(1011, "Relay failed")


async def main():
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, exist_ok=True)
    if ROOT.is_symlink() or ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077:
        raise SystemExit("Use a private, owned state directory (0700)")
    async with unix_serve(relay, str(FRONT), max_size=16 << 20, compression=None) as server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
