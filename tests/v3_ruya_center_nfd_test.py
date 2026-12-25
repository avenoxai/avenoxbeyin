"""Tests that center._overlap_reason recognizes NFD Turkish revocation markers."""
from pathlib import Path
import sys
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "extras/ruya"))
sys.path.insert(0, str(ROOT / "extras/ruya/research"))
sys.path.insert(0, str(ROOT / "extras/ruya/auto"))

import center


class CenterNfdTest(unittest.TestCase):
    def test_overlap_reason_detects_nfd_markers(self):
        line_nfc = "Eski sentetik plan geçersiz kılındı ve değişti."
        line_nfd = unicodedata.normalize("NFD", line_nfc)
        self.assertNotEqual(line_nfc, line_nfd)
        hits_nfc = [("notes/ornek.md", ("## Plan", line_nfc, ""))]
        hits_nfd = [("notes/ornek.md", ("## Plan", line_nfd, ""))]
        reason_nfc = center._overlap_reason({}, hits_nfc, encoder=None)
        reason_nfd = center._overlap_reason({}, hits_nfd, encoder=None)
        self.assertIn("geçersiz", reason_nfc)
        self.assertIn("değişti", reason_nfc)
        self.assertEqual(reason_nfd, reason_nfc)


if __name__ == "__main__":
    unittest.main()
