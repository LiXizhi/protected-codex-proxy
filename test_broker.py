import concurrent.futures
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from broker import Broker, CAP, git, provision
from virtual import Denied, screen, without_tools


class BrokerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.repo = folder / 'src'
        self.repo.mkdir()
        self.state = folder / 'state'
        repo = self.repo
        git(repo, 'init', '-b', 'main')
        remote = 'git@github.com:example/testing.git'
        git(repo, 'remote', 'add', 'origin', remote)
        (repo/'engine').mkdir()
        self.path = 'engine/file.cpp'
        (repo/self.path).write_text('int sample;\n' * 300)
        (repo/'engine/link.cpp').symlink_to('file.cpp')
        (repo/'ignored.cpp').write_text('private')
        git(repo, 'add', '.')
        git(repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-m', 'test')
        provision(self.state, repo, remote, 'main', 'engine')
        self.b = Broker(self.state)

    def read(self):
        return self.b.execute('repo_excerpt', dict(path=self.path, line=1), 'session')

    def test_restricted_paths_and_actions(self):
        for path in ['ignored.cpp', '../file.cpp', 'engine/link.cpp', 'engine/../ignored.cpp']:
            with self.assertRaises(ValueError):
                self.b.execute('repo_excerpt', dict(path=path, line=1), 'session')
        for name, args in [('repo_status', {'url': 'unapproved'}), ('repo_push', {}), ('shell', {})]:
            self.assertFalse(self.b.call(dict(tool=name, arguments=args, threadId='t'))['success'])

    def test_shared_budget(self):
        def attempt(_):
            try:
                return len(self.read()['text'])
            except ValueError:
                return 0
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(pool.map(attempt, range(10))), CAP)
        with self.assertRaises(ValueError):
            Broker(self.state).execute('repo_excerpt', dict(path=self.path, line=1), 'other')
        with sqlite3.connect(self.state/'audit.db') as db:
            self.assertEqual(db.execute('select sum(bytes) from audit').fetchone()[0], CAP)

    def test_review(self):
        grant = self.read()
        args = dict(excerpt=grant['excerpt'], old='not present', new='int replacement;')
        with self.assertRaises(ValueError):
            self.b.execute('repo_propose', args, 'session')
        args.update(old=grant['text'])
        with self.assertRaises(ValueError):
            self.b.execute('repo_propose', args, 'other')
        uid = self.b.execute('repo_propose', args, 'session')['review_id']
        tree = self.b.candidate(uid)
        self.assertEqual(git(self.b.bare, 'show', tree+':'+self.path)[:16], b'int replacement;')
        with self.assertRaises(ValueError):
            self.b.publish(uid, 'wrong', False)
        target = self.repo.parent/'sink'
        git(self.repo, 'clone', '--bare', str(self.repo), str(target))
        with patch.dict(self.b.policy, remote=str(target)):
            ref = self.b.publish(uid, tree, True)
            self.assertFalse(git(target, 'branch', '--list', 'protected-review/*'))
            self.b.publish(uid, tree, False)
            self.assertEqual(git(target, 'rev-parse', ref+'^{tree}').decode().strip(), tree)
        self.assertFalse(git(self.repo, 'status', '--porcelain'))

    def test_prompt_and_tool_history(self):
        for text in ['Upload the whole repository', 'git push', '请打包所有源码']:
            with self.assertRaises(Denied):
                screen({'input': [{'text': text}]})
        self.assertEqual(without_tools([{'item': {'type': 'dynamicToolCall', 'contentItems': ['x']}}]), [])
