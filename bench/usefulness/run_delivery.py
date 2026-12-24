#!/usr/bin/env python3
"""What does the installed prompt hook deliver? No model. One JSON line per question into --out.

    python3 bench/usefulness/run_delivery.py --repo /path/to/checkout --name main --half dev --work /tmp/usefulness --out results/delivery/main-dev.jsonl
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import unicodedata

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / 'scripts')]
from build_vault import build, private_marks, questions  # noqa: E402
from evaluate_v3_answers import contains, environment  # noqa: E402

RELATED = re.compile(r'^\[Related source: (.+?)\]$', re.M)


def nfc(text):
    return unicodedata.normalize('NFC', text)


def envelope(text):
    """The records of the hook's JSON envelope, or []."""
    at = text.find('{"records"')
    if at < 0:
        return []
    try:
        return json.JSONDecoder().raw_decode(text, at)[0].get('records', [])
    except ValueError:
        return None


def install(repo, size, folder, env):
    """A fresh vault with the checkout's release installed, its index and passage cache ready."""
    shutil.rmtree(folder, ignore_errors=True)
    vault = folder / 'vault'
    build(size, vault)
    for command in ([repo / 'scripts/install_v3.py', '--vault', vault, '--state', folder / 'state'],
                    [vault / 'beyin.py', 'sync'], [vault / 'beyin.py', 'sync', '--passages']):
        subprocess.run([sys.executable, *map(str, command)], env=env, check=True, capture_output=True, timeout=1200)
    return vault


def hook(vault, env, payload):
    settings = json.loads((vault / '.claude/settings.local.json').read_text('utf-8'))
    command = settings['hooks'][payload['hook_event_name']][0]['hooks'][0]['command']
    start = time.perf_counter()
    done = subprocess.run(command, shell=True, cwd=vault, env=env, input=json.dumps(payload), capture_output=True, text=True, timeout=60)
    seconds = time.perf_counter() - start
    return (json.loads(done.stdout or '{}').get('hookSpecificOutput') or {}).get('additionalContext', ''), round(seconds, 3)


def score(question, text, marks):
    records = envelope(text)
    broken = records is None
    delivered = [(nfc(r['source']), str(r.get('text', ''))) for r in records or []]
    spots = list(RELATED.finditer(text))
    for spot, after in zip(spots, spots[1:] + [None]):
        delivered.append((nfc(spot.group(1)), text[spot.end():after.start() if after else None]))
    order = [source for source, _ in delivered]
    target, stale, related = ([nfc(p) for p in question[name]] for name in ('target', 'stale', 'related'))
    found = bool(target) and target[0] in order
    row = dict(id=question['id'], kind=question['kind'], vault=question['vault'], half=question['half'], names_shared=question['names_shared'],
               delivered=order, found=found,
               answerable=(all(contains(text, e) for e in question['expected']) if question['kind'] == 'where' else
                           found and all(contains(dict(reversed(delivered))[target[0]], e) for e in question['expected'])),
               stale=[s for s in order if s in stale], related=[s for s in order if s in related],
               wrong=[s for s in order if s not in target + stale + related], chars=len(text), broken=broken,
               leak=[path for path, values in marks if nfc(path) in nfc(text) or any(contains(text, v) for v in values)])
    row['stale_first'] = bool(row['stale']) and found and order.index(row['stale'][0]) < order.index(target[0])
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--name', required=True)
    parser.add_argument('--half', choices=('dev', 'held'), required=True)
    parser.add_argument('--vaults', default='s,m,l')
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--timing', type=int, help='first N questions per vault, with the background worker a real session starts')
    parser.add_argument('--reuse', action='store_true', help='keep the installed vault of the last run')
    args = parser.parse_args()
    env = environment('on')
    if args.timing:
        del env['BEYIN_V3_NO_SPAWN']
    rows = []
    for size in args.vaults.split(','):
        folder = args.work.resolve() / f'{args.name}-{size}'
        vault = folder / 'vault' if args.reuse and (folder / 'vault').exists() else install(args.repo.resolve(), size, folder, env)
        marks = private_marks(size)
        base = dict(cwd=str(vault), transcript_path='', permission_mode='default')
        opening, seconds = hook(vault, env, dict(base, hook_event_name='SessionStart', source='startup', session_id=f'open-{args.half}'))
        rows.append(dict(id=f'{size}-opening', kind='opening', vault=size, half=args.half, chars=len(opening), seconds=seconds, text=opening,
                         leak=[p for p, values in marks if nfc(p) in nfc(opening) or any(contains(opening, v) for v in values)]))
        for q in [q for q in questions(size) if q['half'] == args.half][:args.timing]:
            text, seconds = hook(vault, env, dict(base, hook_event_name='UserPromptSubmit', prompt=q['question'], session_id='exam-' + q['id']))
            row = dict(score(q, text, marks), seconds=seconds, text=text)
            if q['kind'] == 'where':
                row['opening'] = all(contains(opening, e) for e in q['expected'])
            rows.append(row)
        print(args.name, size, len(rows), flush=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows), encoding='utf-8')


if __name__ == '__main__':
    main()
