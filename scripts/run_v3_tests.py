#!/usr/bin/env python3
"""Run V3 unittest discovery concurrently, with a fresh interpreter per filename."""
import argparse
import compileall
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
import json
import math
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
# Measured seconds per module, written by --record: Windows has its own, some modules take ten times
# longer there. They decide only the order and the split: a module missing here still runs (as one of
# UNRECORDED seconds), and a wrong number costs time, never a test.
SECONDS = Path(__file__).resolve().with_name('v3_test_seconds.json')
SYSTEM = 'windows' if os.name == 'nt' else 'posix'
UNRECORDED = 5


def profile_module(filename, report):
    durations = []

    class TimedResult(unittest.TextTestResult):
        def startTest(self, test):
            self.started = time.perf_counter()
            super().startTest(test)

        def stopTest(self, test):
            durations.append((time.perf_counter() - self.started, test.id()))
            super().stopTest(test)

    class TimedRunner(unittest.TextTestRunner):
        resultclass = TimedResult

    # Match python -m unittest's import root, discovery and runner defaults.
    if not sys.flags.safe_path:
        sys.path[0] = str(ROOT)
    with Path(report).open('x', encoding='utf-8') as report_file:
        try:
            unittest.main(module=None, testRunner=TimedRunner,
                          argv=['unittest', 'discover', '-s', 'tests', '-p', filename])
        finally:
            json.dump(durations, report_file)


def fast_temp():
    """TEMP for the test modules of a GitHub Windows runner: a folder on the disk of the checkout.

    The default one lies on the system disk C:, where every flush of a small file or database waits
    for remote storage; a module that writes much took 20 times longer there than elsewhere."""
    folder = os.environ.get('RUNNER_TEMP')
    if os.name != 'nt' or not folder or Path(folder).drive.lower() == Path(tempfile.gettempdir()).drive.lower():
        return {}
    return {'TEMP': folder, 'TMP': folder}


