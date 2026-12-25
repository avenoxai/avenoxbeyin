"""Security regression tests for beyin_v3_user_launcher execution and junction guards."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_user_launcher as launcher


def _make_junction(link: Path, target: Path) -> bool:
    if os.name != "nt":
        return False
    result = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0 and link.exists()


class UserLauncherExecGuardTests(unittest.TestCase):
    def test_wrapper_rejects_shebang_injection_in_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            vault.mkdir()
            (vault / "beyin.py").write_text("# stub\n", encoding="utf-8")
            for bad_exe in (
                'C:\\py" -c "import os;os.system(1)" \\python.exe',
                "C:\\py\n-c evil\\python.exe",
                "C:\\py\r\n-c evil\\python.exe",
                "C:\\py\x00\\python.exe",
            ):
                with self.subTest(bad_exe=bad_exe):
                    with mock.patch.object(os, "name", "nt"), mock.patch.object(sys, "executable", bad_exe):
                        with self.assertRaises(ValueError):
                            launcher.wrapper(vault)

    def test_npm_program_rejects_junction_escape_in_node_modules(self):
        if os.name != "nt":
            self.skipTest("Windows NTFS junction test")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            npm_bin = root / "npm-bin"
            npm_bin.mkdir()
            outside = root / "outside-pkg"
            outside.mkdir()
            (outside / "package.json").write_text(
                json.dumps({"name": "demo", "bin": {"demo": "cli.exe"}}),
                encoding="utf-8",
            )
            (outside / "cli.exe").write_bytes(b"MZstub")
            node_modules = npm_bin / "node_modules"
            node_modules.mkdir()
            junction = node_modules / "demo"
            if not _make_junction(junction, outside):
                self.skipTest("Could not create NTFS junction")
            shim = npm_bin / "demo.cmd"
            shim.write_text(
                "\r\n".join(
                    [
                        "@echo off",
                        "goto start",
                        ":find_dp0",
                        "set dp0=%~dp0",
                        "exit /b",
                        ":start",
                        "setlocal",
                        "call :find_dp0",
                        r'"%dp0%\node_modules\demo\cli.exe" %*',
                    ]
                )
                + "\r\n",
                encoding="utf-8",
            )
            try:
                self.assertIsNone(launcher.npm_program(shim))
            finally:
                if junction.exists():
                    os.rmdir(junction)

    def test_manage_rejects_junction_launcher_directory(self):
        if os.name != "nt":
            self.skipTest("Windows NTFS junction test")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            vault.mkdir()
            (vault / "beyin.py").write_text("# stub\n", encoding="utf-8")
            fake_home = root / "home"
            app_dir = fake_home / "AppData" / "Local" / "Beyin"
            app_dir.mkdir(parents=True)
            outside = root / "outside-bin"
            outside.mkdir()
            bin_link = app_dir / "bin"
            if not _make_junction(bin_link, outside):
                self.skipTest("Could not create NTFS junction")
            try:
                with mock.patch.dict(
                    os.environ,
                    {"HOME": str(fake_home), "USERPROFILE": str(fake_home)},
                    clear=False,
                ), mock.patch.object(Path, "home", return_value=fake_home):
                    with self.assertRaises(ValueError):
                        launcher.manage(vault, ["install", "--default", "claude"])
                self.assertEqual(list(outside.iterdir()), [])
            finally:
                if bin_link.exists():
                    os.rmdir(bin_link)


if __name__ == "__main__":
    unittest.main()
