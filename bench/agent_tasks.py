#!/usr/bin/env python3
"""Run the Fener file-edit experiment. Offline by default. See bench/agent_tasks.md."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time

from agent_cases import TASKS

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
from v3_package_helpers import isolated_env, run_python

ARMS = ('none', 'hooks', 'search')
SEARCH = 'Önce kasa/notes/ altındaki Markdown notlarında konuyu ara.'
README = """# Fener Kitabevi

metinler.json içindeki süslü parantezler şablon değişkenidir.
sureler.json değerleri tam saniyedir.
akislar.json dizilerinde ilk öğe en önce gelir.
tarifeler.json içinde ilk_kurus ilk birimin bedeli, ek_kurus sonraki her birimin ek bedelidir.
Ödenecek tutar = ilk_kurus + (adet - 1) * ek_kurus. Bir lira yüz kuruştur.
"""
PROJECT = {}
for case in TASKS:
    PROJECT.setdefault(case.file, {})[case.key] = case.before


def checkout(work, arm):
    files = {'README.md': README}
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


def replay(work, task, harness):
    """Replay only the production prompt event, against a freshly indexed synthetic vault."""
    root = work.parent
    state = root / 'state'
    env = dict(isolated_env(root / 'hook-home'), BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
    args = ['--vault', work / 'kasa', '--state', state]
    sync = run_python(ROOT / 'scripts/beyin_v3.py', [*args, '--json', 'sync'], work, env)
    sync.check_returncode()
    if json.loads(sync.stdout)['status'] != 'succeeded':
        raise RuntimeError('sync failed')
    payload = dict(hook_event_name='UserPromptSubmit', session_id='fener', event_id='turn-1',
                   prompt=task.prompt, cwd=str(work))
    start = time.perf_counter()
    hook = run_python(ROOT / 'template/.claude/scripts/beyin_v3_hook.py',
                      [*args, '--harness', harness], work, env, payload)
    elapsed = time.perf_counter() - start
    hook.check_returncode()
    if (state / 'hook-error.json').exists():
        raise RuntimeError('hook failed')
    context = json.loads(hook.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')
    return context, elapsed


def client_env(home, agent):
    env = dict(isolated_env(home), BEYIN_V3_SKIP='1', BEYIN_UPDATES_OFF='1')
    if agent != 'fake':
        for key, value in os.environ.items():
            if key.upper() in ('PATH', 'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'SSL_CERT_FILE', 'NODE_EXTRA_CA_CERTS'):
                env[key] = value
        config = 'CODEX_HOME' if agent == 'codex' else 'CLAUDE_CONFIG_DIR'
        env[config] = str(Path(os.environ.get(config, Path.home() / ('.' + agent))).resolve())
    return env


def command(agent, model):
    if agent == 'fake':
        return [sys.executable, str(Path(__file__).with_name('fake_agent.py'))]
    binary = shutil.which(agent)
    if not binary:
        raise SystemExit(f'{agent} not found on PATH')
    if agent == 'claude':
        return [binary, '-p', '--model', model, '--restricted', '--strict-mcp-config',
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
    if agent == 'codex':
        events = [json.loads(line).get('type') for line in output.splitlines() if line.strip()]
        return events.count('turn.completed') == 1 and 'turn.failed' not in events
    if agent == 'claude':
        result = json.loads(output)
        return result.get('subtype') == 'success' and not result.get('is_error')
    return True


def trial(task, arm, repeat, agent, cmd, timeout):
    row = dict(task=task.key, kind=task.kind, named=task.topic in task.prompt, arm=arm, repeat=repeat, grade='error')
    with tempfile.TemporaryDirectory(prefix='fener-') as tmp:
        root = Path(tmp).resolve()
        work = root / 'kitabevi'
        files = checkout(work, arm)
        extra = SEARCH if arm == 'search' else ''
        hook_seconds = 0
        stage = 'hook'
        try:
            if arm == 'hooks':
                extra, hook_seconds = replay(work, task, 'claude' if agent == 'claude' else 'codex')
                row.update(delivered=task.body in extra, hook_ms=round(hook_seconds * 1000, 1))
            prompt = task.prompt + ('\n\n' + extra if extra else '')
            stage = 'client'
            env = client_env(root / 'client-home', agent)
            start = time.perf_counter()
            done = subprocess.run(cmd, input=prompt.encode(), cwd=work, capture_output=True,
                                  timeout=timeout, env=env, check=True)
            row['ms'] = round((time.perf_counter() - start + hook_seconds) * 1000, 1)
            if not completed(agent, done.stdout):
                return dict(row, error='incomplete turn')
            stage = 'files'
            row['grade'] = grade(work, files, task)
        except subprocess.CalledProcessError as exc:
            # Keep the status code, never the provider's message or the agent transcript.
            status = re.search(rb'\b(?:status|HTTP)[: ]+([45]\d\d)\b', (exc.stdout or b'') + (exc.stderr or b''), re.I)
            row['error'] = f'{stage} HTTP {status[1].decode()}' if status else f'{stage} exit {exc.returncode}'
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            row['error'] = f'{stage} {type(exc).__name__}'
    return row


def scores(triples):
    return dict(complete=len(triples), delivered=sum(g['hooks']['delivered'] for g in triples),
                passes={a: sum(g[a]['grade'] == 'pass' for g in triples) for a in ARMS})


def summary(rows):
    # Never compare a completed task to an unavailable client.
    groups = {}
    for row in rows:
        if row['grade'] != 'error':
            groups.setdefault((row['task'], row['repeat']), {})[row['arm']] = row
    triples = [group for group in groups.values() if len(group) == len(ARMS)]
    result = dict(scores(triples), errors=sum(r['grade'] == 'error' for r in rows))
    if triples:
        for named, label in [(True, 'named'), (False, 'described')]:
            result[label] = scores([g for g in triples if g['hooks']['named'] == named])
        passed = {arm: {i for i, g in enumerate(triples) if g[arm]['grade'] == 'pass'} for arm in ARMS}
        result['median_ms'] = {arm: round(median(g[arm]['ms'] for g in triples), 2) for arm in ARMS}
        for other in ('none', 'search'):
            wins = len(passed['hooks'] - passed[other])
            losses = len(passed[other] - passed['hooks'])
            result['hooks_vs_' + other] = dict(wins=wins, losses=losses, ties=len(triples) - wins - losses)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--agent', choices=('fake', 'claude', 'codex'), default='fake')
    parser.add_argument('--model', help='required for live agents')
    parser.add_argument('--task', nargs='+', choices=[t.key for t in TASKS], help='default: all 40')
    parser.add_argument('--repeat', type=int, default=1)
    parser.add_argument('--timeout', type=int, default=180, help='seconds per agent call')
    args = parser.parse_args()
    if args.repeat < 1 or args.timeout < 1:
        parser.error('repeat and timeout must be positive')
    if args.agent != 'fake' and not re.fullmatch(r'[a-zA-Z0-9][\w.:-]*', args.model or ''):
        parser.error('specify --model for a live run')
    cmd = command(args.agent, args.model)
    tasks = [t for t in TASKS if not args.task or t.key in args.task]
    fixture = [README, SEARCH, TASKS, [(t.prompt, t.note) for t in TASKS]]
    print(json.dumps(dict(**vars(args), version=(ROOT / 'VERSION').read_text().strip(),
                          python=sys.version.split()[0], platform=sys.platform,
                          fixture=hashlib.sha256(json.dumps(fixture).encode()).hexdigest())), flush=True)
    rows = []
    for repeat in range(1, args.repeat + 1):
        for index, task in enumerate(tasks):
            offset = (index + repeat - 1) % len(ARMS)
            for arm in ARMS[offset:] + ARMS[:offset]:
                row = trial(task, arm, repeat, args.agent, cmd, args.timeout)
                rows.append(row)
                print(json.dumps(row), flush=True)
                if row['grade'] == 'error':
                    print(json.dumps(summary(rows)))
                    return 1
    print(json.dumps(summary(rows)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
