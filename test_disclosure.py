import concurrent.futures
import json
from pathlib import Path
import tempfile
import unittest

from disclosure import ClientView, Disclosure, HELD, UNREVIEWED, TOTAL, PER_TURN


class DisclosureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / 'private.db'
        self.source = 'UniqueSampleNameForOfflineSyntheticMessageTests'
        self.output = Disclosure(self.db, [self.source.encode()])
        self.view = ClientView(self.output)

    def test_prose_is_free_and_accounting_uses_bytes(self):
        prose = 'The issue is likely caused by a stale viewport. ' * 60
        self.assertEqual(self.output.release('a', prose), prose)
        self.assertEqual(self.output.remaining(), TOTAL)
        code = 'int 变量;'
        self.assertEqual(self.output.release('a', code), code)
        self.assertEqual(self.output.remaining(), TOTAL - len(code.encode()))
        self.assertEqual(self.output.release('a', code), code)
        self.assertEqual(self.output.remaining(), TOTAL - len(code.encode()))
        self.assertEqual(self.output.release('a', 'int 名;\n' * 100), HELD)

    def test_normalized_and_short_split(self):
        sample = ' '.join(self.source.lower())
        self.assertEqual(self.output.release('a', sample), sample)
        self.assertEqual(self.output.remaining(), TOTAL-len(sample))
        self.output.release('b', self.source[:15])
        left = self.output.remaining()
        reopened = Disclosure(self.db, [self.source.encode()])
        reopened.release('c', self.source[15:30])
        self.assertEqual(reopened.remaining(), left-15)

    def test_block_suspicious_output(self):
        for text in ('A'*100, 'file:///private', '![foo](https://example.invalid)',
                     'a\u200bhidden', '%41'*12, 'sk-' + 's'*18):
            self.assertEqual(self.output.release('t', text), HELD)
            self.assertEqual(self.output.replay('t', text), HELD)

    def test_persistent_concurrent_limit_and_free_prose(self):
        msg = 'int z;\n' * 72 + '// close'
        self.assertEqual(len(msg), PER_TURN)
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            results = list(pool.map(lambda i: self.output.release(str(i), msg), range(24)))
        self.assertEqual(results.count(msg), TOTAL//PER_TURN)
        reopen = Disclosure(self.db, [])
        self.assertEqual(reopen.remaining(), 0)
        self.assertEqual(reopen.release('new', 'int a;'), HELD)
        self.assertEqual(reopen.release('new', 'Review is pending.'), 'Review is pending.')

    def test_untrusted_events_and_history(self):
        secret = 'int syntheticCanary;\n' * 80
        item = dict(type='agentMessage', id='i', text=secret, questions=[secret])
        params = dict(item=item, turnId='t', threadId='c')
        events = self.view.events
        self.assertEqual(events('item/agentMessage/delta', dict(delta=secret[:10])), [])
        self.assertEqual(events('turn/diff/updated', dict(diff=secret)), [])
        self.assertEqual(events('item/completed', dict(params, item={'type':'reasoning','text':secret})), [])
        self.assertNotIn('Canary', json.dumps(events('item/started', params)))
        completed = events('item/completed', params)
        self.assertNotIn('Canary', json.dumps(completed))
        self.assertEqual(completed[0]['params']['delta'], HELD)
        self.assertEqual(completed[1]['params']['item']['text'], HELD)
        tool = dict(type='unknownFutureTool', contentItems=[secret])
        turn = dict(id='t', status='completed', items=[tool,item], error={'message':secret})
        thread = dict(id='c', name=secret, preview=secret, turns=[turn], extra=secret)
        for name, raw in [
            ('turn/start', dict(turn=turn)),
            ('thread/read', dict(thread=thread)),
            ('thread/list', dict(data=[thread])),
            ('thread/turns/list', dict(data=[turn])),
            ('thread/items/list', dict(data=[dict(turnId='t',item=t) for t in [tool,item]])),
            ('thread/resume', dict(thread=thread, initialTurnsPage=dict(data=[turn]))),
        ]:
            rendered = json.dumps(self.view.result(name, raw))
            self.assertNotIn('Canary', rendered)
            self.assertIn(HELD, rendered)
        self.assertEqual(self.output.replay('bad', 'uncleared'), UNREVIEWED)
        self.assertEqual(self.output.replay('t', secret, user=True), UNREVIEWED)

    def test_turn_limit_covers_multiple_items(self):
        first = 'int a;\n' * 60
        self.assertEqual(self.output.release('t',first),first)
        self.assertEqual(self.output.release('t','int b;\n'*25), HELD)
        self.assertEqual(self.output.replay('t', first), first)
        self.assertEqual(self.output.replay('another', first), UNREVIEWED)
