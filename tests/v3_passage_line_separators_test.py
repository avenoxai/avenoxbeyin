import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_passage as passage


class PassageLineSeparatorsTest(unittest.TestCase):
    def test_unicode_line_separators_do_not_inject_fake_headings(self):
        text = (
            "## Alpha\r\n"
            "Before\u2028# Fake LS Heading\r\n"
            "Middle\u2029## Fake PS Heading\r\n"
            "Form\x0c### Fake FF Heading\r\n"
            "Tab\x0b# Fake VT Heading\r\n"
            "Nel\x85# Fake NEL Heading\r\n"
            "Sep\x1c# Fake FS Heading\x1d# Fake GS Heading\x1e# Fake RS Heading\r\n\r\n"
            "## Beta\r\n"
            "Real beta body.\r\n"
        )
        blocks = passage.split_blocks(text)
        heads = [head for head, _s, _e in blocks]
        self.assertEqual(heads, ["Alpha", "Beta"])
        self.assertEqual(text[blocks[1][1]:blocks[1][2]], "Real beta body.")

    def test_unicode_line_separators_do_not_open_fake_fences(self):
        text = (
            "## Notes\n"
            "Copied text\u2028```\n"
            "More details inside the same section.\n\n"
            "## Release\n"
            "Ship after verification passes.\n"
        )
        blocks = passage.split_blocks(text)
        heads = [head for head, _s, _e in blocks]
        self.assertEqual(heads, ["Notes", "Release"])
        self.assertEqual(text[blocks[1][1]:blocks[1][2]], "Ship after verification passes.")

    def test_cr_lf_crlf_and_bom_keep_verbatim_offsets(self):
        text = "\ufeff## Start\r\nLine one\rLine two\n\n## End\r\nDone with\u2028separator."
        blocks = passage.split_blocks(text)
        self.assertEqual([h for h, _s, _e in blocks], ["Start", "End"])
        self.assertEqual(text[blocks[0][1]:blocks[0][2]], "Line one\rLine two")
        self.assertEqual(text[blocks[1][1]:blocks[1][2]], "Done with\u2028separator.")

    def test_empty_text_returns_no_blocks(self):
        self.assertEqual(passage.split_blocks(""), [])

    def test_passages_preserves_heading_paths_across_line_separators(self):
        text = (
            "## Overview\n"
            "Summary\u2028# Spurious Title\n\n"
            "## Deployment\n"
            "Roll out gradually by region.\n"
        )
        record = {
            "id": "note-sep-1",
            "revision": 1,
            "source": "docs/ops.md",
            "source_sha256": "abc123",
            "title": "Ops",
            "text": text,
        }
        items = passage._passages(record)
        self.assertEqual([item[0] for item in items], ["Overview", "Deployment"])
        self.assertEqual(text[items[1][1]:items[1][2]], "Roll out gradually by region.")


if __name__ == "__main__":
    unittest.main()
