#!/usr/bin/env python3
"""Run V3 unittest discovery concurrently, with a fresh interpreter per filename."""
import argparse
import compileall
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import py_compile
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
PATTERN = 'v3_*test.py'


def run_tests(filename):
    return subprocess.run(
        [sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-p', filename],
        cwd=ROOT, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'},
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('-j', '--jobs', type=int, default=min(4, os.cpu_count() or 1),
                        help='maximum concurrent test modules (default: up to 4)')
    args = parser.parse_args()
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

    started = time.monotonic()
    failed = []
    print(f'Running {len(sizes)} test modules with up to {args.jobs} workers', flush=True)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        pending = {pool.submit(run_tests, name): name for name in sorted(sizes, key=sizes.get, reverse=True)}
        try:
            for future in as_completed(pending):
                name = pending[future]
                result = future.result()
                print(f'\n[{name}]', flush=True)
                sys.stdout.buffer.write(result.stdout)
                sys.stdout.buffer.flush()
                if result.returncode:
                    failed.append(name)
        except KeyboardInterrupt:
            for future in pending:
                future.cancel()
            raise
    print(f'\n{len(sizes)} test modules, {len(failed)} failed in {time.monotonic() - started:.1f}s')
    if failed:
        print('Failed: ' + ', '.join(sorted(failed)))
    return int(bool(failed))


if __name__ == '__main__':
    sys.exit(main())
