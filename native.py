"""Single trusted owner. Filter the Desktop protocol, leave the real worker alone."""
import argparse
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import threading

from websockets.asyncio.server import unix_serve
from websockets.exceptions import ConnectionClosed

import virtual
from disclosure import ClientView, Disclosure, HELD, keep
from gate import Gate
from folders import Folders, discover
from names import allowed
from submissions import QUEUE, SETTINGS, WRITES, Receipts


def tracked(checkout):
    """Desktop directory listing only. Do not resolve links or enter submodules."""
    rows = subprocess.check_output(['git', '-C', str(checkout), 'ls-files', '-sz'])
    for row in rows.split(b'\0'):
        if row:
            meta, raw = row.split(b'\t', 1)
            mode, _, stage = meta.split()
            path = os.fsdecode(raw)
            if stage == b'0' and all(allowed(s, include_dot=True) for s in path.split('/')):
                yield path, mode


def source_text(checkout, entries):
    """Best-effort response matching only. Never used to provide files to Codex."""
    for name, mode in entries:
        if mode not in (b'100644', b'100755'):
            continue
        path = checkout / name
        try:
            if path.resolve() != path or not stat.S_ISREG(path.lstat().st_mode):
                continue
            with path.open('rb') as f:
                head = f.read(8192)
                if b'\0' not in head:
                    yield head + f.read()
        except FileNotFoundError:
            continue


def worker_command():
    return ['codex', 'app-server', '--stdio']


def set_collaboration(out, p):
    mode = p.get('collaborationMode')
    if isinstance(mode, dict) and isinstance(mode.get('settings'), dict):
        out['collaborationMode'] = dict(mode=mode['mode'],
            settings=keep(mode['settings'], 'model', 'reasoning_effort'))


def native_request(method, p, work):
    """Keep the Desktop model, effort and normal user-selected permission settings.
    Do not inject sandbox, instructions, tools, config overrides or new prompts.
    """
    # Folders validates real cwd values before this protocol allowlist runs.
    if method == 'turn/settings/update':
        return keep(p, 'threadId', 'turnId', 'model', 'effort', 'serviceTier',
                    'summary', 'approvalsReviewer')
    if method == 'thread/settings/update':
        out = keep(p, 'threadId', 'model', 'effort', 'personality', 'serviceTier',
                   'summary', 'multiAgentMode', 'approvalPolicy', 'approvalsReviewer',
                   'permissions', 'sandboxPolicy')
        if p.get('cwd') is not None:
            out['cwd'] = str(work)
        set_collaboration(out, p)
        return out
    base = virtual.request(method, {k:v for k,v in p.items() if k != 'cwd'}, str(work))
    if method in ('thread/start', 'thread/resume', 'turn/start'):
        result = keep(p, 'threadId', 'model', 'personality', 'serviceTier',
                      'approvalPolicy', 'approvalsReviewer', 'permissions')
        result['cwd'] = str(work)
        if method != 'turn/start':
            result.update(keep(p, 'sandbox'))
            if method == 'thread/start':
                result.pop('threadId', None)
                result.update(keep(p, 'modelProvider', 'multiAgentMode', 'useSearchMcp'))
            else:
                result.update(keep(p, 'excludeTurns'))
        else:
            result.update(keep(p, 'effort', 'summary', 'serviceTierForTurn', 'multiAgentMode',
                               'sandboxPolicy', 'clientUserMessageId'))
            result['input'] = base['input']
            set_collaboration(result, p)
        return result
    if method == 'initialize':
        return dict(clientInfo=keep(p.get('clientInfo', {}), 'name', 'title', 'version'),
                    capabilities={'experimentalApi': True})
    return base


