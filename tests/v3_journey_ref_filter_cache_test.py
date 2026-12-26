import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_journey as journey
import beyin_v3_recap as recap


class JourneyRefFilterCacheTest(unittest.TestCase):
    def _build_vault(self, root: Path, receipt_count: int = 80):
        notes_dir = root / "notes"
        receipts_dir = root / "receipts"
        notes_dir.mkdir(parents=True)
        receipts_dir.mkdir(parents=True)

        shared_refs = ["notes/alpha.md", "notes/beta.md"]
        for rel in shared_refs:
            (root / rel).write_text("---\nvisibility: internal\n---\n# Note\n", encoding="utf-8")

        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("CREATE TABLE records(id TEXT PRIMARY KEY, payload TEXT)")
        conn.execute("CREATE TABLE markdown_sources(id TEXT PRIMARY KEY, source TEXT UNIQUE)")
        conn.execute("CREATE TABLE receipts(id TEXT PRIMARY KEY, payload TEXT)")

        for idx, rel in enumerate(shared_refs):
            nid = f"note-{idx}"
            rec = {
                "id": nid,
                "source": rel,
                "visibility": "internal",
                "trusted": True,
                "created": "2026-10-05",
                "source_sha256": "a" * 64,
            }
            conn.execute("INSERT INTO records VALUES (?, ?)", (nid, json.dumps(rec)))
            conn.execute("INSERT INTO markdown_sources VALUES (?, ?)", (nid, rel))

        for i in range(receipt_count):
            ev_id = f"ev-{i:04d}"
            fname = hashlib.sha256(ev_id.encode()).hexdigest() + ".md"
            (receipts_dir / fname).write_text("receipt", encoding="utf-8")
            event = {
                "event_id": ev_id,
                "created_at": "2026-10-12T10:00:00Z",
                "summary": f"Did work {i}",
                "refs": shared_refs,
            }
            conn.execute("INSERT INTO receipts VALUES (?, ?)", (ev_id, json.dumps(event)))

        return conn, shared_refs

    def test_ref_allowed_is_evaluated_once_per_unique_ref(self):
        with tempfile.TemporaryDirectory() as td:
            vault = Path(td)
            conn, shared_refs = self._build_vault(vault, receipt_count=80)
            try:
                real_source_filter = recap.source_filter
                ref_calls = []

                def counting_filter(v, s, **kwargs):
                    inner = real_source_filter(v, s, **kwargs)

                    def wrapped(source, *, reference=False):
                        if reference:
                            ref_calls.append(source)
                        return inner(source, reference=reference)

                    return wrapped

                with mock.patch.object(journey, "source_filter", counting_filter):
                    result = journey.collect_journey(
                        vault, None, None, conn, today=date(2026, 10, 20)
                    )

                self.assertEqual(result["totals"]["receipts"], 80)
                self.assertEqual(result["totals"]["notes"], 2)
                for ref in shared_refs:
                    self.assertLessEqual(
                        ref_calls.count(ref),
                        1,
                        f"Expected allowed({ref!r}, reference=True) to run at most once, got {ref_calls.count(ref)}",
                    )
            finally:
                conn.close()

    def test_private_ref_still_withholds_receipt_from_counts(self):
        with tempfile.TemporaryDirectory() as td:
            vault = Path(td)
            conn, _ = self._build_vault(vault, receipt_count=5)
            try:
                priv_rel = "notes/secret-item.md"
                (vault / priv_rel).write_text("---\nvisibility: private\n---\n# Secret\n", encoding="utf-8")
                rec = {
                    "id": "priv-1",
                    "source": priv_rel,
                    "visibility": "private",
                    "trusted": True,
                    "created": "2026-10-06",
                    "source_sha256": "b" * 64,
                }
                conn.execute("INSERT INTO records VALUES (?, ?)", ("priv-1", json.dumps(rec)))
                conn.execute("INSERT INTO markdown_sources VALUES (?, ?)", ("priv-1", priv_rel))

                ev_id = "ev-priv"
                fname = hashlib.sha256(ev_id.encode()).hexdigest() + ".md"
                (vault / "receipts" / fname).write_text("receipt", encoding="utf-8")
                event = {
                    "event_id": ev_id,
                    "created_at": "2026-10-12T10:00:00Z",
                    "summary": "Touched secret",
                    "refs": [priv_rel],
                }
                conn.execute("INSERT INTO receipts VALUES (?, ?)", (ev_id, json.dumps(event)))

                result = journey.collect_journey(vault, None, None, conn, today=date(2026, 10, 20))
                self.assertEqual(result["totals"]["receipts"], 5)
                self.assertEqual(result["totals"]["notes"], 2)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
