"""Tests for tilde expansion and UTF-8 stdio in extras/ruya/research/queue_store.py."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "extras" / "ruya" / "research" / "queue_store.py"


def _make_queue_db(vault: Path, home: Path) -> None:
    vault.mkdir(parents=True, exist_ok=True)
    home.mkdir(parents=True, exist_ok=True)
    db_path = home / "trial.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
        conn.execute("CREATE TABLE delivery_log (at REAL, kind TEXT, data TEXT)")
        conn.execute("CREATE TABLE delivery_snapshots (id TEXT PRIMARY KEY, stamp TEXT NOT NULL)")
        conn.execute(
            "CREATE TABLE cards (id TEXT PRIMARY KEY, topic TEXT, created REAL, state TEXT, body TEXT, snapshot TEXT, shown REAL, due REAL, run TEXT)"
        )
        conn.executemany(
            "INSERT INTO meta (k, v) VALUES (?, ?)",
            [
                ("version", json.dumps("0.3.0")),
                ("bind", json.dumps([str(vault.resolve()), str((home / "private").resolve())], ensure_ascii=False)),
            ],
        )
        conn.commit()
    finally:
        conn.close()


class RuyaQueueStoreTildeUtf8Test(unittest.TestCase):
    def test_cli_expands_tilde_and_emits_utf8_on_cp1252_pipe(self):
        with tempfile.TemporaryDirectory(prefix="avx-queue-tilde-") as tmp:
            fake_home = Path(tmp)
            vault = fake_home / "kasa-Şule"
            trial_home = fake_home / "trial-Şule"
            _make_queue_db(vault, trial_home)
            env = {
                **os.environ,
                "HOME": str(fake_home),
                "USERPROFILE": str(fake_home),
                "APPDATA": str(fake_home),
                "PYTHONIOENCODING": "cp1252",
                "PYTHONUTF8": "0",
            }
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(SCRIPT),
                    "--vault",
                    "~/kasa-Şule",
                    "--home",
                    "~/trial-Şule",
                    "show",
                ],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertEqual(data["count"], 0)
            self.assertIn("trial-Şule", data["page"])


if __name__ == "__main__":
    unittest.main()
