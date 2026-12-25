"""Regression tests for concurrent PostToolUse .edited marker updates."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_hook as hook  # noqa: E402


def _marker_path(state: Path, session_id: str) -> Path:
    digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
    return state / "receipt-reminders" / (digest + ".edited")


def _payload(session_id: str, file_path: Path) -> dict:
    return {
        "hook_event_name": "PostToolUse",
        "session_id": session_id,
        "tool_name": "Write",
        "tool_input": {"file_path": str(file_path)},
    }


class PostToolUseMarkerRaceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.vault = base / "vault"
        self.state = base / "state"
        (self.vault / "knowledge" / "concepts").mkdir(parents=True)
        (self.vault / "notes").mkdir(parents=True)
        self.state.mkdir(parents=True)
        self.knowledge_note = self.vault / "knowledge" / "concepts" / "lesson.md"
        self.work_note = self.vault / "notes" / "work.md"
        self.knowledge_note.write_text("# Lesson\n", encoding="utf-8")
        self.work_note.write_text("# Work\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_initial_knowledge_edit_writes_flag_in_single_atomic_write(self):
        session_id = "sess-single-write"
        edited = _marker_path(self.state, session_id)
        writes = []
        original_atomic = hook.atomic

        def record_atomic(path, data):
            if path == edited:
                writes.append(dict(data))
            return original_atomic(path, data)

        with mock.patch.object(hook, "atomic", side_effect=record_atomic):
            hook.receipt_reminder(
                _payload(session_id, self.knowledge_note),
                self.state,
                "claude",
                "PostToolUse",
                vault=self.vault,
                gate=True,
            )

        self.assertEqual(
            len(writes),
            1,
            f"Expected single atomic write with knowledge=True, got: {writes!r}",
        )
        self.assertIs(writes[0].get("knowledge"), True)
        self.assertIn("at", writes[0])

    def test_concurrent_initial_edits_preserve_knowledge_flag(self):
        for round_index in range(10):
            session_id = f"sess-race-initial-{round_index}"
            edited = _marker_path(self.state, session_id)
            barrier = threading.Barrier(2, timeout=2.0)
            original_edits_knowledge = hook._edits_knowledge
            errors = []

            def synced_edits_knowledge(vault, payload):
                result = original_edits_knowledge(vault, payload)
                try:
                    barrier.wait()
                except threading.BrokenBarrierError:
                    pass
                return result

            def run_edit(target):
                try:
                    hook.receipt_reminder(
                        _payload(session_id, target),
                        self.state,
                        "claude",
                        "PostToolUse",
                        vault=self.vault,
                        gate=True,
                    )
                except BaseException as exc:
                    errors.append(exc)

            with mock.patch.object(hook, "_edits_knowledge", side_effect=synced_edits_knowledge):
                t1 = threading.Thread(target=run_edit, args=(self.knowledge_note,))
                t2 = threading.Thread(target=run_edit, args=(self.work_note,))
                t1.start()
                t2.start()
                t1.join(timeout=5.0)
                t2.join(timeout=5.0)

            self.assertFalse(errors, f"Unexpected thread errors: {errors!r}")
            self.assertTrue(edited.is_file())
            marker = json.loads(edited.read_text(encoding="utf-8"))
            self.assertIs(
                marker.get("knowledge"),
                True,
                f"Round {round_index}: concurrent PostToolUse lost knowledge=True: {marker!r}",
            )

    def test_concurrent_edits_keep_mtime_monotonic(self):
        session_id = "sess-race-mtime"
        edited = _marker_path(self.state, session_id)
        edited.parent.mkdir(parents=True, exist_ok=True)
        edited.write_text(json.dumps({"at": 1000.0}), encoding="utf-8")
        os.utime(edited, (1200.0, 1200.0))

        with mock.patch.object(hook.time, "time", return_value=1100.0):
            hook.receipt_reminder(
                _payload(session_id, self.work_note),
                self.state,
                "claude",
                "PostToolUse",
                vault=self.vault,
                gate=True,
            )

        self.assertGreaterEqual(
            edited.stat().st_mtime,
            1200.0,
            "Slower concurrent PostToolUse rolled .edited mtime backwards",
        )

    def test_session_note_edit_preserves_existing_mtime_and_marks_knowledge(self):
        session_id = "sess-session-note"
        edited = _marker_path(self.state, session_id)
        edited.parent.mkdir(parents=True, exist_ok=True)
        edited.write_text(json.dumps({"at": 1000.0}), encoding="utf-8")
        os.utime(edited, (1200.0, 1200.0))

        with mock.patch.object(hook.time, "time", return_value=1500.0):
            hook.receipt_reminder(
                _payload(session_id, self.knowledge_note),
                self.state,
                "claude",
                "PostToolUse",
                vault=self.vault,
                gate=True,
            )

        marker = json.loads(edited.read_text(encoding="utf-8"))
        self.assertEqual(marker["at"], 1000.0)
        self.assertIs(marker.get("knowledge"), True)
        self.assertEqual(edited.stat().st_mtime, 1200.0)


if __name__ == "__main__":
    unittest.main()
