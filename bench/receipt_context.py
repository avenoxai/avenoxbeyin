#!/usr/bin/env python3
"""One installed opening, with synthetic history and one currently public reference.

    python3 bench/receipt_context.py --repo /trusted/old-checkout --count 10000 --repeat 9
    python3 bench/receipt_context.py --count 10000 --repeat 9

A real full sync imports immutable sources. Report the in-process receipt reader and
the entire SessionStart in a fresh interpreter separately. No detached worker runs.
Only the isolated reader is traced for Python allocations and receipt JSON decodes.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
import tracemalloc
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
from v3_package_helpers import clean_environ, isolated_env, run_python, without_hook_clock
from v3_perf_budget_test import installed_runtime


def measure(repo, count, repeat, size):
    with tempfile.TemporaryDirectory(prefix='receipt-context-') as temp:
        root = Path(temp).resolve()
        home, vault, state = root / 'home', root / 'vault', root / 'state'
        vault.mkdir()
        env = dict(isolated_env(home), BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
        call = run_python(repo / 'scripts/install_v3.py', ['--vault', vault, '--state', state], repo, env)
        call.check_returncode()
        with clean_environ(**env), installed_runtime(vault) as (_, sync, hook, *_):
            from beyin_v3_projections import render_receipt
            (vault / 'ref.md').write_text('# Synthetic evidence\n', encoding='utf-8')
            directory = vault / 'receipts'
            directory.mkdir(exist_ok=True)
            start = datetime(2025, 2, 10, tzinfo=timezone.utc)
            for number in range(count):
                ident = f'evt-{number:08d}'
                event = dict(event_id=ident, refs=['ref.md'], harness='claude',
                             summary=f'Claim {number:08d} '.ljust(size, 'a'),
                             created_at=(start + timedelta(minutes=number)).isoformat())
                name = hashlib.sha256(ident.encode()).hexdigest() + '.md'
                (directory / name).write_text(render_receipt(event), encoding='utf-8')
            engine = sync.SyncEngine(vault, state)
            try:
                result = engine.sync(full=True)
                assert result['status'] == 'succeeded', result['status']
                with engine.store._connect() as db:
                    assert db.execute('SELECT count(*) FROM receipts').fetchone()[0] == count
            finally:
                engine.store.close()
            expected = hook.receipt_context(vault, state)
            assert name in expected and f'Claim {count - 1:08d}' in expected
            loads, decodes = json.loads, 0

            def observe(*args, **kwargs):
                nonlocal decodes
                value = loads(*args, **kwargs)
                if isinstance(value, dict) and 'event_id' in value and 'summary' in value:
                    decodes += 1
                return value

            with patch.object(json, 'loads', observe):
                assert hook.receipt_context(vault, state) == expected
            tracemalloc.start()
            try:
                assert hook.receipt_context(vault, state) == expected
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            reader, process = [], []
            for index in range(repeat):
                started = time.perf_counter()
                text = hook.receipt_context(vault, state)
                reader.append(round((time.perf_counter() - started) * 1000, 3))
                assert text == expected
                data = dict(hook_event_name='SessionStart', session_id=f'session-{index}',
                            event_id=f'open-{index}', cwd=str(vault))
                started = time.perf_counter()
                call = run_python(vault / '.claude/scripts/beyin_v3_hook.py',
                                  ['--vault', vault, '--state', state, '--harness', 'claude'], vault, env, payload=data)
                process.append(round((time.perf_counter() - started) * 1000, 3))
                call.check_returncode()
                context = json.loads(call.stdout)['hookSpecificOutput']['additionalContext']
                assert name in context and f'Claim {count - 1:08d}' in context
                assert not (state / 'hook-error.json').exists()
            return dict(count=count, summary_bytes=size, version=(repo / 'VERSION').read_text().strip(),
                        python=sys.version, receipt_decodes=decodes, reader_peak_python_bytes=peak,
                        reader_ms=reader, median_reader_ms=statistics.median(reader),
                        session_ms=process, median_session_ms=statistics.median(process),
                        receipt_sha256=hashlib.sha256(without_hook_clock(expected).encode()).hexdigest())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=ROOT)
    parser.add_argument('--count', type=int, default=1000)
    parser.add_argument('--repeat', type=int, default=5)
    parser.add_argument('--size', type=int, default=4096)
    args = parser.parse_args()
    if args.count < 1 or args.repeat < 1 or args.size < 16:
        parser.error('need a positive count, repeat and summary of at least 16 bytes')
    print(json.dumps(measure(args.repo.resolve(), args.count, args.repeat, args.size), indent=2))
