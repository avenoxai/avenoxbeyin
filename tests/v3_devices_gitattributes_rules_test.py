"""_gitattributes_summary recognizes combined attributes and quoted patterns."""
from v3_devices_test import Base, devices

class GitattributesRulesTest(Base):
    def setUp(self):
        super().setUp()
        self.vault, _ = self.machine()
    def _summary(self, content):
        (self.vault / ".gitattributes").write_text(content, encoding="utf-8")
        return devices._gitattributes_summary(self.vault)

    def test_combined_and_quoted_attributes(self):
        content = ('"receipts/**" -text\n"**/Arşiv/*.md" -text\n"**/Last-Session.md" text merge=union\n'
                   '**/Journal.md merge=union -text\n**/Kararlar.md text eol=lf merge=union\n')
        summary = self._summary(content)
        self.assertEqual(summary['missing_union_rules'], [])
        self.assertTrue(summary['receipts_no_text'] and summary['archive_no_text'])
        self.assertFalse(summary['archive_union_conflict'])
    def test_comments_and_other_merge_drivers_do_not_satisfy_rules(self):
        summary = self._summary(
            "# receipts/** -text\n"
            "# **/Last-Session.md merge=union\n"
            "**/Journal.md merge=binary\n" "**/Kararlar.md -merge\n")
        self.assertFalse(summary["receipts_no_text"])
        self.assertEqual(summary["missing_union_rules"], ["**/Last-Session.md merge=union",
                "**/Journal.md merge=union", "**/Kararlar.md merge=union"])
    def test_a_merge_attribute_switched_off_again_is_missing(self):
        for later in (" -merge\n", " binary\n", "\n**/Journal.md merge=ours\n"):
            with self.subTest(later=later):
                summary = self._summary("**/Journal.md merge=union" + later)
                self.assertIn("**/Journal.md merge=union", summary["missing_union_rules"])
                archive = self._summary("**/Arşiv/*.md merge=union" + later.replace("Journal", "Arşiv/*"))
                self.assertFalse(archive["archive_union_conflict"])
