import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "extras" / "hivemind" / "hivemind.py"


def _load_module():
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("hivemind_git_cwd_exec_test", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.dont_write_bytecode = prev


class HivemindGitCwdExecTest(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()

    def test_git_ortami_strips_relative_path_and_sets_no_cwd_lookup(self):
        with tempfile.TemporaryDirectory() as tmp:
            abs_bin = str(Path(tmp) / "bin")
            fake_env = {
                "PATH": os.pathsep.join(["", ".", "relative/dir", abs_bin]),
                "GIT_DIR": "/tmp/evil",
                "GIT_CONFIG_KEY_0": "core.hooksPath",
                "GIT_CONFIG_VALUE_0": "/tmp/evil",
            }
            with mock.patch.dict(os.environ, fake_env, clear=True):
                env = self.mod.git_ortami()
            self.assertEqual(env["PATH"], abs_bin)
            self.assertNotIn("GIT_DIR", env)
            self.assertNotIn("GIT_CONFIG_KEY_0", env)
            self.assertNotIn("GIT_CONFIG_VALUE_0", env)
            if os.name == "nt":
                self.assertEqual(env.get("NoDefaultCurrentDirectoryInExePath"), "1")

    def test_git_yolu_ignores_cwd_and_relative_path_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd_dir = Path(tmp) / "kasa-ornek"
            rel_dir = cwd_dir / "relbin"
            safe_dir = Path(tmp) / "safe-bin"
            cwd_dir.mkdir()
            rel_dir.mkdir()
            safe_dir.mkdir()

            ext = ".exe" if os.name == "nt" else ""
            planted_cwd = cwd_dir / f"git{ext}"
            planted_rel = rel_dir / f"git{ext}"
            real_git = safe_dir / f"git{ext}"
            for p in (planted_cwd, planted_rel, real_git):
                p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                if os.name != "nt":
                    os.chmod(p, 0o755)

            old_cwd = os.getcwd()
            try:
                os.chdir(cwd_dir)
                fake_env = {
                    "PATH": os.pathsep.join([".", "relbin", str(cwd_dir), str(safe_dir)]),
                }
                if os.name == "nt":
                    fake_env["PATHEXT"] = ".EXE;.CMD"
                with mock.patch.dict(os.environ, fake_env, clear=True):
                    resolved = self.mod.git_yolu()
            finally:
                os.chdir(old_cwd)

            self.assertEqual(os.path.normcase(os.path.realpath(resolved)), os.path.normcase(os.path.realpath(real_git)))

    def test_git_komutu_uses_resolved_absolute_path(self):
        fake_git = r"C:\Program Files\Git\cmd\git.exe" if os.name == "nt" else "/usr/bin/git"
        with mock.patch.object(self.mod, "git_yolu", return_value=fake_git):
            cmd = self.mod.git_komutu(Path("/tmp/kovan"))
            recv = self.mod.alici_komutu()
        self.assertEqual(cmd[0], fake_git)
        self.assertNotIn("GIT_NO_LAZY_FETCH=1 git ", recv)
        self.assertIn(fake_git.replace(os.sep, "/"), recv)

    def test_eski_git_returns_false_when_git_missing(self):
        with mock.patch.object(self.mod, "git_yolu", return_value=None):
            self.assertFalse(self.mod.eski_git())


if __name__ == "__main__":
    unittest.main()
