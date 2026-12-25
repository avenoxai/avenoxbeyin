import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / "extras" / "kulak-goz" / "kulak_goz.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("kulak_goz_test_mod", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class KulakGozCommandInjectionTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()
        self.tmp = Path(tempfile.mkdtemp(prefix="avx-kulak-goz-test-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def test_cmd_guvenli_neutralizes_delayed_expansion_and_controls(self):
        raw = 'a!PATH!b\x00c\x1ad&e|f^g%h"i<j>k\nl'
        cleaned = self.mod.cmd_guvenli(raw)
        for forbidden in ("!", "\x00", "\x1a", "&", "|", "^", "%", '"', "<", ">", "\n", "\r"):
            self.assertNotIn(forbidden, cleaned, f"Forbidden char {forbidden!r} left in {cleaned!r}")

    def test_agy_komutu_rejects_cmd_injection_in_model(self):
        shim = self.tmp / "agy.cmd"
        shim.write_text("@echo off\r\necho ok\r\n", encoding="utf-8")
        marker = self.tmp / "pwned.txt"
        payload = f"gemini-4-neon-high&echo PWNED>{marker}"
        with self.assertRaises(self.mod.Hata):
            self.mod.agy_komutu(str(shim), payload, "hello", 30)
        self.assertFalse(marker.exists())

    def test_agy_komutu_rejects_bad_model_values(self):
        agy_bin = str(self.tmp / "agy.exe")
        for bad in ("", "   ", "--dangerously-skip-permissions", "-p", "gemini\necho hi", "gemini model", "a\x00b"):
            with self.subTest(model=bad):
                with self.assertRaises(self.mod.Hata):
                    self.mod.agy_komutu(agy_bin, bad, "hello", 30)

    def test_agy_komutu_accepts_normal_model_names(self):
        agy_bin = str(self.tmp / "agy.cmd")
        for good in ("gemini-4-neon-high", "gemini-2.5-pro", "model_v1.2:latest", "org/model-1"):
            with self.subTest(model=good):
                cmd = self.mod.agy_komutu(agy_bin, good, "check & verify! %TEMP%", 30)
                self.assertEqual(cmd[0], agy_bin)
                self.assertEqual(cmd[2], good)
                self.assertNotIn("&", cmd[-1])
                self.assertNotIn("!", cmd[-1])
                self.assertNotIn("%", cmd[-1])

    def test_ffmpeg_helpers_pass_sanitized_env(self):
        log = self.tmp / "ffmpeg.log"
        fake_env = {
            **os.environ,
            "PATH": os.pathsep.join([".", "relative-bin", str(self.tmp)]),
        }

        def check_env(env):
            self.assertIsNotNone(env, "subprocess must receive explicit sanitized env")
            entries = [e for e in env.get("PATH", "").split(os.pathsep) if e]
            self.assertNotIn(".", entries)
            self.assertNotIn("relative-bin", entries)
            if os.name == "nt":
                self.assertEqual(env.get("NoDefaultCurrentDirectoryInExePath"), "1")

        fake_proc = mock.MagicMock()
        fake_proc.stdin = mock.MagicMock()
        fake_proc.stdout = __import__("io").StringIO("")
        fake_proc.wait.return_value = 0

        with mock.patch.dict(os.environ, fake_env, clear=True):
            with mock.patch.object(self.mod.subprocess, "Popen", return_value=fake_proc) as popen_mock:
                rc = self.mod.ffmpeg_boru(["ffmpeg"], iter([b"\x00\x00\x00"]), log, zaman_asimi=10)
                self.assertEqual(rc, 0)
                check_env(popen_mock.call_args.kwargs.get("env"))

            with mock.patch.object(self.mod.subprocess, "run", return_value=subprocess.CompletedProcess(["ffmpeg"], 0)) as run_mock:
                rc = self.mod._ffmpeg(["ffmpeg", "-version"], log, zaman_asimi=10)
                self.assertEqual(rc, 0)
                check_env(run_mock.call_args.kwargs.get("env"))

            with mock.patch.object(self.mod.subprocess, "Popen", return_value=fake_proc) as popen_mock:
                res = self.mod._kaynakta_paket_var("ffprobe", self.tmp / "a.mp4", "mov", "a:0", 0.0, zaman_asimi=10)
                self.assertFalse(res)
                check_env(popen_mock.call_args.kwargs.get("env"))


if __name__ == "__main__":
    unittest.main()
