"""Regression tests for single-pass summary materialization in extras/kullanim-paneli/usage.py."""

import importlib.util
from pathlib import Path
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

    def test_the_store_keeps_the_version_that_3_38_reads(self):
        # An older panel drops the sessions, tools and hooks of a store with a newer version, also those whose
        # transcripts are gone. A change that needs a new version must be worth that.
        con = self.usage.connect(self.state)
        try:
            self.assertEqual(con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()[0], '2')
        finally:
            con.close()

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
