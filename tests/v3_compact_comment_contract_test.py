"""Regression tests for HTML and Obsidian comment masking in beyin_v3_compact."""
from datetime import datetime
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"))
import beyin_v3_compact as compact  # noqa: E402


class CompactCommentContractTest(unittest.TestCase):
    def test_commented_fences_do_not_swallow_following_cards(self):
        for opener, closer in (("<!--", "-->"), ("%%", "%%")):
            for fence in ("```", "~~~"):
                with self.subTest(opener=opener, fence=fence):
                    lines = [
                        "# Last Session\n",
                        "\n",
                        f"{opener}\n",
                        f"{fence}md\n",
                        f"{closer}\n",
                        "\n",
                        "## 2026-10-01 · real card · abcd1234\n",
                        "body\n",
                    ]
                    entries = [b for b in compact.blocks(lines, "Last-Session.md") if b["kind"] == "entry"]
                    self.assertEqual(len(entries), 1)
                    self.assertEqual(entries[0]["key"], ("2026-10-01", ""))
                    self.assertEqual(entries[0]["start"], 6)

    def test_commented_out_cards_are_not_entries(self):
        lines = [
            "# Last Session\n",
            "\n",
            "<!--\n",
            "## 2026-09-01 · commented html · 11111111\n",
            "old\n",
            "-->\n",
            "%%\n",
            "## 2026-09-02 · commented obsidian · 22222222\n",
            "old\n",
            "%%\n",
            "## 2026-10-01 · real card · abcd1234\n",
            "live\n",
        ]
        entries = [b for b in compact.blocks(lines, "Last-Session.md") if b["kind"] == "entry"]
        self.assertEqual([e["key"] for e in entries], [("2026-10-01", "")])

    def test_decisions_and_open_items_skip_comments_and_commented_fences(self):
        text = (
            "## 2026-10-01 · old card · abcd1234\n"
            "<!--\n"
            "- **Karar:** hidden html decision\n"
            "- **Açık:** hidden html open\n"
            "```\n"
            "-->\n"
            "%%\n"
            "- **Karar:** hidden obsidian decision\n"
            "- **Açık:** hidden obsidian open\n"
            "~~~\n"
            "%%\n"
            "- **Karar:** live decision\n"
            "- **Açık:** live open\n"
        )
        moved = range(len(text.splitlines()))
        decs = compact.decisions(text, moved)
        opens = compact.open_items(text, moved, datetime(2026, 10, 2))
        self.assertEqual(decs, [("## 2026-10-01 · old card · abcd1234", "- **Karar:** live decision")])
        self.assertEqual(opens, [("## 2026-10-01 · old card · abcd1234", "live open")])

    def test_commented_topic_field_does_not_demote_live_field(self):
        lines = [
            "# Threads\n",
            "\n",
            "## Active Threads\n",
            "### Alpha\n",
            "<!--\n",
            "**Sonraki adım:** old commented step\n",
            "-->\n",
            "\n",
            "**Sonraki adım:** real live step\n",
        ]
        fields = compact._topic_fields(lines, 0)
        self.assertEqual(fields, {8})

    def test_checkpoint_card_delimiters_preserved_and_commented_fence_ignored(self):
        owner = "a" * 64
        rev = "b" * 64
        lines = [
            "# Last Session\n",
            "<!--\n",
            "```\n",
            "-->\n",
            f"## 2026-10-01 10:00 · live · 12345678 <!-- beyin-checkpoint:{owner}:{rev} -->\n",
            "body\n",
            f"<!-- /beyin-checkpoint:{owner} -->\n",
        ]
        ranges = compact._checkpoint_ranges(lines, 0)
        self.assertIn(4, ranges)
        self.assertEqual(ranges[4][0], 6)
        self.assertEqual(ranges[4][2], owner)


if __name__ == "__main__":
    unittest.main()
