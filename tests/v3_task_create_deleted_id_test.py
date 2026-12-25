"""Tests for refusing task_create when a task id was previously used and deleted."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from beyin_v3_sync import SyncEngine, _hash  # noqa: E402


class TaskCreateDeletedIdTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.vault = self.root / "vault"
        self.state = self.root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self.engine = SyncEngine(self.vault, self.state)
        self.engine.sync()

    def tearDown(self):
        self.tmp.cleanup()

    def test_reusing_deleted_task_id_from_high_water_refused_before_write(self):
        created = self.engine.task_create(
            "tasks/first.md",
            "Original task body",
            {"id": "task-alpha", "owner": "owner-a", "status": "inbox"},
        )
        updated = self.engine.update_task("task-alpha", created["revision"], {"status": "active"})
        self.assertEqual(updated["revision"], 2)

        (self.vault / "tasks/first.md").unlink()
        self.engine.sync()

        recreate_path = self.vault / "tasks/second.md"
        with self.assertRaisesRegex(ValueError, "previously used"):
            self.engine.task_create(
                "tasks/second.md",
                "Recreated task body",
                {"id": "task-alpha", "owner": "owner-a", "status": "inbox"},
            )

        self.assertFalse(recreate_path.exists())
        with self.engine.store._connect() as db:
            row = db.execute("SELECT payload FROM records WHERE id=?", ("task-alpha",)).fetchone()
            self.assertIsNone(row)
            hw = db.execute(
                "SELECT revision FROM markdown_task_revisions WHERE id_hash=?",
                (_hash("task-alpha"),),
            ).fetchone()
            self.assertEqual(hw, (2,))

    def test_reusing_deleted_task_id_from_events_only_refused_before_write(self):
        self.engine.task_create(
            "tasks/first.md",
            "Original task body",
            {"id": "task-beta", "owner": "owner-a", "status": "inbox"},
        )
        (self.vault / "tasks/first.md").unlink()
        self.engine.sync()

        # Simulate an older release that left only events history.
        with self.engine.store._connect() as db:
            db.execute("DELETE FROM markdown_task_revisions WHERE id_hash=?", (_hash("task-beta"),))

        recreate_path = self.vault / "tasks/first.md"
        with self.assertRaisesRegex(ValueError, "previously used"):
            self.engine.task_create(
                "tasks/first.md",
                "Recreated task body",
                {"id": "task-beta", "owner": "owner-a", "status": "inbox"},
            )

        self.assertFalse(recreate_path.exists())
        with self.engine.store._connect() as db:
            row = db.execute("SELECT payload FROM records WHERE id=?", ("task-beta",)).fetchone()
            self.assertIsNone(row)

    def test_reusing_deleted_path_with_new_id_succeeds(self):
        self.engine.task_create(
            "tasks/slot.md",
            "Old task",
            {"id": "task-old", "owner": "owner-a", "status": "inbox"},
        )
        (self.vault / "tasks/slot.md").unlink()
        self.engine.sync()

        created = self.engine.task_create(
            "tasks/slot.md",
            "New task",
            {"id": "task-new", "owner": "owner-a", "status": "inbox"},
        )
        self.assertEqual(created["id"], "task-new")
        self.assertEqual(created["revision"], 1)
        self.assertTrue((self.vault / "tasks/slot.md").exists())
        with self.engine.store._connect() as db:
            row = db.execute("SELECT payload FROM records WHERE id=?", ("task-new",)).fetchone()
            self.assertEqual(json.loads(row[0])["revision"], 1)

    def test_reusing_deleted_task_id_does_not_leak_pending_journal(self):
        self.engine.task_create(
            "tasks/journaled.md",
            "Old task",
            {"id": "task-gamma", "owner": "owner-a", "status": "inbox"},
        )
        (self.vault / "tasks/journaled.md").unlink()
        self.engine.sync()

        with self.assertRaisesRegex(ValueError, "previously used"):
            self.engine.task_create(
                "tasks/journaled.md",
                "Recreated task",
                {"id": "task-gamma", "owner": "owner-a", "status": "inbox"},
            )

        self.assertEqual(list(self.engine.journal.glob("*.json")), [])


if __name__ == "__main__":
    unittest.main()
