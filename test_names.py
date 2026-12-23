from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from names import allowed, snapshot
from virtual import build_tree, virtual_fs, list_tool, Denied


class NameTests(unittest.TestCase):
    def test_pinned_tree(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)/'example'
            repo.mkdir()
            def git(*args):
                return subprocess.check_output(['git', '-C', str(repo), '-c', 'user.name=Example',
                                                '-c', 'user.email=test@example.invalid', *args]).decode().strip()
            git('init', '-q')
            (repo/'.config').mkdir()
            (repo/'.config'/'example.h').write_text('hidden')
            (repo/'.gitignore').write_text('ignored')
            (repo/'readme').write_text('body')
            (repo/'shortcut').symlink_to('../outside')
            git('add', '.')
            git('commit', '-qm', 'base')
            git('update-index', '--add', '--cacheinfo', '160000', git('rev-parse', 'HEAD'), 'component')
            git('commit', '-qm', 'component')
            pinned = git('rev-parse', 'HEAD')
            (repo/'later').touch()
            git('add', 'later')
            git('commit', '-qm', 'later')
            (repo/'untracked').touch()
            (repo/'ignored').touch()
            self.assertEqual(list(snapshot(repo, revision=pinned)), ['example/readme'])
            full = build_tree(snapshot(repo, all_tracked=True, revision=pinned))
            base = '/workspace/example'
            self.assertEqual(full[base], {'.config': True, 'component': True, 'shortcut': False,
                                          'readme': False, '.gitignore': False})
            self.assertEqual(full[base+'/component'], {})
            self.assertFalse(allowed('.config'))  # Broker path policy remains unchanged.
            with patch('virtual.TREE', full):
                self.assertEqual(virtual_fs('fs/readDirectory', {'path': base+'/.config'})
                                 ['entries'][0]['fileName'], 'example.h')
                for leaf in ('/.config/example.h', '/shortcut', '/.gitignore'):
                    with self.assertRaises(Denied):
                        virtual_fs('fs/readFile', {'path': base+leaf})
                for leaf in ('/.git', '/shortcut', '/component/inner'):
                    with self.assertRaises(Denied):
                        virtual_fs('fs/readDirectory', {'path': base+leaf})

    def test_chat_listing(self):
        tree = build_tree(['demo/.config/'] + [f'demo/f{i}' for i in range(106)])
        with patch('virtual.TREE', tree):
            first = list_tool(dict(path='/workspace/demo', offset=0))
            second = list_tool(dict(path='/workspace/demo', offset=first['next_offset']))
            self.assertEqual(first['entries'][0], '.config/')
            self.assertEqual(len(set(first['entries'] + second['entries'])), 107)
            self.assertIsNone(second['next_offset'])
            for path in ('/tmp', '/workspace/demo/..', '/workspace/demo/f1'):
                with self.assertRaises(Denied):
                    list_tool(dict(path=path, offset=0))

    def test_unsafe_paths(self):
        for item in ['example/.Git/', 'example/../', 'example/x//', 'example/./', 'example/x\0']:
            with self.assertRaises(ValueError):
                build_tree([item])
        with self.assertRaises(ValueError):
            build_tree(['example/f', 'example/f/'])
