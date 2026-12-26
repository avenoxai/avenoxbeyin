"""_gitattributes_summary applies Git's last-attribute-wins rule to receipts and archive rules."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_devices as devices


class GitattributesPrecedenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="beyin-gitattr-prec-")).resolve()
        self.vault = self.tmp / "kasa-a"
        self.vault.mkdir()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _summary(self, content):
        (self.vault / ".gitattributes").write_text(content, encoding="utf-8")
        return devices._gitattributes_summary(self.vault)

    def test_archive_merge_union_cleared_by_later_token_or_line(self):
        for content in (
            '"**/Arşiv/*.md" merge=union -merge\n',
            '"**/Arşiv/*.md" merge=union merge=text\n',
            '"**/Arşiv/*.md" merge=union binary\n',
            '"**/Arşiv/*.md" merge=union\n"**/Arşiv/*.md" -merge\n',
            '"**/Arşiv/*.md" merge=union\n"**/Arşiv/*.md" !merge\n',
            '"**/Arşiv/*.md" merge=union\n"**/Arşiv/*.md" binary\n',
        ):
            with self.subTest(content=content):
                summary = self._summary(content)
                self.assertFalse(summary["archive_union_conflict"])

    def test_archive_merge_union_restored_after_clear_still_warns(self):
        summary = self._summary(
            '"**/Arşiv/*.md" merge=union\n'
            '"**/Arşiv/*.md" -merge\n'
            '"**/Arşiv/*.md" merge=union\n'
        )
        self.assertTrue(summary["archive_union_conflict"])

    def test_receipts_and_archive_text_re_enabled_are_not_sticky(self):
        summary = self._summary(
            "receipts/** -text\n"
            "receipts/** text\n"
            '"**/Arşiv/*.md" -text\n'
            '"**/Arşiv/*.md" text\n'
        )
        self.assertFalse(summary["receipts_no_text"])
        self.assertFalse(summary["archive_no_text"])

    def test_receipts_eol_lf_cleared_by_unset_eol_or_binary(self):
        for content in (
            "receipts/** eol=lf -eol\n",
            "receipts/** eol=lf !eol\n",
            "receipts/** eol=lf\nreceipts/** -eol\n",
            "receipts/** eol=lf\nreceipts/** eol=crlf\n",
            "receipts/** -text\nreceipts/** !text\n",
        ):
            with self.subTest(content=content):
                summary = self._summary(content)
                self.assertFalse(summary["receipts_no_text"])

    def test_binary_keeps_archive_and_receipts_no_text(self):
        summary = self._summary(
            "receipts/** -text\n"
            "receipts/** binary\n"
            '"**/Arşiv/*.md" -text\n'
            '"**/Arşiv/*.md" binary\n'
        )
        self.assertTrue(summary["receipts_no_text"])
        self.assertTrue(summary["archive_no_text"])


if __name__ == "__main__":
    unittest.main()
