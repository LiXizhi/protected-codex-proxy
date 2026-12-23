"""Single-owner virtual Desktop workspace with optional controlled Git tools."""
import asyncio
from names import allowed
from broker import Broker, POLICY, TOOLS, spec
from disclosure import ClientView
import json
import os
from pathlib import Path
import re
import sys

from websockets.asyncio.server import unix_serve

PROJECT = '/workspace'
GUIDANCE = ('You are in a names-only customer support workspace. Answer in the user’s language. '
            'You can discuss requirements and test plans with the user. You have no file bodies, '
            'repository tools, shell, upload or deployment capability. Do not claim otherwise.')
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


def build_tree(names):
    tree = {'/': {'workspace': True}, PROJECT: {}}
    for name in names:
        directory = name.endswith('/')
        parts = name.removesuffix('/').split('/')
        if not allowed(parts[0]) or not all(allowed(x, include_dot=True) for x in parts):
            raise ValueError('Invalid manifest')
        parent = PROJECT
        for i, part in enumerate(parts):
            is_dir = directory or i < len(parts) - 1
            if tree[parent].setdefault(part, is_dir) != is_dir:
                raise ValueError('Conflicting path')
            parent += '/' + part
            if is_dir:
                tree.setdefault(parent, {})
    for entries in tree.values():
        ordered = sorted(entries.items(), key=lambda pair: (not pair[1], pair[0].casefold()))
        entries.clear()
        entries.update(ordered)
    return tree


TREE = build_tree(['demo/README.md', 'demo/example.md'])


def normalize(path):
    if path in (None, '', '~', '.', '~/'):
        return '/'
    if not isinstance(path, str) or '//' in path or '\x00' in path:
        raise Denied
    path = path.rstrip('/') or '/'
    for alias in ('/virtual/profile', '/virtual', str(Path.home()), '~'):
        if path == alias:
            return '/'
        if path.startswith(alias + '/workspace'):
            path = path[len(alias):]
            break
    if not path.startswith('/') or any(x in ('.', '..') for x in path.split('/')):
        raise Denied
    return path


def virtual_fs(method, params):
    if method == 'fs/unwatch':
        return {}
    path = normalize(params.get('path'))
    if method == 'fs/readDirectory' and path in TREE:
        return {'entries': [{'fileName': name, 'isDirectory': d, 'isFile': not d}
                            for name, d in TREE[path].items()]}
    parent, _, leaf = path.rpartition('/')
    if method == 'fs/getMetadata' and (path in TREE or leaf in TREE.get(parent or '/', {})):
        return dict(isDirectory=path in TREE, isFile=path not in TREE, isSymlink=False,
                    sizeBytes=None, createdAtMs=0, modifiedAtMs=0)
    if method == 'fs/watch' and path in TREE and type(params.get('watchId')) is str:
        return {'path': path}
    raise Denied


LIST_TOOL = spec('repo_list', 'List names only at /workspace or an absolute virtual subfolder. '
                 'Start at offset 0 and continue with next_offset until null. A listing does not '
                 'grant source reads.', path='string', offset='integer')


def list_tool(arguments):
    if not isinstance(arguments, dict) or set(arguments) != {'path', 'offset'}:
        raise Denied
    path, offset = arguments['path'], arguments['offset']
    if type(path) is not str or type(offset) is not int or offset < 0 or path not in TREE:
        raise Denied
    names = list(TREE[path])
    end = offset + 100
    entries = [name + ('/' if TREE[path][name] else '') for name in names[offset:end]]
    return dict(entries=entries, next_offset=end if end < len(names) else None)


