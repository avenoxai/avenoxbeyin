"""Regression tests for `~` expansion of state path in extras/kullanim-paneli/usage.py."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import tempfile
import unittest


USAGE_PATH = Path(__file__).resolve().parents[1] / "extras" / "kullanim-paneli" / "usage.py"


def _load_usage():
    spec = importlib.util.spec_from_file_location("usage_tilde_test_mod", USAGE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class UsageStateTildeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="avx-usage-tilde-")
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.cwd = self.root / "cwd"
        self.cwd.mkdir(parents=True, exist_ok=True)
        self._old_cwd = os.getcwd()
        self._old_env = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "APPDATA")}
        os.environ["HOME"] = str(self.home)
        os.environ["USERPROFILE"] = str(self.home)
        os.environ["APPDATA"] = str(self.home / "AppData")
        os.chdir(self.cwd)
        self.usage = _load_usage()

    def tearDown(self):
        os.chdir(self._old_cwd)
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_db_path_expands_tilde(self):
        self.assertEqual(
            self.usage.db_path("~/durum-ornek"),
            self.home / "durum-ornek" / self.usage.DB_NAME,
        )

    def test_prepare_state_expands_tilde_instead_of_literal_dir(self):
        result = self.usage.prepare_state("~/durum-ornek")
        self.assertEqual(result, self.home / "durum-ornek")
        self.assertTrue((self.home / "durum-ornek").is_dir())
        self.assertFalse((self.cwd / "~").exists())

    def test_main_expands_tilde_state_and_creates_db_under_home(self):
        empty_projects = self.root / "projects"
        empty_projects.mkdir()
        rc = self.usage.main(["~/cli-durum", "--projects-dir", str(empty_projects)])
        self.assertEqual(rc, 0)
        self.assertTrue((self.home / "cli-durum" / self.usage.DB_NAME).is_file())
        self.assertFalse((self.cwd / "~").exists())


if __name__ == "__main__":
    unittest.main()
