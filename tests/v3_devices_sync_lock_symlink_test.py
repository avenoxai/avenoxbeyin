"""Regression tests for symlink refusal in beyin_v3_devices._sync_lock()."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"


def _load_devices():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("beyin_v3_devices_lock_test", SCRIPTS / "beyin_v3_devices.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SyncLockSymlinkTest(unittest.TestCase):
    def setUp(self):
        self.devices = _load_devices()

    def test_sync_lock_refuses_symlink_without_mutating_target(self):
        with tempfile.TemporaryDirectory(prefix="avx-devices-lock-") as tmp:
            state = Path(tmp) / "state-user"
            state.mkdir()
            outside = Path(tmp) / "outside.txt"
            outside.write_bytes(b"")
            lock_path = state / self.devices.SYNC_LOCK_FILE

            used_real_symlink = False
            try:
                lock_path.symlink_to(outside)
                used_real_symlink = True
            except OSError:
                lock_path.write_bytes(b"")

            if used_real_symlink:
                with self.assertRaisesRegex(self.devices.DevicesError, "symlink"):
                    with self.devices._sync_lock(state):
                        self.fail("_sync_lock must refuse a symlinked lock file")
                self.assertEqual(outside.read_bytes(), b"")
            else:
                original_is_symlink = Path.is_symlink

                def fake_is_symlink(path_obj):
                    if path_obj == lock_path:
                        return True
                    return original_is_symlink(path_obj)

                with patch.object(Path, "is_symlink", autospec=True, side_effect=fake_is_symlink):
                    with self.assertRaisesRegex(self.devices.DevicesError, "symlink"):
                        with self.devices._sync_lock(state):
                            self.fail("_sync_lock must refuse a symlinked lock file")
                self.assertEqual(lock_path.read_bytes(), b"")

    def test_sync_lock_allows_regular_file(self):
        with tempfile.TemporaryDirectory(prefix="avx-devices-lock-") as tmp:
            state = Path(tmp) / "state-user"
            state.mkdir()
            with self.devices._sync_lock(state) as lock_path:
                self.assertEqual(lock_path, state / self.devices.SYNC_LOCK_FILE)
                self.assertTrue(lock_path.is_file())


if __name__ == "__main__":
    unittest.main()
