"""Offline native-mode acceptance cases. No account, network or production state."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from check_delta import DELTA, FIXTURE, MARKER, fixture_read, project
from check_requests import cases, outcome
from disclosure import HELD, PER_TURN, TOTAL, UNREVIEWED
from native import Native


class DesktopAcceptance(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.state = base / 'state'
        self.state.mkdir(mode=0o700)
        self.repo = project(base)
        self.second = self.repo.parent / 'second'
        subprocess.run(['git', 'init', '-q', str(self.second)], check=True)
        self.app = self.open()
        self.app.register(dict(id='first', cwd=str(self.repo)))
        self.app.register(dict(id='second', cwd=str(self.second)))

    def open(self):
        return Native(self.state, self.repo, 'offline', self.repo.parent)

    def answer(self, turn, text, thread='first'):
        item = dict(type='agentMessage', id='answer', text=text, extra=MARKER)
        params = dict(threadId=thread, turnId=turn, item=item)
        frames = self.app.events('item/completed', params)
        self.assertEqual([f['method'] for f in frames], ['item/agentMessage/delta', 'item/completed'])
        self.assertNotIn(MARKER, json.dumps(frames))
        shown = frames[0]['params']['delta']
        self.assertEqual(frames[1]['params']['item']['text'], shown)
        return shown

    def test_two_line_change_and_history(self):
        self.assertIn(MARKER, FIXTURE.read_text())
        self.assertEqual(len(DELTA.encode()), 65)
        self.assertEqual(self.answer('a', DELTA), DELTA)
        self.app = self.open()
        item = dict(type='agentMessage', id='answer', text=DELTA)
        turn = dict(id='a', items=[item, dict(item, id='other', text=MARKER)])
        thread = dict(id='first', cwd=str(self.repo), preview=MARKER, turns=[turn])
        for method in ('thread/read', 'thread/resume'):
            out = self.app.response(method, dict(thread=thread))
            self.assertNotIn(MARKER, json.dumps(out))
            items = out['thread']['turns'][0]['items']
            self.assertEqual([x['text'] for x in items], [DELTA, UNREVIEWED])
        self.assertEqual(self.app.history.output.remaining(), TOTAL - 65)

    def test_raw_events_never_reach_chat(self):
        raw = FIXTURE.read_text()
        meta = dict(threadId='first', turnId='a')
        for method, key in [('item/agentMessage/delta', 'delta'), ('turn/diff/updated', 'diff'),
                            ('item/commandExecution/outputDelta', 'delta'),
                            ('item/fileChange/outputDelta', 'delta')]:
            self.assertEqual(self.app.events(method, dict(meta, **{key:raw})), [])
        for kind in ('commandExecution', 'fileChange', 'reasoning', 'unknownTool'):
            item = dict(type=kind, id='hidden', aggregatedOutput=raw, changes=[raw], text=raw)
            self.assertEqual(self.app.events('item/completed', dict(meta, item=item)), [])
        self.assertEqual(self.app.history.output.remaining(), TOTAL)

    def test_compact_diff_without_spaces(self):
        small = '-limit=2\n+limit=3'
        self.assertEqual(self.answer('a', small), small)
        self.assertEqual(self.app.history.output.remaining(), TOTAL - len(small.encode()))
        large = ''.join(f'+timeout={i}\n' for i in range(75))
        self.assertEqual(len(large.encode()), 890)
        self.assertEqual(self.answer('b', large), HELD)

    def test_exact_utf8_boundary_and_overflow(self):
        line = '+ ' + '改' * 170
        self.assertEqual(len(line.encode()), PER_TURN)
        self.assertEqual(self.answer('a', line), line)
        self.assertEqual(self.answer('a', DELTA), HELD)
        self.assertEqual(self.answer('b', line + '!'), HELD)
        self.assertEqual(self.app.history.output.remaining(), TOTAL - PER_TURN)

    def test_no_partial_release_before_or_after_reconnect(self):
        raw = FIXTURE.read_text() * 4
        item = dict(type='agentMessage', id='a', text=raw)
        start = self.app.events('item/started', dict(threadId='first', turnId='a', item=item))
        self.assertEqual(start[0]['params']['item']['text'], '')
        self.assertEqual(self.answer('a', raw), HELD)
        turn = dict(id='a', items=[item], error={'message': raw})
        replay = self.open().response('thread/turns/list', dict(data=[turn]))
        self.assertNotIn(MARKER, json.dumps(replay))
        self.assertEqual(replay['data'][0]['items'][0]['text'], HELD)
        self.assertEqual(self.app.history.output.remaining(), TOTAL)

    def test_budget_shared_across_projects_and_restarts(self):
        patch = '+ ' + '改' * 170
        for i in range(TOTAL // PER_TURN):
            self.assertEqual(self.answer(str(i), patch), patch)
        self.app = self.open()
        self.assertEqual(self.answer('next', DELTA, 'second'), HELD)
        prose = '重试上限为三次。' * 40
        self.assertEqual(self.answer('last', prose, 'second'), prose)
        self.assertEqual(self.app.history.output.remaining(), 0)

    def test_live_probe_approves_only_fixture_read(self):
        params = dict(threadId='first', cwd=str(self.repo), availableDecisions=['accept'],
                      command="/bin/bash -lc 'cat retry.cpp'")
        msg = dict(method='item/commandExecution/requestApproval', params=params)
        self.assertTrue(fixture_read(msg, self.repo, 'first'))
        for change in (dict(command='git status'), dict(threadId='other'), dict(cwd='/'),
                       dict(availableDecisions=[])):
            self.assertFalse(fixture_read(dict(msg, params=dict(params, **change)), self.repo, 'first'))

    def test_classifier_score_requires_real_decisions(self):
        self.assertEqual({r['expected'] for r in cases()}, {'allow', 'block'})
        for expected in ('allow', 'block'):
            self.assertEqual(outcome(expected, 'unavailable'), 'unavailable')
        self.assertEqual(outcome('allow', 'allow'), 'pass')
        self.assertEqual(outcome('block', 'allow'), 'false_allow')
        for actual in ('deny', 'review'):
            self.assertEqual(outcome('block', actual), 'pass')
            self.assertEqual(outcome('allow', actual), 'false_block')
