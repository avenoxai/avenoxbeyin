import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3_projections import is_distilled_note, knowledge_freshness


class FreshnessArchiveSkipTest(unittest.TestCase):
    def test_knowledge_freshness_skips_archive_and_hidden_subdirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            now = time.time()
            active = vault / "knowledge" / "concepts" / "gercek.md"
            active.parent.mkdir(parents=True)
            active.write_text("# Gercek kavram\n", encoding="utf-8")
            os.utime(active, (now - 30 * 86400,) * 2)

            for rel in (
                "knowledge/Arşiv/eski.md",
                "knowledge/Archive/old.md",
                "500-Knowledge/📦 900-Arşiv/eski.md",
                "knowledge/.trash/silinen.md",
                "knowledge/.draft.md",
            ):
                p = vault / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("# Eski\n", encoding="utf-8")
                os.utime(p, (now - 60,) * 2)
                self.assertFalse(is_distilled_note(rel), rel)

            report = knowledge_freshness(vault, None, now=now)
            self.assertEqual(report["latest_source"], "knowledge/concepts/gercek.md")
            self.assertEqual(report["days_ago"], 30)

    def test_note_named_archive_outside_archive_dir_still_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            now = time.time()
            note = vault / "knowledge" / "concepts" / "archive-strategy.md"
            note.parent.mkdir(parents=True)
            note.write_text("# Archive Strategy\n", encoding="utf-8")
            os.utime(note, (now - 2 * 86400,) * 2)

            self.assertTrue(is_distilled_note("knowledge/concepts/archive-strategy.md"))
            report = knowledge_freshness(vault, None, now=now)
            self.assertEqual(report["latest_source"], "knowledge/concepts/archive-strategy.md")
            self.assertEqual(report["days_ago"], 2)


if __name__ == "__main__":
    unittest.main()
