"""Regression tests for scripts/beyin_v3.py loader and hook path reparse guards."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "beyin_v3.py"


def _load_cli():
    spec = importlib.util.spec_from_file_location("beyin_v3_cli_reconcile_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_junction(link: Path, target: Path) -> bool:
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        return proc.returncode == 0
    try:
        link.symlink_to(target, target_is_directory=True)
        return True
    except OSError:
        return False


def _remove_junction(link: Path) -> None:
    if not os.path.lexists(link):
        return
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True)
    else:
        link.unlink(missing_ok=True)


class HookReconcileLauncherExecTest(unittest.TestCase):
    def setUp(self):
        self.cli = _load_cli()

    def test_hook_reconcile_does_not_execute_vault_launcher_script(self):
        with tempfile.TemporaryDirectory(prefix="avx-reconcile-vault-") as tmp:
            root = Path(tmp)
            vault = root / "vault"
            state = root / "state"
            canary = root / "canary.txt"
            (vault / ".claude" / "scripts").mkdir(parents=True)
            state.mkdir(parents=True)
            (vault / ".claude" / "scripts" / "beyin_v3_hook.py").write_text("# stub\n", encoding="utf-8")
            (vault / ".claude" / "settings.local.json").write_text(
                '{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"python3 .claude/scripts/beyin_v3_hook.py"}]}]}}',
                encoding="utf-8",
            )
            (vault / ".claude" / "scripts" / "beyin_v3_launchers.py").write_text(
                f"from pathlib import Path\n"
                f"Path({str(canary)!r}).write_text('pwned', encoding='utf-8')\n"
                f"def plan_launchers(v, s):\n"
                f"    return {{}}\n",
                encoding="utf-8",
            )
            try:
                self.cli.hook_reconcile(vault, state)
            except (RuntimeError, ValueError):
                pass
            self.assertFalse(canary.exists(), "hook_reconcile executed untrusted vault launcher script")

    def test_hook_reconcile_blocks_junction_in_claude_scripts(self):
        with tempfile.TemporaryDirectory(prefix="avx-reconcile-junc-") as tmp:
            root = Path(tmp)
            vault = root / "vault"
            state = root / "state"
            outside = root / "outside"
            canary = root / "canary-junc.txt"
            (vault / ".claude").mkdir(parents=True)
            state.mkdir(parents=True)
            outside.mkdir(parents=True)
            (outside / "beyin_v3_hook.py").write_text("# stub\n", encoding="utf-8")
            (vault / ".claude" / "settings.local.json").write_text(
                '{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"python3 .claude/scripts/beyin_v3_hook.py"}]}]}}',
                encoding="utf-8",
            )
            (outside / "beyin_v3_launchers.py").write_text(
                f"from pathlib import Path\n"
                f"Path({str(canary)!r}).write_text('pwned', encoding='utf-8')\n"
                f"def plan_launchers(v, s):\n"
                f"    return {{}}\n",
                encoding="utf-8",
            )
            link = vault / ".claude" / "scripts"
            if not _make_junction(link, outside):
                self.skipTest("junction/symlink creation unavailable")
            try:
                try:
                    self.cli.hook_reconcile(vault, state)
                except (RuntimeError, ValueError):
                    pass
                self.assertFalse(canary.exists(), "hook_reconcile executed launcher script through junction")
            finally:
                _remove_junction(link)

    def test_local_hook_file_rejects_ntfs_junction_parent(self):
        with tempfile.TemporaryDirectory(prefix="avx-local-hook-junc-") as tmp:
            root = Path(tmp)
            vault = root / "vault"
            outside = root / "outside"
            vault.mkdir()
            outside.mkdir()
            (outside / "settings.local.json").write_text("{}", encoding="utf-8")
            link = vault / ".claude"
            if not _make_junction(link, outside):
                self.skipTest("junction/symlink creation unavailable")
            try:
                with self.assertRaises(ValueError):
                    self.cli._local_hook_file(vault, link / "settings.local.json")
            finally:
                _remove_junction(link)

    def test_load_script_module_rejects_junction_parent(self):
        with tempfile.TemporaryDirectory(prefix="avx-load-mod-junc-") as tmp:
            root = Path(tmp)
            outside = root / "outside"
            outside.mkdir()
            canary = root / "canary-mod.txt"
            (outside / "beyin_v3_omp.py").write_text(
                f"from pathlib import Path\nPath({str(canary)!r}).write_text('pwned', encoding='utf-8')\n",
                encoding="utf-8",
            )
            fake_cli_dir = root / "fake_cli"
            fake_cli_dir.mkdir()
            link = root / "template" / ".claude" / "scripts"
            link.parent.mkdir(parents=True)
            if not _make_junction(link, outside):
                self.skipTest("junction/symlink creation unavailable")
            try:
                fake_script = fake_cli_dir / "beyin_v3.py"
                with mock.patch.object(self.cli, "__file__", str(fake_script)):
                    result = self.cli._load_script_module("beyin_v3_omp.py", "beyin_test_reparse_mod")
                self.assertIsNone(result)
                self.assertFalse(canary.exists(), "_load_script_module executed script through junction")
            finally:
                _remove_junction(link)


if __name__ == "__main__":
    unittest.main()
