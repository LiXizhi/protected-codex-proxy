"""Export names from a Git tree without opening file bodies or following links."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import unicodedata


def allowed(name, *, include_dot=False):
    return (isinstance(name, str) and bool(name)
            and (include_dot or not name.startswith('.'))
            and name.casefold() not in ('.', '..', '.git')
            and '\\' not in name and '/' not in name and len(name) <= 255
            and not any(unicodedata.category(c).startswith('C') for c in name))


def snapshot(repo, *, all_tracked=False, revision='HEAD'):
    name = Path(repo).resolve().name
    if not allowed(name):
        raise ValueError('Invalid project name')
    git = ['git', '-C', str(repo), '--no-replace-objects']
    commit = subprocess.check_output(git + ['rev-parse', '--verify', '--end-of-options',
                                            revision + '^{commit}']).decode().strip()
    raw = subprocess.check_output(git + ['ls-tree', '--full-tree', '-r', '-t', '-z', commit])
    if all_tracked:
        yield name + '/'
    for row in raw.split(b'\0'):
        if not row:
            continue
        header, path = row.split(b'\t', 1)
        mode = header.split()[0]
        directory = mode in (b'040000', b'160000')
        if mode not in (b'100644', b'100755') and not (
                all_tracked and (directory or mode == b'120000')):
            continue
        parts = path.decode('utf-8', 'surrogateescape').split('/')
        if all(allowed(part, include_dot=all_tracked) for part in parts):
            yield '/'.join([name, *parts]) + ('/' if directory else '')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('repo')
    parser.add_argument('--revision', default='HEAD')
    parser.add_argument('--all-tracked', action='store_true',
                        help='List dot paths, explicit folders, link names and submodule roots')
    args = parser.parse_args()
    json.dump(list(snapshot(args.repo, all_tracked=args.all_tracked, revision=args.revision)), sys.stdout)
