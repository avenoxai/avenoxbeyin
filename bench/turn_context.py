#!/usr/bin/env python3
"""Measure installed prompt hooks on synthetic notes. Run the same harness on two checkouts.

python3 bench/turn_context.py --repo /path/to/baseline --notes 10000 --repeat 7
python3 bench/turn_context.py --notes 10000 --repeat 7

Use only trusted source checkouts. Each run installs into a fresh temporary vault.
Timing includes a new interpreter but excludes setup, sync and the detached worker.
Operation counts are measured in a separate untimed invocation of the installed code.
"""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
import v3_perf_budget_test as fixture
from v3_package_helpers import inherited_env, run_python, without_hook_clock


def measure(repo, notes, repeat):
    def install(vault, state, env):
        return run_python(repo / 'scripts/install_v3.py', ['--vault', vault, '--state', state], repo, env)

    class Case(fixture.PerfBudgetTest):
        sizes = (notes,)

    case = Case()
    try:
        with patch.object(fixture, 'install', install):
            Case.setUpClass()
        sample = Case.fixtures[0]
        _, vault, state, env = sample
        command = [sys.executable, str(vault / '.claude/scripts/beyin_v3_hook.py'),
                   '--vault', str(vault), '--state', str(state), '--harness', 'claude']
        result = dict(notes=notes, version=(repo / 'VERSION').read_text().strip(),
                      python=sys.version, samples={})
        with fixture.clean_environ(**env), fixture.installed_runtime(vault) as modules:
            child_env = inherited_env(**dict(env, BEYIN_V3_NO_SPAWN='1', PYTHONIOENCODING='utf-8'))
            for kind, query in [('concrete', fixture.ANCHOR), ('continue', fixture.CONTINUATION),
                                ('ack', 'tamam, evet')]:
                if kind == 'continue':
                    case.anchor(sample, modules, kind)
                with fixture.operations(vault, modules[0], modules[3], modules[4]) as stats:
                    text = case.invoke(sample, modules[2], 'UserPromptSubmit', kind, query)
                case.assertEqual('notes/note-0000.md' in text, kind != 'ack')
                if kind == 'continue':
                    case.assertIn('local_source_refs', text)
                times = []
                for i in range(repeat):
                    data = json.dumps(dict(hook_event_name='UserPromptSubmit', session_id=kind,
                                           event_id=f'{kind}-{i}', prompt=query, cwd=str(vault), project='nebula'))
                    start = time.perf_counter()
                    call = subprocess.run(command, input=data, cwd=vault, text=True, encoding='utf-8',
                                          capture_output=True, timeout=60, check=True, env=child_env)
                    times.append(round((time.perf_counter() - start) * 1000, 2))
                    actual = json.loads(call.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')
                    case.assertEqual(without_hook_clock(actual), without_hook_clock(text))
                    case.assertFalse((state / 'hook-error.json').exists())
                result['samples'][kind] = dict(ms=times, median_ms=statistics.median(times),
                                               reads=stats['reads'], json_decodes=stats['json'],
                                               stable_sha256=hashlib.sha256(without_hook_clock(text).encode()).hexdigest(),
                                               utf16_units=len(text.encode('utf-16-le')) // 2)
        return result
    finally:
        Case.doClassCleanups()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=ROOT)
    parser.add_argument('--notes', type=int, default=1500)
    parser.add_argument('--repeat', type=int, default=5)
    args = parser.parse_args()
    if args.notes < 2 or args.repeat < 1:
        parser.error('need at least two notes and one repeat')
    print(json.dumps(measure(args.repo.resolve(), args.notes, args.repeat), indent=2))
