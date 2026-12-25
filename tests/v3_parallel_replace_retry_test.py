import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template' / '.claude' / 'scripts'))

import beyin_v3_files as files
import beyin_v3_parallel as parallel


def _win_perm_error(winerror):
    exc = PermissionError(13, 'Access denied')
    exc.winerror = winerror
    return exc


def windows_os(replace):
    """A module's own view of os. Patching os.name itself breaks Path() on Linux and macOS."""
    return SimpleNamespace(**{**vars(os), 'name': 'nt', 'replace': replace})


class ParallelReplaceRetryTest(unittest.TestCase):
    def test_save_settings_retries_transient_windows_sharing_violation(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'state'
            calls = []
            real_replace = os.replace

            def flaky_replace(src, dst):
                calls.append(dst)
                if len(calls) < 3:
                    raise _win_perm_error(32)
                return real_replace(src, dst)

            with (
                mock.patch.object(files, 'os', windows_os(flaky_replace)),
                mock.patch.object(files.time, 'sleep'),
            ):
                saved = parallel.save_settings(state, True)

            self.assertTrue(saved)
            self.assertEqual(len(calls), 3)
            self.assertEqual(parallel.read_settings(state), (True, True))

    def test_marker_write_retries_transient_windows_sharing_violation(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'marker.json'
            calls = []
            real_replace = os.replace

            def flaky_replace(src, dst):
                calls.append(dst)
                if len(calls) < 3:
                    raise _win_perm_error(32)
                return real_replace(src, dst)

            with (
                mock.patch.object(files, 'os', windows_os(flaky_replace)),
                mock.patch.object(files.time, 'sleep'),
            ):
                ok = parallel._write(target, {'schema': 1, 'session': 'abc'})

            self.assertTrue(ok)
            self.assertEqual(len(calls), 3)
            self.assertTrue(target.exists())

    def test_save_settings_does_not_retry_read_only_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'state'
            calls = []

            def denied(src, dst):
                calls.append(dst)
                raise _win_perm_error(5)

            with (
                mock.patch.object(files, 'os', windows_os(denied)),
                mock.patch.object(files, '_read_only', return_value=True),
                mock.patch.object(files.time, 'sleep') as sleep,
            ):
                with self.assertRaises(PermissionError):
                    parallel.save_settings(state, True)

            self.assertEqual(len(calls), 1)
            sleep.assert_not_called()

if __name__ == '__main__':
    unittest.main()