def run_tests(filename, report):
    if report is None:
        args = ['-m', 'unittest', 'discover', '-s', 'tests', '-p', filename]
    else:
        args = [__file__, '--profile-module', filename, str(report)]
    started = time.perf_counter()
    result = subprocess.run(
        [sys.executable, *args], cwd=ROOT,
        env={**os.environ, **fast_temp(), 'PYTHONDONTWRITEBYTECODE': '1'},
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    return result, time.perf_counter() - started


def recorded_seconds():
    try:
        recorded = json.loads(SECONDS.read_text(encoding='utf-8'))
        return {system: {name: float(value) for name, value in part.items() if math.isfinite(value) and value > 0}
                for system, part in recorded.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def split(names, seconds, count):
    """COUNT parts of about equal time: the longest module left goes to the part with the least."""
    parts = [(0, index, []) for index in range(count)]
    for name in sorted(names, key=lambda name: (-seconds.get(name, UNRECORDED), name)):
        total, index, members = min(parts, key=lambda part: (part[0], len(part[2]), part[1]))
        members.append(name)
        parts[index] = total + seconds.get(name, UNRECORDED), index, members
    return [members for _total, _index, members in parts]


def stdout_text(text):
    encoding = sys.stdout.encoding
    if encoding:
        return text.encode(encoding, errors='backslashreplace').decode(encoding)
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('-j', '--jobs', type=int, default=8,
                        help='maximum concurrent test modules (default: up to 8, capped at one more than the CPUs)')
    parser.add_argument('--shard', nargs=2, type=int, metavar=('INDEX', 'COUNT'),
                        help='run part INDEX of COUNT (one-based)')
    parser.add_argument('--timings', action='store_true',
                        help='report the ten slowest test cases and modules')
    parser.add_argument('--record', action='store_true',
                        help=f'store the measured seconds per module in scripts/{SECONDS.name}')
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
    # unittest-discoverable subpackages.
    sizes = {}
    for path in (ROOT / 'tests').rglob(PATTERN):
        sizes[path.name] = sizes.get(path.name, 0) + path.stat().st_size
    if not sizes:
        parser.error(f'no tests matched {PATTERN}')

    # Longest first, so that no long module starts when the other workers are done.
    recorded = recorded_seconds()
    seconds = recorded.get(SYSTEM, {})
    index, count = args.shard or (1, 1)
    if not 1 <= index <= count <= len(sizes):
        parser.error('--shard requires 1 <= INDEX <= COUNT <= number of modules')
    # Membership depends only on basenames and the record, irrespective of checkout line endings.
    order = sorted(split(sizes, seconds, count)[index - 1],
                   key=lambda name: (seconds.get(name, UNRECORDED), sizes[name]), reverse=True)
    # One more than the CPUs: a test module waits for its child processes and the disk a quarter of its time.
    jobs = min(args.jobs, (os.cpu_count() or 1) + 1, len(order))
    started = time.monotonic()
    failed = []
    selection = f'{len(order)} test modules'
    if args.shard:
        selection = f'{len(order)} of {len(sizes)} test modules (shard {index}/{count})'
    print(f'Running {selection} with up to {jobs} workers', flush=True)
    module_times = []
    test_times = []
    if args.timings:
        print(f'Python {sys.version.split()[0]}, CPUs={os.cpu_count()}, '
              f'temp={stdout_text(fast_temp().get("TEMP") or tempfile.gettempdir())}', flush=True)
    report_dir = tempfile.TemporaryDirectory() if args.timings else nullcontext()
    with report_dir as tmp, ThreadPoolExecutor(max_workers=jobs) as pool:
        reports = {name: Path(tmp) / (name + '.json') if args.timings else None for name in order}
        pending = {pool.submit(run_tests, name, reports[name]): name for name in order}
        try:
            for future in as_completed(pending):
                name = pending[future]
                result, elapsed = future.result()
                failed_module = result.returncode != 0
                module_times.append((elapsed, name))
                print(f'\n[{stdout_text(name)}]', flush=True)
                sys.stdout.buffer.write(result.stdout)
                sys.stdout.buffer.flush()
                if args.timings:
                    report = reports[name]
                    try:
                        timings = json.loads(report.read_text(encoding='utf-8'))
                        if not isinstance(timings, list) or any(
                            not isinstance(row, list) or len(row) != 2
                            or type(row[0]) not in (int, float) or not math.isfinite(row[0]) or row[0] < 0
                            or not isinstance(row[1], str)
                            for row in timings
                        ):
                            raise ValueError('expected a list of duration and test ID pairs')
                        test_times.extend(timings)
                    except (OSError, ValueError, OverflowError, RecursionError) as exc:
                        print(f'Could not read timings for {name}: {exc}', file=sys.stderr, flush=True)
                        failed_module = True
                if failed_module:
                    failed.append(name)
        except KeyboardInterrupt:
            for future in pending:
                future.cancel()
            raise
    if args.timings:
        for label, timings in [('module', module_times), ('test', test_times)]:
            for seconds, name in sorted(timings, reverse=True)[:10]:
                print(f'{label} {seconds:7.2f}s {stdout_text(name)}')
        print(f'Tests over 10s: {sum(seconds > 10 for seconds, _ in test_times)}')
    if args.record:
        # Seconds of modules that no longer exist go; those of the other shards stay.
        measured = {name: value for name, value in recorded.get(SYSTEM, {}).items() if name in sizes}
        measured.update((name, round(elapsed, 1)) for elapsed, name in module_times)
        SECONDS.write_text(json.dumps({**recorded, SYSTEM: measured}, ensure_ascii=False, indent=0, sort_keys=True)
                           + '\n', encoding='utf-8', newline='\n')
    print(f'\n{len(order)} test modules, {len(failed)} failed in {time.monotonic() - started:.1f}s')
    if failed:
        print('Failed: ' + stdout_text(', '.join(sorted(failed))))
    return int(bool(failed))


if __name__ == '__main__':
    sys.exit(main())
