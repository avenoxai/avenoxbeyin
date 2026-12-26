"""Regression tests for day-first created_at normalization and web draft sorting."""
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3 import MemoryStore
from beyin_v3_sync import SyncEngine
import beyin_v3_web as web_module


class CreatedAtDayFirstTest(unittest.TestCase):
    def _make_vault(self, tmp):
        root = Path(tmp)
        vault = root / "vault"
        state = root / "state"
        (vault / "notes").mkdir(parents=True)
        state.mkdir(parents=True)
        return vault, state

    def test_validate_normalizes_day_first_and_slash_created_at(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = self._make_vault(tmp)
            note = vault / "notes" / "draft-tr.md"
            note.write_text("---\ntitle: Draft\nstatus: draft\ncreated_at: 20.12.2026\n---\nBody\n", encoding="utf-8")
            store = MemoryStore(state, vault)
            rec = store._validate({
                "id": "draft-tr",
                "source": "notes/draft-tr.md",
                "text": "Body",
                "created_at": "20.12.2026",
            })
            self.assertEqual(rec["created_at"], "2026-12-20")

            rec_slash = store._validate({
                "id": "draft-slash",
                "source": "notes/draft-tr.md",
                "text": "Body",
                "created_at": "2026/12/20",
            })
            self.assertEqual(rec_slash["created_at"], "2026-12-20")

            rec_month_first = store._validate({
                "id": "draft-us",
                "source": "notes/draft-tr.md",
                "text": "Body",
                "created_at": "12/31/2026",
            })
            self.assertEqual(rec_month_first["created_at"], "12/31/2026")

    def test_web_review_sorts_day_first_draft_after_older_iso_draft(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = self._make_vault(tmp)
            old_note = vault / "notes" / "old.md"
            new_note = vault / "notes" / "new.md"
            old_note.write_text(
                "---\nid: old-draft\ntitle: Eski Taslak\nstatus: draft\ncreated_at: 2026-12-10\n---\nOld body\n",
                encoding="utf-8",
            )
            new_note.write_text(
                "---\nid: new-draft\ntitle: Yeni Taslak\nstatus: taslak\ncreated_at: 20.12.2026\n---\nNew body\n",
                encoding="utf-8",
            )
            engine = SyncEngine(vault, state)
            engine.sync()
            original_raw = new_note.read_text(encoding="utf-8")

            core = web_module.Core(vault, state)
            # Bypass unrelated CLI triage subprocess call; only test draft sorting/display from store.
            core.run = lambda *args, **kwargs: {"inbox": {}, "tasks": {}, "threads": {}}
            review = core.review()
            drafts = review["taslaklar"]
            self.assertEqual([d["id"] for d in drafts], ["old-draft", "new-draft"])
            self.assertEqual(drafts[1]["tarih"], "2026-12-20")
            # Disk note must stay untouched.
            self.assertEqual(new_note.read_text(encoding="utf-8"), original_raw)

    def test_web_review_sorts_unsynced_legacy_day_first_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = self._make_vault(tmp)
            old_note = vault / "notes" / "old.md"
            new_note = vault / "notes" / "new.md"
            old_note.write_text(
                "---\nid: old-draft\ntitle: Eski\nstatus: draft\ncreated_at: 2026-12-10\n---\nOld\n",
                encoding="utf-8",
            )
            new_note.write_text(
                "---\nid: new-draft\ntitle: Yeni\nstatus: draft\ncreated_at: 20.12.2026\n---\nNew\n",
                encoding="utf-8",
            )
            engine = SyncEngine(vault, state)
            engine.sync()
            # Simulate a pre-v3.38.0 index row where created_at was stored raw as DD.MM.YYYY.
            store = MemoryStore(state, vault)
            import json
            with store._connect() as db:
                row = db.execute("SELECT payload FROM records WHERE id=?", ("new-draft",)).fetchone()
                payload = json.loads(row[0])
                payload["created_at"] = "20.12.2026"
                db.execute("UPDATE records SET payload=? WHERE id=?", (json.dumps(payload), "new-draft"))
            core = web_module.Core(vault, state)
            core.run = lambda *args, **kwargs: {"inbox": {}, "tasks": {}, "threads": {}}
            drafts = core.review()["taslaklar"]
            self.assertEqual([d["id"] for d in drafts], ["old-draft", "new-draft"])
            self.assertEqual(drafts[1]["tarih"], "2026-12-20")


if __name__ == "__main__":
    unittest.main()
