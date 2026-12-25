import sys
import unicodedata
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_journey as journey


class JourneyStructuralArchiveNfdTests(unittest.TestCase):
    def test_nfd_archive_folder_is_recognized_as_companion_structural(self):
        comp_dirs = {unicodedata.normalize("NFC", "kasa-Şule")}
        source_nfc = unicodedata.normalize("NFC", "kasa-Şule/Arşiv/eski-oturum.md")
        source_nfd = unicodedata.normalize("NFD", "kasa-Şule/Arşiv/eski-oturum.md")
        self.assertNotEqual(source_nfc, source_nfd)
        self.assertTrue(journey._is_companion_structural(source_nfc, comp_dirs))
        self.assertTrue(journey._is_companion_structural(source_nfd, comp_dirs))

    def test_nfc_source_matches_nfd_comp_dir(self):
        comp_dirs = {unicodedata.normalize("NFD", "kasa-Şule")}
        source_nfc = unicodedata.normalize("NFC", "kasa-Şule/Last-Session.md")
        self.assertTrue(journey._is_companion_structural(source_nfc, comp_dirs))

    def test_regular_note_in_nfd_companion_dir_is_not_structural(self):
        comp_dirs = {unicodedata.normalize("NFC", "kasa-Şule")}
        regular_nfd = unicodedata.normalize("NFD", "kasa-Şule/projeler/not.md")
        self.assertFalse(journey._is_companion_structural(regular_nfd, comp_dirs))


if __name__ == "__main__":
    unittest.main()
