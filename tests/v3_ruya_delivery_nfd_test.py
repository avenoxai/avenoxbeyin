"""Tests that delivery._ruya3_words and _ruya3_conflict match NFD Turkish text."""
from pathlib import Path
import sys
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "extras/ruya/research"))

import delivery


class DeliveryNfdTest(unittest.TestCase):
    def test_ruya3_words_matches_nfd_and_nfc_equivalently(self):
        sample_nfc = "güncel çalışma özeti geçersiz kılındı değişti"
        sample_nfd = unicodedata.normalize("NFD", sample_nfc)
        self.assertNotEqual(sample_nfc, sample_nfd)
        self.assertEqual(delivery._ruya3_words(sample_nfd), delivery._ruya3_words(sample_nfc))

    def test_ruya3_conflict_detects_nfd_override_and_alias(self):
        item = {
            "target": "sentetik proje özeti",
            "action": "güncel raporları kontrol et",
            "names": ["sentetik özeti"],
            "terms": list(delivery._ruya3_words("sentetik proje özeti")),
        }
        line_nfd = unicodedata.normalize("NFD", "Önceki sentetik özeti geçersiz kılındı ve değişti.")
        heading_nfd = unicodedata.normalize("NFD", "## Güncel Çalışma")
        parts = [(heading_nfd, line_nfd, "")]
        self.assertTrue(delivery._ruya3_conflict(item, "notes/kasa-Şule.md", parts, sibling=False))

    def test_ruya3_conflict_detects_nfd_override_without_alias(self):
        item = {
            "target": "sentetik proje özeti",
            "action": "güncel raporları kontrol et",
            "names": ["baska-etiket"],
            "terms": list(delivery._ruya3_words("güncel raporları özeti")),
        }
        line_nfd = unicodedata.normalize("NFD", "Bu raporları artık geçersiz sayıyoruz, değişti.")
        heading_nfd = unicodedata.normalize("NFD", "## Güncel Raporlar")
        parts = [(heading_nfd, line_nfd, "")]
        self.assertTrue(delivery._ruya3_conflict(item, "notes/rapor.md", parts, sibling=False))


if __name__ == "__main__":
    unittest.main()
