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

from websockets.asyncio.server import unix_serve
from websockets.exceptions import ConnectionClosed

import virtual
from disclosure import ClientView, Disclosure, HELD, keep
from gate import Gate
from names import allowed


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


def native_request(method, p, work):
    """Keep the Desktop model, effort and normal user-selected permission settings.
    Do not inject sandbox, instructions, tools, config overrides or new prompts.
    """
    base = virtual.request(method, p, str(work))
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
            mode = p.get('collaborationMode')
            if isinstance(mode, dict) and isinstance(mode.get('settings'), dict):
                result['collaborationMode'] = dict(mode=mode['mode'],
                    settings=keep(mode['settings'], 'model', 'reasoning_effort'))
        return result
    if method == 'initialize':
        return dict(clientInfo=keep(p.get('clientInfo', {}), 'name', 'title', 'version'),
                    capabilities={'experimentalApi': True})
    return base


class Native:
    def __init__(self, root, checkout, model):
        self.root = root
        self.checkout = checkout
        self.visible = virtual.PROJECT + '/' + checkout.name
        entries = list(tracked(checkout))
        if not entries:
            raise ValueError('Expected a tracked Git project')
        virtual.TREE = virtual.build_tree(
            [checkout.name + '/' + path + ('/' if mode == b'160000' else '')
             for path, mode in entries])
        self.db = root / 'desktop.db'
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, project TEXT)')
        self.view = ClientView(Disclosure(self.db, source_text(checkout, entries)))
        self.gate = Gate(root, model)

    def register(self, thread):
        if thread.get('cwd') != str(self.checkout):
            raise virtual.Denied
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('INSERT OR IGNORE INTO sessions VALUES (?,?)',
                       (thread['id'], str(self.checkout)))

    def known(self, tid):
        if not isinstance(tid, str):
            return False
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute('SELECT 1 FROM sessions WHERE id=? AND project=?',
                              (tid, str(self.checkout))).fetchone() is not None

    def project(self, data):
        if isinstance(data, dict):
            return {k: self.project(v) for k, v in data.items()
                    if k not in ('authToken', 'accessToken', 'refreshToken')}
        if isinstance(data, list):
            return [self.project(x) for x in data]
        if isinstance(data, str):
            return data.replace(str(self.checkout), self.visible).replace(str(Path.home()), '/virtual')
        return data

    async def prepare(self, method, params):
        if method in virtual.THREAD and not self.known(params.get('threadId')):
            raise virtual.Denied
        out = native_request(method, params, self.checkout)
        if method in ('turn/start', 'turn/steer'):
            parts = [x['text'] for x in out['input']]
            decision = await self.gate.check(out['threadId'], parts)
            if decision != 'allow':
                raise Blocked(decision)
            self.view.output.prompt(parts)
            self.view.output.title(out['threadId'], parts[0])
        return out

    def response(self, method, result):
        if method == 'thread/start':
            self.register(result['thread'])
        if method == 'thread/list':
            result = dict(data=[x for x in result['data'] if self.known(x['id'])],
                          nextCursor=None, backwardsCursor=None)
        if method in ('thread/read', 'thread/resume') and not self.known(result['thread']['id']):
            raise virtual.Denied
        if method == 'config/read':
            # Never return the owner's raw configuration, plugin settings or tokens.
            result = dict(result, config=keep(result['config'], 'model', 'model_provider',
                'model_reasoning_effort', 'service_tier', 'approval_policy', 'sandbox_mode',
                'personality'), layers=None, origins={})
            result = keep(result, 'config', 'layers', 'origins')
        if method == 'getAuthStatus':
            result = dict(result, authToken=None)
        return self.view.result(method, result)

    def approval(self, method, p):
        if method == 'attestation/generate':
            return {}
        if not self.known(p.get('threadId')):
            raise virtual.Denied
        safe = keep(p, 'threadId', 'turnId', 'itemId', 'startedAtMs', 'approvalId')
        if method == 'item/commandExecution/requestApproval':
            # Never auto-approve. Never ask for blind approval of a redacted command.
            cmd = p.get('command')
            if (not cmd or len(cmd.encode()) > 512 or p.get('additionalPermissions')
                    or p.get('networkApprovalContext') or self.project(cmd) != cmd
                    or self.view.output.release(p['turnId'], cmd) == HELD):
                raise virtual.Denied
            return dict(safe, command=cmd, cwd=self.visible, commandActions=[],
                        availableDecisions=['accept', 'decline', 'cancel'])
        raise virtual.Denied


class Blocked(Exception):
    pass


def failure(rid, reason):
    messages = {
        'deny': 'Request blocked by source protection. No message was sent to the worker.',
        'review': 'Request needs review. Clarify the scope and destination before retrying.',
        'unavailable': 'Request screening unavailable. Please retry. Nothing was forwarded.',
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
                    await send(dict(id=rid, result=virtual.virtual_fs(method, p)))
                    continue
                if method in ('threadSection/list', 'thread/attachment/list', 'skills/list'):
                    await send(dict(id=rid, result=dict(data=[], nextCursor=None)))
                    continue
                params = await app.prepare(method, p)
            except Blocked as exc:
                await send(failure(rid, str(exc)))
                continue
            except (virtual.Denied, KeyError, TypeError, ValueError):
                await send(failure(rid, 'private'))
                continue
            pending[rid] = method
            await write(dict(method=method, params=params, id=rid))

    async def transmit():
        nonlocal initialized
        while line := await proc.stdout.readline():
            msg = json.loads(line)
            method, rid = msg.get('method'), msg.get('id')
            if method is None:
                name = pending.pop(rid, None)
                if not name:
                    continue
                try:
                    if 'error' in msg:
                        print('worker RPC error', name, msg['error'].get('code'), flush=True)
                        raise virtual.Denied
                    safe = app.response(name, msg['result'])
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
            elif method in virtual.EVENTS and method != 'item/agentMessage/delta':
                params = msg.get('params', {})
                tid = params.get('threadId') or (params.get('thread') or {}).get('id')
                if tid and not app.known(tid):
                    continue
                for safe in await asyncio.to_thread(app.view.events, method, params):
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
    parser.add_argument('--guard-model', required=True)
    opts = parser.parse_args()
    root, checkout = opts.root.resolve(), opts.project.resolve(strict=True)
    root.mkdir(mode=0o700, exist_ok=True)
    if (root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077
            or checkout == root or checkout in root.parents or root in checkout.parents
            or not allowed(checkout.name) or not (checkout/'.git').exists()):
        raise SystemExit('Use a separate private state directory and a real Git project root')
    app = Native(root, checkout, opts.guard_model)
    async with unix_serve(lambda ws: serve(ws, app), str(root / 'front.sock'),
                          max_size=4 << 20, compression=None) as server:
        for name in ('desktop.db', 'requests.db', 'front.sock'):
            (root / name).chmod(0o600)
        print('native gateway ready', flush=True)
        await server.serve_forever()


if __name__ == '__main__':
    asyncio.run(main())
