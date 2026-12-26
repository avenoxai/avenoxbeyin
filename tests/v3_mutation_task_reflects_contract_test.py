"""Regression tests for mutation queue task_update reconciliation after crash."""
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_mutation as mutation
import beyin_v3_sync as sync


class MutationTaskReflectsContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / "vault"
        self.state = Path(self.tmp.name) / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self.engine = sync.SyncEngine(self.vault, self.state)
        mutation.set_enabled(self.state, True)
        self.engine.task_create("tasks/t1.md", "Old task", {"id": "t-1", "status": "active", "owner": "dev"})
        self.engine.task_create("tasks/t2.md", "New task", {"id": "t-2", "status": "active", "owner": "dev"})

    def test_supersedes_string_reconciles_as_applied_not_conflict(self):
        # Simulate an interrupted replay where update_task succeeded before queue ack.
        changes = {"supersedes": "t-1"}
        mutation.enqueue_mutation(
            self.state,
            "task_update",
            "tasks/t2.md",
            {"id": "t-2", "expected_revision": 1, "changes": changes},
            vault=self.vault,
        )
        self.engine.update_task("t-2", 1, changes)

        result = mutation.replay_mutations(self.vault, self.state, self.engine)
        item = result["mutations"][0]
        self.assertEqual(item["status"], "applied", item)
        self.assertTrue(item.get("idempotent"))
        self.assertTrue(item.get("reconciled"))
        self.assertEqual(result["conflicts"], 0)

    def test_supersedes_string_with_visibility_alias_reconciles(self):
        changes = {"supersedes": "t-1", "visibility": "INTERNAL"}
        mutation.enqueue_mutation(
            self.state,
            "task_update",
            "tasks/t2.md",
            {"id": "t-2", "expected_revision": 1, "changes": changes},
            vault=self.vault,
        )
        self.engine.update_task("t-2", 1, changes)

        result = mutation.replay_mutations(self.vault, self.state, self.engine)
        item = result["mutations"][0]
        self.assertEqual(item["status"], "applied", item)
        self.assertTrue(item.get("reconciled"))

    def test_different_supersedes_still_reports_conflict(self):
        mutation.enqueue_mutation(
            self.state,
            "task_update",
            "tasks/t2.md",
            {"id": "t-2", "expected_revision": 1, "changes": {"supersedes": "t-other"}},
            vault=self.vault,
        )
        self.engine.update_task("t-2", 1, {"supersedes": "t-1"})

        result = mutation.replay_mutations(self.vault, self.state, self.engine)
        item = result["mutations"][0]
        self.assertEqual(item["status"], "conflict", item)
        self.assertEqual(result["conflicts"], 1)

    def test_day_first_due_at_matches_indexed_iso_date(self):
        # Task index stores ISO dates even when a queued change used day-first format.
        self.engine.update_task("t-2", 1, {"due_at": "2026-12-29"})
        payload = {"id": "t-2", "expected_revision": 1, "changes": {"due_at": "29.12.2026"}}
        self.assertTrue(mutation._task_reflects(self.engine, payload))

        wrong = {"id": "t-2", "expected_revision": 1, "changes": {"due_at": "30.12.2026"}}
        self.assertFalse(mutation._task_reflects(self.engine, wrong))

    def test_supersedes_list_and_null_clear_still_reconcile(self):
        self.engine.update_task("t-2", 1, {"due_at": "2026-12-30", "next_action": "Review"})
        changes = {"supersedes": ["t-1"], "due_at": None, "next_action": None}
        mutation.enqueue_mutation(
            self.state,
            "task_update",
            "tasks/t2.md",
            {"id": "t-2", "expected_revision": 2, "changes": changes},
            vault=self.vault,
        )
        self.engine.update_task("t-2", 2, changes)

        result = mutation.replay_mutations(self.vault, self.state, self.engine)
        item = result["mutations"][0]
        self.assertEqual(item["status"], "applied", item)
        self.assertTrue(item.get("reconciled"))


if __name__ == "__main__":
    unittest.main()