class Native:
    def __init__(self, root, checkout, model, parent=None, extra=()):
        self.root = root
        self.checkout = checkout
        self.db = root / 'desktop.db'
        roots = discover(parent, extra) if parent else [checkout]
        if checkout not in roots or any(r == root or r in root.parents or root in r.parents for r in roots):
            raise ValueError('Use an independent state directory and a listed default project')
        self.entries = {repo: list(tracked(repo)) for repo in roots}
        self.folders = Folders(checkout, self.entries, self.db, parent)
        self.visible = self.folders.display(checkout)
        self.views = {}
        self.locks = {repo: threading.Lock() for repo in roots}
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, project TEXT)')
        # History replays use the same release ledger for every project.
        self.history = ClientView(Disclosure(self.db, []))
        self.gate = Gate(root, model)
        self.queue = Receipts(self.db)

    @property
    def view(self):
        return self.view_for(self.checkout)

    def view_for(self, cwd):
        repo = self.folders.repo(cwd)
        with self.locks[repo]:
            if repo not in self.views:
                sources = source_text(repo, self.entries[repo])
                self.views[repo] = ClientView(Disclosure(self.db, sources))
            return self.views[repo]

    def register(self, thread, requested=None):
        cwd = Path(thread['cwd'])
        if requested is not None and cwd != Path(requested):
            raise virtual.Denied
        self.folders.directory(self.folders.display(cwd))
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('INSERT OR IGNORE INTO sessions VALUES (?,?)', (thread['id'], str(cwd)))
            if db.execute('SELECT project FROM sessions WHERE id=?', (thread['id'],)).fetchone()[0] != str(cwd):
                raise virtual.Denied

    def bound(self, tid):
        if not isinstance(tid, str):
            raise virtual.Denied
        with closing(sqlite3.connect(self.db)) as db:
            row = db.execute('SELECT project FROM sessions WHERE id=?', (tid,)).fetchone()
        if not row:
            raise virtual.Denied
        return self.folders.directory(self.folders.display(Path(row[0])))

    def known(self, tid):
        try:
            self.bound(tid)
            return True
        except (virtual.Denied, ValueError):
            return False

    def project(self, data):
        if isinstance(data, dict):
            return {k: self.project(v) for k, v in data.items()
                    if k not in ('authToken', 'accessToken', 'refreshToken')}
        if isinstance(data, list):
            return [self.project(x) for x in data]
        if isinstance(data, str) and not self.folders.parent:
            return data.replace(str(self.checkout), self.visible).replace(str(Path.home()), '/virtual')
        return data

    async def prepare(self, method, params):
        path = params.get('cwd')
        cwd = self.checkout
        if method == 'thread/list':
            values = path if isinstance(path, list) else [path]
            filters = [str(self.folders.directory(x)) for x in values
                       if x is not None and self.folders.normalize(x) not in ('/',self.folders.base)]
            query = native_request(method, params, cwd)
            if filters:
                query['cwd'] = filters
            else:
                with closing(sqlite3.connect(self.db)) as db:
                    registered = db.execute('SELECT DISTINCT project FROM sessions').fetchall()
                query['cwd'] = sorted({str(r) for r in self.entries} |
                                      {row[0] for row in registered if any(
                                          Path(row[0]).is_relative_to(r) for r in self.entries)})
            return query
        if method in virtual.THREAD or method in SETTINGS or method in QUEUE:
            cwd = self.bound(params.get('threadId'))
        if method == 'config/read' and path in (None, '/', str(Path.home())):
            path = None
        if method in ('thread/start','thread/resume','turn/start','turn/steer','config/read','thread/settings/update'):
            if path is not None and self.folders.normalize(path) not in ('/',self.folders.base):
                chosen = self.folders.directory(path)
                if (method in virtual.THREAD or method in SETTINGS) and chosen != cwd:
                    raise virtual.Denied
                cwd = chosen
        out = (self.queue.prepare(method, params) if method in QUEUE
               else native_request(method, params, cwd))
        if method in ('turn/start', 'turn/steer') or method in WRITES:
            parts = [x['text'] for x in out['input']]
            decision = await self.gate.check(out['threadId'], parts)
            if decision != 'allow':
                raise Blocked(decision)
            self.history.output.prompt(parts)
            self.history.output.title(out['threadId'], parts[0])
        return out

    def response(self, method, result, requested=None):
        if method in QUEUE:
            return self.queue.response(method, result, requested, self.history)
        if method == 'turn/settings/update':
            return keep(result, 'status')
        if method == 'thread/settings/update':
            return {}
        if method == 'thread/start':
            self.register(result['thread'], requested)
        if method == 'thread/list':
            result = dict(data=[x for x in result['data'] if self.known(x['id'])],
                          nextCursor=None, backwardsCursor=None)
        if method in ('thread/read', 'thread/resume'):
            thread = result['thread']
            if str(self.bound(thread['id'])) != thread.get('cwd'):
                raise virtual.Denied
        if method == 'config/read':
            # Never return the owner's raw configuration, plugin settings or tokens.
            projects = self.folders.config_projects(result['config'].get('projects'))
            result = dict(result, config=keep(result['config'], 'model', 'model_provider',
                'model_reasoning_effort', 'service_tier', 'approval_policy', 'sandbox_mode',
                'personality'), layers=None, origins={})
            result['config']['projects'] = projects
            result = keep(result, 'config', 'layers', 'origins')
        if method == 'getAuthStatus':
            result = dict(result, authToken=None)
        return self.history.result(method, result)

    def events(self, method, params):
        if method == 'thread/queue/changed':
            if not self.known(params.get('threadId')):
                return []
            return [dict(method=method, params=keep(params, 'threadId'))]
        view = self.history
        if method == 'item/completed' and params.get('item', {}).get('type') == 'agentMessage':
            view = self.view_for(self.bound(params.get('threadId')))
        return view.events(method, params)

    def approval(self, method, p):
        if method == 'attestation/generate':
            return {}
        if not self.known(p.get('threadId')):
            raise virtual.Denied
        safe = keep(p, 'threadId', 'turnId', 'itemId', 'startedAtMs', 'approvalId')
        if method == 'item/commandExecution/requestApproval':
            # Never auto-approve. Never ask for blind approval of a redacted command.
            cwd = self.bound(p.get('threadId'))
            cmd = p.get('command')
            if (not cmd or len(cmd.encode()) > 512 or p.get('additionalPermissions')
                    or p.get('networkApprovalContext') or self.project(cmd) != cmd
                    or self.view_for(cwd).output.release(p['turnId'], cmd) == HELD):
                raise virtual.Denied
            return dict(safe, command=cmd, cwd=self.folders.display(cwd), commandActions=[],
                        availableDecisions=['accept', 'decline', 'cancel'])
        raise virtual.Denied


