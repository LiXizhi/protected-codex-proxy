"""Export a reviewed Git tree's names without opening blobs or following links."""
import json
from pathlib import Path
import subprocess
import sys
import unicodedata


def allowed(name):
    return (isinstance(name, str) and bool(name) and not name.startswith('.')
            and '\\' not in name and '/' not in name and len(name) <= 255
            and not any(unicodedata.category(c).startswith('C') for c in name))


def snapshot(repo):
    name = Path(repo).resolve().name
    if not allowed(name):
        raise ValueError('Invalid project name')
    raw = subprocess.check_output(['git', '-C', str(repo), 'ls-tree', '-r', '-z', 'HEAD'])
    for row in raw.split(b'\0'):
        if not row:
            continue
        header, path = row.split(b'\t', 1)
        if header.split()[0] not in (b'100644', b'100755'):
            continue
        parts = path.decode('utf-8', 'surrogateescape').split('/')
        if all(map(allowed, parts)):
            yield '/'.join([name, *parts])


if __name__ == '__main__':
    json.dump(list(snapshot(sys.argv[1])), sys.stdout)
