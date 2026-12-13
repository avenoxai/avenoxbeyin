#!/usr/bin/env python3
"""Measure a source check and a late resolution in a disposable installed vault.

    python3 bench/learning_sources.py --repo /trusted/old-checkout --notes 4096
    python3 bench/learning_sources.py --notes 4096

The previous version checked indexed sources only on staging. Newer versions
also check live files on staging and resolution. Time excludes fixture creation
and resetting the ledger. Peak Python allocations do not include SQLite or RSS.
"""
import argparse
from inspect import signature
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
from v3_package_helpers import clean_environ, isolated_env, run_python
from v3_perf_budget_test import installed_runtime


def timing(repeats, operation, reset=None):
    samples = []
    for i in range(repeats + 2):
        if reset:
            reset()
        start = time.process_time_ns()
        operation()
        elapsed = time.process_time_ns() - start
        if i >= 2:
            samples.append(round(elapsed / 1e6, 4))
    return dict(cpu_ms=samples, median_ms=statistics.median(samples))


def measure(repo, notes, entries, repeats):
    with tempfile.TemporaryDirectory(prefix='learning-sources-') as tmp:
        root = Path(tmp).resolve()
        vault, state = root / 'vault', root / 'state'
        directory = vault / 'notes'
        directory.mkdir(parents=True)
        source = 'notes/example.md'
        (vault / source).write_text('---\nid: example\n---\n# Evidence\n', encoding='utf-8')
        (directory / 'hidden.md').write_text('---\nid: hidden\nvisibility: private\n---\n# Hidden\n', encoding='utf-8')
        for i in range(notes):
            (directory / f'item-{i}.md').write_text(f'---\nid: item-{i}\n---\n# Note\n' + 'data ' * 1600,
                                                    encoding='utf-8')
        env = dict(isolated_env(root / 'home'), BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
        run_python(repo / 'scripts/install_v3.py', ['--vault', vault, '--state', state], repo, env).check_returncode()
        with clean_environ(**env), installed_runtime(vault) as (_, sync, *_):
            import beyin_v3_learning as learning
            assert Path(learning.__file__).resolve().is_relative_to(vault)
            engine = sync.SyncEngine(vault, state)
            try:
                result = engine.sync(full=True)
                assert result['status'] == 'succeeded', result['status']
                with engine.store._connect() as db:
                    count = db.execute('SELECT count(*) FROM records').fetchone()[0]
                assert count >= notes + 2
            finally:
                engine.store.close()

            live = {'vault': vault} if 'vault' in signature(learning._check_source_trust).parameters else {}

            def probe():
                learning._check_source_trust(state, source, **live)

            probe()
            try:
                learning._check_source_trust(state, 'notes/hidden.md', **live)
            except ValueError:
                pass
            else:
                raise AssertionError('Private source passed the trust check')
            parse, decodes = json.loads, 0

            def observe(*args, **kw):
                nonlocal decodes
                row = parse(*args, **kw)
                if isinstance(row, dict) and 'source_sha256' in row:
                    decodes += 1
                return row

            with patch.object(json, 'loads', observe):
                probe()
            tracemalloc.start()
            try:
                probe()
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            data = learning.stage_candidate(state, 'first', 'Synthetic lesson', source, **live)
            ledger = state / learning.LEARNING_STATE_FILE
            active = (json.dumps(data) + '\n').encode()
            other = (json.dumps(dict(data, session='other')) + '\n').encode()
            rows = other * (entries - 1) + active

            def resolve():
                n = learning.resolve_candidates(state, session='first', sources=[source], **live)
                assert n == 1, n

            probe_times = timing(repeats, probe)
            last_times = timing(repeats, resolve, lambda: ledger.write_bytes(rows))
            return dict(python=sys.version.split()[0], version=(repo / 'VERSION').read_text().strip(),
                        notes=notes, indexed=count, entries=entries, live_checks=bool(live),
                        source_decodes=decodes, source_peak_python_bytes=peak,
                        source=probe_times, last_hit=last_times)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=ROOT)
    parser.add_argument('--notes', type=int, default=4096)
    parser.add_argument('--entries', type=int, default=20000)
    parser.add_argument('--repeat', type=int, default=16)
    args = parser.parse_args()
    if min(args.notes, args.entries, args.repeat) < 1:
        parser.error('need positive notes, entries and repeat counts')
    print(json.dumps(measure(args.repo.resolve(), args.notes, args.entries, args.repeat), indent=2))
