"""ruya_settings.py RUYA_CONFIG içindeki ~ yolunu ev klasörü olarak açmalı."""

from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = ROOT / "extras" / "ruya" / "research"


class RuyaSettingsTildeTest(unittest.TestCase):
    def _reload_with_env(self, home: Path, ru_config: str):
        old_env = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "APPDATA", "RUYA_CONFIG")}
        old_path = list(sys.path)
        old_mod = sys.modules.pop("ruya_settings", None)
        try:
            os.environ["HOME"] = str(home)
            os.environ["USERPROFILE"] = str(home)
            os.environ["APPDATA"] = str(home / "AppData" / "Roaming")
            os.environ["RUYA_CONFIG"] = ru_config
            sys.path.insert(0, str(RESEARCH_DIR))
            return importlib.import_module("ruya_settings")
        finally:
            sys.path[:] = old_path
            for key, val in old_env.items():
                if val is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = val
            if old_mod is not None:
                sys.modules["ruya_settings"] = old_mod
            else:
                sys.modules.pop("ruya_settings", None)

    def test_ruya_config_tilde_expands_to_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / "home-user"
            cfg_dir = home / ".ruya"
            cfg_dir.mkdir(parents=True)
            cfg_file = cfg_dir / "settings.json"
            paths = {
                k: str(home / k)
                for k in ("vault", "private", "project", "skill", "state", "trial", "auto_dir")
            }
            payload = dict(
                paths,
                version="0.6.0",
                research_dir=str(RESEARCH_DIR.resolve()),
                astra=True,
            )
            cfg_file.write_text(json.dumps(payload), encoding="utf-8")

            mod = self._reload_with_env(home, "~/.ruya/settings.json")
            self.assertEqual(mod.CONFIG, cfg_file)
            self.assertEqual(mod.SETTINGS.get("vault"), paths["vault"])
            self.assertTrue(mod.allowed("astra"))

    def test_relative_ruya_config_still_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / "home-user"
            home.mkdir(parents=True)
            rel = Path("relative-settings.json")
            old_cwd = Path.cwd()
            try:
                os.chdir(home)
                rel.write_text("{}", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "unsafe settings"):
                    self._reload_with_env(home, str(rel))
            finally:
                os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
