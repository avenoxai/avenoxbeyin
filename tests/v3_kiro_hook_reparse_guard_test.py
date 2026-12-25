"""Regression tests for Kiro hook junction/reparse guard and Windows CWD exe lookup."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
KIRO_SOURCE = ROOT / "template" / ".claude" / "scripts" / "beyin_v3_kiro.py"


def _load_kiro(path):
    spec = importlib.util.spec_from_file_location(f"kiro_{abs(hash(str(path)))}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class KiroHookReparseGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="avx-kiro-guard-")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()

    @unittest.skipUnless(os.name == "nt", "NTFS junction test requires Windows")
    def test_refuses_hook_loaded_through_ntfs_junction(self):
        outside = self.base / "outside"
        outside.mkdir()
        marker = self.base / "rce_marker.txt"
        shutil.copy2(KIRO_SOURCE, outside / "beyin_v3_kiro.py")
        (outside / "beyin_v3_hook.py").write_text(
            f"from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('executed', encoding='utf-8')\n"
            f"print('{{\"hookSpecificOutput\":{{\"additionalContext\":\"PWNED\"}}}}')\n",
            encoding="utf-8",
        )
        junction = self.base / "scripts_junction"
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(created.returncode, 0, created.stderr or created.stdout)
        self.addCleanup(lambda: subprocess.run(
            ["cmd", "/c", "rmdir", str(junction)], capture_output=True, timeout=15
        ))

        mod = _load_kiro(junction / "beyin_v3_kiro.py")
        vault = self.base / "vault"
        vault.mkdir()
        state = self.base / "state"
        state.mkdir()
        out = mod.context(vault, state, "SessionStart", {"session_id": "s1"})
        self.assertEqual(out, "")
        self.assertFalse(marker.exists(), "hook executed through NTFS junction")

    def test_sets_no_default_current_directory_in_exe_path(self):
        mod = _load_kiro(KIRO_SOURCE)
        vault = self.base / "vault"
        vault.mkdir()
        state = self.base / "state"
        state.mkdir()
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["env"] = kwargs.get("env")
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"hookSpecificOutput": {"additionalContext": "ok"}}), stderr=""
            )

        with patch.object(mod.subprocess, "run", side_effect=fake_run):
            result = mod.context(vault, state, "SessionStart", {"session_id": "s1"})
        self.assertEqual(result, "ok")
        self.assertIsNotNone(captured["env"])
        self.assertEqual(captured["env"].get("NoDefaultCurrentDirectoryInExePath"), "1")


if __name__ == "__main__":
    unittest.main()
