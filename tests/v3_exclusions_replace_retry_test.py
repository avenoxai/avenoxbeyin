import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template' / '.claude' / 'scripts'))

import beyin_v3_exclusions as exclusions
import beyin_v3_files as files


def _win_perm_error(winerror):
    exc = PermissionError(13, 'Access denied')
    exc.winerror = winerror
    return exc


def windows_os(replace):
    """A module's own view of os. Patching os.name itself breaks Path() on Linux and macOS."""
    return SimpleNamespace(**{**vars(os), 'name': 'nt', 'replace': replace})


class ExclusionsReplaceRetryTest(unittest.TestCase):
    def test_retries_transient_windows_sharing_violation(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            vault.mkdir()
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
                saved = exclusions.save_exclusions(vault, ['launchers'])

            self.assertEqual(saved, ['launchers'])
            self.assertEqual(len(calls), 3)
            self.assertEqual(exclusions.read_exclusions(vault), ['launchers'])

    def test_does_not_retry_read_only_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            vault.mkdir()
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
                    exclusions.save_exclusions(vault, ['launchers'])

            self.assertEqual(len(calls), 1)
            sleep.assert_not_called()

    def test_does_not_retry_on_posix(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'src'
            dst = Path(tmp) / 'dst'
            src.write_text('x', encoding='utf-8')
            calls = []

            def denied(source, target):
                calls.append(target)
                raise PermissionError(13, 'Permission denied')

            with (
                mock.patch.object(files.os, 'name', 'posix'),
                mock.patch.object(files.os, 'replace', side_effect=denied),
                mock.patch.object(files.time, 'sleep') as sleep,
            ):
                with self.assertRaises(PermissionError):
                    files.replace_file(src, dst)

            self.assertEqual(len(calls), 1)
            sleep.assert_not_called()

    def test_cleans_up_temp_file_after_exhausted_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            vault.mkdir()
            calls = []

            def locked(src, dst):
                calls.append(src)
                raise _win_perm_error(33)

            with (
                mock.patch.object(files, 'os', windows_os(locked)),
                mock.patch.object(files, '_read_only', return_value=False),
                mock.patch.object(files.time, 'sleep') as sleep,
            ):
                with self.assertRaises(PermissionError):
                    exclusions.save_exclusions(vault, ['launchers'])

            self.assertEqual(len(calls), len(files.WAITS) + 1)
            self.assertEqual(sleep.call_count, len(files.WAITS))
            self.assertEqual(list(vault.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
