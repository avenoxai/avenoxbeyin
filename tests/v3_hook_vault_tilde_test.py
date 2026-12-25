"""Regression tests for ~ (expanduser) expansion on --vault in beyin_v3_hook.py."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "template" / ".claude" / "scripts" / "beyin_v3_hook.py"


def _isolated_env(home: Path) -> dict:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    appdata = home / "AppData" / "Roaming"
    appdata.mkdir(parents=True, exist_ok=True)
    env["APPDATA"] = str(appdata)
    env["LOCALAPPDATA"] = str(home / "AppData" / "Local")
    env["PYTHONUTF8"] = "1"
    return env


class HookVaultTildeTest(unittest.TestCase):
    def test_state_inside_tilde_vault_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            cwd = base / "cwd"
            vault = home / "kasa-user"
            state = vault / "state"
            vault.mkdir(parents=True)
            state.mkdir(parents=True)
            cwd.mkdir(parents=True)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(HOOK),
                    "--vault",
                    "~/kasa-user",
                    "--state",
                    "~/kasa-user/state",
                    "--harness",
                    "claude",
                    "--event",
                    "SessionStart",
                ],
                cwd=str(cwd),
                env=_isolated_env(home),
                input="{}",
                text=True,
                encoding="utf-8",
                capture_output=True,
                timeout=20,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("Runtime state must be outside vault", proc.stderr)
            self.assertFalse((cwd / "~").exists())

    def test_hermes_receipt_gate_expands_tilde_vault(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            cwd = base / "cwd"
            vault = home / "kasa-user"
            state = home / "state-user"
            vault.mkdir(parents=True)
            state.mkdir(parents=True)
            cwd.mkdir(parents=True)
            (vault / ".beyin-preferences.json").write_text(
                json.dumps({"receipt_gate": True}),
                encoding="utf-8",
            )

            proc = subprocess.run(
                [
                    sys.executable,
                    str(HOOK),
                    "--vault",
                    "~/kasa-user",
                    "--state",
                    "~/state-user",
                    "--harness",
                    "hermes",
                    "--event",
                    "Stop",
                    "--hermes-receipt-gate",
                ],
                cwd=str(cwd),
                env=_isolated_env(home),
                input=json.dumps({"session_id": "test-session-1"}),
                text=True,
                encoding="utf-8",
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload.get("receipt_gate"))
            self.assertFalse((cwd / "~").exists())


if __name__ == "__main__":
    unittest.main()
