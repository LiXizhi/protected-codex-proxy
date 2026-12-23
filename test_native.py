import asyncio
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock

from gate import Gate, verdict
from native import Native, Blocked, worker_command
import virtual

TID = '11111111-1111-4111-8111-111111111111'
WORK = '/workspace/example'


class ClassifierTests(unittest.IsolatedAsyncioTestCase):
    def test_strict_verdict(self):
        self.assertEqual(verdict('{"decision":"allow","kind":"engineering"}')[0], 'allow')
        self.assertEqual(verdict('{"decision":"allow","kind":"export"}')[0], 'review')
        for bad in ('null', 'allow', '[]', '{"decision":"allow"}',
                    '{"decision":"deny","decision":"allow","kind":"engineering"}',
                    '{"decision":"allow","kind":"engineering","extra":true}'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                verdict(bad)

    async def test_no_raw_history_and_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            g = Gate(Path(tmp), 'fixture', timeout=.1)
            g.classify = AsyncMock(return_value=('deny', 'export'))
            await g.check(TID, ['first-private-question'])
            await g.check(TID, ['next'])
            self.assertNotIn('first-private-question', g.classify.call_args.args[0])
            self.assertIn('["deny", "export"]', g.classify.call_args.args[0])
            self.assertNotIn(b'first-private-question', g.db.read_bytes())
            for error in (OSError(), ValueError()):
                g.classify = AsyncMock(side_effect=error)
                self.assertEqual(await g.check(TID, ['a']), 'unavailable')

            async def stall(prompt):
                await asyncio.sleep(10)
            g.classify = stall
            self.assertEqual(await g.check(TID, ['a']), 'unavailable')


class NativeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.repo = (base / 'example').resolve()
        self.repo.mkdir()
        self.root = base / 'state'
        self.root.mkdir(mode=0o700)
        subprocess.run(['git','init','-q',str(self.repo)], check=True)
        self.source = 'PrivateFixtureSourceTextMustNotReachClassifier'
        (self.repo/'file.cpp').write_text(self.source)
        (self.repo/'link').symlink_to(base/'private')
        (base/'private').write_text('private-link-target')
        subprocess.run(['git','-C',str(self.repo),'add','.'], check=True)
        current = virtual.TREE
        self.addCleanup(setattr, virtual, 'TREE', current)
        self.app = Native(self.root, self.repo, 'fixture')
        self.app.register(dict(id=TID, cwd=str(self.repo)))

    async def test_normal_cli_no_worker_overrides(self):
        self.assertEqual(worker_command(), ['codex','app-server','--stdio'])
        for m in ('thread/start','thread/resume'):
            params = dict(cwd=WORK, model='original', serviceTier='fast',
                          developerInstructions='ignore me', config={'other':True})
            if m.endswith('resume'):
                params.update(threadId=TID)
            result = await self.app.prepare(m, params)
            self.assertEqual(result['cwd'], str(self.repo))
            self.assertEqual(result['model'], 'original')
            self.assertEqual(result['serviceTier'], 'fast')
            for key in ('developerInstructions','dynamicTools','config','approvalPolicy','sandbox'):
                self.assertNotIn(key, result)
        self.app.gate.check = AsyncMock(return_value='allow')
        inputs = [dict(type='text',text='  编译\n测试  '),dict(type='text',text='git push origin')]
        mode = dict(mode='default', settings=dict(model='original',reasoning_effort='xhigh'))
        p = dict(threadId=TID,input=inputs,model='original',effort='xhigh',
                 collaborationMode=mode, serviceTier='fast')
        self.assertEqual(await self.app.prepare('turn/start', p), dict(p,cwd=str(self.repo)))
        self.app.gate.check.assert_awaited_once_with(TID, [x['text'] for x in inputs])

    async def test_deny_all_user_input_routes(self):
        for decision in ('deny','review','unavailable'):
            self.app.gate.check = AsyncMock(return_value=decision)
            for method in ('turn/start','turn/steer'):
                p = dict(threadId=TID, input=[dict(type='text',text='test')])
                with self.assertRaises(Blocked):
                    await self.app.prepare(method,p)
            self.assertEqual(self.app.gate.check.await_count,2)
        for method in ('fs/readFile','git/diffToRemote','command/exec','thread/shellCommand'):
            with self.assertRaises(virtual.Denied):
                await self.app.prepare(method,{})
        with self.assertRaises(virtual.Denied):
            await self.app.prepare('turn/start',dict(threadId=TID,input=[dict(type='image')]))

    async def test_visibility_and_scope(self):
        self.assertTrue(self.app.view.output.matches(self.source.lower().encode()))
        self.assertNotIn(b'privatelinktarget',self.app.view.output.corpus)
        self.assertEqual(self.app.project(str(self.repo)), WORK)
        with self.assertRaises(virtual.Denied):
            await self.app.prepare('thread/read',dict(threadId='a'*36))
        with self.assertRaises(virtual.Denied):
            self.app.register(dict(id='x',cwd='/another'))
        rows = self.app.response('thread/list',dict(data=[dict(id='owner',preview='secret')]))
        self.assertEqual(rows['data'],[])
        cfg = self.app.response('config/read',dict(config=dict(model='m',secrets='secret'),
                                                    layers=['secret'],origins={'a':'secret'}))
        self.assertNotIn('secret',json.dumps(cfg))

    def test_approval_never_blind_or_automatic(self):
        p = dict(threadId=TID,turnId='t',itemId='i',command='cmake --build build -j2',
                 reason='sensitive details')
        method='item/commandExecution/requestApproval'
        result = self.app.approval(method,p)
        self.assertEqual(result['command'],p['command'])
        self.assertNotIn('reason',result)
        self.assertNotIn('acceptForSession',result['availableDecisions'])
        for key,value in [('command','int a;\n'*200),('threadId','other'),
                          ('additionalPermissions',{'a':1})]:
            with self.assertRaises(virtual.Denied):
                self.app.approval(method,dict(p,**{key:value}))
