"""Regression tests for UTF-8 stdio handling in extras/ruya/chat_setup.py."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC_SCRIPT = ROOT / "extras" / "ruya" / "chat_setup.py"


class RuyaChatSetupUtf8Tests(unittest.TestCase):
    def test_cli_outputs_utf8_json_under_cp1252_with_turkish_path(self):
        with tempfile.TemporaryDirectory(prefix="avx-chat-setup-") as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            tr_dir = base / "kasa-Şule" / ".agents" / "skills" / "ruya"
            tr_dir.mkdir(parents=True)
            script = tr_dir / "chat_setup.py"
            shutil.copy2(SRC_SCRIPT, script)

            env = dict(os.environ)
            env["HOME"] = str(home)
            env["USERPROFILE"] = str(home)
            env["APPDATA"] = str(home / "AppData" / "Roaming")
            env["LOCALAPPDATA"] = str(home / "AppData" / "Local")
            env["PYTHONIOENCODING"] = "cp1252"
            env["PYTHONUTF8"] = "0"

            proc = subprocess.run(
                [sys.executable, str(script), "claude"],
                capture_output=True,
                env=env,
                cwd=str(home),
            )
            self.assertEqual(
                proc.returncode,
                0,
                msg=f"stderr={proc.stderr.decode('utf-8', 'replace')}",
            )
            payload = json.loads(proc.stdout.decode("utf-8"))
            self.assertIn("hooks", payload)
            self.assertEqual(len(payload["hooks"]), 1)
            self.assertIn("kasa-Şule", payload["hooks"][0]["command"])


if __name__ == "__main__":
    unittest.main()
