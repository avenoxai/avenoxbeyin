import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts" / "install_v3.py"
BUILDER = ROOT / "scripts" / "build_v3_release.py"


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


class EntryPackageTildeTest(unittest.TestCase):
    def test_update_check_expands_tilde_in_package_path(self):
        with tempfile.TemporaryDirectory(prefix="avx-entry-pkg-tilde-") as tmp:
            root = Path(tmp)
            home = root / "home"
            cwd = root / "cwd"
            vault = root / "vault"
            state = root / "state"
            home.mkdir()
            cwd.mkdir()
            vault.mkdir()
            env = _isolated_env(home)

            installed = subprocess.run(
                [sys.executable, "-B", str(INSTALLER), "--vault", str(vault), "--state", str(state)],
                cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
            self.assertEqual(installed.returncode, 0, installed.stderr or installed.stdout)

            pkg = home / "release-check.zip"
            built = subprocess.run(
                [sys.executable, "-B", str(BUILDER), "--output", str(pkg), "--version", "9.9.9"],
                cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
            self.assertEqual(built.returncode, 0, built.stderr or built.stdout)
            self.assertTrue(pkg.is_file())

            checked = subprocess.run(
                [sys.executable, "-B", str(vault / "beyin.py"), "--vault", str(vault), "--state", str(state),
                 "--json", "update", "--check", "--package", "~/release-check.zip"],
                cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
            self.assertEqual(checked.returncode, 0, checked.stderr or checked.stdout)
            payload = json.loads(checked.stdout)
            self.assertEqual(payload.get("status"), "available")
            self.assertEqual(payload.get("version"), "9.9.9")


if __name__ == "__main__":
    unittest.main()
