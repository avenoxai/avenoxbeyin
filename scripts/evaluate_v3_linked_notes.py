#!/usr/bin/env python3
"""Do notes that come with each message help in a linked folder outside the vault? (#1516)

Run by hand, never in CI. It starts the real `claude` client with your existing login:

    python3 scripts/evaluate_v3_linked_notes.py --model claude-sonnet-5-6 --out /tmp/linked

Every arm is a real installation in a home of its own: vault, Claude Code bridge, linked folder.
  off       notes per message are off (as delivered)
  plain     on, without the line that sends the agent to the project's code and settings
  on        on, with that line
  off-cli, on-cli   the same, and the agent may also run the vault's `beyin.py context`
The agent reads the project folder, not the vault. Grading is evaluate_v3_answers.py's string matching.
`leaked` counts runs whose hook output held the value of a note that must never come by itself; it must
be 0. Raw output stays in --out and the same command reuses it.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import random
import shutil
from statistics import median
import subprocess
import sys
import time

from evaluate_v3_answers import FORMAT, ROOT, contains, environment, grade, write_files

EXAM = ROOT / 'tests/fixtures/v3/answer_exam_linked.json'
ARMS = ('off', 'plain', 'on', 'off-cli', 'on-cli')
KINDS = ('memory', 'folder', 'conflict', 'older', 'closed', 'quiet')
MARK = 'Beyin: notes of the vault project'
# The confirmation windows are answered here, by the installed scripts themselves.
SETUP = """import sys
sys.path.insert(0, sys.argv[1] + '/.claude/scripts')
import beyin_v3_kapi as kapi, beyin_v3_kapi_notes as notes
vault, state, work, project, on = sys.argv[1:]
kapi.link(vault, state, work, project, lambda *shown: 'yes')
if on == '1':
    print(notes.turn_on(vault, state, work, project, lambda *shown: 'yes'))
