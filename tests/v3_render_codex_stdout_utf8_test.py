"""Regression tests for UTF-8 stdout in render_codex_hooks.py."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts" / "render_codex_hooks.py"


class RenderCodexStdoutUtf8Test(unittest.TestCase):
    def test_cp1252_pipe_prints_turkish_vault_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "kasa-\u015eule"
            vault.mkdir()
            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "cp1252"
            env["PYTHONUTF8"] = "0"
            env["HOME"] = str(Path(tmp) / "home")
            env["USERPROFILE"] = str(Path(tmp) / "home")
            env["APPDATA"] = str(Path(tmp) / "appdata")
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--vault", str(vault), "--platform", "windows"],
                capture_output=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
            out = proc.stdout.decode("utf-8")
            self.assertIn("kasa-\u015eule", out)
            self.assertTrue((vault / ".codex" / "hooks.json").is_file())


if __name__ == "__main__":
    unittest.main()