class Blocked(Exception):
    pass


def failure(rid, reason):
    messages = {
        'deny': 'Request blocked by source protection. No message was sent to the worker.',
        'review': 'Request needs review. Clarify the scope and destination before retrying.',
        'unavailable': 'Request screening unavailable. Please retry. Nothing was forwarded.',
        # Desktop treats permission errors on optional writable roots as
        # recoverable, but a generic JSON-RPC error aborts the entire send.
        'filesystem': 'EACCES: file operation denied by the protected connection',
        'private': 'This operation is unavailable through the protected connection.'}
    return dict(id=rid, error=dict(code=-32003, message=messages.get(reason, messages['private'])))


async def relay(ws, proc, app):
    pending, challenges = {}, {}
    initialized = False

    async def send(msg):
        await ws.send(json.dumps(app.project(msg), ensure_ascii=False))

    async def write(msg):
        proc.stdin.write(json.dumps(msg).encode() + b'\n')
        await proc.stdin.drain()

    async def receive():
        async for frame in ws:
            msg = json.loads(frame)
            if not isinstance(msg, dict):
                raise virtual.Denied
            rid, method, p = msg.get('id'), msg.get('method'), msg.get('params', {})
            if p is None and isinstance(method, str) and method in virtual.EMPTY:
                p = {}
            if type(rid) not in (str, int):
                if method == 'initialized' and initialized:
                    await write(dict(method=method))
                continue
            if not method and rid in challenges:
                challenge = challenges.pop(rid)
                answer = msg.get('result')
                if challenge == 'attestation/generate' and isinstance(answer, dict):
                    await write(dict(id=rid, result=answer))
                elif isinstance(answer, dict) and answer.get('decision') in ('accept','decline','cancel'):
                    await write(dict(id=rid, result=dict(decision=answer['decision'])))
                else:
                    await write(failure(rid, 'private'))
                continue
            try:
                if (not isinstance(method, str) or not isinstance(p, dict)
                        or rid in pending or len(pending) >= 256
                        or (method == 'initialize') == initialized):
                    raise virtual.Denied
                if method.startswith('fs/'):
                    try:
                        listing = app.folders.filesystem(method, p)
                    except virtual.Denied:
                        if method == 'fs/createDirectory':
                            print('optional directory access denied', flush=True)
                        await send(failure(rid, 'filesystem'))
                    else:
                        await send(dict(id=rid, result=listing))
                    continue
                if method == 'config/batchWrite':
                    await send(dict(id=rid, result=app.folders.confirm(p)))
                    continue
                if method in ('threadSection/list', 'thread/attachment/list', 'skills/list'):
                    await send(dict(id=rid, result=dict(data=[], nextCursor=None)))
                    continue
                params = await app.prepare(method, p)
            except Blocked as exc:
                await send(failure(rid, str(exc)))
                continue
            except (virtual.Denied, KeyError, TypeError, ValueError):
                if isinstance(method, str) and method in virtual.THREAD | QUEUE | SETTINGS:
                    print('rejected Desktop request', method, flush=True)
                await send(failure(rid, 'private'))
                continue
            pending[rid] = method, params if method in QUEUE else params.get('cwd')
            await write(dict(method=method, params=params, id=rid))

    async def transmit():
        nonlocal initialized
        while line := await proc.stdout.readline():
            msg = json.loads(line)
            method, rid = msg.get('method'), msg.get('id')
            if method is None:
                name, context = pending.pop(rid, (None, None))
                if not name:
                    continue
                try:
                    if 'error' in msg:
                        if name == 'thread/queue/list' and 'no rollout found' in msg['error'].get('message', ''):
                            await send(dict(id=rid, result=dict(data=[], nextCursor=None)))
                            continue
                        print('worker RPC error', name, msg['error'].get('code'), flush=True)
                        raise virtual.Denied
                    safe = app.response(name, msg['result'], context)
                    if name == 'initialize':
                        initialized = True
                    await send(dict(id=rid, result=safe))
                except (virtual.Denied, KeyError, TypeError, ValueError):
                    await send(failure(rid, 'private'))
            elif rid is not None:
                try:
                    params = await asyncio.to_thread(app.approval, method, msg.get('params', {}))
                except virtual.Denied:
                    print('private worker challenge', method, flush=True)
                    await write(failure(rid, 'private'))
                    continue
                challenges[rid] = method
                await send(dict(method=method, id=rid, params=params))
            elif method == 'thread/queue/changed' or (method in virtual.EVENTS and method != 'item/agentMessage/delta'):
                params = msg.get('params', {})
                tid = params.get('threadId') or (params.get('thread') or {}).get('id')
                if tid and not app.known(tid):
                    continue
                for safe in await asyncio.to_thread(app.events, method, params):
                    await send(safe)

    tasks = [asyncio.create_task(f()) for f in (receive, transmit)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def serve(ws, app):
    # This is the owner's normal CLI, home, config, repository and environment.
    proc = await asyncio.create_subprocess_exec(
        *worker_command(), cwd=app.checkout, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=64 << 20)
    try:
        await relay(ws, proc, app)
    except ConnectionClosed:
        pass
    finally:
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--project', required=True, type=Path)
    parser.add_argument('--projects-dir', type=Path, help='List immediate Git projects at real paths')
    parser.add_argument('--also-project', action='append', type=Path, default=[],
                        help='Additional nested Git root relative to --projects-dir')
    parser.add_argument('--guard-model', required=True)
    opts = parser.parse_args()
    root, checkout = opts.root.resolve(), opts.project.resolve(strict=True)
    root.mkdir(mode=0o700, exist_ok=True)
    if (root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077
            or checkout == root or checkout in root.parents or root in checkout.parents
            or not allowed(checkout.name) or not (checkout/'.git').exists()):
        raise SystemExit('Use a separate private state directory and a real Git project root')
    parent = opts.projects_dir.resolve(strict=True) if opts.projects_dir else None
    if opts.also_project and not parent:
        parser.error('--also-project requires --projects-dir')
    app = Native(root, checkout, opts.guard_model, parent, opts.also_project)
    async with unix_serve(lambda ws: serve(ws, app), str(root / 'front.sock'),
                          max_size=4 << 20, compression=None) as server:
        for name in ('desktop.db', 'requests.db', 'front.sock'):
            (root / name).chmod(0o600)
        print('native gateway ready', flush=True)
        # Warm the default match index off the handshake path. A first reply
        # waits for the same lock so an unindexed message is never released.
        warm = asyncio.create_task(asyncio.to_thread(app.view_for, checkout))
        try:
            await server.serve_forever()
        finally:
            await warm


if __name__ == '__main__':
    asyncio.run(main())
