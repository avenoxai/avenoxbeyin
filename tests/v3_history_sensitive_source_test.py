"""History filters sensitive sources even after deletion or a move."""
import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
import unicodedata
from pathlib import Path

from v3_package_helpers import ROOT

sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
from beyin_v3 import MemoryStore
from beyin_v3_sync import SyncEngine

SPEC = importlib.util.spec_from_file_location("history_cli", ROOT / "scripts/beyin_v3.py")
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)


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

    def test_a_note_moved_into_a_sensitive_folder_takes_its_history_along(self):
        engine = SyncEngine(self.vault, self.store.state_dir)
        for name in ("maas", "silinen"):
            (self.vault / (name + ".md")).write_text(f"---\nid: {name}\n---\nSynthetic\n", encoding="utf-8")
        engine.sync()
        (self.vault / "isler/Finans").mkdir(parents=True)
        (self.vault / "maas.md").rename(self.vault / "isler/Finans/maas.md")
        (self.vault / "silinen.md").unlink()
        engine.sync()
        self.assertEqual(self.store.history("maas"), [])
        self.assertEqual([row["event_type"] for row in self.store.history("silinen")], ["ingest", "delete"])

    def test_a_moved_note_keeps_its_history_policy_across_unicode_spellings(self):
        old = "Görüşme.md"
        moved = self.vault / "notes" / unicodedata.normalize("NFD", old)
        moved.parent.mkdir()
        self.event("meeting", old, "delete")
        moved.write_text("---\nvisibility: private\n---\nSynthetic\n", encoding="utf-8")
        self.assertEqual(self.store.history("meeting"), [])
        moved.write_text("Synthetic\n", encoding="utf-8")
        self.assertEqual(len(self.store.history("meeting")), 1)

    def test_a_note_made_private_where_it_was_moved_takes_its_history_along(self):
        engine = SyncEngine(self.vault, self.store.state_dir)
        headers = {"private": "visibility: private", "tag": "etiketler: [özel]", "untrusted": "trust: untrusted", "open": "kind: note"}
        for name in headers:  # no id: the moved file is a new record, the old one looks deleted
            (self.vault / (name + ".md")).write_text("Synthetic\n", encoding="utf-8")
        engine.sync()
        (self.vault / "isler").mkdir()
        for name, header in headers.items():
            (self.vault / (name + ".md")).unlink()
            (self.vault / "isler" / (name + ".md")).write_text(f"---\n{header}\n---\nSynthetic\n", encoding="utf-8")
        engine.sync()
        shown = [name for name in headers
                 if self.store.history("md-" + hashlib.sha256((name + ".md").encode()).hexdigest()[:24])]
        self.assertEqual(shown, ["open"])

    def shown(self, name):
        result, code = cli.main(["--vault", str(self.vault), "--state", str(self.store.state_dir), "history", name],
                                return_result=True)
        self.assertEqual(code, 0, result)
        return result

    def test_a_note_is_found_by_its_path_also_after_it_was_deleted(self):
        engine = SyncEngine(self.vault, self.store.state_dir)
        notes = {"Mantı.md": "", "Kira.md": "---\nid: kira\n---\n", "Doktor.md": "---\nvisibility: private\n---\n"}
        for name, header in notes.items():
            (self.vault / name).write_text(header + "Synthetic " + name, encoding="utf-8")
        engine.sync()
        (self.vault / "Mantı.md").write_text("Synthetic edit", encoding="utf-8")
        engine.sync()
        self.assertEqual(["Synthetic Mantı.md", "Synthetic edit"], [row["record"]["text"] for row in self.shown("Mantı.md")])
        for name in notes:
            (self.vault / name).unlink()
        engine.sync()
        self.assertEqual(["Synthetic Mantı.md", "Synthetic edit"],
                         [row["record"]["text"] for row in self.shown("Mantı.md") if row["event_type"] != "delete"])
        self.assertEqual(self.shown("kira"), self.shown("Kira.md"))
        self.assertTrue(self.shown("Kira.md"))
        self.assertEqual([], self.shown("Doktor.md"))
        self.assertEqual([], self.shown("Yok.md"))

    def test_history_masks_task_secrets_when_secret_filter_is_on(self):
        engine = SyncEngine(self.vault, self.store.state_dir)
        secret = "Hunter2SuperGizli99"
        task = self.vault / "tasks" / "t1.md"
        task.parent.mkdir(parents=True)
        task.write_text(
            f'---\nid: t1\nkind: task\nstatus: active\nowner: baki\n'
            f'title: "Aidat password: {secret}"\nnext_action: "Run password: {secret}"\n'
            f'completion_criterion: "Check password: {secret}"\n---\nGovde v1.\n',
            encoding="utf-8",
        )
        engine.sync()
        task.write_text(
            f'---\nid: t1\nkind: task\nstatus: active\nowner: baki\n'
            f'title: "Aidat password: {secret}"\nnext_action: "Retry password: {secret}"\n---\nGovde v2.\n',
            encoding="utf-8",
        )
        engine.sync()
        prefs = self.vault / ".beyin-preferences.json"
        # Negative control: secret_filter off leaves task fields untouched.
        prefs.write_text('{"secret_filter": false}', encoding="utf-8")
        unfiltered = self.shown("t1")
        self.assertEqual(len(unfiltered), 2)
        self.assertIn(secret, unfiltered[0]["record"]["title"])
        self.assertIn(secret, unfiltered[0]["record"]["next_action"])
        # secret_filter on masks every snapshot's task fields.
        prefs.write_text('{"secret_filter": true}', encoding="utf-8")
        filtered = self.shown("t1")
        self.assertEqual(len(filtered), 2)
        for entry in filtered:
            self.assertIn("Aidat", entry["record"]["title"])
            self.assertIn("[REDACTED]", entry["record"]["title"])
            self.assertIn("[REDACTED]", entry["record"]["next_action"])
        self.assertIn("[REDACTED]", filtered[0]["record"]["completion_criterion"])
        self.assertNotIn(secret, json.dumps(filtered))
        # Unreadable preferences count as on.
        prefs.write_text("{broken", encoding="utf-8")
        damaged = self.shown("t1")
        self.assertEqual(len(damaged), 2)
        self.assertNotIn(secret, json.dumps(damaged))


if __name__ == '__main__':
    unittest.main()
