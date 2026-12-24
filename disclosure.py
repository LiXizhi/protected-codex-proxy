"""Output-only source disclosure accounting for the single-owner broker."""
import hashlib
import re
import sqlite3
import unicodedata

PER_TURN = 512
TOTAL = 8192
HELD = '[Reply withheld by the source policy. Ask for a plain-language explanation.]'
UNREVIEWED = '[Private or previously unreviewed message]'
DANGER = re.compile(
    r'https?://|data:|file://|!\[|\]\(|<img\b|-----BEGIN [^\n]*PRIVATE KEY|'
    r'\b(?:gh[pousr]_|github_pat_|sk-|AKIA)[a-zA-Z0-9_-]{14,}|'
    r'[A-Za-z0-9+/=_-]{64,}|(?:\b[0-9a-f]{2,3}[ ,:;]+){12,}|'
    r'(?:%[a-f0-9]{2}){6,}|(?:\\[xu][a-f0-9]{2,4}){4,}|[\x00-\x08\x0b-\x1f]',
    re.IGNORECASE)
# A diff marker is immediately followed by the original line, which may
# have no indentation. Count compact changes such as '+limit=3' too.
CODE = re.compile(
    r'[`{}]|~~~|^[ \t]*(?:#\s*(?:include|define|ifdef|pragma)|//|/\*|@@|[+-](?=[^\r\n]))|'
    r';\s*$|::|->|\b\w+\s*\([^()\n]*\)\s*[;{]|\b(?:class|struct|enum|void|int|float|bool|local|function|return)\s+\w+',
    re.MULTILINE)


def normalize(text):
    return re.sub(r'[\W_]+', '', unicodedata.normalize('NFKC', text).casefold()).encode()


def digest(text):
    return hashlib.sha256(text.encode()).digest()


