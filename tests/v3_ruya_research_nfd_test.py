"""NFD/NFC normalization tests for extras/ruya/research/research.py."""
from __future__ import annotations

from pathlib import Path
import sys
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = ROOT / "extras" / "ruya" / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import research  # noqa: E402


class _FakeState:
    def canonical_event_keys(self, source_ids):
        return frozenset(source_ids)


class RuyaResearchNfdTest(unittest.TestCase):
    def test_normalize_text_and_hash_match_nfc_and_nfd(self) -> None:
        nfc = "Şule   Özet Çağrı"
        nfd = unicodedata.normalize("NFD", nfc)
        self.assertNotEqual(nfc, nfd)
        self.assertEqual(research._normalize_text(nfd), research._normalize_text(nfc))
        self.assertEqual(research._text_hash(nfd), research._text_hash(nfc))

    def test_deduplicate_candidates_rejects_nfd_duplicate_same_author(self) -> None:
        nfc_target = "kasa-Şule özeti"
        nfd_target = unicodedata.normalize("NFD", nfc_target)
        candidates = [
            {
                "candidate_id": "c1",
                "author": "researcher_a",
                "kind": "note",
                "target": nfc_target,
                "source_ids": ["s1"],
                "counter_ids": [],
                "reviewers": ["researcher_b"],
                "status": "accepted",
                "rejection_reasons": [],
                "decision_reasons": [],
            },
            {
                "candidate_id": "c2",
                "author": "researcher_a",
                "kind": "note",
                "target": nfd_target,
                "source_ids": ["s1"],
                "counter_ids": [],
                "reviewers": ["researcher_b"],
                "status": "accepted",
                "rejection_reasons": [],
                "decision_reasons": [],
            },
        ]
        research._deduplicate_candidates(candidates, _FakeState())
        self.assertEqual(candidates[0]["status"], "accepted")
        self.assertEqual(candidates[1]["status"], "rejected")


if __name__ == "__main__":
    unittest.main()
