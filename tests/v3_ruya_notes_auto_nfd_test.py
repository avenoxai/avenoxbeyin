"""Tests that notes_auto._terms normalizes NFD Turkish text before tokenizing."""
from pathlib import Path
import sys
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "extras/ruya/auto"))

import notes_auto


class NotesAutoNfdTest(unittest.TestCase):
    def test_terms_matches_nfd_and_nfc_equivalently(self):
        sample_nfc = "güncel çalışma şeklinde önceki görev özeti"
        sample_nfd = unicodedata.normalize("NFD", sample_nfc)
        self.assertNotEqual(sample_nfc, sample_nfd)
        self.assertEqual(notes_auto._terms(sample_nfd), notes_auto._terms(sample_nfc))

    def test_terms_filters_nfd_stopwords(self):
        stop_nfd = unicodedata.normalize("NFD", "şekilde önceki şimdi")
        self.assertEqual(notes_auto._terms(stop_nfd), set())


if __name__ == "__main__":
    unittest.main()
