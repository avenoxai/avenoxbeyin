import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "extras" / "video-motoru" / "on-kontrol.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("video_on_kontrol_env_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class VideoKontrolEnvLeakTest(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()

    def test_child_env_strips_secrets_loader_and_relative_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            abs_bin = str(Path(tmp) / "bin")
            fake_env = {
                "PATH": os.pathsep.join(["", ".", "rel/bin", abs_bin]),
                "HOME": tmp,
                "TEMP": tmp,
                "LANG": "C.UTF-8",
                "OPENAI_API_KEY": "sk-test-secret",
                "ANTHROPIC_API_KEY": "sk-ant-test-secret",
                "GITHUB_TOKEN": "ghp_testsecret",
                "AWS_SECRET_ACCESS_KEY": "aws-secret",
                "NODE_OPTIONS": "--require /tmp/evil.js",
                "NPM_CONFIG_SCRIPT_SHELL": "/tmp/evil",
                "LD_PRELOAD": "/tmp/evil.so",
            }
            with mock.patch.dict(os.environ, fake_env, clear=True):
                env = self.mod.child_env()
            for leaked in (
                "OPENAI_API_KEY",
                "ANTHROPIC_API_KEY",
                "GITHUB_TOKEN",
                "AWS_SECRET_ACCESS_KEY",
                "NODE_OPTIONS",
                "NPM_CONFIG_SCRIPT_SHELL",
                "LD_PRELOAD",
            ):
                self.assertNotIn(leaked, env)
            self.assertEqual(env["PATH"], abs_bin)
            self.assertEqual(env["HOME"], tmp)
            if os.name == "nt":
                self.assertEqual(env.get("NoDefaultCurrentDirectoryInExePath"), "1")

    def test_run_passes_sanitized_env(self):
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["env"] = kwargs.get("env")
            return mock.Mock(returncode=0, stdout="v22.0.0\n", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(
                os.environ,
                {"OPENAI_API_KEY": "sk-test-secret", "NODE_OPTIONS": "--evil", "PATH": tmp},
                clear=True,
            ):
                with mock.patch.object(self.mod.subprocess, "run", side_effect=fake_run):
                    code, out = self.mod.run(["node", "--version"])
        self.assertEqual(code, 0)
        self.assertIn("v22.0.0", out)
        self.assertIsNotNone(captured["env"])
        self.assertNotIn("OPENAI_API_KEY", captured["env"])
        self.assertNotIn("NODE_OPTIONS", captured["env"])


if __name__ == "__main__":
    unittest.main()
