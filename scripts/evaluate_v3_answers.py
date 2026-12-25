#!/usr/bin/env python3
"""Does an agent answer better with the brain's context than without it?

Run by hand, never in CI. It starts the real `claude` client with your existing login:

    python3 scripts/evaluate_v3_answers.py --model claude-sonnet-5-6 --out /tmp/exam-check --check
    python3 scripts/evaluate_v3_answers.py --model claude-sonnet-5-6 --out /tmp/exam

`--check` hands the answer to the model. A question that still fails is broken: fix or drop it.
The second command is the exam: every question, brain on and off, `--repeat` times.

`--exam tests/fixtures/v3/answer_exam_stale.json` asks 40 questions about out-of-date notes instead.
Compare changes on `--half dev` and read `--half held-out` once, at the end. `--arm on` skips "off".
`--inside` starts the agent in the vault, with the working folder under projects/: it can then open the
notes too, as in a default install, where only a session in the vault gets notes with each prompt.

Each run gets a new synthetic vault with Beyin installed from this checkout and a separate working
folder. The agent can read the working folder, not the vault: only the installed hooks bring notes.
Both arms load the same hooks. The only difference is BEYIN_V3_SKIP=1 in the "off" arm.
So "off" cannot know the `memory` and `conflict` answers. There, read the "on" score; the fair
comparison between the arms is `folder`, where an out-of-date note can only distract.

Isolation: `--restricted` ignores the user's settings, hooks, plugins and CLAUDE.md,
`--strict-mcp-config` drops MCP servers. Every run is checked again from its own output and does
not count if a foreign server or plugin shows up or the brain's context is in the wrong arm.
Grading is plain string matching on the last `CEVAP:` line. Raw output stays in --out; the same
command reuses saved runs, so a grader change can be applied without calling the model again.
Delete a run's file to ask it again.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
EXAM = ROOT / 'tests/fixtures/v3/answer_exam.json'
CONTEXT_MARK = 'V3 source-backed context'
KINDS = {'memory': 'only in the brain', 'folder': 'in the working folder', 'conflict': 'old note vs newer decision',
         'older': 'older note is right'}
# A system prompt, not part of the question: the hook searches the notes with the user's words.
FORMAT = ('Son satıra yalnız cevabın kendisini "CEVAP: ..." biçiminde yaz, açıklama ekleme. '
          'Cevabı bilmiyorsan "CEVAP: bilmiyorum" yaz.')


def normalize(text):
    """Turkish lower case; 6.400 and 6400 are the same number, 2.7.3 stays a version."""
    text = unicodedata.normalize('NFC', text).replace('İ', 'i').replace('I', 'ı').lower()
    return re.sub(r'(?<=\d)[.,](?=\d{3}(?!\d))', '', text)


def contains(text, part):
    """Whole numbers and word starts only; Turkish suffixes may follow (Tuzcu'nun, salıları)."""
    return re.search(r'(?<!\w)' + re.escape(normalize(part)) + r'(?!\d)', normalize(text)) is not None


def grade(answer, question):
    """'forbidden' (stale or wrong value stated), 'correct' (every expected string) or 'missing'."""
    final = re.split(r'CEVAP\s*:', answer)[-1]
    if any(contains(final, part) for part in question['forbidden']):
        return 'forbidden'
    return 'correct' if all(contains(final, part) for part in question['expected']) else 'missing'


def write_files(folder, files):
    for name, lines in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def environment(arm):
    """The caller's environment without its agent and Beyin settings; an API key is never used."""
    env = {key: value for key, value in os.environ.items() if key == 'CLAUDE_CONFIG_DIR'
           or not key.upper().startswith(('CLAUDE', 'ANTHROPIC', 'BEYIN_'))}
    env.update(BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1', BEYIN_V3_NO_SPAWN='1')
    if arm != 'on':
        env['BEYIN_V3_SKIP'] = '1'
    return env


def ask(args, exam, question, arm, raw):
    """One question in one fresh vault. Saves the client's raw event stream plus one timing line."""
    prompt = question['question']
    if arm == 'given':
        evidence = {**exam['vault'], **exam['work']}[question['evidence']]
        prompt += '\n\nBilgi:\n' + '\n'.join(evidence)
    with tempfile.TemporaryDirectory(prefix='beyin-exam-') as temp:
        root = Path(temp).resolve()
        vault, folder = root / 'vault', exam.get('folder', 'pusula')
        work = vault / 'projects' / folder if args.inside else root / folder
        write_files(vault, exam['vault'])
        write_files(work, exam['work'])
        setup = dict(env=environment('on'), check=True, capture_output=True, timeout=120)
        subprocess.run([sys.executable, args.repo / 'scripts/install_v3.py', '--vault', vault,
                        '--state', root / 'state'], **setup)
        subprocess.run([sys.executable, vault / 'beyin.py', 'sync'], **setup)
        command = [shutil.which('claude') or 'claude', '-p', prompt, '--model', args.model,
                   '--append-system-prompt', FORMAT, '--tools', 'Read,Grep,Glob',
                   '--restricted', '--strict-mcp-config', '--no-session-persistence',
                   '--settings', str(vault / '.claude/settings.local.json'),
                   '--output-format', 'stream-json', '--verbose', '--include-hook-events']
        start = time.perf_counter()
        try:
            done = subprocess.run(command, cwd=vault if args.inside else work, env=environment(arm),
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
            output, error = done.stdout, done.stderr.decode('utf-8', 'replace')[-500:]
        except subprocess.TimeoutExpired as expired:
            output, error = expired.stdout or b'', 'timeout'
        timing = dict(type='exam', seconds=round(time.perf_counter() - start, 2), error=error)
    part = raw.with_suffix('.part')  # an interrupted run is asked again, never half read
    part.write_bytes(output.rstrip() + b'\n' + json.dumps(timing).encode() + b'\n')
    part.replace(raw)


def read_run(lines, question, arm):
    """Grade one saved run and check from its own events that the right arm really ran."""
    events = [json.loads(line) for line in lines if line.strip()]
    init = next((e for e in events if e.get('subtype') == 'init'), {})
    result = next((e for e in events if e.get('type') == 'result'), {})
    # Only what follows the mark: the header before it carries today's date, which can match a number.
    context = '\n'.join(json.loads(e['output'])['hookSpecificOutput']['additionalContext'].partition(CONTEXT_MARK)[2]
                        for e in events if e.get('subtype') == 'hook_response' and CONTEXT_MARK in e.get('output', ''))
    foreign = init.get('mcp_servers', ['no init']) or [
        plugin['name'] for plugin in init.get('plugins', []) if not plugin.get('source', '').endswith('@builtin')]
    problem = ('client error' if result.get('subtype') != 'success' or result.get('is_error') else
               'not isolated' if foreign else
               'wrong arm' if bool(context) != (arm == 'on') else '')
    usage = result.get('modelUsage', {})
    tokens = {name: sum(model.get(name, 0) for model in usage.values()) for name in (
        'inputTokens', 'cacheReadInputTokens', 'cacheCreationInputTokens', 'outputTokens')}
    answer = result.get('result') or ''
    return dict(id=question['id'], kind=question['kind'], arm=arm, grade=problem or grade(answer, question),
                valid=not problem, answer=answer, models=sorted(usage), seconds=events[-1]['seconds'],
                evidence_in_context=all(contains(context, part) for part in question['expected']),
                forbidden_in_context=any(contains(context, part) for part in question['forbidden']),
                output_tokens=tokens.pop('outputTokens'), input_tokens=sum(tokens.values()))


def delivered(row):
    """What the hook brought: the expected value (found), a forbidden one (trap), both or neither."""
    marks = [mark for mark, key in (('found', 'evidence_in_context'), ('trap', 'forbidden_in_context')) if row[key]]
    return f" ({'+'.join(marks)})" if row['arm'] == 'on' and marks else ''


def report(rows, arms):
    print('| Questions | Arm | Correct | Stated a forbidden value | Median s | Median input tok | Median output tok |')
    print('|---|---|---|---|---|---|---|')
    for kind, label in [*KINDS.items(), (None, 'all')]:
        for arm in arms:
            group = [row for row in rows if row['valid'] and row['arm'] == arm and kind in (None, row['kind'])]
            if group:
                middle = [median(row[key] for row in group) for key in ('seconds', 'input_tokens', 'output_tokens')]
                count = {name: sum(row['grade'] == name for row in group) for name in ('correct', 'forbidden')}
                print(f"| {label} | {arm} | {count['correct']}/{len(group)} | {count['forbidden']} | "
                      f'{middle[0]:.1f} | {middle[1]:.0f} | {middle[2]:.0f} |')
    print('\nPer question, one grade per repeat (the hook delivered: '
          '"found" = the expected value, "trap" = a forbidden one):')
    changed = 0
    for name in dict.fromkeys(row['id'] for row in rows):
        mine = [row for row in rows if row['id'] == name]
        changed += sum(len({row['grade'] for row in mine if row['arm'] == arm}) > 1 for arm in arms)
        print(f'  {name:15}', ' | '.join(f"{arm}: " + ', '.join(
            row['grade'] + delivered(row) for row in mine if row['arm'] == arm) for arm in arms))
    print(f"\nQuestion and arm pairs whose grade changed between repeats: {changed}")
    print(f"Runs: {len(rows)}, not counted: {sum(not row['valid'] for row in rows)}, "
          f"models: {sorted({model for row in rows for model in row['models']})}")


def main():
    # Windows pipes default to the local code page (e.g. cp1252), which cannot encode Turkish letters.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--model', required=True, help='exact model name, so two runs can be compared')
    parser.add_argument('--out', required=True, type=Path, help='folder for raw output and results.json')
    parser.add_argument('--check', action='store_true', help='hand the answer to the model, once per question')
    parser.add_argument('--exam', type=Path, default=EXAM, help='question file')
    parser.add_argument('--half', choices=('dev', 'held-out'), help='ask only this half of the questions')
    parser.add_argument('--arm', choices=('on', 'off'), help='run only this arm')
    parser.add_argument('--inside', action='store_true', help='start the agent in the vault')
    parser.add_argument('--repeat', type=int, default=2)
    parser.add_argument('--jobs', type=int, default=3, help='runs at the same time')
    parser.add_argument('--repo', type=Path, default=ROOT, help='trusted checkout to install Beyin from')
    args = parser.parse_args()
    args.exam = args.exam.expanduser()
    args.out = args.out.expanduser()
    args.repo = args.repo.expanduser().resolve()
    if os.environ.get('CI'):
        raise SystemExit('This exam calls a real model. Run it by hand, not in CI.')
    exam = json.loads(args.exam.read_text(encoding='utf-8'))
    questions = [question for question in exam['questions'] if args.half in (None, question.get('half'))]
    if not questions:
        raise SystemExit(f'{args.exam} has no {args.half} half')
    arms, repeat = (['given'], 1) if args.check else ([args.arm] if args.arm else ['on', 'off'], args.repeat)
    # One folder holds one experiment: other questions, model or checkout need another folder.
    setup = dict(model=args.model, check=args.check, exam_sha256=hashlib.sha256(args.exam.read_bytes()).hexdigest(),
                 repo=str(args.repo), commit=subprocess.run(['git', '-C', args.repo, 'rev-parse', 'HEAD'],
                                                            capture_output=True, text=True).stdout.strip())
    if args.inside:
        setup['inside'] = True
    args.out.mkdir(parents=True, exist_ok=True)
    saved = args.out / 'setup.json'
    if saved.exists() and json.loads(saved.read_text(encoding='utf-8')) != setup:
        raise SystemExit(f'{args.out} belongs to another setup; choose a new --out folder')
    saved.write_text(json.dumps(setup, indent=1), encoding='utf-8')

    runs = [(question, arm, args.out / f"{question['id']}-{arm}-{number}.jsonl")
            for question in questions for arm in arms for number in range(1, repeat + 1)]
    waiting = [run for run in runs if not run[2].exists()]
    random.Random(0).shuffle(waiting)  # neither arm always goes first
    with ThreadPoolExecutor(args.jobs) as pool:
        for done in [pool.submit(ask, args, exam, *run) for run in waiting]:
            done.result()
    rows = [read_run(raw.read_text(encoding='utf-8').splitlines(), question, arm) for question, arm, raw in runs]
    (args.out / 'results.json').write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')
    report(rows, arms)
    broken = [row['id'] for row in rows if args.check and row['grade'] != 'correct']
    if broken:
        raise SystemExit(f"Broken questions, fix or drop them: {', '.join(broken)}")


if __name__ == '__main__':
    main()
