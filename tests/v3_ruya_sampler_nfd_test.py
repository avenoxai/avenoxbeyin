"""NFD/NFC Turkish normalization tests for extras/ruya/research/sampler.py."""
from __future__ import annotations

from pathlib import Path
import sys
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = ROOT / "extras" / "ruya" / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import sampler  # noqa: E402


class RuyaSamplerNfdTest(unittest.TestCase):
    def test_tr_lower_normalizes_nfd_dotted_i_and_turkish_marks(self) -> None:
        nfc = "İstanbul Şule Çağrı Öğle Ücret"
        nfd = unicodedata.normalize("NFD", nfc)
        self.assertNotEqual(nfc, nfd)
        self.assertEqual(sampler._tr_lower(nfd), sampler._tr_lower(nfc))
        self.assertEqual(sampler._tr_lower(nfd), "istanbul şule çağrı öğle ücret")

    def test_normalize_paragraph_preserves_nfd_turkish_words(self) -> None:
        nfc = "Şule'nin özeti güçlü ölçüm içerir"
        nfd = unicodedata.normalize("NFD", nfc)
        norm_nfc, words_nfc = sampler._normalize_paragraph(nfc)
        norm_nfd, words_nfd = sampler._normalize_paragraph(nfd)
        self.assertEqual(norm_nfd, norm_nfc)
        self.assertEqual(words_nfd, words_nfc)
        self.assertIn("şule", words_nfd)
        self.assertIn("özeti", words_nfd)
        self.assertIn("güçlü", words_nfd)
        self.assertIn("ölçüm", words_nfd)


if __name__ == "__main__":
    unittest.main()
