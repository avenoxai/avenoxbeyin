"""Regression tests for dangling symlink handling in beyin_v3_jev_client._supplied."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_jev_client  # noqa: E402


class JevConfigDanglingSymlinkTest(unittest.TestCase):
    def test_missing_file_returns_empty_dict(self):
        with tempfile.TemporaryDirectory(prefix="avx-swarm-jev-missing-") as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            self.assertEqual(beyin_v3_jev_client._supplied(state), {})

    def test_dangling_symlink_raises_config_invalid(self):
        with tempfile.TemporaryDirectory(prefix="avx-swarm-jev-dangling-") as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            target = state / "jev.json"
            self.assertFalse(target.exists())

            real_is_symlink = Path.is_symlink

            def fake_is_symlink(path_obj):
                if path_obj == target:
                    return True
                return real_is_symlink(path_obj)

            with mock.patch.object(Path, "is_symlink", fake_is_symlink):
                with self.assertRaisesRegex(ValueError, r"^config_invalid$"):
                    beyin_v3_jev_client._supplied(state)


if __name__ == "__main__":
    unittest.main()
