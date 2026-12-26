"""The first-week report must keep runs recorded before a UTC offset change."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env


SCRIPT = Path(__file__).resolve().parents[1] / "extras/ruya/research/evaluate.py"


def report(home, retry=False):
    # The first two opportunities were recorded at UTC+02. The reader defaults to UTC+03.
    start = datetime.fromisoformat("2024-03-28T23:30:00+02:00").timestamp()
    end = start + 7 * 86400
    with closing(sqlite3.connect(home / "trial.db")) as db, db:
        db.executescript("""
            CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE runs(id TEXT PRIMARY KEY, day TEXT UNIQUE, started REAL, ended REAL, status TEXT, summary TEXT);
            CREATE TABLE events(at REAL, run TEXT, event TEXT, data TEXT);
            CREATE TABLE cards(id TEXT, state TEXT, body TEXT, run TEXT, created REAL);
            CREATE TABLE delivery_log(at REAL, kind TEXT, data TEXT);
        """)
        meta = dict(version="0.3.0", start=start, end=end, interval_hours=48, mode="live")
        db.executemany("INSERT INTO meta VALUES(?,?)", [(k, json.dumps(v)) for k, v in meta.items()])
        for key, day, at in (("a" * 16, "2024-03-28", start + 60),
                             ("b" * 16, "2024-03-30T23:30:00+02:00", start + 48 * 3600),
                             ("c" * 16, "2024-04-02T00:30:00+03:00", start + 96 * 3600)):
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)", (key, day, at, at + 5, "ok", "{}"))
            db.execute("INSERT INTO events VALUES(?,?,?,?)", (at + 1, key, "model", '{"input_tokens": 10}'))

        if retry:
            # Historical schedules may have more than one entry in today's interval.
            at = start + 3600
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)",
                       ("d" * 16, "2024-03-29", at, at + 5, "error", "{}"))
            db.execute("INSERT INTO events VALUES(?,?,?,?)", (at + 1, "d" * 16, "model", '{"input_tokens": 7}'))

    result = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "--home", str(home)],
        env=inherited_env(RUYA_CONFIG=str(home / "absent.json")), cwd=home,
        capture_output=True, text=True, encoding="utf-8", timeout=30)
    if result.returncode:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout)


class RuyaEvaluateSlotsTest(unittest.TestCase):
    def test_multiple_records_in_one_interval_keep_costs_and_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = report(Path(tmp).resolve(), retry=True)
        self.assertEqual(data["slots"], {"ok": 3, "missing": 1})
        self.assertEqual([row["run"] for row in data["runs"]], [letter * 16 for letter in "adbc"])
        self.assertEqual(data["cost"]["provider_tokens"]["astra"]["input_tokens"], 37)

    def test_offset_change_keeps_completed_runs_and_costs(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = report(Path(tmp).resolve())
        self.assertEqual(data["slots"], {"ok": 3, "missing": 1})
        self.assertEqual([row["run"] for row in data["runs"]], ["a" * 16, "b" * 16, "c" * 16])
        self.assertEqual([row["day"] for row in data["runs"]],
                         [slot["key"] for slot in data["calendar"][:3]])
        self.assertEqual(data["cost"]["provider_tokens"]["astra"]["input_tokens"], 30)


if __name__ == "__main__":
    unittest.main()
