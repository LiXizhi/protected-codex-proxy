from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import unittest

from virtual import Denied, build_tree, project, request, virtual_fs

WORK = '/example/empty'
TID = '11111111-1111-4111-8111-111111111111'


class WorkspaceTests(unittest.TestCase):
    def test_listing(self):
        root = virtual_fs('fs/readDirectory', {'path': '/'})
        self.assertEqual(['workspace'], [f['fileName'] for f in root['entries']])
        for path in ('', '/virtual', '/virtual/profile', str(Path.home())):
            self.assertEqual(root, virtual_fs('fs/readDirectory', {'path': path}))
        path = '/workspace/demo/README.md'
        self.assertTrue(virtual_fs('fs/getMetadata', {'path': path})['isFile'])
        for op in ('fs/readFile', 'fs/copy', 'fs/writeFile', 'fs/remove'):
            with self.assertRaises(Denied):
                virtual_fs(op, {'path': path})

    def test_invalid_manifest(self):
        for name in ('/private', 'test/.git/config', '../private', 'x//y', 'a/..'):
            with self.assertRaises(ValueError):
                build_tree([name])

    def test_private_paths(self):
        for path in ['/private', '/workspace/../private', '/workspace/.git',
                     '/workspace/.env', '/workspace/%2e%2e/file', '//workspace',
                     '/workspace/README.md\0', '~/private', '/virtual/profile/auth.json']:
            for m in ['fs/readFile', 'fs/getMetadata', 'fs/readDirectory', 'fs/watch']:
                with self.assertRaises(Denied):
                    virtual_fs(m, {'path': path, 'watchId': 'x'})

    def test_unsupported(self):
        for method in ('process/spawn', 'process/writeStdin', 'thread/shellCommand',
                       'git/diffToRemote', 'fs/readFile', 'turn/diff/updated', 'thread/fork',
                       'mcpServer/tool/call', 'account/login/start', 'future/read'):
            with self.assertRaises(Denied):
                request(method, {}, WORK)

    def test_scope(self):
        with self.assertRaises(Denied):
            request('thread/start', {'cwd': '/hidden'}, WORK)
        params = request('thread/start', {'config': {'extra': True}, 'sandbox': 'x'}, WORK)
        self.assertEqual(WORK, params['cwd'])
        self.assertNotIn('config', params)
        self.assertEqual('read-only', params['sandbox'])
        with self.assertRaises(Denied):
            request('turn/start', {'threadId': TID, 'input': [
                {'type': 'localImage', 'path': '/hidden'}]}, WORK)
        params = request('turn/start', {'threadId': TID, 'sandboxPolicy': {},
                         'input': [{'type': 'text', 'text': 'Hi'}]}, WORK)
        self.assertNotIn('sandboxPolicy', params)
        self.assertEqual('Hi', params['input'][0]['text'])

    def test_history_and_auth(self):
        self.assertFalse(request('getAuthStatus', {'includeToken': True}, WORK)['includeToken'])
        data = project({'authToken': 'a', 'nested': [{'cwd': '/state/workspace'}]}, Path('/state'))
        self.assertEqual(data, {'nested': [{'cwd': '/workspace'}]})
        with self.assertRaises(Denied):
            request('thread/resume', {'threadId': '../x'}, WORK)
        self.assertNotIn('path', request('thread/resume', {'threadId': TID, 'path': '/x'}, WORK))

    @unittest.skipUnless(sys.platform == 'linux' and platform.machine() == 'x86_64',
                         'requires Linux x86-64 and Landlock ABI 5+')
    def test_landlock(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / 'public').write_text('ok')
            (home / 'private').write_text('synthetic')
            subprocess.run([sys.executable, '-c', """
import sys
from pathlib import Path
from isolated import restrict, READ
p = Path(sys.argv[1])
restrict([(p / 'public', READ)])
assert (p / 'public').read_text() == 'ok'
for action in [lambda: (p/'private').read_text(), lambda: list(p.iterdir()),
               lambda: (p/'public').write_text('changed')]:
    try:
        action()
    except PermissionError:
        continue
    raise AssertionError('unexpected access')
""", tmp], check=True, cwd=Path(__file__).resolve().parent)
