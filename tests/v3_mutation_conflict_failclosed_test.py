"""Regression tests for fail-closed conflict isolation on unreadable targets."""
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_mutation as mutation
import beyin_v3_sync as sync


class MutationConflictFailClosedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / "vault"
        self.state = Path(self.tmp.name) / "state"
        self.vault.mkdir()
        self.state.mkdir()
        (self.vault / "notes").mkdir()
        (self.vault / "tasks").mkdir()
        self.engine = sync.SyncEngine(self.vault, self.state)
        mutation.set_enabled(self.state, True)

    def _assert_fail_closed(self, relative_copy):
        copy = self.vault / relative_copy
        self.assertTrue(copy.is_file(), relative_copy)
        meta, _ = sync.parse(copy.read_text(encoding="utf-8"))
        self.assertEqual(meta.get("visibility"), "private", meta)
        self.assertIs(meta.get("remote_allowed"), False, meta)
        return meta

    def test_note_create_conflict_with_broken_yaml_isolates_private(self):
        target = self.vault / "notes" / "broken.md"
        target.write_text("---\nvisibility: private\nbad: [unclosed\n---\nold\n", encoding="utf-8")
        mutation.enqueue_mutation(
            self.state, "note_create", "notes/broken.md", {"text": "offline draft"}, vault=self.vault
        )

        result = mutation.replay_mutations(self.vault, self.state, self.engine)
        item = result["mutations"][0]
        self.assertEqual(item["status"], "conflict", item)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["conflicts"], 1)
        self._assert_fail_closed(item["conflict_path"])

    def test_note_create_conflict_with_git_markers_and_recorded_trust_preserves_marks(self):
        target = self.vault / "notes" / "merged.md"
        target.write_text("---\ntrust: untrusted\n---\nold\n", encoding="utf-8")
        mutation.enqueue_mutation(
            self.state, "note_create", "notes/merged.md", {"text": "draft"}, vault=self.vault
        )
        # Simulate a git merge conflict arriving before replay.
        target.write_text("<<<<<<< HEAD\n---\ntrust: untrusted\n---\na\n=======\nb\n>>>>>>> other\n", encoding="utf-8")

        result = mutation.replay_mutations(self.vault, self.state, self.engine)
        item = result["mutations"][0]
        self.assertEqual(item["status"], "conflict", item)
        meta = self._assert_fail_closed(item["conflict_path"])
        self.assertEqual(meta.get("trust"), "untrusted", meta)

    def test_note_create_conflict_with_invalid_utf8_isolates_private(self):
        target = self.vault / "notes" / "binary.md"
        target.write_bytes(b"\xff\xfe\x80\x81invalid utf8")
        mutation.enqueue_mutation(
            self.state, "note_create", "notes/binary.md", {"text": "safe draft"}, vault=self.vault
        )

        result = mutation.replay_mutations(self.vault, self.state, self.engine)
        item = result["mutations"][0]
        self.assertEqual(item["status"], "conflict", item)
        self.assertEqual(result["failed"], 0)
        self._assert_fail_closed(item["conflict_path"])

    def test_task_create_conflict_with_broken_yaml_isolates_private(self):
        target = self.vault / "tasks" / "broken-task.md"
        target.write_text("---\nid: t-broken\nbad: [unclosed\n---\nold\n", encoding="utf-8")
        mutation.enqueue_mutation(
            self.state,
            "task_create",
            "tasks/broken-task.md",
            {"text": "offline task", "metadata": {"id": "t-broken", "status": "active", "owner": "dev"}},
            vault=self.vault,
        )

        result = mutation.replay_mutations(self.vault, self.state, self.engine)
        item = result["mutations"][0]
        self.assertEqual(item["status"], "conflict", item)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["conflicts"], 1)
        self._assert_fail_closed(item["conflict_path"])

    def test_task_create_conflict_with_invalid_utf8_isolates_private(self):
        target = self.vault / "tasks" / "bad-utf8.md"
        target.write_bytes(b"\x80\x81\x82")
        mutation.enqueue_mutation(
            self.state,
            "task_create",
            "tasks/bad-utf8.md",
            {"text": "offline task", "metadata": {"id": "t-utf8", "status": "active", "owner": "dev"}},
            vault=self.vault,
        )

        result = mutation.replay_mutations(self.vault, self.state, self.engine)
        item = result["mutations"][0]
        self.assertEqual(item["status"], "conflict", item)
        self.assertEqual(result["failed"], 0)
        self._assert_fail_closed(item["conflict_path"])


if __name__ == "__main__":
    unittest.main()
