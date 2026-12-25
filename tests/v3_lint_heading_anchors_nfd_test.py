import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_lint as lint


class LintHeadingAnchorsNfdTests(unittest.TestCase):
    def test_heading_anchors_normalizes_nfd_turkish_headings(self):
        nfd_doc = unicodedata.normalize("NFD", "## İlk Çıktı Özeti\n")
        anchors = lint._heading_anchors(nfd_doc)
        expected_nfc = unicodedata.normalize("NFC", "ilk-çıktı-özeti")
        self.assertIn(expected_nfc, anchors)

    def test_markdown_link_matches_heading_across_nfc_and_nfd(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            target_text = unicodedata.normalize("NFD", "# Not\n\n## İlk Çıktı Özeti\nIcerik.\n")
            source_nfc = unicodedata.normalize("NFC", "# Ana\n\n[git](hedef.md#ilk-çıktı-özeti)\n")
            (vault / "hedef.md").write_text(target_text, encoding="utf-8")
            (vault / "ana.md").write_text(source_nfc, encoding="utf-8")
            report = lint.lint_vault(vault)
            self.assertEqual(report["broken_links"], [])

    def test_nfd_markdown_link_matches_nfc_heading(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            target_text = unicodedata.normalize("NFC", "# Not\n\n## Şablon Değerleri\nIcerik.\n")
            source_nfd = unicodedata.normalize("NFD", "# Ana\n\n[git](hedef.md#şablon-değerleri)\n")
            (vault / "hedef.md").write_text(target_text, encoding="utf-8")
            (vault / "ana.md").write_text(source_nfd, encoding="utf-8")
            report = lint.lint_vault(vault)
            self.assertEqual(report["broken_links"], [])


if __name__ == "__main__":
    unittest.main()
