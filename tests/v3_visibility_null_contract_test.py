"""Cross-module contract: explicit null/empty visibility fails closed across triage and recap."""
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3
import beyin_v3_audit as audit
import beyin_v3_companion as companion
import beyin_v3_lint as lint
import beyin_v3_recap as recap
import beyin_v3_sync as sync
import beyin_v3_triage as triage


class VisibilityNullContractTests(unittest.TestCase):
    def test_missing_visibility_defaults_to_internal_but_explicit_null_is_withheld(self):
        vault = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        note = vault / "tasks/task.md"
        note.parent.mkdir()
        for field, allowed in (("", True), ("visibility: null\n", False)):
            with self.subTest(field=field):
                note.write_text(f"---\nkind: task\n{field}status: active\nupdated_at: 2026-01-01\n---\n# Task\nBody.\n",
                                encoding="utf-8")
                meta, _ = sync.parse(note.read_text(encoding="utf-8"))
                self.assertEqual(beyin_v3.effective_visibility(meta), "internal" if allowed else None)
                self.assertEqual(triage._scan_allowed(note, vault, frozenset()), allowed)
                self.assertEqual(triage.scan_stale_tasks(vault, 1793000000.0)["open_count"], int(allowed))
                if not allowed:
                    self.assertIsNone(audit._auditable(note, "tasks/task.md"))
                    self.assertTrue(lint._withheld_metadata(meta))
                    self.assertTrue(companion._front_matter_withheld(note))
                    self.assertFalse(recap.source_filter(vault, None)("tasks/task.md"))

    def test_threads_with_null_or_empty_visibility_stay_out_of_triage_and_recap(self):
        vault = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        note = vault / "companion/Threads.md"
        note.parent.mkdir()
        for value in ("null", '""', "restricted"):
            with self.subTest(value=value):
                note.write_text(f"---\nvisibility: {value}\n---\n## Active Threads\n### Hidden Topic\nNext: Hidden step\n",
                                encoding="utf-8")
                self.assertEqual(recap._collect_thread_nexts(vault, None), ([], False))
                self.assertEqual(triage.scan_stale_threads(vault, 1793000000.0)["open_count"], 0)


if __name__ == '__main__':
    unittest.main()
