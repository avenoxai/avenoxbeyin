#!/usr/bin/env python3
"""Regression tests for atomic rollback across hook_reconcile phases."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ScratchDirectory, clean_environ, inherited_env, isolated_path, run_installer

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template/.claude/scripts"
INSTALLER = ROOT / "scripts/install_v3.py"
CLI = ROOT / "scripts/beyin_v3.py"


def _load_cli():
    spec = importlib.util.spec_from_file_location("v3_cli_rollback_test", CLI)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HookReconcileRollbackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix="v3-hook-reconcile-rollback-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / "Synthetic Vault"
        self.vault.mkdir()
        self.state = self.root / "state-outside"
        home = self.root / "home"
        home.mkdir()
        env = {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "APPDATA": str(home / "appdata"),
            "LOCALAPPDATA": str(home / "localappdata"),
            "TEMP": str(self.root),
            "TMP": str(self.root),
            "PATH": isolated_path(),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "BEYIN_V3_NO_SPAWN": "1",
        }
        for key in ("SYSTEMROOT", "WINDIR"):
            if key in os.environ:
                env[key] = os.environ[key]
        self.env = inherited_env(**env)
        env_patch = clean_environ()
        env_patch.start()
        self.addCleanup(env_patch.stop)
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(lambda: sys.path.remove(str(SCRIPTS)))
        result = run_installer(self.vault, self.state, self.env, cwd=self.vault, timeout=30, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def _seen(self, harness):
        done = self.state / "hook-done"
        done.mkdir(parents=True, exist_ok=True)
        (done / f"{harness}.json").write_text(
            json.dumps({"harness": harness, "event": "SessionStart"}), encoding="utf-8"
        )

    def _stale_commands(self):
        spec = importlib.util.spec_from_file_location("v3_installer_rollback_test", INSTALLER)
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        old = self.root / "other" / "Old Vault"
        return installer.commands([
            str(self.root / "other" / "python.exe"),
            str(old / ".claude/scripts/beyin_v3_hook.py"),
            "--vault", str(old),
            "--state", str(self.root / "other" / "state"),
            "--harness", "claude",
        ])

    def _make_manifest_write_fail(self, cli):
        manifest_path = (self.state / "v3-install.json").resolve()
        real_write = cli._write_hook_json

        def failing_write(path, data):
            if Path(path).resolve() == manifest_path:
                raise OSError("simulated disk full on v3-install.json")
            return real_write(path, data)

        return failing_write

    def test_rollback_restores_pre_restore_bytes_when_manifest_write_fails(self):
        """A file touched by both _restore_hook_entries and rewrite() must revert to pre-command bytes."""
        self._seen("claude")
        settings = self.vault / ".claude/settings.local.json"
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["hooks"].pop("Stop")
        stale_posix, stale_win = self._stale_commands()
        stale_cmd = stale_win if os.name == "nt" else stale_posix
        data["hooks"]["SessionStart"][0]["hooks"][0]["command"] = stale_cmd
        before = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        settings.write_bytes(before)

        cli = _load_cli()
        with patch.object(cli, "_write_hook_json", side_effect=self._make_manifest_write_fail(cli)):
            with self.assertRaises(RuntimeError) as ctx:
                cli.hook_reconcile(self.vault, self.state)

        self.assertIn("nothing changed", str(ctx.exception))
        self.assertEqual(settings.read_bytes(), before)

    def test_rollback_removes_file_recreated_by_restore_when_manifest_write_fails(self):
        """A deleted hook file recreated by _restore_hook_entries must be removed on rollback."""
        self._seen("codex")
        codex_hooks = self.vault / ".codex/hooks.json"
        codex_hooks.unlink()
        settings = self.vault / ".claude/settings.local.json"
        data = json.loads(settings.read_text(encoding="utf-8"))
        stale_posix, stale_win = self._stale_commands()
        stale_cmd = stale_win if os.name == "nt" else stale_posix
        data["hooks"]["SessionStart"][0]["hooks"][0]["command"] = stale_cmd
        before_settings = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        settings.write_bytes(before_settings)

        cli = _load_cli()
        with patch.object(cli, "_write_hook_json", side_effect=self._make_manifest_write_fail(cli)):
            with self.assertRaises(RuntimeError) as ctx:
                cli.hook_reconcile(self.vault, self.state)

        self.assertIn("nothing changed", str(ctx.exception))
        self.assertEqual(settings.read_bytes(), before_settings)
        self.assertFalse(codex_hooks.exists())


if __name__ == "__main__":
    unittest.main()
