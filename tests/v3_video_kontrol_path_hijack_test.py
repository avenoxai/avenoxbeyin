import importlib.util
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / "extras" / "video-motoru" / "on-kontrol.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("video_on_kontrol_test_mod", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_fake_tool(directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        path = directory / f"{name}.cmd"
        path.write_text("@echo off\r\necho v24.0.0\r\n", encoding="utf-8")
    else:
        path = directory / name
        path.write_text("#!/bin/sh\necho v24.0.0\n", encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class VideoKontrolPathHijackTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()
        self.tmp = Path(tempfile.mkdtemp(prefix="avx-video-kontrol-test-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def test_run_sanitizes_env_and_cwd(self):
        fake_bin = self.tmp / "tools" / "node.exe"
        fake_bin.parent.mkdir(parents=True)
        fake_bin.write_bytes(b"")
        fake_env = {
            **os.environ,
            "PATH": os.pathsep.join([".", "relbin", str(fake_bin.parent)]),
        }
        with mock.patch.dict(os.environ, fake_env, clear=True):
            with mock.patch.object(
                self.mod.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([str(fake_bin)], 0, "v24.0.0\n", ""),
            ) as run_mock:
                code, _ = self.mod.run([str(fake_bin), "--version"])
        self.assertEqual(code, 0)
        kwargs = run_mock.call_args.kwargs
        self.assertFalse(kwargs.get("shell"))
        env = kwargs.get("env")
        self.assertIsNotNone(env, "run() must pass explicit sanitized env")
        entries = [e for e in env.get("PATH", "").split(os.pathsep) if e]
        self.assertNotIn(".", entries)
        self.assertNotIn("relbin", entries)
        if os.name == "nt":
            self.assertEqual(env.get("NoDefaultCurrentDirectoryInExePath"), "1")
        self.assertEqual(kwargs.get("cwd"), str(fake_bin.parent))

    def test_check_node_ignores_cwd_and_relative_path_binary(self):
        cwd_dir = self.tmp / "vault"
        rel_dir = cwd_dir / "relbin"
        _write_fake_tool(cwd_dir, "node")
        _write_fake_tool(rel_dir, "node")
        old_cwd = os.getcwd()
        try:
            os.chdir(cwd_dir)
            with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([".", "relbin"])}, clear=False):
                report = []
                with mock.patch.object(self.mod, "run") as run_mock:
                    self.mod.check_node(report)
                self.assertEqual(report[0]["status"], "missing")
                run_mock.assert_not_called()
        finally:
            os.chdir(old_cwd)

    def test_check_ffmpeg_ignores_planted_cwd_binary_even_if_in_path(self):
        cwd_dir = self.tmp / "vault"
        _write_fake_tool(cwd_dir, "ffmpeg")
        _write_fake_tool(cwd_dir, "ffprobe")
        old_cwd = os.getcwd()
        try:
            os.chdir(cwd_dir)
            with mock.patch.dict(os.environ, {"PATH": str(cwd_dir)}, clear=False):
                report = []
                with mock.patch.object(self.mod, "run") as run_mock:
                    self.mod.check_ffmpeg(report)
                statuses = {item["name"]: item["status"] for item in report}
                self.assertEqual(statuses["ffmpeg"], "missing")
                self.assertEqual(statuses["ffprobe"], "missing")
                run_mock.assert_not_called()
        finally:
            os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
