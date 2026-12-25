"""Regression tests for dangling symlink handling in beyin_v3_hermes.read_platforms."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_hermes  # noqa: E402


class HermesPlatformsDanglingSymlinkTest(unittest.TestCase):
    def test_missing_file_returns_valid_empty_settings(self):
        with tempfile.TemporaryDirectory(prefix="avx-swarm-hermes-missing-") as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            settings, valid = beyin_v3_hermes.read_platforms(state=state)
            self.assertEqual(settings, {"attended": [], "unattended": []})
            self.assertTrue(valid)

    def test_dangling_symlink_returns_invalid(self):
        with tempfile.TemporaryDirectory(prefix="avx-swarm-hermes-dangling-") as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            target = state / beyin_v3_hermes.SETTINGS_FILE
            self.assertFalse(target.exists())

            real_is_symlink = Path.is_symlink

            def fake_is_symlink(path_obj):
                if path_obj == target:
                    return True
                return real_is_symlink(path_obj)

            with mock.patch.object(Path, "is_symlink", fake_is_symlink):
                settings, valid = beyin_v3_hermes.read_platforms(state=state)

            self.assertEqual(settings, {"attended": [], "unattended": []})
            self.assertFalse(valid)


if __name__ == "__main__":
    unittest.main()
