"""Regression tests for NTFS junction escapes and executable lookup in flush.py."""

from __future__ import annotations

import datetime as dt
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"


def _load_flush():
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec = importlib.util.spec_from_file_location("flush_guard_under_test", SCRIPTS / "flush.py")
        module = importlib.util.module_from_spec(spec)
        assert spec is not None and spec.loader is not None
        spec.loader.exec_module(module)
        return module
    finally:
        if str(SCRIPTS) in sys.path:
            sys.path.remove(str(SCRIPTS))


def _make_junction(link: Path, target: Path) -> None:
    result = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"mklink /J failed: {result.stderr or result.stdout}")


class FlushSecurityGuardsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.flush = _load_flush()
        self.tmp = tempfile.TemporaryDirectory(prefix="avx-flush-guard-")
        self.root = Path(self.tmp.name)
        self.fake_home = self.root / "home"
        self.fake_home.mkdir()
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.fake_home),
                "USERPROFILE": str(self.fake_home),
                "APPDATA": str(self.fake_home / "AppData" / "Roaming"),
            },
            clear=False,
        )
        self.env_patch.start()

    def tearDown(self) -> None:
        self.env_patch.stop()
        for path in sorted(self.root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            try:
                if os.name == "nt" and getattr(os.path, "isjunction", lambda _: False)(path):
                    os.rmdir(path)
            except OSError:
                pass
        self.tmp.cleanup()

    @unittest.skipUnless(os.name == "nt", "Windows NTFS junction test")
    def test_maybe_trigger_compile_rejects_daily_junction(self) -> None:
        vault = self.root / "vault"
        vault.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "2026-12-25.md").write_text("synthetic outside\n", encoding="utf-8")
        _make_junction(vault / "daily", outside)

        with self.assertRaises(ValueError) as ctx:
            self.flush.maybe_trigger_compile(
                vault_root=vault,
                now=dt.datetime(2026, 12, 25, 19, 0, tzinfo=dt.timezone.utc),
                popen_factory=lambda *a, **k: self.fail("should not spawn compile"),
            )
        self.assertEqual(str(ctx.exception), "unsafe-daily-directory")

    @unittest.skipUnless(os.name == "nt", "Windows CWD binary planting test")
    def test_run_claude_and_antigravity_ignore_cwd_and_relative_path(self) -> None:
        vault = self.root / "vault"
        vault.mkdir()
        cwd_dir = self.root / "untrusted-cwd"
        cwd_dir.mkdir()
        marker = self.root / "pwned.txt"
        for tool in ("claude.cmd", "agy.cmd"):
            script = cwd_dir / tool
            script.write_text(
                f'@echo off\r\necho {tool}>>"{marker}"\r\nexit /b 0\r\n',
                encoding="utf-8",
            )
        rel_dir = cwd_dir / "relbin"
        rel_dir.mkdir()
        for tool in ("claude.cmd", "agy.cmd"):
            (rel_dir / tool).write_text(
                f'@echo off\r\necho rel-{tool}>>"{marker}"\r\nexit /b 0\r\n',
                encoding="utf-8",
            )

        empty_bin = self.root / "empty-bin"
        empty_bin.mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(cwd_dir)
            with mock.patch.dict(os.environ, {"PATH": f"relbin;{empty_bin}"}, clear=False):
                claude_out, claude_err = self.flush._run_claude("synthetic prompt", vault)
                agy_out, agy_err = self.flush._run_antigravity("synthetic prompt", vault)
        finally:
            os.chdir(old_cwd)

        self.assertFalse(marker.exists(), "planted CWD/relative PATH executable ran")
        self.assertIsNone(claude_out)
        self.assertEqual(claude_err, "claude-cli-missing")
        self.assertIsNone(agy_out)
        self.assertEqual(agy_err, "antigravity-cli-missing")


if __name__ == "__main__":
    unittest.main()
