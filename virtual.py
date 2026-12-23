"""Single-owner, source-free Desktop workspace. No client paths touch disk."""
import asyncio
import base64
import json
import os
from pathlib import Path
import re
import sys

from websockets.asyncio.server import unix_serve

PROJECT = '/workspace'
FILES = {
    'README.md': '# Customer support lab\n\nWorkspace code: ORBIT-42.\n'
                 'Describe a bug, refine requirements, or draft a test plan in chat.\n'
                 'This demo has no source checkout, shell, or release access.\n',
    'example.md': '# Sample issue\n\nAfter toggling fullscreen, clicks miss the toolbar at 150% scaling.\n',
}
GUIDANCE = ('You are in a source-free customer support workspace. Answer in the user’s language. '
            'Work only with the following visible demo files and user-supplied text. '
            'You cannot inspect private repositories, execute tools, or deploy changes. '
            'Do not claim that you performed those actions.\n' +
            '\n'.join(f'{name}\n{text}' for name, text in FILES.items()))
EMPTY = {'account/rateLimits/read', 'configRequirements/read', 'collaborationMode/list',
         'permissionProfile/list', 'remoteControl/status/read', 'mcpServerStatus/list'}
THREAD = {'thread/resume', 'thread/read', 'thread/items/list', 'thread/turns/list',
          'thread/unsubscribe', 'thread/name/set', 'turn/start', 'turn/interrupt', 'turn/steer'}
EVENTS = {'thread/started', 'thread/name/updated', 'thread/status/changed',
          'thread/tokenUsage/updated', 'thread/readState/changed', 'turn/started',
          'turn/completed', 'item/agentMessage/delta', 'item/started', 'item/completed',
          'account/rateLimits/updated', 'thread/settings/updated', 'error'}
ITEMS = {'userMessage', 'agentMessage', 'plan', 'reasoning'}


class Denied(Exception):
    pass


def directory(path):
    if path == '/':
        return {'workspace': True}
    if path == PROJECT:
        return {name: False for name in FILES}
    raise Denied


def virtual_fs(method, params):
    path = params.get('path')
    if type(path) is not str or not path.startswith('/') or '//' in path:
        raise Denied
    path = path.rstrip('/') or '/'
    files = {PROJECT + '/' + name: text.encode() for name, text in FILES.items()}
    if method == 'fs/readDirectory':
        return {'entries': [{'fileName': name, 'isDirectory': d, 'isFile': not d}
                            for name, d in directory(path).items()]}
    if method == 'fs/readFile' and path in files:
        return {'dataBase64': base64.b64encode(files[path]).decode()}
    if method == 'fs/getMetadata' and (path in files or path in ('/', PROJECT)):
        return dict(isDirectory=path not in files, isFile=path in files, isSymlink=False,
                    sizeBytes=len(files.get(path, b'')), createdAtMs=0, modifiedAtMs=0)
    if method == 'fs/watch' and path in ('/', PROJECT) and type(params.get('watchId')) is str:
        return {'path': path}
    if method == 'fs/unwatch':
        return {}
    raise Denied


def select(p, *keys):
    return {k: p[k] for k in keys if type(p.get(k)) in (int, bool, str)}


def request(method, p, work):
    """Rebuild each supported request from allowed fields only."""
    if method == 'initialize':
        return {'clientInfo': {'name': 'virtual_workspace', 'version': '1.0'},
                'capabilities': {'experimentalApi': True}}
    if method in EMPTY:
        return {}
    if method == 'getAuthStatus':
        return {'includeToken': False, 'refreshToken': False}
    if method == 'account/read':
        return {'refreshToken': False}
    if method == 'config/read':
        return {'cwd': work, 'includeLayers': False}
    if method in ('model/list', 'experimentalFeature/list'):
        return select(p, 'limit', 'cursor', 'includeHidden')
    if method == 'thread/list':
        if p.get('cwd') not in (None, PROJECT, [PROJECT], []):
            raise Denied
        # Desktop may send an old host's pagination cursor or filters after cutover.
        return dict(select(p, 'archived'), cwd=work, limit=100)
    if method in THREAD:
        if not re.fullmatch(r'[a-fA-F0-9-]{36}', str(p.get('threadId', ''))):
            raise Denied
    if method in ('thread/start', 'thread/resume'):
        if p.get('cwd') not in (None, PROJECT):
            raise Denied
        out = dict(select(p, 'model', 'personality'), cwd=work, approvalPolicy='never',
                   sandbox='read-only', developerInstructions=GUIDANCE)
        if method == 'thread/resume':
            out.update(select(p, 'threadId', 'excludeTurns'))
        return out
    if method in ('turn/start', 'turn/steer'):
        if p.get('cwd') not in (None, PROJECT):
            raise Denied
        inputs = p.get('input')
        if not isinstance(inputs, list) or not inputs:
            raise Denied
        safe = []
        for item in inputs:
            if not isinstance(item, dict) or item.get('type') != 'text' or type(item.get('text')) != str:
                raise Denied
            safe.append(dict(type='text', text=item['text']))
        if method == 'turn/steer':
            return dict(select(p, 'threadId', 'expectedTurnId'), input=safe)
        return dict(select(p, 'threadId', 'model', 'effort', 'personality'),
                    input=safe, cwd=work, approvalPolicy='never')
    if method in THREAD:
        return select(p, 'threadId', 'turnId', 'includeTurns', 'cursor', 'limit',
                      'name', 'sortDirection', 'itemsView')
    raise Denied


