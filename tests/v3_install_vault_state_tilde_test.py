import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts" / "install_v3.py"


def _load_installer():
    spec = importlib.util.spec_from_file_location("beyin_install_tilde_test", INSTALLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _isolated_env(home: Path) -> dict:
    appdata = home / "AppData" / "Roaming"
    appdata.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({
        "HOME": str(home),
        "USERPROFILE": str(home),
        "APPDATA": str(appdata),
        "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    return env


class InstallVaultStateTildeTest(unittest.TestCase):
    def test_cli_plan_expands_tilde_for_vault_and_state(self):
        with tempfile.TemporaryDirectory(prefix="avx-install-tilde-") as tmp:
            root = Path(tmp)
            home = root / "home"
            cwd = root / "cwd"
            vault = home / "kasa-Sule"
            vault.mkdir(parents=True)
            cwd.mkdir()
            env = _isolated_env(home)
            result = subprocess.run(
                [sys.executable, "-B", str(INSTALLER), "--plan", "--vault", "~/kasa-Sule", "--state", "~/durum"],
                cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertFalse((cwd / "~").exists(), "installer created literal ~ under cwd")
            self.assertFalse((vault / "beyin.py").exists(), "--plan must not mutate vault")
            payload = json.loads(result.stdout)
            self.assertEqual(payload.get("status"), "plan")

    def test_install_function_expands_tilde_for_vault_and_state(self):
        with tempfile.TemporaryDirectory(prefix="avx-install-fn-tilde-") as tmp:
            root = Path(tmp)
            home = root / "home"
            cwd = root / "cwd"
            vault = home / "kasa-fn"
            vault.mkdir(parents=True)
            cwd.mkdir()
            installer = _load_installer()
            old_cwd = Path.cwd()
            try:
                os.chdir(cwd)
                with patch.dict(os.environ, _isolated_env(home), clear=True):
                    result = installer.install(Path("~/kasa-fn"), Path("~/durum-fn"))
            finally:
                os.chdir(old_cwd)
            self.assertFalse((cwd / "~").exists(), "install() resolved ~ under cwd")
            self.assertTrue((vault / "beyin.py").is_file())
            self.assertTrue((home / "durum-fn").is_dir())
            self.assertEqual(result.get("status"), "installed")


if __name__ == "__main__":
    unittest.main()
