"""Regression tests for extras/ruya/auto/center.py DUR kill-switch fail-closed guard."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest
from unittest import mock

RUYA_DIR = Path(__file__).resolve().parents[1] / "extras" / "ruya"
for sub in (RUYA_DIR, RUYA_DIR / "auto", RUYA_DIR / "research"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import center


class CenterStopGuardTest(unittest.TestCase):
    def test_stopped_fail_closed_on_dangling_symlink_and_oserror(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertFalse(center._stopped(base))
            dur = base / "DUR"
            with mock.patch("os.lstat", return_value=mock.Mock(st_mode=stat.S_IFLNK | 0o777, st_reparse_tag=0xA000000C)):
                self.assertTrue(center._stopped(base))
            with mock.patch("os.lstat", side_effect=PermissionError("locked")):
                self.assertTrue(center._stopped(base))
            dur.write_text("", encoding="utf-8")
            self.assertTrue(center._stopped(base))

    def test_research_does_not_schedule_upcoming_on_dangling_dur(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            vault = base / "vault"
            trial = base / "trial"
            vault.mkdir()
            trial.mkdir()
            db = trial / "trial.db"
            now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
            start = now.timestamp() - 3600
            end = now.timestamp() + 86400 * 5
            with closing(sqlite3.connect(db)) as c:
                c.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
                c.execute("CREATE TABLE runs (id TEXT, started REAL, status TEXT, summary TEXT)")
                c.execute("CREATE TABLE events (at REAL, run TEXT, event TEXT, data TEXT)")
                c.execute("CREATE TABLE cards (id TEXT, state TEXT, body TEXT, snapshot TEXT, due REAL, created REAL)")
                c.execute("CREATE TABLE delivery_log (at REAL, kind TEXT, data TEXT)")
                meta = {
                    "bind": [str(vault)],
                    "version": "0.3.0",
                    "start": start,
                    "end": end,
                    "mode": "live",
                    "render_pending": False,
                    "interval_hours": 12,
                    "continuous": False,
                }
                for k, v in meta.items():
                    c.execute("INSERT INTO meta VALUES (?, ?)", (k, json.dumps(v)))
                c.commit()

            dur = trial / "DUR"
            real_lstat = os.lstat

            def fake_lstat(p, *args, **kwargs):
                if Path(p) == dur:
                    return mock.Mock(st_mode=stat.S_IFLNK | 0o777, st_reparse_tag=0xA000000C)
                return real_lstat(p, *args, **kwargs)

            rows = {k: [] for k in ("reports", "runs", "outcomes", "closed", "pending", "unverified", "defer", "accepted", "rejected", "reviews", "review_groups", "candidates", "held", "no_packet", "lastweekly", "lastmonthly", "usage", "jev")}
            encoder = mock.Mock()
            cards = mock.Mock(survey=None)
            with (
                mock.patch("os.lstat", side_effect=fake_lstat),
                mock.patch.object(center, "allowed", return_value=False),
            ):
                _last, upcoming = center._research(vault, trial, now, rows, encoder, cards)
            self.assertEqual(upcoming, "Plan yok")


if __name__ == "__main__":
    unittest.main()
