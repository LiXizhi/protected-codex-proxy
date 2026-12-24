import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock

from folders import Denied
from native import Native

TID = '22222222-2222-4222-8222-222222222222'


def edit(path):
    return dict(keyPath='projects.' + json.dumps(str(path)) + '.trust_level',
                mergeStrategy='replace', value='trusted')


class PickerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.src = base / 'src'
        self.root = base / 'private'
        self.root.mkdir(mode=0o700)
        self.a = self.src / 'engine'
        self.b = self.src / 'other project'
        self.c = self.src / 'group' / 'client'
        self.out = base / 'outside'
        for repo in (self.a, self.b, self.c, self.out):
            repo.mkdir(parents=True)
            subprocess.run(['git','init','-q',str(repo)],check=True)
            (repo / 'module').mkdir()
            (repo / 'module' / 'sample.txt').write_text(repo.name * 24)
            subprocess.run(['git','-C',str(repo),'add','.'],check=True)
        (self.src / 'personal').mkdir()
        (self.src / 'alias').symlink_to(self.out)
        (self.a / 'link').symlink_to(self.out)
        (self.a / 'private').write_text('local-only')
        subprocess.run(['git','-C',str(self.a),'add','link'],check=True)
        self.app = self.open_app()
        self.f = self.app.folders

    def open_app(self):
        return Native(self.root,self.a,'fixture',self.src,[self.c.relative_to(self.src)])

    def names(self, path):
        result = self.f.filesystem('fs/readDirectory', dict(path=str(path)))
        return [x['fileName'] for x in result['entries']]

    def test_real_names_and_old_bookmarks(self):
        self.assertEqual(self.names(self.src), ['engine','group','other project'])
        self.assertEqual(self.names(self.a), ['module','link'])
        self.assertEqual(self.names(self.c.parent), ['client'])
        self.assertEqual(self.names('/virtual/workspace/engine'), self.names(self.a))
        self.assertEqual(self.f.directory('/workspace/engine'), self.a)
        self.assertEqual(self.app.project(str(self.b)),str(self.b))
        for path in [self.a/'link',self.a/'private',self.out,self.src/'alias',
                     self.src/'personal',self.a/'.git',str(self.b)+'/../engine']:
            with self.assertRaises(Denied):
                self.f.directory(str(path))
        for method in ['fs/readFile','fs/copy','fs/writeFile','fs/remove']:
            with self.assertRaises(Denied):
                self.f.filesystem(method,dict(path=str(self.b/'module/sample.txt')))

    def test_desktop_consent_only(self):
        original = {'config':{'projects':{str(self.a):{'trust_level':'trusted','secret':'private'},
                                           str(self.out):{'trust_level':'trusted'}}}}
        cfg = self.app.response('config/read',original)
        self.assertEqual(cfg['config']['projects'], {str(self.a):{'trust_level':'trusted'}})
        params = dict(edits=[edit(self.b)],expectedVersion=None,filePath=None)
        self.assertEqual(self.f.confirm(params)['status'],'ok')
        self.assertEqual(self.open_app().folders.config_projects({})[str(self.b)]['trust_level'],'trusted')
        self.assertEqual(self.f.config_projects({str(self.b):{'trust_level':'untrusted'}})[str(self.b)]['trust_level'],'untrusted')
        self.assertEqual(self.f.confirm(dict(edits=[edit('/virtual/workspace/engine')]))['status'],'ok')

    def test_refuse_arbitrary_config_writes_atomically(self):
        for e in [edit(self.out),edit(self.src),edit(self.a/'link'),edit(self.src/'alias'),
                  dict(edit(self.a),value='off'),dict(edit(self.a),keyPath='model'),
                  dict(edit(self.a),mergeStrategy='append'),dict(edit(self.a),extra=1)]:
            with self.assertRaises(Denied):
                self.f.confirm(dict(edits=[edit(self.b),e]))
        with self.assertRaises(Denied):
            self.f.confirm(dict(edits=[edit(self.a)],filePath=str(self.out/'file')))
        self.assertEqual(self.f.config_projects({}),{})

    async def test_each_thread_stays_in_its_own_project(self):
        p = await self.app.prepare('thread/start',dict(cwd=str(self.b)))
        self.assertEqual(p['cwd'],str(self.b))
        self.app.register(dict(id=TID,cwd=str(self.b)),p['cwd'])
        self.app.gate.check = AsyncMock(return_value='allow')
        p = await self.app.prepare('turn/start',dict(threadId=TID,input=[dict(type='text',text='check')]))
        self.assertEqual(p['cwd'],str(self.b))
        self.assertEqual((await self.open_app().prepare('thread/resume',dict(threadId=TID)))['cwd'],str(self.b))
        self.assertTrue(self.app.view_for(self.b).output.matches(b'otherproject'*5))
        self.assertFalse(self.app.view_for(self.a).output.matches(b'otherproject'*5))
        self.assertEqual(self.app.view_for(self.a).output.database,self.app.view_for(self.b).output.database)
        with self.assertRaises(Denied):
            await self.app.prepare('thread/resume',dict(threadId=TID,cwd=str(self.a)))
        with self.assertRaises(Denied):
            self.app.register(dict(id=TID,cwd=str(self.a)),str(self.b))
        with self.assertRaises(Denied):
            await self.app.prepare('thread/start',dict(cwd=str(self.src/'personal')))
        with self.assertRaises(Denied):
            await self.app.prepare('config/batchWrite',dict(edits=[edit(self.a)]))
        p = await self.app.prepare('thread/list',dict(cwd=[str(self.b),str(self.c)]))
        self.assertEqual(p['cwd'], [str(self.b),str(self.c)])