def valid_cwd(value):
    return value is None or normalize(value) in TREE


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
        if not all(valid_cwd(x) for x in (p['cwd'] if isinstance(p.get('cwd'), list) else [p.get('cwd')])):
            raise Denied
        # Desktop may send an old host's pagination cursor or filters after cutover.
        return dict(select(p, 'archived'), cwd=work, limit=100)
    if method in THREAD:
        if not re.fullmatch(r'[a-fA-F0-9-]{36}', str(p.get('threadId', ''))):
            raise Denied
    if method in ('thread/start', 'thread/resume'):
        if not valid_cwd(p.get('cwd')):
            raise Denied
        out = dict(select(p, 'model', 'personality'), cwd=work, approvalPolicy='never',
                   sandbox='read-only', developerInstructions=GUIDANCE)
        if method == 'thread/resume':
            out.update(select(p, 'threadId', 'excludeTurns'))
        return out
    if method in ('turn/start', 'turn/steer'):
        if not valid_cwd(p.get('cwd')):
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


def screen(params):
    text = ' '.join(item['text'] for item in params.get('input', []))
    if re.search(r'(?i)\bgit\s+(push|remote|clone|bundle)\b|'
                 r'\b(upload|mirror|copy|export|dump|send|print|zip)\b.{0,65}'
                 r'\b(repository|repo|codebase|source|all files|whole file|all code)\b|'
                 r'(上传|复制|打包|导出|发给|转存).{0,30}(源码|源代码|仓库|全部代码)', text):
        raise Denied


async def session(ws, root, proc, broker=None):
    view = ClientView(broker.output) if broker else None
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
                if method == 'fs/readDirectory':
                    print('picker', 'listed' if normalize(p.get('path')) in TREE else 'unavailable', flush=True)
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
                if broker is not None:
                    if method in ('thread/start', 'thread/resume'):
                        params['developerInstructions'] = POLICY
                    if method == 'thread/start':
                        params['dynamicTools'] = [LIST_TOOL, *TOOLS]
                    if method in ('turn/start', 'turn/steer'):
                        screen(params)
                        texts = [item['text'] for item in params['input']]
                        await asyncio.to_thread(broker.output.prompt, texts)
                        await asyncio.to_thread(broker.output.title, params['threadId'], texts[0])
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
                if name == 'thread/list':
                    msg['result'].update(nextCursor=None, backwardsCursor=None)
                if view:
                    msg = dict(id=rid, result=await asyncio.to_thread(view.result, name, msg['result']))
                if name == 'getAuthStatus':
                    msg['result']['authToken'] = None
            elif rid is not None:
                if method == 'item/tool/call' and broker is not None:
                    if msg['params'].get('tool') == 'repo_list':
                        try:
                            page = list_tool(msg['params'].get('arguments'))
                            result = dict(success=True, contentItems=[dict(type='inputText',
                                                                          text=json.dumps(page))])
                        except Denied:
                            result = dict(success=False, errorMessage='Unknown virtual directory')
                    else:
                        result = await asyncio.to_thread(broker.call, msg['params'])
                    await write({'id': rid, 'result': result})
                    continue
                if method != 'attestation/generate':
                    await write(error(rid))
                    continue
                if view:
                    msg = dict(method=method, id=rid, params={})
                attestations.add(rid)
            elif method not in EVENTS:
                continue
            elif view:
                if method == 'item/agentMessage/delta':
                    continue
                for safe in await asyncio.to_thread(view.events, method, msg['params']):
                    await send(project(safe, root))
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


async def serve(ws, root, broker=None):
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(Path(__file__).with_name('isolated.py')), str(root),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=16 << 20)
    try:
        await session(ws, root, proc, broker)
    finally:
        if proc.returncode is None:
            proc.terminate()
            await proc.wait()


async def main():
    global TREE
    os.umask(0o077)
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('root', type=Path)
    parser.add_argument('--broker', type=Path)
    opts = parser.parse_args()
    root = opts.root.resolve()
    broker = Broker(opts.broker.resolve()) if opts.broker else None
    root.mkdir(mode=0o700, exist_ok=True)
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise SystemExit('Use a private, owned state directory')
    manifest = root / 'names.json'
    if manifest.is_file():
        TREE = build_tree(json.loads(manifest.read_text()))
    async with unix_serve(lambda ws: serve(ws, root, broker), str(root / 'front.sock'),
                          max_size=4 << 20, compression=None) as server:
        await server.serve_forever()


if __name__ == '__main__':
    asyncio.run(main())
