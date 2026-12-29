"""A checkpoint must not cut a line at a pseudo-heading."""
import unittest
from v3_checkpoint_test import CheckpointFixture, excerpt
from beyin_v3_companion import headings

SEP = "\u2028"


class CheckpointLineSeparatorTest(CheckpointFixture):
    def run_request(self, request, session="123456789012345678901234"):
        self.sync.sync()
        return self.save(request, harness="claude", session=session)

    def test_next_step_does_not_promote_a_pseudo_closed_heading(self):
        self.threads.write_bytes(("# Threads\n\n## Active Threads\n### Konu\n- eski adım" + SEP
                                  + "## Closed Threads kuyruk\n\n### USERTOPIC\n**Durum:** sürüyor.\n\n"
                                  "## Closed Threads\n").encode())
        result = self.run_request({"threads": [{"heading": "Konu", "next_step": "yeni adım"}]})
        self.assertIn("threads", result["steps"])
        text = self.threads.read_bytes().decode("utf-8")
        self.assertIn("- eski adım" + SEP + "## Closed Threads kuyruk\n- yeni adım\n", text)
        self.assertEqual([line for line in text.split("\n") if line.startswith("## Closed")], ["## Closed Threads"])
        self.assertIn("USERTOPIC", excerpt("Threads.md", text))

    def test_next_step_does_not_attach_to_a_pseudo_topic_heading(self):
        self.threads.write_bytes(("# Threads\n\n## Active Threads\n### Diğer\n- not" + SEP + "### Konu\n\n"
                                  "### Sonraki\n- iş\n\n## Closed Threads\n").encode())
        self.run_request({"threads": [{"heading": "Konu", "next_step": "yeni adım"}]})
        text = self.threads.read_bytes().decode("utf-8")
        self.assertIn("- not" + SEP + "### Konu\n\n### Sonraki\n", text, "the pseudo line stays whole")
        self.assertIn("\n### Konu\n- yeni adım\n", text)

    def test_new_card_is_not_inserted_at_a_pseudo_heading_in_the_preamble(self):
        self.last.write_bytes(("# Son oturum\nönsöz" + SEP + "## Sahte başlık\n\n"
                               "## 2026-11-01 10:00 · eski oturum · 12345678\nEski kart\n").encode())
        self.run_request({"card": {"label": "yeni oturum", "body": "Yeni gövde."}})
        text = self.last.read_bytes().decode("utf-8")
        self.assertIn("önsöz" + SEP + "## Sahte başlık\n", text)
        self.assertNotIn("\n## Sahte", text)
        self.assertLess(text.index("Yeni gövde."), text.index("Eski kart"))

    def test_card_with_unicode_line_separator_before_fence_does_not_inject_unclosed_fence(self):
        self.last.write_bytes(("# Son oturum\n\n## 2026-11-01 10:00 · eski oturum · 12345678\n"
                               "Eski kart\n\n## Önceki oturumlar\n- ozet\n").encode())
        self.run_request({"card": {"label": "yeni oturum", "body": "satir" + SEP + "```python"}})
        text = self.last.read_bytes().decode("utf-8")
        self.assertIn("satir" + SEP + "```python\n", text)
        self.assertNotIn("\n```\n", text)
        self.assertEqual(len(headings(text, 2, lf_only=True)), 3)
        self.assertEqual(len(headings(text, 2)), 3)
        shown = excerpt("Last-Session.md", text)
        self.assertIn("Eski kart", shown)
        # excerpt() strips "## Önceki oturumlar" when the heading is visible (not swallowed by a fence).
        self.assertNotIn("## Önceki oturumlar", shown)
        self.assertIn("## Önceki oturumlar", text)

    def test_threads_with_unicode_line_separator_before_fence_is_not_refused(self):
        self.threads.write_bytes(("# Threads\n\n## Active Threads\n### Konu\n- not" + SEP
                                  + "```python\n\n## Closed Threads\n").encode())
        result = self.run_request({"threads": [{"heading": "Konu", "next_step": "yeni adım"}]})
        self.assertIn("threads", result["steps"])
        text = self.threads.read_bytes().decode("utf-8")
        self.assertIn("- yeni adım\n", text)

    def test_a_fence_behind_a_line_separator_does_not_hide_the_topics_below_it(self):
        for newline in ("\n", "\r\n"):
            for sep in (SEP, "\x0c", "\x85"):
                with self.subTest(newline=newline, sep=sep):
                    self.threads.write_bytes(("# Threads\n\n## Active Threads\n### Konu\n- not" + sep + "```python\n\n"
                                              "### Alt\n- alt iş\n\n## Closed Threads\n### Bitti\n- biten iş\n")
                                             .replace("\n", newline).encode())
                    self.run_request({"threads": [{"heading": "Konu", "next_step": "bir adım"},
                                                  {"heading": "Alt", "next_step": "iki adım"}]}, session=repr(newline + sep))
                    text = self.threads.read_bytes().decode("utf-8")
                    self.assertIn(f"```python{newline}- bir adım{newline}", text)
                    self.assertEqual(text.count("### Alt"), 1)
                    self.assertLess(text.index("- iki adım"), text.index("## Closed Threads"))
                    self.assertNotIn("biten iş", excerpt("Threads.md", text))


if __name__ == "__main__":
    unittest.main()
