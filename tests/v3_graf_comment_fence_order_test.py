"""Regression tests for graf_kontrol comment vs. code-span/fence precedence."""

from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import graf_kontrol


class GrafCommentFenceOrderTest(unittest.TestCase):
    def test_percent_markers_inside_inline_code_do_not_swallow_links(self):
        text = "Use `%%` for comments.\n\n[[target]]\n\nAnd `%%` closes them.\n"
        cleaned = graf_kontrol._wikilink_metni(text)
        self.assertIn("[[target]]", cleaned)

    def test_percent_markers_inside_separate_fences_do_not_swallow_links(self):
        text = (
            "```python\n"
            'a = "%%"\n'
            "```\n\n"
            "See [[middle]] and [[missing]].\n\n"
            "```python\n"
            'b = "%%"\n'
            "```\n"
            "After [[after]].\n"
        )
        cleaned = graf_kontrol._wikilink_metni(text)
        links = graf_kontrol.WIKILINK.findall(cleaned)
        self.assertEqual(links, ["middle", "missing", "after"])

    def test_real_obsidian_comments_are_still_stripped(self):
        text = (
            "Before [[live]]\n"
            "%% [[inline-comment]] %%\n"
            "%%\n"
            "[[multi-comment]]\n"
            "```\n"
            "%%\n"
            "After [[tail]]\n"
        )
        cleaned = graf_kontrol._wikilink_metni(text)
        links = graf_kontrol.WIKILINK.findall(cleaned)
        self.assertEqual(links, ["live", "tail"])

    def test_tara_preserves_graph_edges_around_code_percent_tokens(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "source.md").write_text(
                "Syntax `%%` comment.\n\n"
                "Links to [[target]] and [[broken-ref]].\n\n"
                "Closing example `%%`.\n",
                encoding="utf-8",
            )
            (root / "target.md").write_text("body\n", encoding="utf-8")

            total, broken, orphans = graf_kontrol.tara(root)

        self.assertEqual(total, 2)
        self.assertEqual([t for _, t in broken], ["broken-ref"])
        self.assertEqual([str(p) for p in orphans], ["source.md"])


if __name__ == "__main__":
    unittest.main()
