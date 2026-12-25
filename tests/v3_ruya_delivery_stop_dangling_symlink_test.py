"""Regression tests for dangling symlink DUR stop marker in ruya delivery.take."""
from pathlib import Path
import importlib.util
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = str(ROOT / "extras/ruya/research")
if RESEARCH_DIR not in sys.path:
    sys.path.insert(0, RESEARCH_DIR)

SPEC = importlib.util.spec_from_file_location(
    "ruya_research_delivery_dangling",
    ROOT / "extras/ruya/research/delivery.py",
)
DELIVERY = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(DELIVERY)


class TestRuyaDeliveryStopDanglingSymlink(unittest.TestCase):
    def test_dangling_dur_stop_marker_blocks_before_opening_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vault = base / "kasa-test"
            state = base / "state"
            home = base / "home"
            for folder in (vault, state, home):
                folder.mkdir()
            db = home / "trial.db"
            db.write_bytes(b"")
            dur = home / "DUR"

            real_exists = Path.exists
            real_is_symlink = Path.is_symlink

            def fake_exists(self):
                if self == dur:
                    return False
                return real_exists(self)

            def fake_is_symlink(self):
                if self == dur:
                    return True
                return real_is_symlink(self)

            import ruya_settings as cfg

            with mock.patch.object(
                cfg,
                "path",
                side_effect=lambda k: {
                    "vault": vault.resolve(),
                    "state": state.resolve(),
                    "trial": home.resolve(),
                }[k],
            ), mock.patch.object(Path, "exists", fake_exists), mock.patch.object(
                Path, "is_symlink", fake_is_symlink
            ), mock.patch.object(
                sqlite3, "connect", side_effect=AssertionError("DB must not be opened when DUR is a dangling symlink")
            ):
                result = DELIVERY.take(vault, state, home, "claude")

            self.assertEqual(result, "")


if __name__ == "__main__":
    unittest.main()
