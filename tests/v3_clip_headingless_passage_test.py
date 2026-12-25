#!/usr/bin/env python3
"""Long note clipping centers on the matched passage even when the note has no Markdown headings."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3  # noqa: E402


class ClipHeadinglessPassageTest(unittest.TestCase):
    def _record(self, text, rid="prose-log"):
        return {
            "id": rid,
            "source": f"notes/{rid}.md",
            "kind": "note",
            "visibility": "internal",
            "revision": 1,
            "facts": {},
            "supersedes": [],
            "text": text,
        }

    def test_pack_context_keeps_answer_in_long_headingless_note(self):
        paragraphs = [
            f"Paragraph {i}: routine archival summary about seasonal scheduling and maintenance records."
            for i in range(1, 90)
        ]
        paragraphs.append(
            "Final decision: KUZEY_PUSULA_9418 parameter stays pinned to strict_mode until next audit."
        )
        full_text = "\n\n".join(paragraphs)
        rec = self._record(full_text)

        result = beyin_v3.pack_context([rec], limit=1, budget_chars=2400, query="KUZEY_PUSULA_9418 strict_mode")
        delivered = result["records"][0]
        self.assertTrue(delivered.get("text_truncated"))
        self.assertIn("KUZEY_PUSULA_9418", delivered["text"])
        self.assertLessEqual(result["used_chars"], 2400)

        rendered, _ = beyin_v3.render_context(result, 1800, prefix="CTX ")
        self.assertIn("KUZEY_PUSULA_9418", rendered)
        self.assertLessEqual(len(rendered), 1800)

    def test_locate_matching_passage_finds_answer_in_single_long_paragraph(self):
        lead = ("ordinary background narrative without target keywords. " * 120)
        tail = ("trailing context after the actual answer sentence. " * 60)
        text = lead + "UNIQUE_TOKEN_7721 configured inside production pool. " + tail
        span = beyin_v3._locate_matching_passage(text, "UNIQUE_TOKEN_7721 production pool", reach=300)
        self.assertIsNotNone(span)
        start, end, hit = span
        pos = text.index("UNIQUE_TOKEN_7721")
        self.assertLessEqual(start, pos)
        self.assertGreaterEqual(end, pos)
        self.assertLess(abs(hit - pos), 200)

        rec = self._record(text, rid="single-para")
        result = beyin_v3.pack_context([rec], limit=1, budget_chars=1200, query="UNIQUE_TOKEN_7721")
        self.assertIn("UNIQUE_TOKEN_7721", result["records"][0]["text"])
        self.assertLessEqual(result["used_chars"], 1200)

    def test_locate_matching_passage_returns_none_when_no_query_terms_match(self):
        text = "Routine archival notes.\n\nNothing relevant lives in this plain document."
        self.assertIsNone(beyin_v3._locate_matching_passage(text, "NONEXISTENT_XYZ_999"))


if __name__ == "__main__":
    unittest.main()
