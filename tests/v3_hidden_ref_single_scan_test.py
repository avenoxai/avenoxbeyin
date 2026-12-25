import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_projections as projections


class _CountingDB:
    def __init__(self, conn):
        self._conn = conn
        self.full_source_scans = 0
        self.queries = []

    def execute(self, sql, params=()):
        self.queries.append(sql)
        if sql.strip() == "SELECT source FROM markdown_sources":
            self.full_source_scans += 1
        return self._conn.execute(sql, params)


def _make_db():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE records(id TEXT PRIMARY KEY, payload TEXT)")
    conn.execute("CREATE TABLE markdown_sources(id TEXT PRIMARY KEY, source TEXT UNIQUE)")
    return conn


def _add_note(conn, note_id, source, *, visibility="internal", trusted=True, sha="a" * 64):
    payload = {
        "id": note_id,
        "source": source,
        "visibility": visibility,
        "trusted": trusted,
        "source_sha256": sha,
    }
    conn.execute("INSERT INTO records VALUES (?, ?)", (note_id, json.dumps(payload)))
    conn.execute("INSERT INTO markdown_sources VALUES (?, ?)", (note_id, source))


class HiddenRefSingleScanTest(unittest.TestCase):
    def test_scans_markdown_sources_at_most_once_across_many_chunks(self):
        conn = _make_db()
        try:
            for i in range(100):
                _add_note(conn, f"n-{i:04d}", f"notes/note-{i:04d}.md")
            _add_note(conn, "priv-tr", "notes/İstanbul.md", visibility="private")
            _add_note(conn, "pub-tr", "notes/İzmir.md", visibility="public")

            refs = [f"receipts/{hashlib.sha256(f'ev-{i}'.encode()).hexdigest()}.md" for i in range(1400)]
            refs.extend(f"notes/note-{i:04d}.md" for i in range(100))
            # Force alias lookups in different 500-ref chunks (sorted list).
            refs.extend([
                "notes/istanbul.md",   # Turkish alias to private notes/İstanbul.md
                "notes/izmir.md",      # Turkish alias to public notes/İzmir.md
                "notes/İstanbul.md",   # Exact private match
            ])

            counter = _CountingDB(conn)
            indexed_hashes = {}
            private = {}
            hidden = projections._hidden_ref_sources(
                counter, refs, private=private, indexed_hashes=indexed_hashes
            )

            self.assertLessEqual(
                counter.full_source_scans,
                1,
                f"Expected at most 1 full markdown_sources scan, got {counter.full_source_scans}",
            )
            self.assertIn("notes/İstanbul.md", hidden)
            self.assertIn("notes/istanbul.md", hidden)
            self.assertNotIn("notes/izmir.md", hidden)
            self.assertIn("notes/izmir.md", indexed_hashes)
            self.assertIn("notes/istanbul.md", private)
        finally:
            conn.close()

    def test_no_full_scan_when_all_refs_match_exactly(self):
        conn = _make_db()
        try:
            refs = []
            for i in range(600):
                src = f"notes/exact-{i:04d}.md"
                _add_note(conn, f"e-{i:04d}", src)
                refs.append(src)

            counter = _CountingDB(conn)
            hidden = projections._hidden_ref_sources(counter, refs)
            self.assertEqual(counter.full_source_scans, 0)
            self.assertEqual(hidden, set())
        finally:
            conn.close()

    def test_bare_receipts_db_without_markdown_sources_does_not_fail_or_scan(self):
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT)")
            refs = [f"receipts/{hashlib.sha256(f'r-{i}'.encode()).hexdigest()}.md" for i in range(600)]
            counter = _CountingDB(conn)
            hidden = projections._hidden_ref_sources(counter, refs)
            self.assertEqual(counter.full_source_scans, 0)
            self.assertEqual(hidden, set())
        finally:
            conn.close()

    def test_exclusions_and_unreadable_still_withheld_across_chunks(self):
        conn = _make_db()
        try:
            conn.execute(
                "INSERT INTO metadata VALUES (?, ?)",
                (projections.EXCLUDED_DIRS_ROW, json.dumps(["gizli"])),
            )
            conn.execute(
                "INSERT INTO metadata VALUES (?, ?)",
                (projections.UNREADABLE_SOURCES_ROW, json.dumps(["notes/Bozuk.md"])),
            )
            refs = [f"receipts/{hashlib.sha256(f'x-{i}'.encode()).hexdigest()}.md" for i in range(1100)]
            refs.extend(["gizli/item.md", "notes/bozuk.md", "notes/ok.md"])

            counter = _CountingDB(conn)
            hidden = projections._hidden_ref_sources(counter, refs)
            self.assertLessEqual(counter.full_source_scans, 1)
            self.assertIn("gizli/item.md", hidden)
            self.assertIn("notes/bozuk.md", hidden)
            self.assertNotIn("notes/ok.md", hidden)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
