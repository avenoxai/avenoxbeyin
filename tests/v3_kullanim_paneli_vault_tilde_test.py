"""Regression tests for `~` expansion in extras/kullanim-paneli/panel.py load_cli()."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import tempfile
import unittest


PANEL_PATH = Path(__file__).resolve().parents[1] / "extras" / "kullanim-paneli" / "panel.py"


def _load_panel():
    spec = importlib.util.spec_from_file_location("panel_tilde_test_mod", PANEL_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LoadCliTildeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="avx-panel-tilde-")
        self.home = Path(self._tmp.name) / "home"
        self.vault = self.home / "kasa-ornek"
        self.cli_file = self.vault / ".claude" / "scripts" / "beyin_v3_cli.py"
        self.cli_file.parent.mkdir(parents=True, exist_ok=True)
        self.cli_file.write_text("MARKER = 'from-tilde-vault'\n", encoding="utf-8")
        self._old_env = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "APPDATA")}
        os.environ["HOME"] = str(self.home)
        os.environ["USERPROFILE"] = str(self.home)
        os.environ["APPDATA"] = str(self.home / "AppData")
        self.panel = _load_panel()

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_load_cli_expands_tilde_vault_string(self):
        mod = self.panel.load_cli("~/kasa-ornek")
        self.assertIsNotNone(mod)
        self.assertEqual(getattr(mod, "MARKER", None), "from-tilde-vault")

    def test_load_cli_expands_tilde_vault_path(self):
        mod = self.panel.load_cli(Path("~/kasa-ornek"))
        self.assertIsNotNone(mod)
        self.assertEqual(getattr(mod, "MARKER", None), "from-tilde-vault")


if __name__ == "__main__":
    unittest.main()
