"""Regression tests for dangling symlinks in beyin_v3_secret_health.health()."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_secret_health as secret_health


class SecretHealthDanglingSymlinkTest(unittest.TestCase):
    def test_missing_file_returns_empty_health(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            self.assertEqual(
                secret_health.health(state),
                {"total": 0, "last_count": 0, "last_at": None},
            )

    def test_regular_database_returns_recorded_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            secret_health.record(state, 3)
            result = secret_health.health(state)
            self.assertEqual(result["total"], 3)
            self.assertEqual(result["last_count"], 3)
            self.assertIsNotNone(result["last_at"])

    def test_directory_at_db_path_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            (state / "secret-filter.sqlite3").mkdir()
            with self.assertRaisesRegex(ValueError, "regular file"):
                secret_health.health(state)

    def test_dangling_symlink_raises_instead_of_reporting_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            db_path = state / "secret-filter.sqlite3"
            missing_target = Path(tmp) / "does-not-exist.sqlite3"
            symlink_created = False
            try:
                os.symlink(missing_target, db_path)
                symlink_created = True
            except OSError:
                pass

            if symlink_created:
                self.assertFalse(db_path.exists())
                self.assertTrue(db_path.is_symlink())
                with self.assertRaisesRegex(ValueError, "regular file"):
                    secret_health.health(state)
            else:
                orig_is_symlink = Path.is_symlink
                orig_exists = Path.exists

                def fake_is_symlink(self_path):
                    if self_path == db_path:
                        return True
                    return orig_is_symlink(self_path)

                def fake_exists(self_path, *args, **kwargs):
                    if self_path == db_path:
                        return False
                    return orig_exists(self_path, *args, **kwargs)

                with mock.patch.object(Path, "is_symlink", fake_is_symlink), \
                     mock.patch.object(Path, "exists", fake_exists):
                    with self.assertRaisesRegex(ValueError, "regular file"):
                        secret_health.health(state)


if __name__ == "__main__":
    unittest.main()
