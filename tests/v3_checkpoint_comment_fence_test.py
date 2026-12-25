"""Regression tests for comment masking in beyin_v3_checkpoint._left_open."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"))
import beyin_v3_checkpoint as checkpoint  # noqa: E402


class CheckpointCommentFenceTest(unittest.TestCase):
    def test_commented_fence_is_not_reported_open(self):
        for opener, closer in (("<!--", "-->"), ("%%", "%%")):
            for fence in ("```", "~~~"):
                with self.subTest(opener=opener, fence=fence):
                    text = f"{opener}\n{fence}python\nx = 1\n{closer}\n"
                    self.assertEqual(checkpoint._left_open(text), "")
                    self.assertEqual(checkpoint._closed_fence(text.rstrip("\n")), text.rstrip("\n"))

    def test_refuse_open_fence_allows_commented_fence(self):
        above = "### Topic\n<!--\n```\n-->\n- step one\n"
        checkpoint._refuse_open_fence(above, "Topic")
        above_obs = "### Topic\n%%\n~~~\n%%\n- step one\n"
        checkpoint._refuse_open_fence(above_obs, "Topic")

    def test_real_unclosed_fence_is_still_detected(self):
        self.assertEqual(checkpoint._left_open("<!-- comment -->\n```python\nx = 1\n"), "```")
        self.assertEqual(checkpoint._closed_fence("```python\nx = 1"), "```python\nx = 1\n```")
        with self.assertRaises(checkpoint.HiddenThread):
            checkpoint._refuse_open_fence("### Topic\n```python\nx = 1\n", "Topic")

    def test_inline_triple_backtick_line_is_not_an_open_fence(self):
        self.assertEqual(checkpoint._left_open("```code```\n"), "")
        self.assertEqual(checkpoint._closed_fence("```code```"), "```code```")


if __name__ == "__main__":
    unittest.main()
