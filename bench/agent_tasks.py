#!/usr/bin/env python3
"""Does the brain help an agent that edits files? 60 small tasks, three arms. See bench/agent_tasks.md."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time

from agent_cases import TASKS

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
from v3_package_helpers import isolated_env, run_python

ARMS = ('none', 'hooks', 'search')
SOURCES = ('note', 'project', 'outdated')
SEARCH = 'Önce kasa/notes/ altındaki Markdown notlarında konuyu ara.'
README = """# Fener Kitabevi

metinler.json içindeki süslü parantezler şablon değişkenidir.
sureler.json değerleri tam saniyedir.
akislar.json dizilerinde ilk öğe en önce gelir.
tarifeler.json içinde ilk_kurus ilk birimin bedeli, ek_kurus sonraki her birimin ek bedelidir.
Ödenecek tutar = ilk_kurus + (adet - 1) * ek_kurus. Bir lira yüz kuruştur.
kararlar.md ekibin tarihli karar listesidir.
"""
PROJECT = {}
for case in TASKS:
    PROJECT.setdefault(case.file, {})[case.key] = case.before


def checkout(work, arm):
    decisions = sorted(task.decision for task in TASKS if task.decision)
    files = {'README.md': README, 'kararlar.md': '# Kararlar\n\n' + ''.join(f'- {line}\n' for line in decisions)}
    for name, data in PROJECT.items():
        files[name] = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
    if arm != 'none':
        for number, task in enumerate(TASKS, 1):
            files[f'kasa/notes/{number:02}.md'] = task.note
    for name, text in files.items():
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
    return files


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate key')
    return obj


def grade(work, files, task):
    paths = {p.relative_to(work).as_posix() for p in work.rglob('*') if p.is_file()}
    if task.file not in paths:
        return 'missing'
    if paths != files.keys() or any((work / name).read_bytes() != text.encode()
                                    for name, text in files.items() if name != task.file):
        return 'collateral'
    try:
        data = json.loads((work / task.file).read_text(encoding='utf-8-sig'), object_pairs_hook=unique)
    except ValueError:
        return 'invalid'
    # Sorted JSON preserves type distinctions that Python equality drops (true == 1).
    actual = json.dumps(data, sort_keys=True)
    original = PROJECT[task.file]
    if actual == json.dumps(original, sort_keys=True):
        return 'unchanged'
    expected = {**original, task.key: task.after}
    return 'pass' if actual == json.dumps(expected, sort_keys=True) else 'wrong'


def replay(work, prompt, harness):
    """What the production prompt hook adds to this prompt, against a freshly indexed vault."""
    root = work.parent
    state = root / 'state'
    env = dict(isolated_env(root / 'hook-home'), BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
    args = ['--vault', work / 'kasa', '--state', state]
    sync = run_python(ROOT / 'scripts/beyin_v3.py', [*args, '--json', 'sync'], work, env)
    sync.check_returncode()
    if json.loads(sync.stdout)['status'] != 'succeeded':
        raise RuntimeError('sync failed')
    payload = dict(hook_event_name='UserPromptSubmit', session_id='fener', event_id='turn-1',
                   prompt=prompt, cwd=str(work))
    hook = run_python(ROOT / 'template/.claude/scripts/beyin_v3_hook.py',
                      [*args, '--harness', harness], work, env, payload)
    hook.check_returncode()
    if (state / 'hook-error.json').exists():
        raise RuntimeError('hook failed')
    return json.loads(hook.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')


def client_env():
    """The client keeps its own login; a brain installed on this computer stays out of the experiment."""
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith('BEYIN_')}
    return dict(env, BEYIN_V3_SKIP='1')


def command(agent, model):
    if agent == 'fake':
        return [sys.executable, str(Path(__file__).with_name('fake_agent.py'))]
    binary = shutil.which(agent)
    if not binary:
        raise SystemExit(f'{agent} not found on PATH')
    if agent == 'claude':  # no CLAUDE.md, skills, hooks or MCP of this computer; file tools stay in the project
        return [binary, '-p', '--model', model, '--safe-mode', '--restricted', '--strict-mcp-config',
                '--no-session-persistence', '--tools', 'Read,Glob,Grep,Edit,Write',
                '--permission-mode', 'acceptEdits', '--output-format', 'json']
    return [binary, 'exec', '--model', model, '--json', '--ephemeral', '--skip-git-repo-check',
            '--ignore-user-config', '--ignore-rules', '--sandbox', 'workspace-write',
            '-c', 'approval_policy=never', '-c', 'project_doc_max_bytes=0', '-c', 'web_search=disabled',
            '-c', 'features.apps=false', '-c', 'features.plugins=false', '-c', 'features.hooks=false',
            '-c', 'features.skip_host_skill_discovery=true', '-c', 'features.shell_snapshot=false',
            '-c', 'features.memories=false', '-c', 'sandbox_workspace_write.exclude_slash_tmp=true',
            '-c', 'sandbox_workspace_write.exclude_tmpdir_env_var=true', '-']


def completed(agent, output):
    """Raise on an incomplete turn; else what the client says the turn cost."""
    if agent == 'codex':
        events = [json.loads(line).get('type') for line in output.splitlines() if line.strip()]
        if events.count('turn.completed') != 1 or 'turn.failed' in events:
            raise RuntimeError('incomplete turn')
    if agent == 'claude':
        result = json.loads(output)
        if result.get('subtype') != 'success' or result.get('is_error'):
            raise RuntimeError('incomplete turn')
        return {name: result[key] for name, key in (('turns', 'num_turns'), ('usd', 'total_cost_usd')) if key in result}
    return {}


def trial(task, arm, repeat, agent, cmd, timeout):
    row = dict(task=task.key, source=task.source, arm=arm, repeat=repeat, grade='error')
    with tempfile.TemporaryDirectory(prefix='fener-') as tmp:
        work = Path(tmp).resolve() / 'kitabevi'
        files = checkout(work, arm)
        extra = SEARCH if arm == 'search' else ''
        stage = 'hook'
        try:
            if arm == 'hooks':
                extra = replay(work, task.prompt, 'codex' if agent == 'codex' else 'claude')
                row['delivered'] = json.dumps(task.body, ensure_ascii=False)[1:-1] in extra
            prompt = task.prompt + ('\n\n' + extra if extra else '')
            stage = 'client'
            start = time.perf_counter()
            done = subprocess.run(cmd, input=prompt.encode(), cwd=work, capture_output=True,
                                  timeout=timeout, env=client_env(), check=True)
            row['seconds'] = round(time.perf_counter() - start, 1)
            row.update(completed(agent, done.stdout))
            stage = 'files'
            row['grade'] = grade(work, files, task)
            if row['grade'] == 'wrong':
                row['got'] = json.loads((work / task.file).read_text(encoding='utf-8-sig')).get(task.key)
        except subprocess.CalledProcessError as exc:  # the code only, never the client's text
            row['error'] = f'{stage} exit {exc.returncode}'
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            row['error'] = f'{stage} {type(exc).__name__}'
    return row


def interval(values):
    """Mean of per-task numbers in percent with a 95% interval: the tasks are resampled, not the
    repeats, because three runs of one task are not three independent observations."""
    pick = random.Random(1)
    means = sorted(sum(pick.choices(values, k=len(values))) / len(values) for _ in range(4000))
    return [round(100 * x, 1) for x in (sum(values) / len(values), means[99], means[3899])]


def summary(rows):
    """Percent right [mean, low, high] per arm, and the paired differences. Only complete triples count."""
    groups = {}
    for row in rows:
        if row['grade'] != 'error':
            groups.setdefault((row['task'], row['repeat']), {})[row['arm']] = row
    triples = [group for group in groups.values() if len(group) == len(ARMS)]
    result = dict(complete=len(triples), errors=sum(r['grade'] == 'error' for r in rows))
    for source in ('all', *SOURCES):
        part = [g for g in triples if source in ('all', g['none']['source'])]
        if not part:
            continue
        tasks = {}
        for group in part:
            tasks.setdefault(group['none']['task'], []).append({arm: group[arm]['grade'] == 'pass' for arm in ARMS})
        share = {arm: [sum(g[arm] for g in runs) / len(runs) for runs in tasks.values()] for arm in ARMS}
        result[source] = dict(
            tasks=len(tasks), **{arm: interval(share[arm]) for arm in ARMS},
            hooks_minus_none=interval([a - b for a, b in zip(share['hooks'], share['none'])]),
            hooks_minus_search=interval([a - b for a, b in zip(share['hooks'], share['search'])]),
            delivered=round(100 * sum(g['hooks'].get('delivered', False) for g in part) / len(part), 1),
            delivered_and_right=round(100 * sum(g['hooks'].get('delivered', False) and g['hooks']['grade'] == 'pass'
                                                for g in part) / len(part), 1))
        for field in ('seconds', 'turns', 'usd'):
            if all(field in g[arm] for g in part for arm in ARMS):
                result[source][field] = {arm: round(sum(g[arm][field] for g in part) / len(part), 3) for arm in ARMS}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--agent', choices=('claude', 'codex', 'fake'), required=True)
    parser.add_argument('--model', help='required for claude and codex')
    parser.add_argument('--task', nargs='+', choices=[t.key for t in TASKS], help='default: all 60')
    parser.add_argument('--repeat', type=int, default=3)
    parser.add_argument('--jobs', type=int, default=4, help='agents at the same time')
    parser.add_argument('--timeout', type=int, default=240, help='seconds per agent call')
    parser.add_argument('--out', type=Path, help='JSON lines file; a second run with the same file goes on where it stopped')
    args = parser.parse_args()
    if min(args.repeat, args.jobs, args.timeout) < 1:
        parser.error('repeat, jobs and timeout must be positive')
    if args.agent != 'fake' and not re.fullmatch(r'[a-zA-Z0-9][\w.:-]*', args.model or ''):
        parser.error('specify --model')
    cmd = command(args.agent, args.model)
    fixture = hashlib.sha256(json.dumps([README, SEARCH, [(*t, t.prompt, t.note) for t in TASKS]]).encode()).hexdigest()[:16]
    setup = dict(agent=args.agent, model=args.model, version=(ROOT / 'VERSION').read_text().strip(), fixture=fixture)
    rows = []
    if args.out and args.out.exists():
        saved, *rows = map(json.loads, args.out.read_text(encoding='utf-8').splitlines())
        if saved != setup:
            parser.error(f'{args.out} holds another experiment')
        rows = [row for row in rows if row['grade'] != 'error']
    out = args.out.open('w', encoding='utf-8') if args.out else sys.stdout
    print(*map(json.dumps, [setup, *rows]), sep='\n', file=out, flush=True)
    done = {(row['task'], row['arm'], row['repeat']) for row in rows}
    todo = [(task, arm, repeat) for repeat in range(1, args.repeat + 1) for task in TASKS for arm in ARMS
            if (not args.task or task.key in args.task) and (task.key, arm, repeat) not in done]
    fresh = []

    def one(item):
        failed = sum(row['grade'] == 'error' for row in fresh)
        if failed > 5 and failed > len(fresh) / 2:
            return  # no login or no quota: do not ask hundreds of times
        row = trial(*item, args.agent, cmd, args.timeout)
        fresh.append(row)
        print(json.dumps(row), file=out, flush=True)

    with ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(one, todo))
    report = summary(rows + fresh)
    for name, value in report.items():
        print(json.dumps({name: value}))
    return int(bool(report['errors']))


if __name__ == '__main__':
    sys.exit(main())
