"""A checkpoint write never lands in the middle of a line at a pseudo-heading.

`headings()` also breaks lines at U+2028, form feed and the other `str.splitlines()` separators,
while the opening and Markdown read `\\n` lines. A Threads.md next step or a new Last-Session card
must not be inserted at such an offset: that would cut the line and turn its tail into a real
heading (for example a second `## Closed Threads` that hides active topics). Synthetic data only.
"""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "template" / ".claude" / "scripts"))

from beyin_v3_checkpoint import run_checkpoint  # noqa: E402
from beyin_v3_companion import excerpt  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

SEP = " "
SESSION = "123456789012345678901234"


class CheckpointLineSeparatorTest(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="checkpoint-sep-")
        self.addCleanup(shutil.rmtree, self.test_dir, True)
        self.vault = Path(self.test_dir) / "vault"
        self.state = Path(self.test_dir) / "state"
        self.state.mkdir()
        self.comp = self.vault / "🔮 850-Companion"
        self.comp.mkdir(parents=True)
        self.last = self.comp / "Last-Session.md"
        self.threads = self.comp / "Threads.md"
        self.last.write_bytes("# Son oturum\n\n## 2026-11-01 10:00 · eski oturum · 12345678\nEski kart\n".encode())
        self.threads.write_bytes("# Threads\n\n## Active Threads\n### Konu\n- adım\n\n## Closed Threads\n".encode())

    def run_request(self, request):
        sync = SyncEngine(self.vault, self.state)
        sync.sync()
        return run_checkpoint(sync, self.vault, self.state, request, harness="claude", session=SESSION)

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
