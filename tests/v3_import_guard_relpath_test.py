#!/usr/bin/env python3
"""Regression tests for relative paths and cwd slot in beyin_v3_import_guard."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
GUARD_PATH = ROOT / "template/.claude/scripts/beyin_v3_import_guard.py"


def load_fresh_guard():
    spec = importlib.util.spec_from_file_location("beyin_v3_import_guard_test_copy", GUARD_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ImportGuardRelpathTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="v3-import-guard-rel-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.scripts = self.root / "scripts"
        self.other = self.root / "other"
        self.scripts.mkdir()
        self.other.mkdir()
        self.orig_cwd = os.getcwd()
        self.orig_path_hooks = list(sys.path_hooks)
        self.orig_cache = dict(sys.path_importer_cache)
        self.orig_sys_path = list(sys.path)
        self.addCleanup(self._restore)

    def _restore(self):
        os.chdir(self.orig_cwd)
        sys.path_hooks[:] = self.orig_path_hooks
        sys.path_importer_cache.clear()
        sys.path_importer_cache.update(self.orig_cache)
        sys.path[:] = self.orig_sys_path

    def test_relative_protected_path_survives_chdir(self):
        guard = load_fresh_guard()
        os.chdir(self.scripts)
        self.assertTrue(guard.protect("."))
        os.chdir(self.other)
        self.assertTrue(guard._protected(str(self.scripts)))

    def test_empty_path_cache_entry_is_wrapped_when_cwd_matches(self):
        (self.scripts / "stray_shadow_mod.py").write_text("VALUE = 1\n", encoding="utf-8")
        guard = load_fresh_guard()
        os.chdir(self.scripts)
        # Ensure '' is present in sys.path_importer_cache as a plain finder.
        sys.path_importer_cache.pop("", None)
        plain = guard._plain_finder("")
        self.assertIsNotNone(plain)
        sys.path_importer_cache[""] = plain

        self.assertTrue(guard.protect(str(self.scripts)))
        self.assertIsInstance(sys.path_importer_cache[""], guard._OwnModulesOnly)
        self.assertIsNone(sys.path_importer_cache[""].find_spec("stray_shadow_mod"))


if __name__ == "__main__":
    unittest.main()
