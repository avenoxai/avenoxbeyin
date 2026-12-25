"""Regression tests ensuring MemoryStore.history() never leaks sensitive folders."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as v3


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class HistorySensitiveSourceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self.tmp.name) / "vault"
        self.state = Path(self.tmp.name) / "state"
        (self.vault / "private").mkdir(parents=True)
        (self.vault / "notes").mkdir(parents=True)
        self.state.mkdir(parents=True)
        self.store = v3.MemoryStore(self.state, self.vault)

    def tearDown(self):
        self.tmp.cleanup()

    def _insert_record(self, record):
        with self.store._connect() as db:
            db.execute("INSERT INTO records(id, payload) VALUES (?,?)", (record["id"], json.dumps(record)))

    def _insert_event(self, event_type, record):
        with self.store._connect() as db:
            db.execute(
                "INSERT INTO events(event_type,record_id,revision,record) VALUES (?,?,?,?)",
                (event_type, record["id"], record["revision"], json.dumps(record)),
            )

    def test_current_record_under_sensitive_folder_returns_empty(self):
        note = self.vault / "private" / "creds.md"
        note.write_text("SECRET-TOKEN-123", encoding="utf-8")
        record = {
            "id": "sens-current",
            "source": "private/creds.md",
            "title": "Creds",
            "text": "SECRET-TOKEN-123",
            "facts": {},
            "project": None,
            "kind": "note",
            "visibility": "internal",
            "revision": 1,
            "source_sha256": _sha256(note),
            "updated_at": "2026-12-25",
        }
        self._insert_record(record)
        self._insert_event("ingest", record)

        for audience in ("public", "internal", "private"):
            self.assertEqual(self.store.history("sens-current", audience=audience), [])

    def test_deleted_record_under_sensitive_folder_returns_empty(self):
        record = {
            "id": "sens-deleted",
            "source": "Kasa/hesap.md",
            "title": "Hesap",
            "text": "IBAN-TR-SECRET",
            "facts": {},
            "project": None,
            "kind": "note",
            "visibility": "internal",
            "revision": 1,
            "source_sha256": "a" * 64,
            "updated_at": "2026-12-25",
        }
        self._insert_event("delete", record)

        for audience in ("public", "internal", "private"):
            self.assertEqual(self.store.history("sens-deleted", audience=audience), [])

    def test_moved_record_filters_out_prior_sensitive_event(self):
        note = self.vault / "notes" / "public.md"
        note.write_text("clean public note", encoding="utf-8")
        old_record = {
            "id": "sens-moved",
            "source": "Şifreler/old.md",
            "title": "Old",
            "text": "OLD-PASSWORD-999",
            "facts": {},
            "project": None,
            "kind": "note",
            "visibility": "internal",
            "revision": 1,
            "source_sha256": "b" * 64,
            "updated_at": "2026-12-24",
        }
        new_record = {
            "id": "sens-moved",
            "source": "notes/public.md",
            "title": "Public",
            "text": "clean public note",
            "facts": {},
            "project": None,
            "kind": "note",
            "visibility": "internal",
            "revision": 2,
            "source_sha256": _sha256(note),
            "updated_at": "2026-12-25",
        }
        self._insert_record(new_record)
        self._insert_event("ingest", old_record)
        self._insert_event("update", new_record)

        history = self.store.history("sens-moved", audience="internal")
        self.assertEqual([item["record"]["source"] for item in history], ["notes/public.md"])


if __name__ == "__main__":
    unittest.main()
