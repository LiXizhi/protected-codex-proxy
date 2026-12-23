"""Run with a real CLI and an empty temporary home. No model turn."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from websockets.asyncio.client import unix_connect


async def check(root, processes):
    for sock in ("back.sock", "front.sock"):
        for _ in range(150):
            if (root / sock).is_socket():
                break
            if any(p.poll() is not None for p in processes):
                raise RuntimeError("A child exited during startup")
            await asyncio.sleep(0.1)
        else:
            raise TimeoutError(sock)
    async with unix_connect(str(root / "front.sock"), proxy=None) as ws:
        await ws.send(json.dumps({"id": 1, "method": "initialize", "params": {
            "clientInfo": {"name": "proxy_smoke", "version": "1.0"}}}))
        while True:
            response = json.loads(await ws.recv())
            if response.get("id") == 1:
                assert "userAgent" in response["result"]
                print("App Server initialize OK")
                return


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir="/tmp") as home:
        root = Path(home) / ".protected-codex-proxy"
        (root / "home").mkdir(parents=True)
        root.chmod(0o700)
        env = {"HOME": home, "CODEX_HOME": str(root / "home"), "PATH": os.environ["PATH"]}
        children = []
        try:
            for cmd in ([shutil.which("codex"), "app-server", "--listen", "unix://" + str(root / "back.sock")],
                        [sys.executable, str(Path(__file__).resolve().with_name("proxy.py"))]):
                children.append(subprocess.Popen(cmd, env=env, cwd=home))
            asyncio.run(asyncio.wait_for(check(root, children), 25))
        finally:
            for child in reversed(children):
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
