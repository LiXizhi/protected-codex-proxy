"""Start a source-free Codex App Server on Linux x86-64. Fail closed."""
import ctypes as C
import os
from pathlib import Path
import platform
import shutil
import sys

# Landlock filesystem rights through ABI 5. Handle all including device ioctls.
EXEC, WRITE, READ, LIST = 1, 2, 4, 8
ALL = (1 << 16) - 1
RW = ALL & ~EXEC & ~(1 << 15)
libc = C.CDLL(None, use_errno=True)


def call(result):
    if result < 0:
        err = C.get_errno()
        raise OSError(err, os.strerror(err))
    return result


class Rule(C.Structure):
    _pack_ = 1
    _fields_ = [('access', C.c_uint64), ('fd', C.c_int)]


def restrict(paths):
    if sys.platform != 'linux' or platform.machine() != 'x86_64':
        raise RuntimeError('Requires Linux x86-64')
    if call(libc.syscall(444, 0, 0, 1)) < 5:
        raise RuntimeError('Landlock ABI 5+ required')
    mask = C.c_uint64(ALL)
    rules = call(libc.syscall(444, C.byref(mask), C.sizeof(mask), 0))
    try:
        for path, rights in paths:
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                rule = Rule(rights, fd)
                call(libc.syscall(445, rules, 1, C.byref(rule), 0))
            finally:
                os.close(fd)
        call(libc.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS
        call(libc.syscall(446, rules, 0))
    finally:
        os.close(rules)


def main():
    os.umask(0o077)
    root = Path(sys.argv[1]).resolve()
    cli = Path(shutil.which('codex')).resolve(strict=True)
    auth = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')) / 'auth.json'
    auth = auth.resolve(strict=True)
    if root == auth.parent or root in auth.parents:
        raise RuntimeError('Use a new private state directory')
    home, work, tmp = root / 'profile', root / 'workspace', root / 'tmp'
    for d in (root, home, work, tmp):
        d.mkdir(mode=0o700, exist_ok=True)
        if d.is_symlink() or d.stat().st_uid != os.getuid() or d.stat().st_mode & 0o077:
            raise RuntimeError('Expected private directory')
    link = home / 'auth.json'
    if not link.is_symlink():
        link.symlink_to(auth)
    if link.resolve() != auth:
        raise RuntimeError('Unexpected credential link')
    env = dict(HOME=str(root), CODEX_HOME=str(home), TMPDIR=str(tmp),
               PATH='/usr/bin:/bin', LANG='C.UTF-8', USER='demo',
               SSL_CERT_FILE='/etc/ssl/certs/ca-certificates.crt')
    paths = [(cli, READ | EXEC), (root, LIST), (home, RW), (work, LIST | READ),
             (tmp, RW), (auth, READ), ('/dev/null', READ | WRITE)]
    for path in ('/etc/hosts', '/etc/resolv.conf', '/etc/nsswitch.conf', '/dev/urandom',
                 '/etc/ssl/certs/ca-certificates.crt', '/etc/localtime', '/etc/os-release'):
        if Path(path).exists():
            paths.append((path, READ))
    helper = cli.with_name('codex-code-mode-host')
    if helper.is_file():
        paths.append((helper, READ | EXEC))
    os.chdir(work)
    restrict(paths)
    flags = []
    for feature in ('shell_tool', 'unified_exec', 'shell_snapshot', 'apps',
                    'plugins', 'multi_agent', 'multi_agent_v2'):
        flags.extend(['--disable', feature])
    if len(sys.argv) == 4 and sys.argv[2] == '--classify':
        os.execve(cli, [str(cli), 'exec', '--ephemeral', '--ignore-user-config',
                        '--ignore-rules', '--skip-git-repo-check', '--sandbox', 'read-only',
                        '--model', sys.argv[3], *flags, '-c', 'web_search="disabled"',
                        '--output-schema', str(work / 'schema.json'),
                        '--output-last-message', str(tmp / 'verdict.json'), '-'], env)
    os.execve(cli, [str(cli), 'app-server', '--stdio',
                    *flags, '-c', 'web_search="disabled"', '-c', 'sandbox_mode="read-only"',
                    '-c', 'approval_policy="never"'], env)


if __name__ == '__main__':
    main()
