import sys
import unicodedata
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_source_paths as source_paths


class SourcePathsStampedCopyNfdTests(unittest.TestCase):
    def test_stamped_copy_detects_nfd_turkish_sync_stamps(self):
        nfc_cases = [
            "not (çakışan kopya).md",
            "kasa-Şule (çakışma kopyası).md",
            "rapor (kasa-Şule - çakışan kopya 2026-10-06).md",
            "dükkan (Ece’nin çakışan kopyası).md",
        ]
        for name in nfc_cases:
            nfc = unicodedata.normalize("NFC", name)
            nfd = unicodedata.normalize("NFD", name)
            self.assertNotEqual(nfc, nfd, msg=f"expected distinct NFC/NFD forms for {name!r}")
            with self.subTest(form="NFC", name=nfc):
                self.assertTrue(source_paths.stamped_copy(nfc))
            with self.subTest(form="NFD", name=nfd):
                self.assertTrue(source_paths.stamped_copy(nfd))

    def test_stamped_copy_rejects_ordinary_nfd_note(self):
        name = unicodedata.normalize("NFD", "kasa-Şule toplantı notu.md")
        self.assertFalse(source_paths.stamped_copy(name))


if __name__ == "__main__":
    unittest.main()
