"""Writers of cards, settings and installed files against a target another Windows program holds open."""
import errno
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_dedupe
import beyin_v3_hygiene
import beyin_v3_preferences
import beyin_v3_releases
import beyin_v3_update
import beyin_v3_workspaces
import beyin_v3_yakala


class BrieflyLockedTargetTest(unittest.TestCase):
    """Cards, settings and the installer wait out a short Windows lock like sync and update do."""

    def writers(self, root):
        state = root / 'state'
        state.mkdir()
        return {
            'card': (root / 'card.md', lambda: beyin_v3_yakala._atomic_text(root / 'card.md', 'x')),
            'yakala bytes': (root / 'a.bin', lambda: beyin_v3_yakala.write_file(root / 'a.bin', b'x')),
            'install': (root / 'b.bin', lambda: beyin_v3_update.atomic(root / 'b.bin', b'x')),  # what the installer uses
            'preferences': (beyin_v3_preferences.preferences_path(root),
                            lambda: beyin_v3_preferences.save(root, {}, 'normal')),
            'daily layout': (beyin_v3_preferences._daily_layout_path(root),
                             lambda: beyin_v3_preferences.save_daily_layout(root, 'v3')),
            'hygiene': (state / 'hygiene.json', lambda: beyin_v3_hygiene.save_settings(state, {})),
            'inbox': (state / 'inbox-report.json', lambda: beyin_v3_hygiene.save_inbox_settings(state, {})),
            'dedupe': (state / 'context-dedupe.json', lambda: beyin_v3_dedupe.save_settings(state, True)),
            'release state': (state / 'r.json', lambda: beyin_v3_releases.atomic_json(state / 'r.json', {})),
            'workspaces': (root / beyin_v3_workspaces.WORKSPACES_FILE,
                           lambda: beyin_v3_workspaces._save_registry(root, {'schema_version': 1})),
        }

    @unittest.skipUnless(os.name == 'nt', 'Windows sharing semantics')
    def test_write_waits_for_a_target_held_open_briefly(self):
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        with tempfile.TemporaryDirectory() as temporary:
            for name, (path, write) in self.writers(Path(temporary)).items():
                with self.subTest(writer=name):
                    write()
                    # GENERIC_READ, shared for reading and writing but not for deletion: how an editor opens it.
                    handle = kernel.CreateFileW(str(path), 0x80000000, 3, None, 3, 0, None)
                    self.assertNotEqual(handle, wintypes.HANDLE(-1).value)
                    timer = threading.Timer(0.05, kernel.CloseHandle, (handle,))
                    timer.start()
                    try:
                        write()
                    finally:
                        timer.join()

    def test_the_hotkey_copy_keeps_the_original_refusal(self):
        """`yakala kur` copies beyin_v3_yakala.py alone; that copy has no beyin_v3_sync to wait with (#501)."""
        with tempfile.TemporaryDirectory() as temporary:
            copy = Path(temporary) / 'beyin_v3_yakala.py'
            copy.write_bytes(Path(beyin_v3_yakala.__file__).read_bytes())
            lone = importlib.util.spec_from_file_location('v3_brief_lock_copy', copy)
            alone = importlib.util.module_from_spec(lone)
            lone.loader.exec_module(alone)
            refused = PermissionError(errno.EACCES, 'denied')
            refused.winerror = 5
            with patch.dict(sys.modules, {'beyin_v3_sync': None}), \
                    patch.object(os, 'replace', side_effect=refused), self.assertRaises(PermissionError) as caught:
                alone._atomic_text(Path(temporary) / 'card.md', 'x')
            self.assertIs(caught.exception, refused)
            self.assertEqual([entry.name for entry in Path(temporary).iterdir() if entry.is_file()], [copy.name])

    def test_posix_refusal_is_not_retried(self):
        with tempfile.TemporaryDirectory() as temporary:
            for name, (path, write) in self.writers(Path(temporary)).items():
                with self.subTest(writer=name):
                    with patch.object(os, 'replace', side_effect=PermissionError(errno.EACCES, 'denied')) as replace, \
                            patch.object(time, 'sleep') as sleep, self.assertRaises(PermissionError):
                        write()
                    sleep.assert_not_called()
                    self.assertFalse(path.exists())


if __name__ == '__main__':
    unittest.main()
