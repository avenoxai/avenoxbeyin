"""Tests for write_log indexes and undo_plan history grouping."""
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "template/.claude/scripts"))

from beyin_v3_sync import SyncEngine
from beyin_v3_writelog import connect_log, source_key, undo_plan


class WriteLogIndexesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.state = self.root / "state"
        self.engine = SyncEngine(self.vault, self.state)

    def tearDown(self):
        self.temp.cleanup()

    def _plan_details(self, db, sql, params):
        return [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()]

    def test_log_writes_creates_and_uses_session_and_source_indexes(self):
        now = time.time()
        self.engine.log_writes([
            ("op-1", 0, "sess-1", "codex", now, "cli", source_key("notes/a.md"), "a" * 64, "b" * 64),
        ])
        with connect_log(self.engine.store) as db:
            indexes = {
                row[1]
                for row in db.execute("PRAGMA index_list('write_log')").fetchall()
            }
            self.assertIn("write_log_at", indexes)
            self.assertIn("write_log_session", indexes)
            self.assertIn("write_log_source", indexes)

            session_plan = self._plan_details(
                db,
                "SELECT session, harness, at, kind, source, before_sha256, after_sha256 "
                "FROM write_log WHERE session=? ORDER BY at, rowid",
                ("sess-1",),
            )
            self.assertTrue(any("SEARCH write_log USING INDEX write_log_session" in line for line in session_plan), session_plan)

            source_plan = self._plan_details(
                db,
                "SELECT session, harness, at, kind, source, before_sha256, after_sha256 "
                "FROM write_log WHERE source=? ORDER BY at, rowid",
                (source_key("notes/a.md"),),
            )
            self.assertTrue(any("SEARCH write_log USING INDEX write_log_source" in line for line in source_plan), source_plan)

            undo_plan_sql = (
                "SELECT session, harness, at, kind, source, before_sha256, after_sha256 "
                "FROM write_log WHERE source IN "
                "(SELECT source FROM write_log WHERE session=?) ORDER BY at, rowid"
            )
            undo_details = self._plan_details(db, undo_plan_sql, ("sess-1",))
            self.assertTrue(any("SEARCH write_log USING INDEX write_log_source" in line for line in undo_details), undo_details)
            self.assertTrue(any("SEARCH write_log USING INDEX write_log_session" in line for line in undo_details), undo_details)
            self.assertFalse(any("SCAN write_log" in line for line in undo_details), undo_details)

            evidence_plan = self._plan_details(
                db,
                "SELECT kind, after_sha256 FROM write_log "
                "WHERE session=? AND harness=? AND source=? AND at<=?",
                ("sess-1", "codex", source_key("notes/a.md"), now + 1),
            )
            self.assertTrue(any("SEARCH write_log USING INDEX write_log_source" in line for line in evidence_plan), evidence_plan)

            turn_plan = self._plan_details(
                db,
                "SELECT DISTINCT source FROM write_log "
                "WHERE harness=? AND session=? AND at BETWEEN ? AND ? AND kind IN ('cli','refresh')",
                ("codex", "sess-1", now - 1, now + 1),
            )
            self.assertTrue(any("SEARCH write_log USING INDEX write_log_session" in line for line in turn_plan), turn_plan)

    def test_existing_write_log_gains_indexes_on_next_write(self):
        with connect_log(self.engine.store, write=True) as db:
            db.execute(
                "CREATE TABLE write_log(operation TEXT NOT NULL, ordinal INTEGER NOT NULL, "
                "session TEXT NOT NULL, harness TEXT NOT NULL, at REAL NOT NULL, kind TEXT NOT NULL, "
                "source TEXT NOT NULL, before_sha256 TEXT, after_sha256 TEXT NOT NULL, "
                "PRIMARY KEY(operation, ordinal))"
            )
            db.execute("CREATE INDEX write_log_at ON write_log(at)")
        self.engine.log_writes([
            ("op-2", 0, "sess-2", "codex", time.time(), "cli", source_key("notes/b.md"), None, "c" * 64),
        ])
        with connect_log(self.engine.store) as db:
            indexes = {row[1] for row in db.execute("PRAGMA index_list('write_log')").fetchall()}
        self.assertIn("write_log_session", indexes)
        self.assertIn("write_log_source", indexes)

    def test_undo_plan_groups_multiple_notes_correctly(self):
        self.engine.note_create("notes/alpha.md", "alpha v1")
        self.engine.note_create("notes/beta.md", "beta v1")
        a1 = self.engine.note_read("notes/alpha.md")["sha256"]
        b1 = self.engine.note_read("notes/beta.md")["sha256"]
        self.engine.note_edit({
            "source": "notes/alpha.md",
            "expected_sha256": a1,
            "edits": [{"old": "alpha v1", "new": "alpha v2"}],
        })
        self.engine.note_edit({
            "source": "notes/beta.md",
            "expected_sha256": b1,
            "edits": [{"old": "beta v1", "new": "beta v2"}],
        })
        a2 = self.engine.note_read("notes/alpha.md")["sha256"]
        b2 = self.engine.note_read("notes/beta.md")["sha256"]
        now = time.time()
        self.engine.log_writes([
            ("op-a", 0, "sess-x", "codex", now - 2, "cli", source_key("notes/alpha.md"), a1, a2),
            ("op-b", 0, "sess-x", "codex", now - 1, "cli", source_key("notes/beta.md"), b1, b2),
            ("op-c", 0, "sess-y", "codex", now, "cli", source_key("notes/beta.md"), b1, b2),
        ])
        plan = undo_plan(self.engine.store, self.vault, "sess-x", client="codex")
        by_source = {row["source"]: row for row in plan["notes"]}
        self.assertEqual(by_source["notes/alpha.md"]["action"], "candidate")
        self.assertEqual(by_source["notes/alpha.md"]["target_sha256"], a1)
        self.assertEqual(by_source["notes/beta.md"]["action"], "skip")
        self.assertEqual(by_source["notes/beta.md"]["reason"], "a later row belongs to another writer")


if __name__ == "__main__":
    unittest.main()