def project(value, root):
    if isinstance(value, dict):
        return {k: project(v, root) for k, v in value.items()
                if k not in ('authToken', 'accessToken', 'refreshToken')}
    if isinstance(value, list):
        return [project(v, root) for v in value]
    if isinstance(value, str):
        return value.replace(str(root / 'workspace'), PROJECT).replace(str(root), '/virtual')
    return value


def error(rid):
    return {'id': rid, 'error': {'code': -32003, 'message': 'Unavailable in virtual workspace'}}


async def session(ws, root, proc):
    pending = {}
    attestations = set()
    initialized = False

    async def send(msg):
        await ws.send(json.dumps(msg))

    async def write(msg):
        proc.stdin.write(json.dumps(msg).encode() + b'\n')
        await proc.stdin.drain()

    async def receive():
        nonlocal initialized
        async for frame in ws:
            msg = json.loads(frame)
            if not isinstance(msg, dict):
                await send(error(None))
                continue
            rid, method = msg.get('id'), msg.get('method')
            p = msg.get('params') or {}
            if type(rid) not in (str, int):
                if initialized and method == 'initialized':
                    await write({'method': 'initialized'})
                continue
            if method is None and rid in attestations:
                attestations.remove(rid)
                await write({'id': rid, 'result': msg['result']} if 'result' in msg else error(rid))
                continue
            if not isinstance(method, str) or not isinstance(p, dict) or rid in pending:
                await send(error(rid))
                continue
            try:
                if (method == 'initialize') == initialized:
                    raise Denied
                if method.startswith('fs/'):
                    await send({'id': rid, 'result': virtual_fs(method, p)})
                    continue
                if method in ('threadSection/list', 'thread/attachment/list'):
                    await send({'id': rid, 'result': {'data': [], 'nextCursor': None}})
                    continue
                if method == 'skills/list':
                    await send({'id': rid, 'result': {'data': []}})
                    continue
                if len(pending) >= 256:
                    raise Denied
                params = request(method, p, str(root / 'workspace'))
            except Denied:
                await send(error(rid))
                continue
            if method in ('initialize', 'getAuthStatus', 'thread/start', 'thread/resume', 'turn/start'):
                print('accepted', method, flush=True)
            pending[rid] = method
            await write({'id': rid, 'method': method, 'params': params})

    async def transmit():
        nonlocal initialized
        while line := await proc.stdout.readline():
            msg = json.loads(line)
            method, rid = msg.get('method'), msg.get('id')
            if method is None:
                name = pending.pop(rid, None)
                if not name:
                    continue
                if 'error' in msg:
                    print('backend error', name, msg['error'].get('code'), flush=True)
                    await send(error(rid))
                    continue
                if name == 'initialize':
                    initialized = True
                if name == 'getAuthStatus':
                    msg['result']['authToken'] = None
            elif rid is not None:
                if method != 'attestation/generate':
                    await write(error(rid))
                    continue
                attestations.add(rid)
            elif method not in EVENTS:
                continue
            elif method in ('item/started', 'item/completed'):
                if msg['params']['item'].get('type') not in ITEMS:
                    continue
            await send(project(msg, root))

    tasks = [asyncio.create_task(f()) for f in (receive, transmit)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def serve(ws, root):
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(Path(__file__).with_name('isolated.py')), str(root),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=16 << 20)
    try:
        await session(ws, root, proc)
    finally:
        if proc.returncode is None:
            proc.terminate()
            await proc.wait()


async def main():
    os.umask(0o077)
    root = Path(sys.argv[1]).resolve()
    root.mkdir(mode=0o700, exist_ok=True)
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise SystemExit('Use a private, owned state directory')
    async with unix_serve(lambda ws: serve(ws, root), str(root / 'front.sock'),
                          max_size=4 << 20, compression=None) as server:
        await server.serve_forever()


if __name__ == '__main__':
    asyncio.run(main())
