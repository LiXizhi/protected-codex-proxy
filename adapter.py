"""OpenSSH forced command. Never execute a shell payload sent by the client."""
import argparse
import os
import re
import shlex
import shutil
from pathlib import Path

ROOT = Path.home() / ".protected-codex-proxy"


def parse(command):
    args = shlex.split(command)
    prefix = b""
    if len(args) == 5 and args[:2] == ["sh", "-c"] and args[3] == "sh":
        command = args[4]
        match = re.match(r"printf '%b' '((?:\\[0-3][0-7]{2}){8})'; ", command)
        if match:
            prefix = bytes(int(o, 8) for o in match[1].split('\\')[1:])
            command = command[match.end():]
    if "uid=$(id -u)" in command and "CODEX_SSH_SKIP_APP_SERVER_BOOT" in command:
        return prefix, "bootstrap"
    if "app-server" in command and "proxy" in command:
        return prefix, "proxy"
    if "command -v codex" in command and "codex --version" in command:
        return prefix, "version"
    raise ValueError("Unsupported SSH command")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--virtual', type=Path, metavar='STATE_DIR')
    virtual = parser.parse_args().virtual
    root = virtual or ROOT
    try:
        prefix, action = parse(os.environ.get("SSH_ORIGINAL_COMMAND", ""))
    except ValueError:
        raise SystemExit(1)
    os.write(1, prefix)
    if action == "bootstrap":
        for name in (("front.sock",) if virtual else ("back.sock", "front.sock")):
            if not (root / name).is_socket():
                raise SystemExit(1)
        print(os.getuid())
        print("no-control-socket")
        return
    cli = shutil.which("codex", path=f"{Path.home()}/.local/bin:/usr/local/bin:/usr/bin")
    if not cli:
        raise SystemExit("Codex CLI missing")
    args = (["--version"] if action == "version" else
            ["app-server", "proxy", "--sock", str(root / "front.sock")])
    os.execv(cli, [cli, *args])


if __name__ == "__main__":
    main()
