"""_gitattributes_summary recognizes combined attributes and quoted patterns."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_devices as devices


class GitattributesRulesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="beyin-gitattr-rules-")).resolve()
        self.vault = self.tmp / "kasa-a"
        self.vault.mkdir()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _summary(self, content):
        (self.vault / ".gitattributes").write_text(content, encoding="utf-8")
        return devices._gitattributes_summary(self.vault)

    def test_combined_attributes_with_merge_union_are_recognized(self):
        summary = self._summary(
            "receipts/** -text\n"
            '"**/Arşiv/*.md" -text\n'
            "**/Last-Session.md text merge=union\n"
            "**/Journal.md merge=union -text\n"
            "**/Kararlar.md text eol=lf merge=union\n"
        )
        self.assertEqual(summary["missing_union_rules"], [])
        self.assertTrue(summary["receipts_no_text"])
        self.assertTrue(summary["archive_no_text"])
        self.assertFalse(summary["archive_union_conflict"])

    def test_quoted_receipts_and_union_patterns_are_recognized(self):
        summary = self._summary(
            '"receipts/**" -text\n'
            '"**/Arşiv/*.md" -text\n'
            '"**/Last-Session.md" merge=union\n'
            '"**/Journal.md" merge=union\n'
            '"**/Kararlar.md" merge=union\n'
        )
        self.assertTrue(summary["receipts_no_text"])
        self.assertTrue(summary["archive_no_text"])
        self.assertEqual(summary["missing_union_rules"], [])

    def test_comments_and_other_merge_drivers_do_not_satisfy_rules(self):
        summary = self._summary(
            "# receipts/** -text\n"
            "# **/Last-Session.md merge=union\n"
            "**/Journal.md merge=binary\n"
            "**/Kararlar.md -merge\n"
        )
        self.assertFalse(summary["receipts_no_text"])
        self.assertEqual(
            summary["missing_union_rules"],
            [
                "**/Last-Session.md merge=union",
                "**/Journal.md merge=union",
                "**/Kararlar.md merge=union",
            ],
        )

    def test_a_merge_attribute_switched_off_again_is_missing(self):
        for later in (" -merge\n", " binary\n", "\n**/Journal.md merge=ours\n"):
            with self.subTest(later=later):
                summary = self._summary("**/Journal.md merge=union" + later)
                self.assertIn("**/Journal.md merge=union", summary["missing_union_rules"])
                archive = self._summary("**/Arşiv/*.md merge=union" + later.replace("Journal", "Arşiv/*"))
                self.assertFalse(archive["archive_union_conflict"])


if __name__ == "__main__":
    unittest.main()
