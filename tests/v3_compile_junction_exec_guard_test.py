"""Regression tests for NTFS junction escapes and executable lookup in compile.py."""

from __future__ import annotations

import hashlib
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


def _load_compile():
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec = importlib.util.spec_from_file_location("compile_guard_under_test", SCRIPTS / "compile.py")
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


class CompileSecurityGuardsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.compile = _load_compile()
        self.tmp = tempfile.TemporaryDirectory(prefix="avx-compile-guard-")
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
        # Remove any junctions before TemporaryDirectory cleanup on Windows.
        for path in sorted(self.root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            try:
                if os.name == "nt" and getattr(os.path, "isjunction", lambda _: False)(path):
                    os.rmdir(path)
            except OSError:
                pass
        self.tmp.cleanup()

    @unittest.skipUnless(os.name == "nt", "Windows NTFS junction test")
    def test_validate_live_destination_rejects_knowledge_junction(self) -> None:
        vault = self.root / "vault"
        vault.mkdir()
        outside = self.root / "outside"
        (outside / "concepts").mkdir(parents=True)
        _make_junction(vault / "knowledge", outside)

        with self.assertRaises(self.compile.PolicyError):
            self.compile._validate_live_destination(
                vault,
                "knowledge/concepts/escaped.md",
                None,
            )

    @unittest.skipUnless(os.name == "nt", "Windows NTFS junction test")
    def test_changed_daily_logs_rejects_daily_junction_inside_vault(self) -> None:
        vault = self.root / "vault"
        vault.mkdir()
        internal_other = vault / "notes"
        internal_other.mkdir()
        (internal_other / "2026-12-25.md").write_text("synthetic\n", encoding="utf-8")
        _make_junction(vault / "daily", internal_other)

        with self.assertRaises(self.compile.PolicyError):
            self.compile.changed_daily_logs(vault, {})

    @unittest.skipUnless(os.name == "nt", "Windows NTFS junction test")
    def test_check_source_and_manifest_reject_internal_junction(self) -> None:
        vault = self.root / "vault"
        (vault / "knowledge" / "concepts").mkdir(parents=True)
        internal_other = vault / "private"
        internal_other.mkdir()
        (internal_other / "secret.md").write_text("synthetic secret\n", encoding="utf-8")
        junction = vault / "knowledge" / "concepts" / "linked"
        _make_junction(junction, internal_other)

        with self.assertRaises(self.compile.PolicyError):
            self.compile._check_source(junction, vault, directory=True)

        stage = self.root / "stage"
        stage.mkdir()
        stage_target = stage / "linked"
        _make_junction(stage_target, stage / "other" if (stage / "other").exists() else internal_other)
        with self.assertRaises(self.compile.PolicyError):
            self.compile._manifest(stage)

    @unittest.skipUnless(os.name == "nt", "Windows CWD binary planting test")
    def test_run_claude_and_antigravity_ignore_cwd_and_relative_path(self) -> None:
        cwd_dir = self.root / "untrusted-cwd"
        cwd_dir.mkdir()
        stage = self.root / "stage"
        stage.mkdir()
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
                claude_err = self.compile._run_claude("synthetic prompt", stage)
                agy_err = self.compile._run_antigravity("synthetic prompt", stage)
        finally:
            os.chdir(old_cwd)

        self.assertFalse(marker.exists(), "planted CWD/relative PATH executable ran")
        self.assertEqual(claude_err, "claude-cli-missing")
        self.assertEqual(agy_err, "antigravity-cli-missing")

    def test_validate_live_destination_accepts_regular_vault_path(self) -> None:
        vault = self.root / "vault"
        concepts = vault / "knowledge" / "concepts"
        concepts.mkdir(parents=True)
        existing = concepts / "note.md"
        existing.write_text("synthetic\n", encoding="utf-8")
        digest = hashlib.sha256(existing.read_bytes()).hexdigest()

        dest = self.compile._validate_live_destination(
            vault,
            "knowledge/concepts/note.md",
            digest,
        )
        self.assertEqual(dest.resolve(), existing.resolve())


if __name__ == "__main__":
    unittest.main()
