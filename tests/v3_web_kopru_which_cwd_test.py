"""Regression tests for web_kopru.py avoiding CWD/relative PATH binary lookup."""

from __future__ import annotations

import importlib.util
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "extras" / "web-kopru" / "web_kopru.py"


def _load_module():
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("web_kopru_which_cwd_test_mod", SCRIPT)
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
    path.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class WebKopruWhichCwdTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_module()
        self.tmp = tempfile.TemporaryDirectory(prefix="web-kopru-which-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.old_cwd = Path.cwd()
        self.addCleanup(lambda: os.chdir(self.old_cwd))

    def test_yoldan_bul_ignores_cwd_and_relative_path_entries(self) -> None:
        cwd_dir = self.root / "kasa-ornek"
        rel_dir = cwd_dir / "relbin"
        safe_dir = self.root / "safe-bin"
        bin_name = "gdrive.cmd" if os.name == "nt" else "gdrive"
        _make_fake_bin(cwd_dir, bin_name)
        _make_fake_bin(rel_dir, bin_name)
        os.chdir(cwd_dir)

        only_untrusted = os.pathsep.join([".", "relbin", str(cwd_dir)])
        with mock.patch.dict(os.environ, {"PATH": only_untrusted, "PATHEXT": ".CMD;.EXE"}, clear=False):
            self.assertIsNone(self.mod.yoldan_bul("gdrive"))

        safe_bin = _make_fake_bin(safe_dir, bin_name)
        with_safe = os.pathsep.join([".", "relbin", str(cwd_dir), str(safe_dir)])
        with mock.patch.dict(os.environ, {"PATH": with_safe, "PATHEXT": ".CMD;.EXE"}, clear=False):
            found = self.mod.yoldan_bul("gdrive")
            self.assertIsNotNone(found)
            self.assertEqual(Path(found).resolve(), safe_bin.resolve())

    def test_kontrol_does_not_call_shutil_which(self) -> None:
        import argparse
        import io
        import json
        from contextlib import redirect_stdout

        vault = self.root / "kasa-ornek"
        vault.mkdir()
        buf = io.StringIO()
        args = argparse.Namespace(vault=str(vault), config=None, json=True)
        with mock.patch.object(
            self.mod.shutil,
            "which",
            side_effect=AssertionError("shutil.which must not be called by kontrol"),
        ):
            with redirect_stdout(buf):
                self.mod.cmd_kontrol(args)

        payload = json.loads(buf.getvalue())
        self.assertIn("gdrive", payload["tools"])
        self.assertIn("rclone", payload["tools"])


if __name__ == "__main__":
    unittest.main()
