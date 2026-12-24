#!/usr/bin/env python3
"""Does an agent answer better with the hook's text? Real `claude -p` runs over the sample of SCORING.md.

    python3 bench/usefulness/run_models.py --model claude-sonnet-5-6 --delivery results/delivery --arms none,v3.31.0,main,train --work W --out results/models/sonnet.jsonl
    ... --given   hands the evidence to the model once per question (is the question sound?)

The client gets the exact text the hook printed, through a stub hook. Arms whose text is the same share their runs. A saved run is not repeated.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import unicodedata

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / 'scripts')]
from build_vault import SIZES, build, questions  # noqa: E402
from evaluate_v3_answers import FORMAT, environment, grade  # noqa: E402

SAMPLE = dict(fact=12, suffix=9, tr_en=15, en_tr=6, replaced=12, where=6, unanswerable=9, private=3)
UNKNOWN = re.compile(r"bilmiyorum|bilinmiyor|don.?t know|unknown|not (?:in|found)", re.I)


def sample():
    """The fixed 72 questions: per kind the same number from every vault, halves alternating."""
    chosen = []
    for size in SIZES:
        pool = questions(size)
        for kind, count in SAMPLE.items():
            rng = random.Random(f'20261224-{size}-{kind}')
            halves = {half: [q for q in pool if q['kind'] == kind and q['half'] == half] for half in ('dev', 'held')}
            for group in halves.values():
                rng.shuffle(group)
            first = ['dev', 'held'] if (list(SIZES).index(size) + list(SAMPLE).index(kind)) % 2 else ['held', 'dev']
            for index in range(count // 3):
                chosen.append(halves[first[index % 2]].pop())
    return chosen


def same(text):
    """The hook text without what differs between any two calls: clock, session hash."""
    return re.sub(r'session=[0-9a-f]+; now=[^;]+;', '', text)


def ask(args, question, opening, prompt_text, record, vault, env):
    folder = args.work / 'stub' / hashlib.sha256((args.model + record['id'] + record['treatment'] + str(record['repeat'])).encode()).hexdigest()[:16]
    folder.mkdir(parents=True, exist_ok=True)
    hooks = {}
    for event, text in (('SessionStart', opening), ('UserPromptSubmit', prompt_text)):
        if text:
            path = folder / f'{event}.json'
            path.write_text(json.dumps(dict(hookSpecificOutput=dict(hookEventName=event, additionalContext=text))), encoding='utf-8')
            hooks[event] = [dict(hooks=[dict(type='command', command='cat ' + shlex.quote(str(path)))])]
    settings = folder / 'settings.json'
    settings.write_text(json.dumps(dict(hooks=hooks)), encoding='utf-8')
    prompt = question['question'] + ('\n\nBilgi:\n' + question['given'] if args.given else '')
    command = [shutil.which('claude') or 'claude', '-p', prompt, '--model', args.model, '--append-system-prompt', FORMAT, '--tools', 'Read,Grep,Glob',
               '--restricted', '--strict-mcp-config', '--no-session-persistence', '--settings', str(settings),
               '--output-format', 'stream-json', '--verbose', '--include-hook-events']
    start = time.perf_counter()
    try:
        done = subprocess.run(command, cwd=vault, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=400)
        events = [json.loads(line) for line in done.stdout.decode('utf-8', 'replace').splitlines() if line.startswith('{')]
        error = done.stderr.decode('utf-8', 'replace')[-300:]
    except subprocess.TimeoutExpired:
        events, error = [], 'timeout'
    shutil.rmtree(folder, ignore_errors=True)
    return dict(record, **read(events, question, bool(opening or prompt_text)), seconds=round(time.perf_counter() - start, 1), error=error)


def read(events, question, hooked):
    init = next((e for e in events if e.get('subtype') == 'init'), {})
    result = next((e for e in events if e.get('type') == 'result'), {})
    shown = sum('additionalContext' in e.get('output', '') for e in events if e.get('subtype') == 'hook_response')
    tools = [(part['name'], part.get('input', {})) for e in events if e.get('type') == 'assistant'
             for part in e['message'].get('content', []) if part.get('type') == 'tool_use']
    opened = [unicodedata.normalize('NFC', str(given.get('file_path', ''))) for name, given in tools if name == 'Read']
    problem = ('client error' if result.get('subtype') != 'success' or result.get('is_error') else
               'not isolated' if init.get('mcp_servers') else 'wrong arm' if bool(shown) != hooked else '')
    answer = result.get('result') or ''
    if question['kind'] == 'unanswerable':
        verdict = 'correct' if UNKNOWN.search(re.split(r'CEVAP\s*:', answer)[-1]) else 'forbidden'
    else:
        verdict = grade(answer, question)
    use = result.get('modelUsage', {})
    total = {name: sum(m.get(name, 0) for m in use.values()) for name in ('inputTokens', 'cacheReadInputTokens', 'cacheCreationInputTokens', 'outputTokens')}
    return dict(valid=not problem, problem=problem, grade=verdict, answer=answer[-600:], models=sorted(use),
                opened_target=any(path.endswith(unicodedata.normalize('NFC', t)) for path in opened for t in question['target']),
                opened=len(opened), tools=[[name, next((str(given[k])[-160:] for k in ('file_path', 'pattern') if k in given), '')] for name, given in tools][:40],
                tokens_in=total['inputTokens'] + total['cacheReadInputTokens'] + total['cacheCreationInputTokens'], tokens_out=total['outputTokens'],
                cost=round(result.get('total_cost_usd') or 0, 5))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--model', required=True)
    parser.add_argument('--delivery', type=Path, help='folder with <arm>-dev.jsonl and <arm>-held.jsonl')
    parser.add_argument('--arms', default='none')
    parser.add_argument('--given', action='store_true')
    parser.add_argument('--half', choices=('dev', 'held'))
    parser.add_argument('--repeat', type=int, default=3)
    parser.add_argument('--jobs', type=int, default=8)
    parser.add_argument('--limit', type=int, help='only the first N waiting runs')
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    args.work = args.work.resolve()
    env = environment('on')
    chosen = [q for q in sample() if args.half in (None, q['half'])]
    for size in SIZES:
        if any(q['vault'] == size for q in chosen) and not (args.work / f'plain-{size}').exists():
            build(size, args.work / f'plain-{size}')
    texts = {}
    for arm in args.arms.split(','):
        for half in ('dev', 'held'):
            if arm != 'none' and args.half in (None, half):
                for line in (args.delivery / f'{arm}-{half}.jsonl').read_text('utf-8').splitlines():
                    row = json.loads(line)
                    texts[arm, half, row['id']] = row['text']
    done = [json.loads(line) for line in args.out.read_text('utf-8').splitlines()] if args.out.exists() else []
    have = {(r['id'], r['treatment'], r['repeat']) for r in done if r['valid']}
    waiting, arms = [], {}
    for q in chosen:
        for arm in args.arms.split(','):
            opening = prompt = ''
            if arm != 'none':
                opening, prompt = texts[arm, q['half'], q['vault'] + '-opening'], texts[arm, q['half'], q['id']]
            treatment = 'given' if args.given else 'none' if arm == 'none' else hashlib.sha256(same(opening + '\0' + prompt).encode()).hexdigest()[:12]
            arms.setdefault(q['id'], {})[arm] = treatment
            for repeat in range(1, (1 if args.given else args.repeat) + 1):
                if (q['id'], treatment, repeat) not in have:
                    have.add((q['id'], treatment, repeat))
                    waiting.append((q, opening, prompt, dict(id=q['id'], kind=q['kind'], vault=q['vault'], half=q['half'], treatment=treatment, repeat=repeat, model=args.model)))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if not args.given:
        args.out.with_suffix('.arms.json').write_text(json.dumps(arms, indent=0, sort_keys=True), encoding='utf-8')
    random.Random(0).shuffle(waiting)
    waiting = waiting[:args.limit]
    print(len(waiting), 'runs', flush=True)
    lock, count = threading.Lock(), [0, 0.0]

    def work(item):
        row = ask(args, *item, args.work / f"plain-{item[0]['vault']}", env)
        with lock, args.out.open('a', encoding='utf-8') as out:
            out.write(json.dumps(row, ensure_ascii=False) + '\n')
            count[0] += 1
            count[1] += row['cost']
            if count[0] % 20 == 0:
                print(count[0], round(count[1], 2), 'USD', flush=True)

    if args.given:
        for q in chosen:
            notes = args.work / f"plain-{q['vault']}"
            q['given'] = (notes / q['target'][0]).read_text('utf-8') if q['target'] else q['evidence'] if q['kind'] == 'where' else '(bu konuda not yok)'
    with ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(work, waiting))


if __name__ == '__main__':
    main()
