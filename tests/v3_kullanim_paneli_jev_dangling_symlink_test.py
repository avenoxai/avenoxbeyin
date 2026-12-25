"""Regression tests for dangling symlinks in kullanim-paneli jev._read_status."""
from pathlib import Path
import importlib.util
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "kullanim_paneli_jev",
    ROOT / "extras/kullanim-paneli/jev.py",
)
JEV = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(JEV)


class TestJevDanglingSymlink(unittest.TestCase):
    def test_dangling_jev_json_fails_closed_as_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            cfg_path = state / "jev.json"
            real_exists = Path.exists
            real_is_symlink = Path.is_symlink

            def fake_exists(self):
                if self == cfg_path:
                    return False
                return real_exists(self)

            def fake_is_symlink(self):
                if self == cfg_path:
                    return True
                return real_is_symlink(self)

            with mock.patch.object(Path, "exists", fake_exists), mock.patch.object(
                Path, "is_symlink", fake_is_symlink
            ):
                status = JEV._read_status(state)

            self.assertTrue(status["configured"])
            self.assertEqual(status["mode"], "off")
            self.assertEqual(status["saved_mode"], "off")
            self.assertIsNone(status["provider"])
            self.assertIsNone(status["key_present"])
            self.assertFalse(status["automatic_model_calls"])

    def test_dangling_kill_switch_marker_disables_jev(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            kill_path = state / "jev.disabled"
            cfg_path = state / "jev.json"
            cfg_path.write_text(
                '{"mode":"shadow","provider":"typesafe","features":["auto_context"]}',
                encoding="utf-8",
            )
            real_exists = Path.exists
            real_is_symlink = Path.is_symlink

            def fake_exists(self):
                if self == kill_path:
                    return False
                return real_exists(self)

            def fake_is_symlink(self):
                if self == kill_path:
                    return True
                return real_is_symlink(self)

            with mock.patch.dict("os.environ", {"BEYIN_JEV_DISABLE": ""}, clear=False), \
                mock.patch.object(Path, "exists", fake_exists), \
                mock.patch.object(Path, "is_symlink", fake_is_symlink):
                status = JEV._read_status(state)

            self.assertTrue(status["kill_switch"])
            self.assertEqual(status["mode"], "off")


if __name__ == "__main__":
    unittest.main()
