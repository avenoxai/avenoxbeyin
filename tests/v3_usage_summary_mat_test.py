"""Regression tests for ureq fork attribution parity and single-pass summary
materialization in extras/kullanim-paneli/usage.py.
"""

import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
USAGE_PATH = ROOT / "extras" / "kullanim-paneli" / "usage.py"


def _load_usage():
    spec = importlib.util.spec_from_file_location("usage_summary_mat_test_mod", USAGE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class UsageSummaryMaterializationTest(unittest.TestCase):
    def setUp(self):
        self.usage = _load_usage()
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def test_ureq_matches_event_views_when_session_first_ts_is_null(self):
        con = self.usage.connect(self.state)
        try:
            # Known main session (has first_ts)
            con.execute(
                "INSERT INTO sessions VALUES('sess-known', 'proj', '2026-12-10T10:00:00Z', '2026-12-10T11:00:00Z')"
            )
            # Duplicate request: orphan copy (no sessions row, earlier r.ts) vs known session copy
            con.execute(
                "INSERT INTO requests VALUES('/a/orphan.jsonl', 'msg1:req1', '2026-12-09T09:00:00Z', '2026-12-09', "
                "'sess-orphan', 'proj', 'claude-opus', NULL, 0, 1, 100, 50, 0, 0, 0)"
            )
            con.execute(
                "INSERT INTO requests VALUES('/z/known.jsonl', 'msg1:req1', '2026-12-10T10:05:00Z', '2026-12-10', "
                "'sess-known', 'proj', 'claude-opus', NULL, 0, 1, 100, 50, 0, 0, 0)"
            )
            # Same situation for tools/hooks (EVENT_VIEWS)
            con.execute(
                "INSERT INTO tools VALUES('/a/orphan.jsonl', 'sess-orphan', 'proj', 'tool1', '2026-12-09', 'Read', 100)"
            )
            con.execute(
                "INSERT INTO tools VALUES('/z/known.jsonl', 'sess-known', 'proj', 'tool1', '2026-12-10', 'Read', 100)"
            )
            con.commit()

            tool_owner = con.execute("SELECT session FROM utools WHERE id='tool1'").fetchone()[0]
            req_owner = con.execute("SELECT session FROM ureq WHERE key='msg1:req1'").fetchone()[0]
            self.assertEqual(tool_owner, "sess-known")
            self.assertEqual(
                req_owner,
                tool_owner,
                "ureq must match utools/uhooks fork attribution: sessions with NULL first_ts sort last",
            )
        finally:
            con.close()

    def test_schema_v2_migrates_without_data_loss(self):
        self.state.mkdir(parents=True, exist_ok=True)
        db = self.usage.db_path(self.state)
        con = sqlite3.connect(str(db))
        try:
            con.executescript(self.usage.SCHEMA + self.usage.EVENT_VIEWS)
            con.execute("INSERT OR REPLACE INTO meta VALUES('schema', '2')")
            con.execute(
                "INSERT INTO sessions VALUES('s1', 'proj', '2026-12-10T10:00:00Z', '2026-12-10T10:10:00Z')"
            )
            con.execute(
                "INSERT INTO requests VALUES('/f/s1.jsonl', 'k1', '2026-12-10T10:00:00Z', '2026-12-10', "
                "'s1', 'proj', 'm1', NULL, 0, 1, 10, 20, 0, 0, 0)"
            )
            con.execute("INSERT INTO requests VALUES('/f/s2.jsonl', 'k1', '2026-12-09T09:00:00Z', '2026-12-09', "
                        "'s-orphan', 'proj', 'm1', NULL, 0, 1, 10, 20, 0, 0, 0)")
            con.commit()
        finally:
            con.close()

        migrated = self.usage.connect(self.state)
        try:
            ver = migrated.execute("SELECT value FROM meta WHERE key='schema'").fetchone()[0]
            self.assertEqual(ver, str(self.usage.SCHEMA_VERSION))
            count = migrated.execute("SELECT COUNT(*) FROM requests").fetchone()[0]
            self.assertEqual(count, 2)
            owner = migrated.execute("SELECT session FROM ureq WHERE key='k1'").fetchone()[0]
            self.assertEqual(owner, "s1")
        finally:
            migrated.close()

    def test_summary_scans_ureq_view_once_not_fifteen_times(self):
        con = self.usage.connect(self.state)
        try:
            con.execute(
                "INSERT INTO sessions VALUES('s1', 'proj', '2026-12-10T10:00:00Z', '2026-12-10T12:00:00Z')"
            )
            rows = [
                (
                    "/f/s1.jsonl",
                    f"k{i}",
                    f"2026-12-10T10:{i % 60:02d}:00Z",
                    "2026-12-10",
                    "s1",
                    "proj",
                    "m1",
                    None,
                    i // 10,
                    i + 1,
                    100,
                    50,
                    0,
                    0,
                    1000,
                )
                for i in range(600)
            ]
            con.executemany(
                "INSERT INTO requests VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows
            )
            con.commit()
        finally:
            con.close()

        orig_connect = self.usage.connect
        ureq_queries = []

        def traced_connect(state):
            c = orig_connect(state)
            c.set_trace_callback(lambda sql: ureq_queries.append(sql) if "ureq" in sql.lower() else None)
            return c

        orig_summary = self.usage.summary
        self.usage.connect = traced_connect
        try:
            t0 = time.perf_counter()
            out = orig_summary(self.state, days=30, now=1796900000)
            _elapsed = time.perf_counter() - t0
        finally:
            self.usage.connect = orig_connect

        self.assertEqual(out["toplam"]["istek"], 600)
        # Expect only the single materialization query to touch the `ureq` view.
        view_hits = [q for q in ureq_queries if "from ureq" in q.lower()]
        self.assertLessEqual(
            len(view_hits),
            1,
            f"ureq view queried {len(view_hits)} times in summary()",
        )


if __name__ == "__main__":
    unittest.main()
