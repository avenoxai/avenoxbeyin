"""trial.py CLI cp1252 borusunda UTF-8 yazmalı ve eksik/geçersiz komutta exit 2 dönmeli."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = ROOT / "extras" / "ruya" / "research"
TRIAL_PY = RESEARCH_DIR / "trial.py"


class RuyaTrialCliUtf8Test(unittest.TestCase):
    def _env(self, home: Path, cfg_path: Path | None = None) -> dict[str, str]:
        env = {
            **os.environ,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "APPDATA": str(home / "AppData" / "Roaming"),
            "PYTHONIOENCODING": "cp1252",
            "PYTHONUTF8": "0",
        }
        if cfg_path is not None:
            env["RUYA_CONFIG"] = str(cfg_path)
        return env

    def _setup_trial(self, root: Path) -> Path:
        paths = {
            k: str(root / k)
            for k in ("vault", "private", "project", "skill", "state", "trial", "auto_dir")
        }
        trial_dir = root / "trial"
        trial_dir.mkdir(parents=True)
        cfg_file = root / "settings.json"
        cfg_file.write_text(
            json.dumps(
                dict(
                    paths,
                    version="0.6.0",
                    research_dir=str(RESEARCH_DIR.resolve()),
                    research=True,
                    astra=True,
                )
            ),
            encoding="utf-8",
        )
        db_file = trial_dir / "trial.db"
        conn = sqlite3.connect(db_file)
        try:
            conn.executescript(
                """
                CREATE TABLE meta(k TEXT PRIMARY KEY,v TEXT NOT NULL);
                CREATE TABLE events(at REAL,run TEXT,event TEXT,data TEXT);
                CREATE TABLE runs(id TEXT PRIMARY KEY,day TEXT UNIQUE,started REAL,ended REAL,status TEXT,summary TEXT);
                CREATE TABLE decisions(fingerprint TEXT PRIMARY KEY,run TEXT,kind TEXT);
                """
            )
            conn.execute("INSERT INTO meta(k,v) VALUES('mode', '\"live\"')")
            conn.execute("INSERT INTO meta(k,v) VALUES('version', '\"0.3.0\"')")
            conn.execute(
                "INSERT INTO runs(id,day,started,ended,status,summary) VALUES(?,?,?,?,?,?)",
                ("r1", "kasa-Şule-gün", 1.0, 2.0, "ok", "{}"),
            )
            conn.commit()
        finally:
            conn.close()
        return cfg_file

    def test_status_outputs_turkish_json_under_cp1252_pipe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            cfg_file = self._setup_trial(root)
            proc = subprocess.run(
                [sys.executable, str(TRIAL_PY), "status"],
                env=self._env(root, cfg_file),
                capture_output=True,
            )
            stderr = proc.stderr.decode("utf-8", errors="replace")
            self.assertEqual(proc.returncode, 0, msg=f"rc={proc.returncode} stderr={stderr}")
            data = json.loads(proc.stdout.decode("utf-8"))
            self.assertEqual(data["runs"][0]["day"], "kasa-Şule-gün")

    def test_missing_or_unknown_command_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            cfg_file = self._setup_trial(root)
            for args in ([], ["unknown"]):
                proc = subprocess.run(
                    [sys.executable, str(TRIAL_PY), *args],
                    env=self._env(root, cfg_file),
                    capture_output=True,
                )
                self.assertEqual(
                    proc.returncode,
                    2,
                    msg=f"args={args} rc={proc.returncode} stderr={proc.stderr.decode('utf-8', 'replace')}",
                )


if __name__ == "__main__":
    unittest.main()
