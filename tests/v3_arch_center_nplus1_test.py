"""Regression tests for eliminating N+1 SQLite queries in extras/ruya/auto/center.py."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
AUTO = ROOT / "extras" / "ruya" / "auto"
RESEARCH = ROOT / "extras" / "ruya" / "research"
RUYA = ROOT / "extras" / "ruya"
for _p in (AUTO, RESEARCH, RUYA):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import center  # noqa: E402


def _make_trial_db(path: Path, vault: Path, run_count: int) -> None:
    now_ts = 1_760_000_000.0
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
            CREATE TABLE runs (id TEXT PRIMARY KEY, started REAL, status TEXT, summary TEXT);
            CREATE TABLE events (run TEXT, event TEXT, data TEXT);
            CREATE TABLE delivery_log (at REAL, kind TEXT, data TEXT);
            CREATE TABLE cards (id TEXT PRIMARY KEY, state TEXT, body TEXT, snapshot TEXT, due REAL, created REAL);
            """
        )
        meta = {
            "bind": [str(vault), str(path.parent)],
            "version": "3.37.0",
            "start": now_ts - 86400,
            "end": now_ts + 86400,
            "mode": "dry",
            "render_pending": 0,
            "interval_hours": 12,
            "continuous": False,
        }
        conn.executemany("INSERT INTO meta (k, v) VALUES (?, ?)", [(k, json.dumps(v)) for k, v in meta.items()])
        for i in range(run_count):
            rid = f"run-{i:03d}"
            started = now_ts - (run_count - i) * 3600
            summary = {"release": "3.37.0", "published": 1 if i % 4 == 0 else 0, "jev": 2, "jev_scored": 2}
            conn.execute(
                "INSERT INTO runs (id, started, status, summary) VALUES (?, ?, ?, ?)",
                (rid, started, "ok", json.dumps(summary)),
            )
            conn.execute(
                "INSERT INTO events (run, event, data) VALUES (?, ?, ?)",
                (rid, "model", json.dumps({"input_tokens": 100 + i, "cached_input_tokens": 10, "output_tokens": 20})),
            )
            conn.execute(
                "INSERT INTO events (run, event, data) VALUES (?, ?, ?)",
                (rid, "model", json.dumps({"input_tokens": 50, "cached_input_tokens": 5, "output_tokens": 10})),
            )
            conn.execute(
                "INSERT INTO events (run, event, data) VALUES (?, ?, ?)",
                (rid, "other", json.dumps({"input_tokens": 9999})),
            )
            for _ in range((i % 3) + 1):
                conn.execute(
                    "INSERT INTO delivery_log (at, kind, data) VALUES (?, ?, ?)",
                    (started, "quarantined", json.dumps({"run": rid})),
                )
            if i % 2 == 0:
                conn.execute(
                    "INSERT INTO delivery_log (at, kind, data) VALUES (?, ?, ?)",
                    (started, "published", json.dumps({"run": rid})),
                )
                conn.execute(
                    "INSERT INTO delivery_log (at, kind, data) VALUES (?, ?, ?)",
                    (started, "published", json.dumps({"run": rid})),
                )
        # Rows that must be ignored by run aggregation.
        conn.execute("INSERT INTO delivery_log (at, kind, data) VALUES (?, ?, ?)", (now_ts, "published", json.dumps({})))
        conn.execute(
            "INSERT INTO delivery_log (at, kind, data) VALUES (?, ?, ?)",
            (now_ts, "other", json.dumps({"run": "run-000"})),
        )
        conn.commit()
    finally:
        conn.close()


class CenterNPlusOneTest(unittest.TestCase):
    def test_research_avoids_n_plus_one_and_preserves_counts(self):
        run_count = 20
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vault = base / "vault"
            trial = base / "trial"
            vault.mkdir()
            trial.mkdir()
            _make_trial_db(trial / "trial.db", vault, run_count)

            rows = {k: [] for k in ("reports", "runs", "outcomes", "closed", "old", "unverified", "reviews", "review_groups", "defer", *center.TITLES)}
            queries: list[str] = []
            real_connect = sqlite3.connect

            def tracing_connect(*args, **kwargs):
                conn = real_connect(*args, **kwargs)
                conn.set_trace_callback(queries.append)
                return conn

            def allow_all(*_args, **_kwargs):
                return True

            with patch.object(center.sqlite3, "connect", side_effect=tracing_connect):
                center._research(vault, trial, datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc), rows, shown=allow_all)

            event_queries = [q for q in queries if "FROM events" in q]
            delivery_run_queries = [q for q in queries if "FROM delivery_log" in q and "json_extract" in q]

            self.assertEqual(len(rows["runs"]), run_count)
            # Latest run (run-019): odd index => 0 published rows, (19%3)+1=2 quarantined, tokens: 169/15/30
            self.assertIn("kart 0 · karantina olayı 2", rows["runs"][0])
            self.assertIn("girdi 169, önbellekten 15, çıktı 30", rows["runs"][0])
            # run-000: even index => max(summary.published=1, count=2)=2, quarantined=1, tokens: 150/15/30
            self.assertIn("kart 2 · karantina olayı 1", rows["runs"][-1])
            self.assertIn("girdi 150, önbellekten 15, çıktı 30", rows["runs"][-1])

            # Constant query count: 1 query for events and 1 query for delivery_log aggregation.
            self.assertEqual(len(event_queries), 1, f"expected 1 events query, got {len(event_queries)}")
            self.assertEqual(len(delivery_run_queries), 1, f"expected 1 delivery_log run query, got {len(delivery_run_queries)}")


if __name__ == "__main__":
    unittest.main()
