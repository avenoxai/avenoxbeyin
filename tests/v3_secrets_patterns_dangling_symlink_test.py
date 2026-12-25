"""Regression tests for dangling symlink handling in beyin_v3_secrets._custom_literals."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_secrets  # noqa: E402


class SecretsPatternsDanglingSymlinkTest(unittest.TestCase):
    def test_missing_file_returns_empty_list(self):
        with tempfile.TemporaryDirectory(prefix="avx-swarm-secrets-missing-") as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            self.assertEqual(beyin_v3_secrets._custom_literals(state), [])

    def test_dangling_symlink_raises_value_error(self):
        with tempfile.TemporaryDirectory(prefix="avx-swarm-secrets-dangling-") as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            target = state / "secret-patterns.txt"
            self.assertFalse(target.exists())

            real_is_symlink = Path.is_symlink

            def fake_is_symlink(path_obj):
                if path_obj == target:
                    return True
                return real_is_symlink(path_obj)

            with mock.patch.object(Path, "is_symlink", fake_is_symlink):
                with self.assertRaisesRegex(
                    ValueError,
                    r"secret-patterns\.txt must be a regular file no larger than 64 KiB",
                ):
                    beyin_v3_secrets._custom_literals(state)


if __name__ == "__main__":
    unittest.main()
