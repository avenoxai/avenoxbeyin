"""Tests for NFC/NFD Turkish heading matching in checkpoint Threads updates."""
from pathlib import Path
import sys
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "template" / ".claude" / "scripts"))

import beyin_v3_checkpoint as checkpoint


class CheckpointThreadsHeadingNfdTest(unittest.TestCase):
    def test_prepare_threads_matches_nfd_heading_without_duplicate(self):
        nfc_heading = "Türkçe işler"
        nfd_heading = unicodedata.normalize("NFD", nfc_heading)
        self.assertNotEqual(nfc_heading, nfd_heading)
        content = f"# Threads\n\n## Active Threads\n\n### {nfd_heading}\n- İlk adım\n"
        updated, replayed, _ = checkpoint._prepare_threads(
            content,
            [{"heading": nfc_heading, "next_step": "İkinci adım"}],
            "session-nfd-test",
        )
        self.assertFalse(replayed)
        self.assertIsNotNone(updated)
        heading_lines = [
            line.strip()
            for line in updated.splitlines()
            if unicodedata.normalize("NFC", line.strip()) == f"### {nfc_heading}"
        ]
        self.assertEqual(len(heading_lines), 1)
        self.assertIn("- İkinci adım", updated)

    def test_changed_topics_finds_nfd_heading(self):
        nfc_heading = "Türkçe işler"
        nfd_heading = unicodedata.normalize("NFD", nfc_heading)
        content = f"# Threads\n\n## Active Threads\n\n### {nfd_heading}\n- İlk adım\n"
        topics = checkpoint._changed_topics(
            content,
            [{"heading": nfc_heading, "next_step": "İkinci adım"}],
        )
        self.assertEqual(len(topics), 1)
        self.assertIsNotNone(topics[0])
        self.assertIn(nfd_heading, topics[0])

    def test_a_topic_the_old_release_split_in_two_still_takes_steps(self):
        heading = "Şirket"
        nfd = unicodedata.normalize("NFD", heading)
        for closed in ("", "## Kapanan Konular\n\n"):
            with self.subTest(closed=bool(closed)):
                content = f"# Threads\n\n## Aktif Konular\n\n### {heading}\n- yeni\n\n{closed}### {nfd}\n- eski\n"
                steps = [{"heading": heading, "next_step": "sonraki"}, {"heading": "Başka", "next_step": "ayrı"}]
                updated, _, _ = checkpoint._prepare_threads(content, steps, "session-split-test")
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
