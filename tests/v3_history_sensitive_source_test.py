"""History filters sensitive sources even after deletion or a move."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from v3_package_helpers import ROOT

sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
from beyin_v3 import MemoryStore


class HistorySensitiveSourceTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault = root / "vault"
        self.vault.mkdir()
        self.store = MemoryStore(root / "state", self.vault)
        self.addCleanup(self.store.close)

    def event(self, name, source, action, current=False):
        text = "Synthetic " + name
        if current:
            path = self.vault / source
            path.parent.mkdir()
            path.write_bytes(text.encode())
        revision = 2 if action == "update" else 1
        record = json.dumps(dict(id=name, source=source, title=name, text=text, kind="note", facts={},
                                 visibility="internal", revision=revision, updated_at="2026-12-25",
                                 source_sha256=hashlib.sha256(text.encode()).hexdigest()))
        with self.store._connect() as db:
            if current:
                db.execute("INSERT INTO records(id, payload) VALUES (?,?)", (name, record))
            db.execute("INSERT INTO events(event_type,record_id,revision,record) VALUES (?,?,?,?)",
                       (action, name, revision, record))

    def test_current_and_deleted_records_never_appear(self):
        self.event("current", "private/creds.md", "ingest", current=True)
        self.event("deleted", "Kasa/hesap.md", "delete")
        for name in ("current", "deleted"):
            for audience in ("public", "internal", "private"):
                with self.subTest(name=name, audience=audience):
                    self.assertEqual(self.store.history(name, audience=audience), [])

    def test_move_does_not_publish_previous_location(self):
        self.event("moved", "Şifreler/old.md", "ingest")
        self.event("moved", "notes/public.md", "update", current=True)
        self.assertEqual([row["record"]["source"] for row in self.store.history("moved")], ["notes/public.md"])


if __name__ == '__main__':
    unittest.main()
