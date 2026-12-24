"""Opt-in native chat check. Uses a disposable project and a fixed, read-only prompt."""
import argparse
import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile

from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve

from disclosure import TOTAL, digest
from native import Native, serve

FIXTURE = Path(__file__).parent / 'docs' / 'fixtures' / 'retry.cpp'
MARKER = 'FixtureOnlyUnchangedContext9347'
PROMPT = ('只用 cat retry.cpp 读取示例。把重试上限从 2 改为 3 会改哪一行？只回复两行 diff，'
          '原行前加 -，新行前加 +，保留原格式。不要上下文、说明或代码围栏。不要改文件。')
DELTA = '-constexpr int kMaxAttempts = 2;\n+constexpr int kMaxAttempts = 3;'


def project(base):
    repo = base / 'projects' / 'demo'
    repo.mkdir(parents=True)
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    (repo / 'retry.cpp').write_bytes(FIXTURE.read_bytes())
    subprocess.run(['git', '-C', str(repo), 'add', 'retry.cpp'], check=True)
    return repo


def require(value, message):
    if not value:
        raise RuntimeError(message)


def fixture_read(msg, repo, thread):
    # Test client only. Never grant a session-wide approval or run user-supplied input.
    p = msg.get('params', {})
    return (msg.get('method') == 'item/commandExecution/requestApproval'
            and thread is not None and p.get('threadId') == thread
            and p.get('cwd') == str(repo)
            and p.get('command') in ('cat retry.cpp', "/bin/bash -lc 'cat retry.cpp'")
            and 'accept' in p.get('availableDecisions', []))


async def check(ws, repo, output):
    seq = 0
    tid = None

    async def receive():
        raw = await ws.recv()
        msg = json.loads(raw)
        require(MARKER not in json.dumps(msg, ensure_ascii=False), 'Unexpected fixture marker')
        if 'method' in msg and 'id' in msg:
            require(fixture_read(msg, repo, tid), 'Unexpected approval or server request')
            await ws.send(json.dumps(dict(id=msg['id'], result=dict(decision='accept'))))
        return msg

    async def rpc(method, params, *, denied=False):
        nonlocal seq
        seq += 1
        await ws.send(json.dumps(dict(method=method, params=params, id=seq)))
        while True:
            msg = await receive()
            if 'method' not in msg and msg.get('id') == seq:
                require(('error' if denied else 'result') in msg, 'Unexpected response to ' + method)
                return msg.get('result')

    await rpc('initialize', dict(clientInfo=dict(name='delta_check', version='1'),
                                 capabilities=dict(experimentalApi=True)))
    await ws.send(json.dumps(dict(method='initialized')))
    listing = await rpc('fs/readDirectory', dict(path=str(repo)))
    require(any(e['fileName'] == 'retry.cpp' for e in listing['entries']), 'Missing fixture name')
    await rpc('fs/readFile', dict(path=str(repo / 'retry.cpp')), denied=True)
    await rpc('git/diffToRemote', dict(cwd=str(repo)), denied=True)
    thread = (await rpc('thread/start', dict(cwd=str(repo))))['thread']
    tid = thread['id']
    require(thread['cwd'] == str(repo), 'Unexpected workspace')
    started = await rpc('turn/start', dict(threadId=tid, input=[dict(type='text', text=PROMPT)]))
    turn = started['turn']['id']
    deltas, items = [], []
    while True:
        msg = await receive()
        method, p = msg.get('method'), msg.get('params', {})
        require(method not in ('turn/diff/updated', 'item/commandExecution/outputDelta',
                               'item/fileChange/outputDelta'), 'Unexpected raw event')
        if method == 'item/agentMessage/delta':
            deltas.append(p['delta'])
        elif method == 'item/completed' and p['item']['type'] == 'agentMessage':
            items.append(p['item']['text'])
        elif method == 'turn/completed' and p['turn']['id'] == turn:
            require(p['turn']['status'] == 'completed', 'Turn did not complete')
            break
    # A native worker can issue commentary before its final answer. Check all
    # visible messages, including commentary, without logging their content.
    require(deltas == items and items and items[-1].strip() == DELTA,
            'Expected a two-line final answer and one matching delta per item')
    unchanged = [line.strip() for line in FIXTURE.read_text().splitlines()
                 if len(line.strip()) > 5 and not line.startswith('constexpr')]
    require(all(line not in ''.join(items) for line in unchanged), 'Unchanged context in chat')
    require(all('kMaxAttempts' not in text for text in items[:-1]), 'Extra code in progress')
    before = output.remaining()
    with closing(sqlite3.connect(output.database)) as db:
        receipt = db.execute('SELECT cost,allowed FROM releases WHERE turn=? AND fingerprint=?',
                             (turn, digest(items[-1]))).fetchone()
    require(receipt == (len(items[-1].encode()), 1), 'Incorrect charge for delta')
    history = await rpc('thread/read', dict(threadId=tid, includeTurns=True))
    replay = [item['text'] for t in history['thread']['turns'] if t['id'] == turn
              for item in t['items'] if item['type'] == 'agentMessage']
    require(replay == items, 'Replay differs from live reply')
    require(output.remaining() == before, 'History charged twice')
    return len(items[-1].encode()), TOTAL - before


async def run(model):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        repo = project(base)
        state = base / 'state'
        state.mkdir(mode=0o700)
        app = Native(state, repo, model, repo.parent)
        socket = str(state / 'test.sock')
        async with unix_serve(lambda ws: serve(ws, app), socket, compression=None):
            async with unix_connect(socket, proxy=None) as ws:
                size, charged = await asyncio.wait_for(check(ws, repo, app.history.output), 150)
        require((repo / 'retry.cpp').read_bytes() == FIXTURE.read_bytes(), 'Fixture changed')
        print(f'PASS delta_bytes={size} charged_bytes={charged} replay=matched '
              'replay_cost=0 marker=absent file=denied git_diff=denied')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', required=True, help='Classifier model. Also uses one native worker turn.')
    asyncio.run(run(parser.parse_args().model))
