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

    def test_knowledge_freshness_skips_redirected_root_and_subdir(self):
        from v3_transaction_root_test import link_directory
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            outside = base / "outside"
            outside.mkdir()
            secret = outside / "secret.md"
            secret.write_text("---\nupdated: 2026-12-20\n---\n# External Secret\n", encoding="utf-8")

            root_vault = base / "root-vault"
            root_vault.mkdir()
            if not link_directory(outside, root_vault / "knowledge"):
                self.skipTest("directory links unavailable")
            report = knowledge_freshness(root_vault, None)
            self.assertIsNone(report["latest_source"])
            self.assertIsNone(report["last_distilled_at"])

            sub_vault = base / "sub-vault"
            (sub_vault / "knowledge").mkdir(parents=True)
            if not link_directory(outside, sub_vault / "knowledge" / "sub"):
                self.skipTest("directory links unavailable")
            report = knowledge_freshness(sub_vault, None)
            self.assertIsNone(report["latest_source"])
            self.assertIsNone(report["last_distilled_at"])


if __name__ == "__main__":
    unittest.main()
