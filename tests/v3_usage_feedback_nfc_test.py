"""Regression tests for NFC/NFD Turkish path matching in beyin_v3_usage.record_feedback."""
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = str(ROOT / "template/.claude/scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import beyin_v3_usage as usage


class UsageFeedbackNfcTest(unittest.TestCase):
    def _seed_turn(self, state, session, record_id, source):
        record = {
            "id": record_id,
            "source": source,
            "visibility": "internal",
            "revision": 1,
            "source_sha256": "a" * 64,
        }
        usage.record_injected(state, [record], session=session, turn="turn-1")

    def test_nfd_target_matches_nfc_stored_source(self):
        nfc_source = unicodedata.normalize("NFC", "notes/kasa-Şule-ölçüm.md")
        nfd_target = unicodedata.normalize("NFD", "notes/kasa-Şule-ölçüm.md")
        self.assertNotEqual(nfc_source, nfd_target)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            self._seed_turn(state, "sess-nfc", "note-nfc", nfc_source)
            result = usage.record_feedback(state, nfd_target, "stale", session="sess-nfc")
        self.assertTrue(result["success"])
        self.assertEqual(result["target"], "note-nfc")
        self.assertEqual(result["verdict"], "stale")
        self.assertEqual(result["feedback"]["stale"], 1)

    def test_nfc_target_matches_nfd_stored_source(self):
        nfd_source = unicodedata.normalize("NFD", "notes/kasa-Şule-ölçüm.md")
        nfc_target = unicodedata.normalize("NFC", "notes/kasa-Şule-ölçüm.md")
        self.assertNotEqual(nfd_source, nfc_target)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            self._seed_turn(state, "sess-nfd", "note-nfd", nfd_source)
            result = usage.record_feedback(state, nfc_target.replace("/", "\\"), "wrong", session="sess-nfd")
        self.assertTrue(result["success"])
        self.assertEqual(result["target"], "note-nfd")
        self.assertEqual(result["verdict"], "wrong")
        self.assertEqual(result["feedback"]["wrong"], 1)


if __name__ == "__main__":
    unittest.main()
