"""Regression test: kur.py must emit UTF-8 on redirected cp1252 pipes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
KUR = ROOT / "extras" / "ruya" / "kur.py"


class RuyaKurUtf8PipeTest(unittest.TestCase):
    def test_prepare_dry_run_survives_cp1252_pipe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="avx-swarm-lane-wave6-a-ruya-kur-utf8-") as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            fake_home.mkdir()
            vault = base / "kasa-Şule"
            skill_dir = vault / ".agents" / "skills" / "ruya"
            skill_dir.mkdir(parents=True)
            state = base / "state"
            state.mkdir()
            (vault / ".beyin-runtime.json").write_text(
                json.dumps({"state": str(state)}), encoding="utf-8"
            )
            src_dir = ROOT / "extras" / "ruya"
            for name in ("kur.py", "settings.example.json"):
                (skill_dir / name).write_bytes((src_dir / name).read_bytes())
            env = {
                **os.environ,
                "HOME": str(fake_home),
                "USERPROFILE": str(fake_home),
                "APPDATA": str(fake_home / "AppData" / "Roaming"),
                "PYTHONIOENCODING": "cp1252",
                "PYTHONUTF8": "0",
            }
            env.pop("RUYA_CONFIG", None)
            proc = subprocess.run(
                [sys.executable, str(skill_dir / "kur.py"), "prepare"],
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
            self.assertIn("Tüm izinler kapalı", stdout_text)
            self.assertIn("kasa-Şule" if "kasa-Şule" in stdout_text else "settings.json", stdout_text)
            self.assertNotIn("UnicodeEncodeError", stderr_text)


if __name__ == "__main__":
    unittest.main()
