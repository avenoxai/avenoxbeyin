#!/usr/bin/env python3
"""Run V3 unittest discovery concurrently, with a fresh interpreter per filename."""
import argparse
import compileall
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import py_compile
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
PATTERN = 'v3_*test.py'


def profile_module(filename, report):
    durations = []

    class TimedResult(unittest.TextTestResult):
        def startTest(self, test):
            self.started = time.perf_counter()
            super().startTest(test)

        def stopTest(self, test):
            durations.append((time.perf_counter() - self.started, test.id()))
            super().stopTest(test)

    # Match python -m unittest's import root, discovery and exit status.
    sys.path[0] = str(ROOT)
    runner = unittest.TextTestRunner(resultclass=TimedResult)
    try:
        unittest.main(module=None, testRunner=runner,
                      argv=['unittest', 'discover', '-s', 'tests', '-p', filename])
    finally:
        Path(report).write_text(json.dumps(durations), encoding='utf-8')


def run_tests(filename, report):
    if report is None:
        args = ['-m', 'unittest', 'discover', '-s', 'tests', '-p', filename]
    else:
        args = [__file__, '--profile-module', filename, str(report)]
    started = time.perf_counter()
    result = subprocess.run(
        [sys.executable, *args], cwd=ROOT,
        env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'},
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    return result, time.perf_counter() - started


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('-j', '--jobs', type=int, default=8,
                        help='maximum concurrent test modules (default: up to 8, capped at the CPU count)')
    parser.add_argument('--shard', nargs=2, type=int, metavar=('INDEX', 'COUNT'),
                        default=(1, 1), help='run part INDEX of COUNT (one-based)')
    parser.add_argument('--timings', action='store_true',
                        help='report the ten slowest test cases and modules')
    parser.add_argument('--profile-module', nargs=2, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.profile_module:
        profile_module(*args.profile_module)
        return
    if args.jobs < 1:
        parser.error('--jobs must be positive')

    # CLI and hook tests start thousands of interpreters with bytecode writes
    # disabled. They can still read these source-validated, checkout-local caches.
    for directory in (ROOT / 'scripts', ROOT / 'template/.claude/scripts'):
        if not compileall.compile_dir(directory, quiet=1, maxlevels=0, force=True,
                                      invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH):
            return 1

    # One discovery per distinct basename also picks up names repeated in
    # unittest-discoverable subpackages. Start larger modules early.
    sizes = {}
    for path in (ROOT / 'tests').rglob(PATTERN):
        sizes[path.name] = sizes.get(path.name, 0) + path.stat().st_size
    if not sizes:
        parser.error(f'no tests matched {PATTERN}')

    # These modules exercise a large install/rollback matrix even though
    # their test files are short. Starting them late leaves other cores idle.
    install_matrices = {'v3_line_endings_test.py', 'v3_update_test.py', 'v3_homepage_policy_test.py'}
    order = sorted(sizes, key=lambda name: (name in install_matrices, sizes[name]), reverse=True)
    index, count = args.shard
    if not 1 <= index <= count <= len(order):
        parser.error('--shard requires 1 <= INDEX <= COUNT <= number of modules')
    # Membership depends only on basenames, irrespective of checkout line endings.
    members = set(sorted(sizes)[index - 1::count])
    order = [name for name in order if name in members]
    jobs = min(args.jobs, os.cpu_count() or 1, len(order))
    started = time.monotonic()
    failed = []
    print(f'Running {len(order)} of {len(sizes)} test modules (shard {index}/{count}) with up to {jobs} workers', flush=True)
    module_times = []
    test_times = []
    if args.timings:
        print(f'Python {sys.version.split()[0]}, CPUs={os.cpu_count()}, '
              f'temp={tempfile.gettempdir()}', flush=True)
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=jobs) as pool:
        reports = {name: Path(tmp) / (name + '.json') if args.timings else None for name in order}
        pending = {pool.submit(run_tests, name, reports[name]): name for name in order}
        try:
            for future in as_completed(pending):
                name = pending[future]
                result, elapsed = future.result()
                if args.timings:
                    module_times.append((elapsed, name))
                    report = reports[name]
                    if report.is_file():
                        test_times.extend(json.loads(report.read_text(encoding='utf-8')))
                print(f'\n[{name}]', flush=True)
                sys.stdout.buffer.write(result.stdout)
                sys.stdout.buffer.flush()
                if result.returncode:
                    failed.append(name)
        except KeyboardInterrupt:
            for future in pending:
                future.cancel()
            raise
    if args.timings:
        for label, timings in [('module', module_times), ('test', test_times)]:
            for seconds, name in sorted(timings, reverse=True)[:10]:
                print(f'{label} {seconds:7.2f}s {name}')
        print(f'Tests over 10s: {sum(seconds > 10 for seconds, _ in test_times)}')
    print(f'\n{len(order)} test modules, {len(failed)} failed in {time.monotonic() - started:.1f}s')
    if failed:
        print('Failed: ' + ', '.join(sorted(failed)))
    return int(bool(failed))


if __name__ == '__main__':
    sys.exit(main())
