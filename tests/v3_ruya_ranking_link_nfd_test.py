"""NFD/NFC wikilink key normalization tests for extras/ruya/research/ranking.py."""
from __future__ import annotations

from pathlib import Path
import sys
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = ROOT / "extras" / "ruya" / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import ranking  # noqa: E402


class RuyaRankingLinkNfdTest(unittest.TestCase):
    def test_link_key_matches_nfc_wikilink_and_nfd_filename(self) -> None:
        nfc_link = "[[notlar/kasa-Şule Öğle#Başlık|etiket]]"
        nfd_path = unicodedata.normalize("NFD", "notlar/kasa-Şule Öğle.md")
        self.assertNotEqual(
            unicodedata.normalize("NFC", nfd_path),
            nfd_path,
        )
        self.assertEqual(ranking._link_key(nfc_link), ranking._link_key(nfd_path))


if __name__ == "__main__":
    unittest.main()
