"""Regression tests for gecistirme.py binary lookup and child env hardening."""

from __future__ import annotations

import importlib.util
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "extras" / "gecistirme-denetcisi" / "gecistirme.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("gecistirme_which_env_test_mod", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_fake_bin(directory: Path, name: str) -> Path:
    path = directory / name
    path.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class GecistirmeWhichEnvTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_module()
        self.tmp = tempfile.TemporaryDirectory(prefix="gecistirme-which-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.old_cwd = Path.cwd()
        self.addCleanup(lambda: os.chdir(self.old_cwd))

    def test_yargica_sor_ignores_cwd_planted_claude_and_sanitizes_env(self) -> None:
        cwd_dir = self.root / "kasa-ornek"
        cwd_dir.mkdir()
        rel_dir = cwd_dir / "relbin"
        rel_dir.mkdir()
        safe_dir = self.root / "safe-bin"
        safe_dir.mkdir()

        bin_name = "claude.cmd" if os.name == "nt" else "claude"
        _make_fake_bin(cwd_dir, bin_name)
        _make_fake_bin(rel_dir, bin_name)
        safe_claude = _make_fake_bin(safe_dir, bin_name)

        os.chdir(cwd_dir)
        captured: dict[str, object] = {}

        class _FakeProc:
            pid = 1234

            def communicate(self, data: str, timeout: int):
                captured["stdin"] = data
                captured["timeout"] = timeout
                return "ARIZA: yok\nNEDEN: yok\nARAYIS: yok\nKARAR: GEC\n", ""

        def _fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["env"] = kwargs.get("env")
            return _FakeProc()

        fake_path = os.pathsep.join([".", "relbin", str(cwd_dir), str(safe_dir)])
        with mock.patch.dict(os.environ, {"PATH": fake_path, "PATHEXT": ".CMD;.EXE"}, clear=False):
            with mock.patch.object(self.mod.subprocess, "Popen", side_effect=_fake_popen):
                self.mod.yargica_sor("ornek hata mesaji")

        cmd = captured["cmd"]
        assert isinstance(cmd, list)
        self.assertEqual(Path(cmd[0]).resolve(), safe_claude.resolve())

        prompt_idx = cmd.index("--system-prompt-file")
        expected_prompt = SCRIPT.resolve().parent / "istem.txt"
        self.assertEqual(Path(cmd[prompt_idx + 1]).resolve(), expected_prompt)

        env = captured["env"]
        assert isinstance(env, dict)
        self.assertEqual(env.get("BEYIN_V3_SKIP"), "1")
        self.assertEqual(env.get("CLAUDE_CODE_EFFORT_LEVEL"), "medium")
        path_entries = [p for p in env["PATH"].split(os.pathsep) if p]
        self.assertEqual(path_entries, [str(safe_dir)])
        if os.name == "nt":
            self.assertEqual(env.get("NoDefaultCurrentDirectoryInExePath"), "1")

    def test_yargica_sor_raises_when_only_cwd_or_relative_claude_exists(self) -> None:
        cwd_dir = self.root / "kasa-ornek"
        cwd_dir.mkdir()
        rel_dir = cwd_dir / "relbin"
        rel_dir.mkdir()
        bin_name = "claude.cmd" if os.name == "nt" else "claude"
        _make_fake_bin(cwd_dir, bin_name)
        _make_fake_bin(rel_dir, bin_name)

        os.chdir(cwd_dir)
        fake_path = os.pathsep.join([".", "relbin", str(cwd_dir)])
        with mock.patch.dict(os.environ, {"PATH": fake_path, "PATHEXT": ".CMD;.EXE"}, clear=False):
            with mock.patch.object(self.mod.subprocess, "Popen") as popen_mock:
                with self.assertRaises(FileNotFoundError):
                    self.mod.yargica_sor("ornek hata mesaji")
                popen_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
