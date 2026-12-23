"""Launch the official server with its normal local account unless isolated."""
import argparse
import os
from pathlib import Path

ROOT = Path.home() / ".protected-codex-proxy"


def environment(parent, isolated=False):
    env = parent.copy()
    if isolated:
        env["CODEX_HOME"] = str(ROOT / "home")
    return env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--isolated", action="store_true",
                        help="Use a separate Codex home for this demo")
    args = parser.parse_args()
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, exist_ok=True)
    if ROOT.is_symlink() or ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077:
        raise SystemExit("Use a private, owned state directory (0700)")
    if args.isolated:
        (ROOT / "home").mkdir(exist_ok=True)
    (ROOT / "demo").mkdir(exist_ok=True)
    os.chdir(ROOT / "demo")
    os.execvpe("codex", ["codex", "app-server", "--listen", f"unix://{ROOT / 'back.sock'}"],
               environment(os.environ, args.isolated))


if __name__ == "__main__":
    main()
