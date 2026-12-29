"""Tests for NFC/NFD Turkish heading matching in checkpoint Threads updates."""
from pathlib import Path
import sys
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "template" / ".claude" / "scripts"))

import beyin_v3_checkpoint as checkpoint


class CheckpointThreadsHeadingNfdTest(unittest.TestCase):
    def test_edit_finds_the_existing_nfd_topic_and_keeps_its_spelling(self):
        heading = "Türkçe işler"
        nfd = unicodedata.normalize("NFD", heading)
        content = f"# Threads\n\n## Active Threads\n\n### {nfd}\n- İlk adım\n"
        steps = [{"heading": heading, "next_step": "İkinci adım"}]
        updated, _, replayed, _ = checkpoint._prepare_threads(content, steps, "session-nfd-test")
        self.assertFalse(replayed)
        self.assertEqual(updated.count("### "), 1)
        self.assertIn(f"### {nfd}\n- İlk adım\n- İkinci adım", updated)
        topic, = checkpoint._changed_topics(content, steps)
        self.assertIn(nfd, topic)

    def test_a_topic_the_old_release_split_in_two_still_takes_steps(self):
        heading = "Şirket"
        nfd = unicodedata.normalize("NFD", heading)
        for closed in ("", "## Kapanan Konular\n\n"):
            with self.subTest(closed=bool(closed)):
                content = f"# Threads\n\n## Aktif Konular\n\n### {heading}\n- yeni\n\n{closed}### {nfd}\n- eski\n"
                steps = [{"heading": heading, "next_step": "sonraki"}, {"heading": "Başka", "next_step": "ayrı"}]
                updated, *_ = checkpoint._prepare_threads(content, steps, "session-split-test")
                self.assertIn(f"### {heading}\n- yeni\n- sonraki\n", updated)
                self.assertIn(f"### {nfd}\n- eski\n", updated)
                self.assertIn("### Başka\n- ayrı\n", updated)
                self.assertIn("- yeni", checkpoint._changed_topics(content, steps)[0])

    def test_an_exact_closed_topic_is_not_opened_by_its_other_spelling(self):
        heading = "Şirket"
        nfd = unicodedata.normalize("NFD", heading)
        content = f"# Threads\n\n## Aktif Konular\n\n### {nfd}\n- a\n\n## Kapanan Konular\n\n### {heading}\n- b\n"
        with self.assertRaises(checkpoint.HiddenThread):
            checkpoint._prepare_threads(content, [{"heading": heading, "next_step": "c"}], "session-closed-test")


if __name__ == "__main__":
    unittest.main()
