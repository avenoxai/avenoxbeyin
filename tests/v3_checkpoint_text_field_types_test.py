"""Regression tests for non-string checkpoint text fields refused before any write."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3_checkpoint import run_checkpoint  # noqa: E402
from beyin_v3_companion import DEFAULT_DIRECTORY, initialize  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402


class CheckpointTextFieldTypesTest(unittest.TestCase):
    def _make_vault(self, tmp):
        vault = Path(tmp) / "vault"
        state = Path(tmp) / "state"
        vault.mkdir()
        state.mkdir()
        initialize(vault, state)
        sync = SyncEngine(vault, state)
        sync.sync()
        return vault, state, sync

    def test_non_string_threads_old_and_new_refused_before_card_write(self):
        cases = (
            ("old", {"old": 123, "new": "updated line"}),
            ("new", {"old": "existing line", "new": 456}),
            ("old", {"old": ["a"], "new": "updated line"}),
            ("new", {"old": "existing line", "new": {"x": 1}}),
        )
        for field, thread_item in cases:
            with self.subTest(field=field, thread_item=thread_item), tempfile.TemporaryDirectory() as tmp:
                vault, state, sync = self._make_vault(tmp)
                last_session = vault / DEFAULT_DIRECTORY / "Last-Session.md"
                before = last_session.read_text(encoding="utf-8")
                with self.assertRaisesRegex(ValueError, rf"threads item {field} must be a text; nothing was written"):
                    run_checkpoint(
                        sync,
                        vault,
                        state,
                        {
                            "card": {"label": "work", "body": "Should not be written."},
                            "threads": [thread_item],
                        },
                        harness="claude",
                        session="sess-text-1",
                    )
                self.assertEqual(last_session.read_text(encoding="utf-8"), before)

    def test_non_string_learn_source_and_scope_refused_before_card_write(self):
        cases = (
            ("source", {"candidate": "Real lesson", "source": 456}),
            ("scope", {"candidate": "Real lesson", "scope": 789}),
        )
        for field, learn_item in cases:
            with self.subTest(field=field, learn_item=learn_item), tempfile.TemporaryDirectory() as tmp:
                vault, state, sync = self._make_vault(tmp)
                last_session = vault / DEFAULT_DIRECTORY / "Last-Session.md"
                before = last_session.read_text(encoding="utf-8")
                with self.assertRaisesRegex(ValueError, rf"learn item {field} must be a text; nothing was written"):
                    run_checkpoint(
                        sync,
                        vault,
                        state,
                        {
                            "card": {"label": "work", "body": "Should not be written."},
                            "learn": [learn_item],
                        },
                        harness="claude",
                        session="sess-text-3",
                    )
                self.assertEqual(last_session.read_text(encoding="utf-8"), before)

    def test_non_string_receipt_text_fields_refused_before_card_write(self):
        cases = (
            ("event_id", {"event_id": 123, "summary": "ok"}),
            ("summary", {"event_id": "evt-1", "summary": 456}),
            ("reason", {"event_id": "evt-1", "summary": "ok", "reason": 789}),
        )
        for field, receipt_item in cases:
            with self.subTest(field=field, receipt_item=receipt_item), tempfile.TemporaryDirectory() as tmp:
                vault, state, sync = self._make_vault(tmp)
                last_session = vault / DEFAULT_DIRECTORY / "Last-Session.md"
                before = last_session.read_text(encoding="utf-8")
                with self.assertRaisesRegex(ValueError, rf"receipt {field} must be a text; nothing was written"):
                    run_checkpoint(
                        sync,
                        vault,
                        state,
                        {
                            "card": {"label": "work", "body": "Should not be written."},
                            "receipt": receipt_item,
                        },
                        harness="claude",
                        session="sess-text-4",
                    )
                self.assertEqual(last_session.read_text(encoding="utf-8"), before)

    def test_empty_or_none_optional_fields_still_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, state, sync = self._make_vault(tmp)
            result = run_checkpoint(
                sync,
                vault,
                state,
                {
                    "card": {"label": "ok", "title": None, "body": "Saved cleanly."},
                    "threads": [{"heading": "Topic", "next_step": "Next", "old": None, "new": ""}],
                    "learn": [{"candidate": "A real lesson", "source": "", "scope": None}],
                },
                harness="claude",
                session="sess-text-5",
            )
            self.assertEqual(result["status"], "succeeded")
            self.assertEqual(result["steps"]["card"], "written")


if __name__ == "__main__":
    unittest.main()
