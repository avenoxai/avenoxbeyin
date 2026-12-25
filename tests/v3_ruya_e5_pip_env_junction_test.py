"""Regression tests for extras/ruya/e5.py pip env isolation and reparse guards."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ruya_e5_test_mod", ROOT / "extras" / "ruya" / "e5.py")
e5 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(e5)


def _create_junction(link: Path, target: Path) -> bool:
    if sys.platform != "win32":
        return False
    res = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
    )
    return res.returncode == 0


class RuyaE5SecurityTest(unittest.TestCase):
    def test_pip_install_sanitizes_secret_and_pip_env_and_pins_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            env_dir = home / "venv"
            scripts = env_dir / "Scripts"
            scripts.mkdir(parents=True)
            (env_dir / "pyvenv.cfg").write_text("home = C:\\python\n", encoding="utf-8")
            (scripts / "python.exe").write_bytes(b"fake")
            e5_dir = home / "e5"
            e5_dir.mkdir()
            for name in e5.FILES:
                (e5_dir / name).write_bytes(b"ok")

            captured = {}

            def fake_run(cmd, **kwargs):
                captured["cmd"] = cmd
                captured["env"] = kwargs.get("env")
                captured["cwd"] = kwargs.get("cwd")
                return subprocess.CompletedProcess(cmd, 0)

            secret_env = {
                "PATH": os.environ.get("PATH", ""),
                "SYSTEMROOT": os.environ.get("SYSTEMROOT", "C:\\Windows"),
                "TEMP": tmp,
                "TMP": tmp,
                "OPENAI_API_KEY": "sk-secret-openai-token",
                "ANTHROPIC_API_KEY": "sk-ant-secret",
                "TYPESAFE_API_KEY": "ts-secret",
                "GITHUB_TOKEN": "ghp_secret",
                "AWS_SECRET_ACCESS_KEY": "aws-secret",
                "PIP_INDEX_URL": "https://evil.example/simple",
                "PIP_EXTRA_INDEX_URL": "https://evil2.example/simple",
                "PIP_TRUSTED_HOST": "evil.example",
                "PIP_CONFIG_FILE": str(home / "evil-pip.ini"),
                "PYTHONPATH": str(home / "evil-site"),
            }
            with (
                mock.patch.object(sys, "platform", "win32"),
                mock.patch.dict(os.environ, secret_env, clear=True),
                mock.patch.object(e5.subprocess, "run", side_effect=fake_run),
                mock.patch.object(e5, "verify", return_value=None),
            ):
                e5.setup(home)

            env_passed = captured.get("env")
            self.assertIsInstance(env_passed, dict, "subprocess.run must receive an explicit sanitized env")
            for blocked in (
                "OPENAI_API_KEY",
                "ANTHROPIC_API_KEY",
                "TYPESAFE_API_KEY",
                "GITHUB_TOKEN",
                "AWS_SECRET_ACCESS_KEY",
                "PIP_INDEX_URL",
                "PIP_EXTRA_INDEX_URL",
                "PIP_TRUSTED_HOST",
                "PIP_FIND_LINKS",
                "PYTHONPATH",
            ):
                self.assertNotIn(blocked, env_passed, f"{blocked} leaked into pip subprocess env")
            self.assertEqual(env_passed.get("PIP_CONFIG_FILE"), os.devnull)
            self.assertEqual(Path(captured.get("cwd")), home)

    @unittest.skipUnless(sys.platform == "win32", "Windows NTFS junction test")
    def test_setup_rejects_ntfs_junction_for_venv_and_e5(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            outside = base / "outside"
            outside.mkdir()
            link = home / "venv"
            if not _create_junction(link, outside):
                self.skipTest("mklink /J unavailable")
            with self.assertRaises(ValueError):
                e5.setup(home)

    @unittest.skipUnless(sys.platform == "win32", "Windows NTFS junction test")
    def test_setup_rejects_ntfs_junction_for_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside = base / "outside"
            outside.mkdir()
            home_link = base / "home-junction"
            if not _create_junction(home_link, outside):
                self.skipTest("mklink /J unavailable")
            with self.assertRaises(ValueError):
                e5.setup(home_link)

    def test_no_reparse_helper_rejects_reparse_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "folder"
            p.mkdir()
            fake_stat = os.stat_result((0o040755, 0, 0, 1, 0, 0, 0, 0, 0, 0))
            with mock.patch("os.lstat", return_value=mock.Mock(st_mode=fake_stat.st_mode, st_reparse_tag=0xA0000003)):
                with self.assertRaises(ValueError):
                    e5._no_reparse(p)


if __name__ == "__main__":
    unittest.main()
