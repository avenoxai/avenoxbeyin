"""Regression test: auto/runner.py must emit UTF-8 on redirected cp1252 pipes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "extras" / "ruya" / "auto" / "runner.py"


class RuyaRunnerUtf8PipeTest(unittest.TestCase):
    def test_status_with_turkish_result_survives_cp1252_pipe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="avx-swarm-lane-wave6-a-ruya-runner-utf8-") as tmp:
            base = Path(tmp).resolve()
            fake_home = base / "home"
            fake_home.mkdir()
            vault = base / "kasa-Şule"
            state = base / "state"
            private = base / "private"
            trial = base / "trial"
            project = base / "project"
            for d in (vault, state, private, trial, project):
                d.mkdir(parents=True)
            cfg_path = fake_home / "settings.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "version": "0.6.0",
                        "vault": str(vault),
                        "state": str(state),
                        "private": str(private),
                        "trial": str(trial),
                        "project": str(project),
                        "skill": str((ROOT / "extras" / "ruya").resolve()),
                        "auto_dir": str((ROOT / "extras" / "ruya" / "auto").resolve()),
                        "research_dir": str((ROOT / "extras" / "ruya" / "research").resolve()),
                        "utc_offset_minutes": 180,
                        "first_weekly": "2020-01-05",
                        "first_monthly": "2020-02-01",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            # Invoke runner.main() with execute() returning a Turkish path so we test
            # the exact stdout serialization path without needing a full paid run.
            code = (
                "import sys;"
                f"sys.path.insert(0, {str(RUNNER.parent)!r});"
                "import runner;"
                "runner.execute = lambda *a, **kw: {'status': 'ok', 'report': 'C:/kasa-Şule/çağrı-rapor.md'};"
                "sys.argv = ['runner.py', 'status', 'weekly'];"
                "raise SystemExit(runner.main())"
            )
            env = {
                **os.environ,
                "HOME": str(fake_home),
                "USERPROFILE": str(fake_home),
                "APPDATA": str(fake_home / "AppData" / "Roaming"),
                "RUYA_CONFIG": str(cfg_path),
                "PYTHONIOENCODING": "cp1252",
                "PYTHONUTF8": "0",
            }
            proc = subprocess.run(
                [sys.executable, "-c", code],
                env=env,
                capture_output=True,
                timeout=30,
            )
            stderr_text = proc.stderr.decode("utf-8", errors="replace")
            stdout_text = proc.stdout.decode("utf-8", errors="replace")
            self.assertEqual(
                proc.returncode,
                0,
                f"Expected exit 0 under cp1252 pipe, got {proc.returncode}: out={stdout_text} err={stderr_text}",
            )
            payload = json.loads(proc.stdout.decode("utf-8"))
            self.assertEqual(payload["status"], "ok")
            self.assertEqual(payload["report"], "C:/kasa-Şule/çağrı-rapor.md")


if __name__ == "__main__":
    unittest.main()