class Disclosure:
    def __init__(self, database, sources):
        self.database = database
        self.corpus = b'\0'.join(normalize(raw.decode('utf-8', 'replace')) for raw in sources)
        with sqlite3.connect(database) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS releases(
              turn TEXT, fingerprint BLOB, cost INTEGER, allowed INTEGER,
              PRIMARY KEY(turn, fingerprint));
            CREATE TABLE IF NOT EXISTS boundary(id INTEGER PRIMARY KEY, tail BLOB);
            CREATE TABLE IF NOT EXISTS labels(thread TEXT PRIMARY KEY, label TEXT);
            CREATE TABLE IF NOT EXISTS prompts(fingerprint BLOB PRIMARY KEY);
            """)

    def prompt(self, texts):
        with sqlite3.connect(self.database, timeout=40) as db:
            db.executemany('INSERT OR IGNORE INTO prompts VALUES (?)', [(digest(s),) for s in texts])

    def matches(self, normalized):
        # A 40-byte matching run contains a 24-byte anchor at a 16-byte boundary.
        return any(normalized[i:i+24] in self.corpus for i in range(0, len(normalized)-23, 16))

    def classify(self, text):
        cleaned = unicodedata.normalize('NFKC', text)
        if DANGER.search(cleaned) or any(unicodedata.category(c) == 'Cf' for c in cleaned):
            return None
        if CODE.search(cleaned) or self.matches(normalize(cleaned)):
            return len(text.encode())
        return 0

    def release(self, turn, text):
        """Only a completed, server-authored assistant item can mint a release."""
        if not turn or not isinstance(text, str):
            return HELD
        cost = self.classify(text)
        key = (turn, digest(text))
        with sqlite3.connect(self.database, timeout=40) as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT allowed FROM releases WHERE turn=? AND fingerprint=?', key).fetchone()
            if old is not None:
                return text if old[0] else HELD
            total, current = db.execute(
                'SELECT coalesce(sum(cost),0),coalesce(sum(cost) FILTER (WHERE turn=?),0) FROM releases',
                (turn,)).fetchone()
            # Check adjacent messages too, across threads and service restarts.
            record = db.execute('SELECT tail FROM boundary WHERE id=1').fetchone()
            tail = record[0] if record else b''
            norm = normalize(text)
            if cost == 0 and tail and norm and any(
                    (tail + norm[:23])[i:i+24] in self.corpus
                    for i in range(max(0, min(len(tail), len(tail)+len(norm)-23)))):
                cost = len(text.encode())
            ok = cost is not None and current + cost <= PER_TURN and total + cost <= TOTAL
            if ok:
                db.execute('INSERT OR REPLACE INTO boundary VALUES (1,?)', ((tail+norm)[-23:],))
            db.execute('INSERT INTO releases VALUES (?,?,?,?)', (*key, cost if ok else 0, ok))
        return text if ok else HELD

    def remaining(self):
        with sqlite3.connect(self.database) as db:
            return max(0, TOTAL - db.execute('SELECT coalesce(sum(cost),0) FROM releases').fetchone()[0])

    def replay(self, turn, text, user=False):
        if not isinstance(text, str):
            return UNREVIEWED
        with sqlite3.connect(self.database, timeout=40) as db:
            if user:
                ok = db.execute('SELECT 1 FROM prompts WHERE fingerprint=?', (digest(text),)).fetchone()
            else:
                ok = db.execute('SELECT allowed FROM releases WHERE turn=? AND fingerprint=?',
                                (turn, digest(text))).fetchone()
        return UNREVIEWED if ok is None else (text if ok[0] else HELD)

    def title(self, thread_id, first=None):
        with sqlite3.connect(self.database, timeout=40) as db:
            if first:
                db.execute('INSERT OR IGNORE INTO labels VALUES (?,?)',
                           (thread_id, ' '.join(first.split())[:72]))
            row = db.execute('SELECT label FROM labels WHERE thread=?', (thread_id,)).fetchone()
            return row[0] if row else 'Workspace chat ' + str(thread_id)[-6:]


def keep(data, *keys):
    return {key: data[key] for key in keys if key in data}


class ClientView:
    """Construct only public chat records. Never forward raw deltas or tool items."""

    def __init__(self, output):
        self.output = output

    def item(self, raw, turn, stage='history'):
        kind = raw.get('type')
        if kind not in ('userMessage', 'agentMessage'):
            return None
        item = keep(raw, 'id', 'type', 'startedAtMs', 'completedAtMs')
        if kind == 'userMessage':
            item['content'] = [
                dict(type='text', text=self.output.replay(turn, c.get('text'), user=True),
                     text_elements=[]) for c in raw.get('content', []) if c.get('type') == 'text']
        else:
            text = raw.get('text')
            if stage == 'start':
                item['text'] = ''
            elif stage == 'finish':
                item['text'] = self.output.release(turn, text)
            else:
                item['text'] = self.output.replay(turn, text)
            if raw.get('phase') in ('commentary', 'final_answer'):
                item['phase'] = raw['phase']
        return item

    def turn(self, raw):
        out = keep(raw, 'id', 'itemsView', 'status', 'startedAt', 'completedAt', 'durationMs',
                   'rootTurnId', 'clientTurnId')
        out['items'] = [x for i in raw.get('items', []) if (x := self.item(i, raw['id']))]
        out['error'] = {'message': 'Private turn failed'} if raw.get('error') else None
        return out

    def thread(self, raw):
        out = keep(raw, 'cliVersion', 'createdAt', 'cwd', 'ephemeral', 'id', 'modelProvider',
                   'projectId', 'sessionId', 'status', 'updatedAt', 'recencyAt', 'model',
                   'historyMode', 'reasoningEffort', 'canAcceptDirectInput')
        out['source'] = 'appServer'
        out['name'] = out['preview'] = self.output.title(raw['id'])
        out['turns'] = [self.turn(t) for t in raw.get('turns', [])]
        return out

    def page(self, name, raw):
        out = keep(raw, 'nextCursor', 'backwardsCursor')
        if name == 'thread/items/list':
            rows = []
            for entry in raw['data']:
                item = self.item(entry['item'], entry['turnId'])
                if item:
                    rows.append(dict(item=item, turnId=entry['turnId']))
            out['data'] = rows
        elif name == 'thread/list':
            out['data'] = [self.thread(t) for t in raw['data']]
        else:
            out['data'] = [self.turn(t) for t in raw['data']]
        return out

    def result(self, name, raw):
        if name in ('thread/items/list', 'thread/list', 'thread/turns/list'):
            return self.page(name, raw)
        if name in ('thread/start', 'thread/resume', 'thread/read'):
            out = keep(raw, 'approvalPolicy', 'approvalsReviewer', 'cwd', 'model', 'modelProvider',
                       'sandbox', 'reasoningEffort', 'serviceTier', 'itemsBackwardsCursor',
                       'turnsBackwardsCursor')
            out['thread'] = self.thread(raw['thread'])
            if raw.get('initialTurnsPage'):
                out['initialTurnsPage'] = self.page('thread/turns/list', raw['initialTurnsPage'])
            return out
        if name == 'turn/start':
            return {'turn': self.turn(raw['turn'])}
        if name == 'turn/steer':
            return keep(raw, 'turnId')
        if name == 'thread/unsubscribe':
            return keep(raw, 'status')
        if name.startswith(('thread/', 'turn/')):
            return {}
        return raw  # only separate, allowlisted setup and account RPCs

    def events(self, method, p):
        """Synthetic delta only after classification, followed by the completed item."""
        meta = keep(p, 'threadId', 'turnId')
        if method in ('item/started', 'item/completed'):
            complete = method == 'item/completed'
            item = self.item(p['item'], p['turnId'], 'finish' if complete else 'start')
            if item is None:
                return []
            if complete and item['type'] == 'agentMessage':
                return [dict(method='item/agentMessage/delta',
                             params=dict(meta, itemId=item['id'], delta=item['text'])),
                        dict(method=method, params=dict(meta, item=item))]
            out = dict(meta, item=item)
        elif method == 'thread/started':
            out = dict(thread=self.thread(p['thread']))
        elif method in ('turn/started', 'turn/completed'):
            out = dict(meta, turn=self.turn(p['turn']))
        elif method == 'thread/name/updated':
            out = dict(meta, threadName=self.output.title(p['threadId']))
        elif method == 'thread/status/changed':
            out = dict(meta, status=p['status'])
        elif method == 'account/rateLimits/updated':
            out = keep(p, 'rateLimits')
        else:
            return []
        return [dict(method=method, params=out)]
