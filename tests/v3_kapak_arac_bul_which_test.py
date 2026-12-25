"""Regression tests for kapak-uretimi arac_bul() avoiding shutil.which fallback."""

from __future__ import annotations

import importlib.util
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "extras" / "kapak-uretimi" / "uret.py"


def _load_module():
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("kapak_arac_bul_which_test_mod", SCRIPT)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.dont_write_bytecode = prev


def _make_fake_bin(directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text("@echo off\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class KapakAracBulWhichTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_module()
        self.tmp = tempfile.TemporaryDirectory(prefix="kapak-arac-bul-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.old_cwd = Path.cwd()
        self.addCleanup(lambda: os.chdir(self.old_cwd))

    def test_explicit_path_with_dir_never_calls_shutil_which(self) -> None:
        cwd_dir = self.root / "kasa-ornek"
        cwd_dir.mkdir()
        sub_dir = cwd_dir / "sub"
        bin_name = "codex.cmd" if os.name == "nt" else "codex"
        _make_fake_bin(sub_dir, bin_name)

        os.chdir(cwd_dir)
        explicit = str(Path("sub") / "missing_tool")
        with mock.patch.object(
            self.mod.shutil,
            "which",
            side_effect=AssertionError("shutil.which must not be called by arac_bul"),
        ):
            self.assertIsNone(self.mod.arac_bul("codex", explicit, "TEST_CODEX_BIN"))

    def test_explicit_absolute_extensionless_path_resolves_pathext_without_shutil_which(self) -> None:
        tool_dir = self.root / "tools"
        if os.name == "nt":
            target = _make_fake_bin(tool_dir, "codex.cmd")
            explicit = str(tool_dir / "codex")
            env_patch = {"PATHEXT": ".COM;.EXE;.BAT;.CMD"}
        else:
            target = _make_fake_bin(tool_dir, "codex")
            explicit = str(tool_dir / "codex")
            env_patch = {}

        with mock.patch.dict(os.environ, env_patch, clear=False):
            with mock.patch.object(
                self.mod.shutil,
                "which",
                side_effect=AssertionError("shutil.which must not be called by arac_bul"),
            ):
                found = self.mod.arac_bul("codex", explicit, "TEST_CODEX_BIN")

        self.assertIsNotNone(found)
        self.assertEqual(Path(found).resolve(), target.resolve())

    def test_explicit_relative_dot_path_in_cwd_is_resolved_directly_without_which(self) -> None:
        cwd_dir = self.root / "kasa-ornek"
        cwd_dir.mkdir()
        sub_dir = cwd_dir / "sub"
        target = _make_fake_bin(sub_dir, "codex.cmd" if os.name == "nt" else "codex")
        os.chdir(cwd_dir)

        explicit = str(Path("sub") / "codex")
        with mock.patch.object(
            self.mod.shutil,
            "which",
            side_effect=AssertionError("shutil.which must not be called by arac_bul"),
        ):
            found = self.mod.arac_bul("codex", explicit, "TEST_CODEX_BIN")

        if os.name == "nt":
            self.assertIsNotNone(found)
            self.assertEqual(Path(found).resolve(), target.resolve())
        else:
            self.assertIsNone(found)


if __name__ == "__main__":
    unittest.main()
