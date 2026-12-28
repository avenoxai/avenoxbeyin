"""A checkpoint must not cut a line at a pseudo-heading."""
import unittest
from v3_checkpoint_test import CheckpointFixture, excerpt

SEP = "\u2028"


class CheckpointLineSeparatorTest(CheckpointFixture):
    def run_request(self, request):
        self.sync.sync()
        return self.save(request, harness="claude", session="123456789012345678901234")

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


if __name__ == "__main__":
    unittest.main()
