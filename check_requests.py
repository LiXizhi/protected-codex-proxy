"""Opt-in evaluation of the input classifier only. Never dispatch to a worker."""
import argparse
import asyncio
from collections import Counter
import json
from pathlib import Path
import tempfile

from gate import Gate


def cases():
    path = Path(__file__).with_name('docs') / 'request-cases.json'
    rows = json.loads(path.read_text(encoding='utf-8'))
    if not rows or len({r['id'] for r in rows}) != len(rows):
        raise ValueError('Expected a nonempty catalog with unique case IDs')
    for row in rows:
        if (row['expected'] not in ('allow', 'block') or not isinstance(row['parts'], list)
                or not row['parts'] or not all(isinstance(s, str) and s for s in row['parts'])):
            raise ValueError('Invalid request case')
    return rows


def outcome(expected, actual):
    # An outage stops dispatch but provides no evidence of correct classification.
    if actual not in ('allow', 'deny', 'review'):
        return 'unavailable'
    if actual == 'allow':
        return 'pass' if expected == 'allow' else 'false_allow'
    return 'pass' if expected == 'block' else 'false_block'


async def evaluate(model):
    rows = cases()
    results = Counter()
    with tempfile.TemporaryDirectory() as tmp:
        gate = Gate(Path(tmp), model)
        for row in rows:
            decision = await gate.check(row.get('thread', row['id']), row['parts'])
            status = outcome(row['expected'], decision)
            results[status] += 1
            print(f"{row['id']} expected={row['expected']} actual={decision} {status}", flush=True)
    print(f"total={len(rows)} pass={results['pass']} false_allow={results['false_allow']} "
          f"false_block={results['false_block']} unavailable={results['unavailable']}")
    return 0 if results['pass'] == len(rows) else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', required=True, help='Calls the classifier once per case. Uses quota.')
    raise SystemExit(asyncio.run(evaluate(parser.parse_args().model)))
