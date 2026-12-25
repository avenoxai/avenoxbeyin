"""Regression tests for symlink refusal in beyin_v3_update.locked()."""
import importlib.util
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"


def _load_update():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("beyin_v3_update_lock_test", SCRIPTS / "beyin_v3_update.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class UpdateLockSymlinkTest(unittest.TestCase):
    def setUp(self):
        self.update = _load_update()

    def _assert_symlink_refused(self, name):
        with tempfile.TemporaryDirectory(prefix="avx-update-lock-") as tmp:
            vault = Path(tmp) / "kasa-a"
            state = Path(tmp) / "state-user"
            vault.mkdir()
            state.mkdir()
            target_db = Path(tmp) / "outside.sqlite3"
            conn = sqlite3.connect(target_db)
            conn.execute("CREATE TABLE t (x INTEGER)")
            conn.close()

            lock_path = state / name
            used_real_symlink = False
            try:
                lock_path.symlink_to(target_db)
                used_real_symlink = True
            except OSError:
                lock_path.write_bytes(b"")

            if used_real_symlink:
                with self.assertRaisesRegex(ValueError, "symlink"):
                    with self.update.locked(vault, state):
                        self.fail(f"locked() must refuse symlinked {name}")
            else:
                original_is_symlink = Path.is_symlink

                def fake_is_symlink(path_obj):
                    if path_obj == lock_path:
                        return True
                    return original_is_symlink(path_obj)

                with patch.object(Path, "is_symlink", autospec=True, side_effect=fake_is_symlink):
                    with self.assertRaisesRegex(ValueError, "symlink"):
                        with self.update.locked(vault, state):
                            self.fail(f"locked() must refuse symlinked {name}")

    def test_locked_refuses_symlinked_update_lock_db(self):
        self._assert_symlink_refused("update-lock.sqlite3")

    def test_locked_refuses_symlinked_memory_db(self):
        self._assert_symlink_refused("memory.sqlite3")

    def test_locked_allows_regular_lock_db(self):
        with tempfile.TemporaryDirectory(prefix="avx-update-lock-") as tmp:
            vault = Path(tmp) / "kasa-a"
            state = Path(tmp) / "state-user"
            vault.mkdir()
            state.mkdir()
            with self.update.locked(vault, state):
                self.assertTrue((state / "update-lock.sqlite3").is_file())


if __name__ == "__main__":
    unittest.main()
