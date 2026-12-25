"""Regression test: ruya.py must emit UTF-8 on redirected cp1252 pipes."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUYA = ROOT / "extras" / "ruya" / "ruya.py"
MONTHLY_EXAMPLE = ROOT / "extras" / "ruya" / "monthly-example.json"


class RuyaCliUtf8PipeTest(unittest.TestCase):
    def test_monthly_text_output_survives_cp1252_pipe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="avx-swarm-lane-wave6-a-ruya-cli-utf8-") as tmp:
            base = Path(tmp).resolve()
            fake_home = base / "home"
            fake_home.mkdir()
            trial_home = base / "trial"
            trial_home.mkdir()
            input_path = base / "monthly.json"
            input_path.write_bytes(MONTHLY_EXAMPLE.read_bytes())
            env = {
                **os.environ,
                "HOME": str(fake_home),
                "USERPROFILE": str(fake_home),
                "APPDATA": str(fake_home / "AppData" / "Roaming"),
                "PYTHONIOENCODING": "cp1252",
                "PYTHONUTF8": "0",
            }
            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUYA),
                    "monthly",
                    "--enable",
                    "--input",
                    str(input_path),
                    "--as-of",
                    "2026-12-25",
                ],
                env=env,
                capture_output=True,
                timeout=30,
            )
            stderr_text = proc.stderr.decode("utf-8", errors="replace")
            self.assertEqual(
                proc.returncode,
                0,
                f"Expected exit 0 under cp1252 pipe, got {proc.returncode}: {stderr_text}",
            )
            stdout_text = proc.stdout.decode("utf-8")
            self.assertIn("Stratejik Rüya", stdout_text)
            self.assertIn("ölçüm", stdout_text)
            self.assertNotIn("UnicodeEncodeError", stderr_text)


if __name__ == "__main__":
    unittest.main()
