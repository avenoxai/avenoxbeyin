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
    def test_explicit_null_visibility_matches_core_across_triage_and_readers(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp).resolve()
            note = vault / "tasks" / "secret-null.md"
            note.parent.mkdir()
            note.write_text(
                "---\nkind: task\nvisibility: null\nstatus: active\nupdated_at: 2026-01-01\n---\n"
                "# Secret Task\nBody.\n",
                encoding="utf-8",
            )
            meta, _ = sync.parse(note.read_text(encoding="utf-8"))
            self.assertIsNone(beyin_v3.effective_visibility(meta))
            self.assertIsNone(audit._auditable(note, "tasks/secret-null.md"))
            self.assertTrue(lint._withheld_metadata(meta))
            self.assertTrue(companion._front_matter_withheld(note))

            # Triage and recap source_filter must fail closed just like core/audit/lint/companion.
            self.assertFalse(triage._scan_allowed(note, vault, frozenset()))
            self.assertEqual(triage.scan_stale_tasks(vault, 1793000000.0)["open_count"], 0)
            allowed = recap.source_filter(vault, None)
            self.assertFalse(allowed("tasks/secret-null.md"))

    def test_missing_visibility_still_defaults_to_internal(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp).resolve()
            note = vault / "tasks" / "normal.md"
            note.parent.mkdir()
            note.write_text(
                "---\nkind: task\nstatus: active\nupdated_at: 2026-01-01\n---\n"
                "# Normal Task\nBody.\n",
                encoding="utf-8",
            )
            self.assertTrue(triage._scan_allowed(note, vault, frozenset()))
            self.assertEqual(triage.scan_stale_tasks(vault, 1793000000.0)["open_count"], 1)

    def test_threads_with_null_or_empty_visibility_stay_out_of_triage_and_recap(self):
        for raw_visibility in ("null", '""', "restricted"):
            with self.subTest(visibility=raw_visibility):
                with tempfile.TemporaryDirectory() as tmp:
                    vault = Path(tmp).resolve()
                    comp_dir = vault / "companion"
                    comp_dir.mkdir()
                    (comp_dir / "Threads.md").write_text(
                        f"---\nvisibility: {raw_visibility}\n---\n"
                        "## Active Threads\n"
                        "### Hidden Topic\n"
                        "Next: Hidden step\n",
                        encoding="utf-8",
                    )
                    nexts, unavailable = recap._collect_thread_nexts(vault, None)
                    self.assertEqual(nexts, [])
                    self.assertFalse(unavailable)
                    threads_report = triage.scan_stale_threads(vault, 1793000000.0)
                    self.assertEqual(threads_report["open_count"], 0)


if __name__ == "__main__":
    unittest.main()
