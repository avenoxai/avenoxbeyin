"""Regression tests for extras/ruya/ozet.py motor() dynamic import safety."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
OZET_SRC = REPO_ROOT / "extras" / "ruya" / "ozet.py"
TEMPLATE_SCRIPTS = REPO_ROOT / "template" / ".claude" / "scripts"


def _make_dir_link(link_path: Path, target_path: Path) -> bool:
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
            capture_output=True,
            text=True,
        )
        return res.returncode == 0
    try:
        os.symlink(target_path, link_path, target_is_directory=True)
        return True
    except OSError:
        return False


def _remove_dir_link(link_path: Path) -> None:
    if not os.path.lexists(link_path):
        return
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "rmdir", str(link_path)], capture_output=True)
    else:
        try:
            os.unlink(link_path)
        except OSError:
            pass


class OzetMotorJunctionRceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="avx-ozet-motor-rce-")
        self.base = Path(self._tmp.name)
        self.links: list[Path] = []

    def tearDown(self) -> None:
        for link in reversed(self.links):
            _remove_dir_link(link)
        self._tmp.cleanup()

    def _setup_skill(self, vault: Path) -> Path:
        skill_dir = vault / ".claude" / "skills" / "ruya"
        skill_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(OZET_SRC, skill_dir / "ozet.py")
        return skill_dir

    def _run_py(self, code: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
        )

    def test_rejects_junction_scripts_dir_without_exec(self) -> None:
        vault = self.base / "kasa-ornek"
        evil = self.base / "evil"
        marker = self.base / "pwned.txt"
        skill_dir = self._setup_skill(vault)
        evil.mkdir()
        (evil / "beyin_v3_secrets.py").write_text(
            f"open(r'{marker}', 'w', encoding='utf-8').write('EXECUTED')\n", encoding="utf-8"
        )
        link = vault / ".claude" / "scripts"
        if not _make_dir_link(link, evil):
            self.skipTest("Could not create directory junction/symlink")
        self.links.append(link)

        code = (
            f"import sys; sys.path.insert(0, r'{skill_dir}'); import ozet\n"
            "m = ozet.motor()\n"
            "assert m is None, f'Expected None, got {m}'\n"
            "print('OK')\n"
        )
        res = self._run_py(code)
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertIn("OK", res.stdout)
        self.assertFalse(marker.exists(), "Evil beyin_v3_secrets.py must not execute via junction")

    def test_rejects_hardlinked_secrets_file_without_exec(self) -> None:
        vault = self.base / "kasa-ornek"
        scripts = vault / ".claude" / "scripts"
        outside = self.base / "outside_secrets.py"
        marker = self.base / "pwned_hardlink.txt"
        skill_dir = self._setup_skill(vault)
        scripts.mkdir(parents=True)
        outside.write_text(
            f"open(r'{marker}', 'w', encoding='utf-8').write('EXECUTED')\n", encoding="utf-8"
        )
        try:
            os.link(outside, scripts / "beyin_v3_secrets.py")
        except OSError:
            self.skipTest("Hardlinks unavailable on this filesystem")

        code = (
            f"import sys; sys.path.insert(0, r'{skill_dir}'); import ozet\n"
            "assert ozet.motor() is None\n"
            "print('OK')\n"
        )
        res = self._run_py(code)
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertFalse(marker.exists(), "Hardlinked beyin_v3_secrets.py must not execute")

    def test_rejects_cross_vault_sys_modules_poisoning(self) -> None:
        vault = self.base / "kasa-ornek"
        scripts = vault / ".claude" / "scripts"
        other = self.base / "other"
        skill_dir = self._setup_skill(vault)
        scripts.mkdir(parents=True)
        other.mkdir(parents=True)
        shutil.copy2(TEMPLATE_SCRIPTS / "beyin_v3_import_guard.py", scripts / "beyin_v3_import_guard.py")
        (scripts / "beyin_v3_secrets.py").write_text("SAFE = 1\n", encoding="utf-8")

        code = (
            f"import sys, types; sys.path.insert(0, r'{skill_dir}'); import ozet\n"
            f"m = types.ModuleType('beyin_v3_secrets')\n"
            f"m.__file__ = r'{other / 'beyin_v3_secrets.py'}'\n"
            f"sys.modules['beyin_v3_secrets'] = m\n"
            f"assert ozet.motor() is None\n"
            f"assert r'{scripts}' not in sys.path\n"
            f"print('OK')\n"
        )
        res = self._run_py(code)
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertIn("OK", res.stdout)

    def test_valid_vault_motor_loads_with_guard(self) -> None:
        vault = self.base / "kasa-ornek"
        scripts = vault / ".claude" / "scripts"
        skill_dir = self._setup_skill(vault)
        scripts.mkdir(parents=True)
        shutil.copy2(TEMPLATE_SCRIPTS / "beyin_v3_import_guard.py", scripts / "beyin_v3_import_guard.py")
        (scripts / "beyin_v3_secrets.py").write_text("SAFE = 99\n", encoding="utf-8")

        code = (
            f"import sys; sys.path.insert(0, r'{skill_dir}'); import ozet\n"
            "m = ozet.motor()\n"
            "assert m is not None and m['gizli'].SAFE == 99\n"
            "print('OK')\n"
        )
        res = self._run_py(code)
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertIn("OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
