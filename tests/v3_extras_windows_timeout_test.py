"""A time limit must end the wait when the command's own child still holds the output pipe.

On Windows subprocess.run kills only the direct child, then reads the pipe without a limit.
"""
import importlib.util
import io
from contextlib import redirect_stderr
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CHILD = 'import time; time.sleep(15)'
PARENT = f'import subprocess, sys, time; subprocess.Popen([sys.executable, "-c", {CHILD!r}], stdout=sys.stdout, stderr=sys.stderr); time.sleep(15)'


def windows_run(*args, input=None, capture_output=False, timeout=None, check=False, **options):
    """subprocess.run as CPython runs it on Windows, so the test fails without the fix everywhere."""
    if input is not None:
        options['stdin'] = subprocess.PIPE
    if capture_output:
        options['stdout'] = options['stderr'] = subprocess.PIPE
    with subprocess.Popen(*args, **options) as process:
        try:
            out, err = process.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
    return subprocess.CompletedProcess(args[0], process.returncode, out, err)


def load(relative):
    spec = importlib.util.spec_from_file_location('timeout_' + Path(relative).stem, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    with patch.object(sys, 'dont_write_bytecode', True):  # no __pycache__ in the package folders
        spec.loader.exec_module(module)
    return module


class TimeoutTest(unittest.TestCase):
    def bounded(self, call):
        with patch.object(subprocess, 'run', windows_run):
            start = time.monotonic()
            result = call()
        self.assertLess(time.monotonic() - start, 10)
        return result

    def test_hivemind_git(self):
        hivemind = load('extras/hivemind/hivemind.py')
        with patch.object(hivemind, 'git_komutu', return_value=[sys.executable, '-c', PARENT]), \
                patch.object(hivemind, 'GIT_SURESI', 1), redirect_stderr(io.StringIO()):
            self.assertIsNone(self.bounded(lambda: hivemind.git(ROOT, 'fetch', sure_dolunca_dur=False)))
            with self.assertRaises(hivemind.Hata) as failure:
                self.bounded(lambda: hivemind.git(ROOT, 'fetch'))
            self.assertIn('fetch 1 saniyede bitmedi', repr(vars(failure.exception)) + repr(failure.exception.args))

    def test_hivemind_git_still_passes_input_and_output(self):
        hivemind = load('extras/hivemind/hivemind.py')
        echo = 'import sys; sys.stdout.write(sys.stdin.read().upper()); sys.stderr.write("uyari")'
        with patch.object(hivemind, 'git_komutu', return_value=[sys.executable, '-c', echo]):
            result = hivemind.git(ROOT, 'hash-object', girdi=b'metin')
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, 'METIN', 'uyari'))
            self.assertEqual(hivemind.git(ROOT, 'status').stdout, '')

    def test_kulak_goz_probe(self):
        kulak = load('extras/kulak-goz/kulak_goz.py')
        self.assertEqual(self.bounded(lambda: kulak.calistir([sys.executable, '-c', PARENT], 1)), (None, ''))
        self.assertEqual(kulak.calistir([sys.executable, '-c', 'import sys; print("a"); sys.exit(3)'])[0], 3)


if __name__ == '__main__':
    unittest.main()
