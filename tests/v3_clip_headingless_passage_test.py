#!/usr/bin/env python3
"""Long note clipping centers on the matched passage even when the note has no Markdown headings."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3  # noqa: E402


class ClipHeadinglessPassageTest(unittest.TestCase):
    def test_answer_survives_packing_and_rendering_without_headings(self):
        lead = "Routine archival summary about seasonal scheduling and maintenance records. "
        for separator, budget in (("\n\n", 2400), (" ", 1200)):
            with self.subTest(separator=separator):
                text = (lead + separator) * 120 + "KUZEY_PUSULA_9418 stays in strict_mode."
                if separator == " ":
                    text += lead * 60
                note = dict(id="prose", source="notes/prose.md", kind="note", visibility="internal",
                            revision=1, facts={}, supersedes=[], text=text)
                result = beyin_v3.pack_context([note], limit=1, budget_chars=budget, query="KUZEY_PUSULA_9418 strict_mode")
                delivered, = result["records"]
                self.assertTrue(delivered["text_truncated"])
                self.assertIn("KUZEY_PUSULA_9418", delivered["text"])
                self.assertLessEqual(result["used_chars"], budget)
                rendered, _ = beyin_v3.render_context(result, 1800, prefix="CTX ")
                self.assertIn("KUZEY_PUSULA_9418", rendered)
                self.assertLessEqual(len(rendered), 1800)


if __name__ == "__main__":
    unittest.main()
