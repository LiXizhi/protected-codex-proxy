"""The native Desktop picker sees real project paths and names, never file data."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import uuid

from names import allowed
from virtual import Denied


def git_root(path):
    marker = path / '.git'
    return (path.is_dir() and path.resolve() == path and not marker.is_symlink()
            and (marker.is_file() or marker.is_dir()))


def discover(parent, extra=()):
    """Opt in to immediate Git roots. Nested roots require explicit inclusion."""
    parent = parent.resolve(strict=True)
    roots = {p for p in parent.iterdir() if allowed(p.name) and git_root(p)}
    for p in extra:
        p = parent / p
        if (not p.is_relative_to(parent) or not git_root(p)
                or not all(allowed(x) for x in p.relative_to(parent).parts)):
            raise ValueError('Invalid nested project')
        roots.add(p)
    return sorted(roots)


class Folders:
    def __init__(self, default, entries, database, parent=None):
        self.default = default
        self.parent = parent
        self.db = database
        self.base = str(parent) if parent else '/workspace'
        self.roots = set(entries)
        self.tree = {'/': {}}
        self.aliases = {}
        for repo, files in entries.items():
            name = self.display(repo)
            self.add(name, True)
            for path, mode in files:
                self.add(name + '/' + path, mode == b'160000')
        for path, children in self.tree.items():
            self.tree[path] = dict(sorted(children.items(), key=lambda x: (not x[1], x[0].casefold())))
        if parent:
            for prefix in ('/workspace', '/virtual/workspace', str(Path.home() / 'workspace')):
                self.aliases[prefix] = self.base
        with closing(sqlite3.connect(database)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS picker_consent(path TEXT PRIMARY KEY)')

    def display(self, path):
        if self.parent:
            return str(path)
        if not path.is_relative_to(self.default):
            raise Denied
        return '/workspace/' + str(path.relative_to(self.default.parent))

    def add(self, path, directory):
        parts = path.strip('/').split('/')
        current = '/'
        for i, part in enumerate(parts):
            is_dir = directory or i < len(parts)-1
            if not allowed(part, include_dot=True):
                raise ValueError('Invalid listing path')
            children = self.tree[current]
            if part in children and children[part] != is_dir:
                raise ValueError('Conflicting listing paths')
            children[part] = is_dir
            current = current.rstrip('/') + '/' + part
            if is_dir:
                self.tree.setdefault(current, {})

    def normalize(self, path):
        if path in (None, '', '.', '~', '~/', '/virtual', '/virtual/profile'):
            if self.parent:
                home = str(Path.home())
                return home if home in self.tree else self.base
            return '/'
        if (not isinstance(path, str) or not path.startswith(('/', '~/'))
                or '//' in path or any(p in ('.', '..') for p in path.split('/'))):
            raise Denied
        path = path.rstrip('/') or '/'
        home = str(Path.home())
        if path.startswith('~/'):
            path = home + path[1:]
        if self.parent and path.split('/')[:3] == ['', 'virtual', self.parent.name]:
            path = str(self.parent.parent) + path[len('/virtual'):]
        if not self.parent:
            for prefix in ('/virtual/profile', '/virtual', home):
                if path == prefix:
                    return '/'
                if path.startswith(prefix + '/workspace'):
                    return path[len(prefix):]
        for alias, real in self.aliases.items():
            if path == alias or path.startswith(alias + '/'):
                return real + path[len(alias):]
        return path

    def filesystem(self, method, p):
        if method == 'fs/unwatch':
            return {}
        path = self.normalize(p.get('path'))
        if method == 'fs/readDirectory' and path in self.tree:
            return dict(entries=[dict(fileName=k, isDirectory=v, isFile=not v)
                                 for k, v in self.tree[path].items()])
        if method == 'fs/getMetadata':
            parent, _, name = path.rpartition('/')
            if path in self.tree or name in self.tree.get(parent or '/', {}):
                return dict(isDirectory=path in self.tree, isFile=path not in self.tree,
                            isSymlink=False, sizeBytes=None, createdAtMs=0, modifiedAtMs=0)
        if method == 'fs/watch' and path in self.tree and isinstance(p.get('watchId'), str):
            return dict(path=path)
        raise Denied

    def directory(self, path):
        visible = self.normalize(path)
        if visible not in self.tree:
            raise Denied
        if self.parent:
            actual = Path(visible)
        else:
            if not visible.startswith('/workspace/'):
                raise Denied
            actual = self.default.parent / visible[len('/workspace/'):]
        if not actual.is_dir() or actual.resolve() != actual:
            raise Denied
        self.repo(actual)
        return actual

    def repo(self, cwd):
        for candidate in (cwd, *cwd.parents):
            if candidate in self.roots and git_root(candidate):
                return candidate
        raise Denied

    def config_projects(self, upstream):
        # Only the folder consent field is relevant. No credentials or other roots.
        with closing(sqlite3.connect(self.db)) as db:
            saved = {r[0] for r in db.execute('SELECT path FROM picker_consent')}
        result = {}
        for path in saved | {str(r) for r in self.roots}:
            try:
                real = self.directory(self.display(Path(path)))
            except (Denied, ValueError):
                continue
            level = ((upstream or {}).get(path) or {}).get('trust_level')
            if level not in ('trusted', 'untrusted'):
                level = 'trusted' if path in saved else None
            if level:
                result[self.display(real)] = dict(trust_level=level)
        return result

    def confirm(self, params):
        """Store Desktop's picker consent locally. Never edit the CLI trust policy."""
        edits = params.get('edits')
        if (set(params) - {'edits','filePath','expectedVersion','reloadUserConfig'}
                or params.get('filePath') is not None or params.get('expectedVersion') is not None
                or params.get('reloadUserConfig', False) is not False
                or not isinstance(edits, list) or not 1 <= len(edits) <= 100):
            raise Denied
        paths = []
        for edit in edits:
            if (not isinstance(edit, dict) or set(edit) != {'keyPath','mergeStrategy','value'}
                    or edit['mergeStrategy'] != 'replace' or edit['value'] != 'trusted'):
                raise Denied
            key = edit['keyPath']
            if not isinstance(key, str) or not key.startswith('projects."') or not key.endswith('".trust_level'):
                raise Denied
            try:
                path = json.loads(key[len('projects.'):-len('.trust_level')])
            except ValueError:
                raise Denied
            if not isinstance(path, str) or not path.startswith('/'):
                raise Denied
            paths.append((str(self.directory(path)),))
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executemany('INSERT OR IGNORE INTO picker_consent VALUES (?)', paths)
        return dict(status='ok', filePath=str(self.db), version=uuid.uuid4().hex)
