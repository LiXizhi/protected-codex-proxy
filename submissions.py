"""Desktop follow-up queue. Store receipts, never a second copy of the prompt."""
from contextlib import closing
import json
import sqlite3

from disclosure import digest, keep
from virtual import Denied, request

PREFIX = 'thread/queue/'
QUEUE = {PREFIX + op for op in ('list', 'add', 'update', 'start', 'delete', 'reorder')}
WRITES = {PREFIX + 'add', PREFIX + 'update'}
SETTINGS = {'thread/settings/update', 'turn/settings/update'}


def input_text(p):
    # Apply the same text-only validation as a direct turn. No attachments or
    # unreviewed client metadata are passed along with a queued submission.
    return request('turn/start', {'threadId': p['threadId'], 'input': p['input']}, '')['input']


def identifier(value):
    if not isinstance(value, str) or not 0 < len(value) <= 256:
        raise Denied
    return value


def fingerprint(items):
    return digest(json.dumps([item['text'] for item in items], ensure_ascii=False))


class Receipts:
    def __init__(self, db):
        self.db = db
        with closing(sqlite3.connect(db)) as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS screened_queue(
                thread TEXT, submission TEXT, message TEXT, fingerprint BLOB,
                PRIMARY KEY(thread,submission))''')

    def get(self, thread, submission):
        with closing(sqlite3.connect(self.db)) as conn:
            return conn.execute('SELECT message,fingerprint FROM screened_queue '
                                'WHERE thread=? AND submission=?', (thread, submission)).fetchone()

    def prepare(self, method, p):
        tid = p['threadId']
        out = dict(threadId=tid)
        if method == PREFIX + 'list':
            out.update(keep(p, 'cursor', 'limit'))
            return out
        if method in WRITES:
            out['input'] = input_text(p)
        if method == PREFIX + 'add':
            out['clientUserMessageId'] = identifier(p['clientUserMessageId'])
            return out
        if method == PREFIX + 'reorder':
            ids = p['queuedSubmissionIds']
            if not isinstance(ids, list) or len(ids) > 256:
                raise Denied
            out['queuedSubmissionIds'] = ids
        else:
            # Always select an explicit, screened entry. Never start an
            # unspecified queue head from some other native client.
            ids = [p['queuedSubmissionId']]
            out['queuedSubmissionId'] = ids[0]
        if not all(self.get(tid, identifier(uid)) for uid in ids):
            raise Denied
        return out

    def entry(self, raw, tid, submitted=None):
        uid = identifier(raw['id'])
        client = identifier(raw['clientUserMessageId'])
        items = input_text(dict(threadId=tid, input=raw['input']))
        stamp = fingerprint(items)
        if submitted is None:
            if self.get(tid, uid) != (client, stamp):
                raise Denied
        else:
            if (stamp != fingerprint(submitted['input'])
                    or submitted.get('queuedSubmissionId', uid) != uid
                    or submitted.get('clientUserMessageId', client) != client):
                raise Denied
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute('INSERT OR REPLACE INTO screened_queue VALUES (?,?,?,?)',
                             (tid, uid, client, stamp))
        return dict(id=uid, clientUserMessageId=client, input=items)

    def response(self, method, raw, sent, view):
        tid = sent['threadId']
        if method in WRITES:
            return dict(queuedSubmission=self.entry(raw['queuedSubmission'], tid, sent))
        if method == PREFIX + 'list':
            entries = []
            for item in raw['data']:
                try:
                    entries.append(self.entry(item, tid))
                except (Denied, KeyError, TypeError):
                    continue
            return dict(data=entries, nextCursor=raw.get('nextCursor'))
        if method in (PREFIX + 'delete', PREFIX + 'start'):
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute('DELETE FROM screened_queue WHERE thread=? AND submission=?',
                             (tid, sent['queuedSubmissionId']))
            if method == PREFIX + 'start':
                return dict(turn=view.turn(raw['turn']))
            return dict(deleted=raw.get('deleted') is True)
        return {}
