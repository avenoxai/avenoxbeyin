"""Regression tests for dangling symlink remote-identities.json in ruya corpus."""
from pathlib import Path
from types import SimpleNamespace
import importlib.util
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = str(ROOT / "extras/ruya/research")
if RESEARCH_DIR not in sys.path:
    sys.path.insert(0, RESEARCH_DIR)

SPEC = importlib.util.spec_from_file_location(
    "ruya_research_corpus_dangling",
    ROOT / "extras/ruya/research/corpus.py",
)
CORPUS = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(CORPUS)


class TestRuyaIdentitiesDanglingSymlink(unittest.TestCase):
    def test_dangling_remote_identities_symlink_raises_invalid_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            config = folder / "remote-identities.json"
            real_exists = Path.exists
            real_lstat = Path.lstat

            def fake_exists(self):
                if self == config:
                    return False
                return real_exists(self)

            def fake_lstat(self):
                if self == config:
                    return SimpleNamespace(
                        st_mode=stat.S_IFLNK | 0o777,
                        st_size=12,
                        st_reparse_tag=0,
                    )
                return real_lstat(self)

            perms = object.__new__(CORPUS.Permissions)
            with mock.patch.object(Path, "exists", fake_exists), mock.patch.object(
                Path, "lstat", fake_lstat
            ):
                with self.assertRaisesRegex(ValueError, "invalid_identity_policy"):
                    perms.identities(folder)

    def test_missing_remote_identities_still_uses_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            perms = object.__new__(CORPUS.Permissions)
            hard, aliases = perms.identities(folder)
            self.assertIsNone(aliases)
            self.assertIsNotNone(hard)


if __name__ == "__main__":
    unittest.main()
