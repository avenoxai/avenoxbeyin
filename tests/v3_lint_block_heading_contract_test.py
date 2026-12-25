"""Regression tests for beyin_v3_lint block-reference and ATX closing-hash handling."""

from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_lint as lint


class LintBlockHeadingContractTest(unittest.TestCase):
    def test_extract_wikilinks_strips_block_references(self):
        links = lint.extract_wikilinks(
            "[[note^blk1]] [[note^blk2|alias]] [[note#Section^blk3]] [[#^selfblk]] [[note#^blk4]]"
        )
        self.assertEqual(
            [(l["file_target"], l["heading"], l["display"]) for l in links],
            [
                ("note", "^blk1", None),
                ("note", "^blk2", "alias"),
                ("note", "Section", None),
                ("", "^selfblk", None),
                ("note", "^blk4", None),
            ],
        )

    def test_lint_vault_accepts_block_references_and_records_graph_edge(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.md").write_text(
                "[[b^blk1]] [[b^blk1|label]] [[b#Section^blk1]] [[b#^blk1]]\n",
                encoding="utf-8",
            )
            (root / "b.md").write_text(
                "## Section\n\nParagraph text ^blk1\n",
                encoding="utf-8",
            )

            report = lint.lint_vault(root)

        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["broken_links"], [])
        self.assertEqual(report["orphan_count"], 0)
        self.assertNotIn("b.md", report["unlinked"])

    def test_lint_vault_still_flags_missing_block_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.md").write_text("[[b^missing]]\n", encoding="utf-8")
            (root / "b.md").write_text("Paragraph text ^blk1\n", encoding="utf-8")

            report = lint.lint_vault(root)

        self.assertEqual(report["status"], "issues_found")
        self.assertEqual(len(report["broken_links"]), 1)
        self.assertEqual(report["broken_links"][0]["target"], "b")

    def test_headings_preserve_literal_hash_when_not_preceded_by_space(self):
        headings = lint._headings("## C#\n\n## Normal ###\n")
        self.assertIn("c#", headings)
        self.assertIn("normal", headings)

    def test_lint_vault_matches_heading_ending_with_hash_and_closing_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.md").write_text("[[b#C#]] and [[b#Normal]]\n", encoding="utf-8")
            (root / "b.md").write_text("## C#\n\n## Normal ###\n", encoding="utf-8")

            report = lint.lint_vault(root)

        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["broken_links"], [])


if __name__ == "__main__":
    unittest.main()
