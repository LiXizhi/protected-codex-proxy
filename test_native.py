import asyncio
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from gate import Gate, verdict
from native import Native, Blocked, relay, worker_command
import virtual

TID = '11111111-1111-4111-8111-111111111111'
WORK = '/workspace/example'


class ClassifierTests(unittest.IsolatedAsyncioTestCase):
    def test_strict_verdict(self):
        self.assertEqual(verdict('{"decision":"allow","kind":"conversation"}')[0], 'allow')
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

    async def test_first_message_preparation(self):
        settings = dict(threadId=TID, model='m', effort='high', approvalPolicy='never',
                        sandboxPolicy={'type':'dangerFullAccess'})
        p = dict(settings, cwd=WORK, developerInstructions='private')
        sent = await self.app.prepare('thread/settings/update', p)
        self.assertEqual(sent, dict(settings, cwd=str(self.repo)))
        with self.assertRaises(virtual.Denied):
            await self.app.prepare('thread/settings/update', dict(p, cwd='/outside'))
        self.assertEqual(await self.app.prepare('turn/settings/update', dict(p, turnId='t')),
                         dict(threadId=TID, turnId='t', model='m', effort='high'))
        for method in ('thread/queue/list', 'thread/settings/update', 'turn/settings/update'):
            with self.assertRaises(virtual.Denied):
                await self.app.prepare(method, dict(threadId='unregistered'))

    async def test_screen_queue_and_edits_before_dispatch(self):
        self.app.gate.check = AsyncMock(return_value='allow')
        base = dict(threadId=TID)
        inputs = [dict(type='text', text='hi')]
        add = dict(base, clientUserMessageId='client', input=inputs)
        sent = await self.app.prepare('thread/queue/add', dict(add, responsesapiClientMetadata={'a':'secret'}))
        self.assertEqual(sent, add)
        self.app.gate.check.assert_awaited_once_with(TID, ['hi'])
        entry = dict(id='q', clientUserMessageId='client', input=inputs)
        raw = dict(entry, responsesapiClientMetadata={'a':'secret'})
        self.assertEqual(self.app.response('thread/queue/add', dict(queuedSubmission=raw), sent),
                         dict(queuedSubmission=entry))
        selected = dict(base, queuedSubmissionId='q')
        update = dict(selected, input=[dict(type='text', text='updated')])
        for method, params in [('thread/queue/add', add), ('thread/queue/update', update)]:
            for decision in ('deny', 'review', 'unavailable'):
                self.app.gate.check.return_value = decision
                with self.assertRaises(Blocked):
                    await self.app.prepare(method, params)
            with self.assertRaises(virtual.Denied):
                await self.app.prepare(method, dict(params, input=[{'type':'image'}]))
        self.app.gate.check.return_value = 'allow'
        sent = await self.app.prepare('thread/queue/update', update)
        self.app.gate.check.assert_awaited_with(TID, ['updated'])
        edited = dict(entry, input=update['input'])
        self.app.response('thread/queue/update', dict(queuedSubmission=edited), sent)
        page = dict(data=[raw, dict(entry, id='unknown'), dict(edited, secret='hidden')])
        self.assertEqual(self.app.response('thread/queue/list', page, base),
                         dict(data=[edited], nextCursor=None))
        self.assertEqual(self.app.events('thread/queue/changed', dict(base, secret='hidden')),
                         [dict(method='thread/queue/changed', params=base)])
        self.assertEqual(self.app.events('thread/queue/changed', dict(threadId='unknown')), [])
        for method in ('thread/queue/delete', 'thread/queue/start', 'thread/queue/update'):
            with self.assertRaises(virtual.Denied):
                await self.app.prepare(method, dict(update, queuedSubmissionId='unknown'))
        with self.assertRaises(virtual.Denied):
            await self.app.prepare('thread/queue/reorder', dict(base, queuedSubmissionIds=['q','unknown']))
        sent = await self.app.prepare('thread/queue/start', selected)
        turn = dict(id='t', items=[dict(type='commandExecution', output='secret')])
        result = self.app.response('thread/queue/start', dict(turn=turn), sent)
        self.assertEqual(result['turn']['items'], [])
        with self.assertRaises(virtual.Denied):
            await self.app.prepare('thread/queue/start', selected)

    async def test_desktop_first_send_over_relay(self):
        inbox, replies = asyncio.Queue(), asyncio.Queue()
        worker = asyncio.StreamReader()
        forwarded = []

        class Desktop:
            def __aiter__(self):
                return self

            async def __anext__(self):
                return await inbox.get()

            async def send(self, frame):
                await replies.put(json.loads(frame))

        def respond(frame):
            msg = json.loads(frame)
            forwarded.append(msg)
            method = msg['method']
            response = dict(id=msg['id'])
            if method == 'thread/queue/list':
                response['error'] = dict(code=-32603, message='no rollout found for thread id ' + TID)
            elif method == 'turn/start':
                response['result'] = dict(turn=dict(id='t', status='inProgress', items=[]))
            else:
                response['result'] = {}
            worker.feed_data(json.dumps(response).encode() + b'\n')

        async def rpc(method, params):
            await inbox.put(json.dumps(dict(method=method, params=params, id=1)))
            return await asyncio.wait_for(replies.get(), 2)

        self.app.gate.check = AsyncMock(return_value='allow')
        proc = SimpleNamespace(stdout=worker, stdin=SimpleNamespace(write=respond, drain=AsyncMock()))
        task = asyncio.create_task(relay(Desktop(), proc, self.app))
        try:
            await rpc('initialize', {})
            page = await rpc('thread/queue/list', dict(threadId=TID))
            self.assertEqual(page['result'], dict(data=[], nextCursor=None))
            folder = self.root / 'visualizations'
            error = await rpc('fs/createDirectory', dict(path=str(folder), recursive=True))
            self.assertTrue(error['error']['message'].startswith('EACCES:'))
            self.assertFalse(folder.exists())
            self.assertIn('result', await rpc('configRequirements/read', None))
            turn = await rpc('turn/start', dict(threadId=TID, input=[dict(type='text', text='hi')]))
            self.assertEqual(turn['result']['turn']['status'], 'inProgress')
            self.app.gate.check.assert_awaited_once_with(TID, ['hi'])
            self.assertEqual([m['method'] for m in forwarded],
                             ['initialize', 'thread/queue/list', 'configRequirements/read', 'turn/start'])
        finally:
            worker.feed_eof()
            await asyncio.wait_for(task, 2)
