"""Tests for tilde expansion and UTF-8 stdio in extras/ruya/research/evaluate.py."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "extras" / "ruya" / "research" / "evaluate.py"
RESEARCH_DIR = SCRIPT.parent


def _make_trial_db(home: Path, label: str = "kasa-Şule") -> None:
    home.mkdir(parents=True, exist_ok=True)
    db_path = home / "trial.db"
    now = time.time()
    start = now - 3600
    end = start + 7 * 24 * 3600
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
        conn.execute(
            "CREATE TABLE runs (id TEXT PRIMARY KEY, day TEXT, started REAL, ended REAL, status TEXT, summary TEXT)"
        )
        conn.execute("CREATE TABLE events (run TEXT, at REAL, event TEXT, data TEXT)")
        conn.execute("CREATE TABLE delivery_log (at REAL, kind TEXT, data TEXT)")
        conn.execute(
            "CREATE TABLE cards (id TEXT PRIMARY KEY, topic TEXT, created REAL, state TEXT, body TEXT, snapshot TEXT, shown REAL, due REAL, run TEXT)"
        )
        meta = {
            "version": "0.3.0",
            "mode": "quiet",
            "start": start,
            "end": end,
            "interval_hours": 12,
            "label": label,
        }
        conn.executemany(
            "INSERT INTO meta (k, v) VALUES (?, ?)",
            [(k, json.dumps(v, ensure_ascii=False)) for k, v in meta.items()],
        )
        conn.execute(
            "INSERT INTO cards (id, topic, created, state, body, snapshot, shown, due, run) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("c1", label, start, "shown", json.dumps({"note": label}, ensure_ascii=False), "s1", start, None, "r1"),
        )
        conn.commit()
    finally:
        conn.close()


class RuyaEvaluateTildeUtf8Test(unittest.TestCase):
    def test_evaluate_expands_tilde_home(self):
        with tempfile.TemporaryDirectory(prefix="avx-eval-tilde-") as tmp:
            fake_home = Path(tmp)
            trial_home = fake_home / "trial-Şule"
            _make_trial_db(trial_home)
            env = {
                **os.environ,
                "HOME": str(fake_home),
                "USERPROFILE": str(fake_home),
                "APPDATA": str(fake_home),
                "PYTHONIOENCODING": "cp1252",
                "PYTHONUTF8": "0",
            }
            proc = subprocess.run(
                [sys.executable, "-B", str(SCRIPT), "--home", "~/trial-Şule"],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertEqual(data.get("assessment"), "partial")

    def test_evaluate_main_handles_non_cp1252_output(self):
        with tempfile.TemporaryDirectory(prefix="avx-eval-utf8-") as tmp:
            fake_home = Path(tmp)
            trial_home = fake_home / "trial-Şule"
            _make_trial_db(trial_home)
            env = {
                **os.environ,
                "HOME": str(fake_home),
                "USERPROFILE": str(fake_home),
                "APPDATA": str(fake_home),
                "PYTHONIOENCODING": "cp1252",
                "PYTHONUTF8": "0",
            }
            code = f"""
import json, sys, unittest.mock
sys.path.insert(0, {str(RESEARCH_DIR)!r})
import evaluate
with unittest.mock.patch.object(evaluate, "evaluate", return_value={{"note": "kasa-Şule önerisi"}}), \\
     unittest.mock.patch.object(sys, "argv", ["evaluate.py", "--home", {str(trial_home)!r}]):
    evaluate.main()
"""
            proc = subprocess.run(
                [sys.executable, "-B", "-c", code],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            self.assertIn("kasa-Şule önerisi", proc.stdout)


if __name__ == "__main__":
    unittest.main()