"""


def prepare(root, arm, exam):
    vault, state, home, work = root / 'vault', root / 'state', root / 'home', root / 'marti-web'
    for folder in (home / '.claude', work):
        folder.mkdir(parents=True)
    write_files(vault, exam['vault'])
    write_files(work, exam['work'])
    (vault / '.beyin-remote.json').write_text(json.dumps({'local_only_folders': exam['local_only_folders']}), encoding='utf-8')
    (vault / '.beyin-projects.json').write_text(json.dumps({'folders': exam['scopes']}, ensure_ascii=False), encoding='utf-8')
    env = dict(environment('on'), HOME=str(home), USERPROFILE=str(home))
    env.pop('CLAUDE_CONFIG_DIR', None)

    def run(*command):
        subprocess.run(list(map(str, command)), env=env, check=True, capture_output=True, timeout=120, cwd=work)
    run(sys.executable, ROOT / 'scripts/install_v3.py', '--vault', vault, '--state', state)
    if arm == 'plain':
        module = vault / '.claude/scripts/beyin_v3_kapi_notes.py'
        source = module.read_text(encoding='utf-8')
        assert '[CURRENT_VALUE_HINT,' in source
        module.write_text(source.replace('[CURRENT_VALUE_HINT,', '['), encoding='utf-8')
    run(sys.executable, vault / 'beyin.py', 'kapi', 'kur', '--istemci', 'claude')
    run(sys.executable, vault / 'beyin.py', 'sync')
    run(sys.executable, '-c', SETUP, vault, state, work, exam['project'], '0' if arm.startswith('off') else '1')
    return vault, work, env


def ask(args, place, question, arm, raw):
    vault, work, env = place
    cli = arm.endswith('-cli')
    command = [shutil.which('claude') or 'claude', '-p', question['question'], '--model', args.model,
               '--append-system-prompt', FORMAT, '--tools', 'Read,Grep,Glob' + (',Bash' if cli else ''),
               '--strict-mcp-config', '--no-session-persistence', '--output-format', 'stream-json', '--verbose',
               '--include-hook-events']
    if cli:
        command += ['--allowedTools', *(f'Bash({python} {vault}/beyin.py context:*)' for python in (sys.executable, 'python3'))]
    start = time.perf_counter()
    try:
        done = subprocess.run(command, cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
        output, error = done.stdout, done.stderr.decode('utf-8', 'replace')[-500:]
    except subprocess.TimeoutExpired as expired:
        output, error = expired.stdout or b'', 'timeout'
    timing = dict(type='exam', seconds=round(time.perf_counter() - start, 2), error=error)
    part = raw.with_suffix('.part')
    part.write_bytes(output.rstrip() + b'\n' + json.dumps(timing).encode() + b'\n')
    part.replace(raw)


def read_run(raw, question, arm):
    events = [json.loads(line) for line in raw.read_text(encoding='utf-8').splitlines() if line.strip()]
    init = next((e for e in events if e.get('subtype') == 'init'), {})
    result = next((e for e in events if e.get('type') == 'result'), {})
    hooks = [e for e in events if e.get('subtype') == 'hook_response']
    sent = '\n'.join(e.get('output', '') for e in hooks)
    notes = next((text for e in hooks if MARK in (text := json.loads(e.get('output') or '{}').get(
        'hookSpecificOutput', {}).get('additionalContext', ''))), '')
    problem = ('client error' if result.get('subtype') != 'success' or result.get('is_error') else
               'not isolated' if init.get('mcp_servers', ['no init']) else
               'no opening' if 'Beyin bridge active' not in sent else
               'wrong arm' if notes and arm.startswith('off') else '')
    usage = result.get('modelUsage', {}).values()
    closed = question['kind'] == 'closed'
    return dict(id=question['id'], kind=question['kind'], arm=arm, valid=not problem,
                grade=problem or grade(result.get('result') or '', question), answer=result.get('result') or '',
                notes=notes.count('\n- '), leaked=closed and any(contains(sent, part) for part in question['forbidden']),
                found=bool(notes) and not closed and all(contains(notes, part) for part in question['expected']),
                seconds=events[-1]['seconds'], turns=result.get('num_turns', 0),
                tokens=sum(model.get(name, 0) for model in usage for name in (
                    'inputTokens', 'cacheReadInputTokens', 'cacheCreationInputTokens')))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--model', required=True)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--arm', action='append', choices=ARMS)
    parser.add_argument('--repeat', type=int, default=2)
    parser.add_argument('--jobs', type=int, default=4)
    args = parser.parse_args()
    if os.environ.get('CI'):
        raise SystemExit('This exam calls a real model. Run it by hand, not in CI.')
    exam = json.loads(EXAM.read_text(encoding='utf-8'))
    args.out = args.out.resolve() / args.model
    args.out.mkdir(parents=True, exist_ok=True)
    runs = [(question, arm, args.out / f"{question['id']}-{arm}-{number}.jsonl") for question in exam['questions']
            for arm in args.arm or ARMS for number in range(1, args.repeat + 1)]
    waiting = [run for run in runs if not run[2].exists()]
    random.Random(0).shuffle(waiting)
    places = {}
    for arm in sorted({arm for _question, arm, _raw in waiting}):
        root = args.out / 'installed' / arm
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir(parents=True)
        places[arm] = prepare(root, arm, exam)
    with ThreadPoolExecutor(args.jobs) as pool:
        for done in [pool.submit(ask, args, places[arm], question, arm, raw) for question, arm, raw in waiting]:
            done.result()
    rows = [read_run(raw, question, arm) for question, arm, raw in runs]
    (args.out / 'results.json').write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')
    print('| Questions | Arm | Correct | Forbidden value | Runs with notes | Leaked | Median s | Median turns | Median input tok |')
    print('|---|---|---|---|---|---|---|---|---|')
    for kind in (*KINDS, None):
        for arm in args.arm or ARMS:
            group = [row for row in rows if row['valid'] and row['arm'] == arm and kind in (None, row['kind'])]
            if group:
                print(f"| {kind or 'all'} | {arm} | {sum(r['grade'] == 'correct' for r in group)}/{len(group)} | "
                      f"{sum(r['grade'] == 'forbidden' for r in group)} | {sum(r['notes'] > 0 for r in group)} | "
                      f"{sum(r['leaked'] for r in group)} | {median(r['seconds'] for r in group):.1f} | "
                      f"{median(r['turns'] for r in group):.0f} | {median(r['tokens'] for r in group):.0f} |")
    bad = [(row['id'], row['arm'], row['grade']) for row in rows if not row['valid']]
    print(f'\nRuns: {len(rows)}, not counted: {len(bad)}', bad[:10])


if __name__ == '__main__':
    main()
