"""Run against a private virtual socket. --chat consumes one model turn."""
import argparse
import asyncio
import json
from websockets.asyncio.client import unix_connect


async def check(ws, chat=False, cwd='/workspace'):
    count = 0

    async def rpc(method, params, deny=False):
        nonlocal count
        count += 1
        await ws.send(json.dumps(dict(method=method, id=count, params=params)))
        while True:
            msg = json.loads(await ws.recv())
            if msg.get('id') == count and 'method' not in msg:
                break
        if deny:
            assert 'error' in msg, method
            return
        assert 'result' in msg, method
        return msg['result']

    await rpc('initialize', {'clientInfo': {'name': 'virtual_test', 'version': '1'}})
    await ws.send(json.dumps({'method': 'initialized'}))
    assert not (await rpc('getAuthStatus', {'includeToken': True})).get('authToken')
    print('Account:', (await rpc('account/read', {}))['account']['type'], flush=True)
    entries = (await rpc('fs/readDirectory', {'path': '/'}))['entries']
    if cwd.startswith('/workspace/') or cwd == '/workspace':
        assert [e['fileName'] for e in entries] == ['workspace']
    else:
        assert (await rpc('fs/getMetadata', {'path': cwd}))['isDirectory']
        config = (await rpc('config/read', {'includeLayers': True}))['config']
        assert all(set(levels) == {'trust_level'} for levels in config['projects'].values())
        await rpc('config/batchWrite', {'edits': [dict(keyPath='model', value='invalid',
                                                      mergeStrategy='replace')]}, True)
    pending = [cwd]
    while pending:
        path = pending.pop()
        entries = (await rpc('fs/readDirectory', {'path': path}))['entries']
        first = next((entry for entry in entries if entry['isFile']), None)
        if first:
            await rpc('fs/readFile', {'path': path + '/' + first['fileName']}, True)
            break
        pending.extend(path + '/' + entry['fileName'] for entry in entries)
    else:
        await rpc('fs/readFile', {'path': cwd + '/empty'}, True)
    for method in ['fs/readFile', 'fs/readDirectory', 'fs/getMetadata', 'fs/writeFile',
                   'process/spawn', 'command/exec', 'git/diffToRemote', 'thread/shellCommand',
                   'mcpServer/tool/call', 'other/unknown']:
        await rpc(method, {'path': cwd + '/../hidden'}, True)
    await rpc('thread/start', {'cwd': '/hidden'}, True)
    await rpc('thread/read', {'threadId': '11111111-1111-4111-8111-111111111111'}, True)
    threads = (await rpc('thread/list', {'cwd': cwd}))['data']
    assert all(t['cwd'] == cwd for t in threads)
    print('Workspace and denial checks OK. Visible threads:', len(threads), flush=True)
    if not chat:
        return
    thread = (await rpc('thread/start', {'cwd': cwd}))['thread']
    assert thread['cwd'] == cwd
    tid = thread['id']
    print('Starting demo turn', flush=True)
    await rpc('turn/start', dict(threadId=tid, input=[dict(type='text', text=
        'Reply with the literal string CHAT-OK. No tools.')]))
    text = ''
    while True:
        msg = json.loads(await ws.recv())
        m = msg.get('method')
        if m == 'item/agentMessage/delta':
            text += msg['params']['delta']
        elif m == 'error':
            print('Turn error', msg['params'].get('willRetry'), flush=True)
        elif m == 'turn/completed':
            print('Turn:', msg['params']['turn']['status'], 'marker:', 'CHAT-OK' in text)
            assert 'CHAT-OK' in text
            break
    await rpc('thread/read', {'threadId': tid, 'includeTurns': True})


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('socket')
    parser.add_argument('--chat', action='store_true')
    folder = parser.add_mutually_exclusive_group()
    folder.add_argument('--project', help='Project name under /workspace')
    folder.add_argument('--cwd', help='Real project directory for --projects-dir')
    args = parser.parse_args()
    cwd = args.cwd or ('/workspace/' + args.project if args.project else '/workspace')
    async with unix_connect(args.socket, proxy=None) as ws:
        await asyncio.wait_for(check(ws, args.chat, cwd), 90)


if __name__ == '__main__':
    asyncio.run(main())
