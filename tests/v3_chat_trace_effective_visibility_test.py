"""Tests for effective_visibility and untrusted checks in beyin_v3_chat_trace.write."""
from __future__ import annotations

from datetime import date
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_chat_trace as chat_trace


class ChatTraceEffectiveVisibilityTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="avx-chat-trace-vis-")
        self.root = Path(self._tmp.name)
        self.vault = self.root / "vault"
        self.state = self.root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self._env_backup = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "APPDATA")}
        os.environ["HOME"] = str(self.root)
        os.environ["USERPROFILE"] = str(self.root)
        os.environ["APPDATA"] = str(self.root / "appdata")
        (self.state / "chat-trace.json").write_text(
            json.dumps({"schema": 1, "enabled": True}), encoding="utf-8"
        )

    def tearDown(self) -> None:
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def _seed_trace_note(self, month: str, extra_frontmatter: str) -> Path:
        note = self.vault / "knowledge" / "conversations" / f"{month}.md"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(
            "---\n"
            "kind: note\n"
            f"title: Sohbet izleri {month}\n"
            "visibility: internal\n"
            "remote_allowed: false\n"
            "chat_trace: 1\n"
            f"{extra_frontmatter}\n"
            "---\n"
            f"# Sohbet izleri {month}\n\n"
            "Existing content.\n",
            encoding="utf-8",
        )
        return note

    def test_refuses_note_marked_private_alias(self) -> None:
        today = date.today()
        note = self._seed_trace_note(today.isoformat()[:7], "private: true")
        before = note.read_text(encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ownership/privacy"):
            chat_trace.write(self.vault, self.state, "claude", "a" * 24, "New summary line", day=today)
        self.assertEqual(note.read_text(encoding="utf-8"), before)

    def test_refuses_note_with_private_tag(self) -> None:
        today = date.today()
        note = self._seed_trace_note(today.isoformat()[:7], "tags:\n  - private")
        before = note.read_text(encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ownership/privacy"):
            chat_trace.write(self.vault, self.state, "claude", "b" * 24, "New summary line", day=today)
        self.assertEqual(note.read_text(encoding="utf-8"), before)

    def test_refuses_note_with_case_variant_visibility(self) -> None:
        today = date.today()
        note = self._seed_trace_note(today.isoformat()[:7], "Visibility: private")
        before = note.read_text(encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ownership/privacy"):
            chat_trace.write(self.vault, self.state, "claude", "c" * 24, "New summary line", day=today)
        self.assertEqual(note.read_text(encoding="utf-8"), before)

    def test_refuses_note_marked_untrusted(self) -> None:
        today = date.today()
        note = self._seed_trace_note(today.isoformat()[:7], "trust: untrusted")
        before = note.read_text(encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ownership/privacy"):
            chat_trace.write(self.vault, self.state, "claude", "d" * 24, "New summary line", day=today)
        self.assertEqual(note.read_text(encoding="utf-8"), before)

    def test_allows_normal_owned_note(self) -> None:
        today = date.today()
        note = self._seed_trace_note(today.isoformat()[:7], "")
        result = chat_trace.write(self.vault, self.state, "claude", "e" * 24, "Valid summary", day=today)
        self.assertEqual(result["status"], "written")
        self.assertIn("Valid summary", note.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
