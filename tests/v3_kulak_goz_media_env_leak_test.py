import importlib.util
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "extras" / "kulak-goz" / "kulak_goz.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("kulak_goz_media_env_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class KulakGozMediaEnvLeakTest(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()

    def test_medya_ortami_strips_secrets_and_relative_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            abs_bin = str(Path(tmp) / "bin")
            fake_env = {
                "PATH": os.pathsep.join(["", ".", "rel/dir", abs_bin]),
                "HOME": tmp,
                "TEMP": tmp,
                "LANG": "C.UTF-8",
                "OPENAI_API_KEY": "sk-test-secret",
                "ANTHROPIC_API_KEY": "sk-ant-test-secret",
                "GITHUB_TOKEN": "ghp_testsecret",
                "LD_PRELOAD": "/tmp/evil.so",
                "NODE_OPTIONS": "--require /tmp/evil.js",
            }
            with mock.patch.dict(os.environ, fake_env, clear=True):
                env = self.mod.medya_ortami()
            self.assertNotIn("OPENAI_API_KEY", env)
            self.assertNotIn("ANTHROPIC_API_KEY", env)
            self.assertNotIn("GITHUB_TOKEN", env)
            self.assertNotIn("LD_PRELOAD", env)
            self.assertNotIn("NODE_OPTIONS", env)
            self.assertEqual(env["PATH"], abs_bin)
            self.assertEqual(env["HOME"], tmp)
            if os.name == "nt":
                self.assertEqual(env.get("NoDefaultCurrentDirectoryInExePath"), "1")

    def test_ffmpeg_boru_passes_sanitized_env(self):
        captured = {}

        class FakeProc:
            stdin = mock.Mock()

            def wait(self, timeout=None):
                return 0

        def fake_popen(cmd, **kwargs):
            captured["env"] = kwargs.get("env")
            return FakeProc()

        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "ffmpeg.log"
            with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test-secret", "PATH": tmp}, clear=True):
                with mock.patch.object(self.mod.subprocess, "Popen", side_effect=fake_popen):
                    code = self.mod.ffmpeg_boru(["ffmpeg"], [], log)
        self.assertEqual(code, 0)
        self.assertIsNotNone(captured["env"])
        self.assertNotIn("OPENAI_API_KEY", captured["env"])

    def test_ffmpeg_run_passes_sanitized_env(self):
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["env"] = kwargs.get("env")
            return mock.Mock(returncode=0)

        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "ffmpeg.log"
            with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-secret", "PATH": tmp}, clear=True):
                with mock.patch.object(self.mod.subprocess, "run", side_effect=fake_run):
                    code = self.mod._ffmpeg(["ffmpeg"], log, 5)
        self.assertEqual(code, 0)
        self.assertIsNotNone(captured["env"])
        self.assertNotIn("ANTHROPIC_API_KEY", captured["env"])

    def test_kaynakta_paket_var_passes_sanitized_env(self):
        captured = {}

        class FakeProc:
            stdout = io.StringIO("")

            def wait(self):
                return 0

            def kill(self):
                pass

        def fake_popen(cmd, **kwargs):
            captured["env"] = kwargs.get("env")
            return FakeProc()

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_secret", "PATH": tmp}, clear=True):
                with mock.patch.object(self.mod.subprocess, "Popen", side_effect=fake_popen):
                    result = self.mod._kaynakta_paket_var("ffprobe", Path(tmp) / "a.mp4", "mp4", "v:0", 0.0)
        self.assertFalse(result)
        self.assertIsNotNone(captured["env"])
        self.assertNotIn("GITHUB_TOKEN", captured["env"])

    def test_kaynak_bilgisi_passes_sanitized_env_to_calistir(self):
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["env"] = kwargs.get("env")
            return mock.Mock(
                returncode=0,
                stdout='{"format": {"format_name": "mp4", "duration": "10.0"}, "streams": []}',
                stderr="",
            )

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-secret", "PATH": tmp}, clear=True):
                with mock.patch.object(self.mod, "ffmpeg_gerekli", return_value=("ffmpeg", "ffprobe")):
                    with mock.patch.object(self.mod.subprocess, "run", side_effect=fake_run):
                        info = self.mod.kaynak_bilgisi(Path(tmp) / "a.mp4")
        self.assertEqual(info["bicim"], "mp4")
        self.assertIsNotNone(captured["env"])
        self.assertNotIn("OPENAI_API_KEY", captured["env"])


if __name__ == "__main__":
    unittest.main()
