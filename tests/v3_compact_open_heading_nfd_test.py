"""Tests for NFC/NFD matching of open-item heading and starter placeholder in companion-compact."""
from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "template" / ".claude" / "scripts"))

import beyin_v3_compact as compact


class CompactOpenHeadingNfdTest(unittest.TestCase):
    def _make_vault(self, root: Path, threads_text: str):
        vault = root / "kasa-Şule"
        companion = vault / "Companion"
        companion.mkdir(parents=True)
        (companion / "Threads.md").write_text(threads_text, encoding="utf-8")
        return vault, companion

    def test_nfd_open_heading_is_reused_without_duplicate(self):
        nfd_heading = unicodedata.normalize("NFD", compact.OPEN_HEADING)
        self.assertNotEqual(nfd_heading, compact.OPEN_HEADING)
        initial = (
            "# Threads\n\n"
            "## Active Threads\n\n"
            f"{nfd_heading}\n"
            "- Açık: eski iş (kart: Önceki; arşiv: `Companion/Arşiv/Last-Session-2026-12.md`)\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            vault, companion = self._make_vault(Path(tmp).resolve(), initial)
            added = compact._carry_open_items(
                companion,
                vault,
                [("## 2026-12-25 10:00 · Yeni · abcd1234", "yeni iş")],
                "Companion/Arşiv/Last-Session-2026-12.md",
            )
            self.assertEqual(added, 1)
            result = (companion / "Threads.md").read_text(encoding="utf-8")
            heading_lines = [
                line for line in result.splitlines()
                if unicodedata.normalize("NFC", line.strip()) == compact.OPEN_HEADING
            ]
            self.assertEqual(len(heading_lines), 1)
            self.assertIn("- Açık: yeni iş", result)

    def test_nfd_empty_placeholder_is_replaced(self):
        nfd_placeholder = unicodedata.normalize("NFD", "Henüz açık bir konu kaydedilmedi.")
        self.assertNotEqual(nfd_placeholder, "Henüz açık bir konu kaydedilmedi.")
        initial = f"# Threads\n\n## Active Threads\n\n{nfd_placeholder}\n"
        with tempfile.TemporaryDirectory() as tmp:
            vault, companion = self._make_vault(Path(tmp).resolve(), initial)
            added = compact._carry_open_items(
                companion,
                vault,
                [("## 2026-12-25 10:00 · Yeni · abcd1234", "yeni iş")],
                "Companion/Arşiv/Last-Session-2026-12.md",
            )
            self.assertEqual(added, 1)
            result = (companion / "Threads.md").read_text(encoding="utf-8")
            self.assertNotIn(nfd_placeholder, result)
            self.assertIn(compact.OPEN_HEADING, result)
            self.assertIn("- Açık: yeni iş", result)


if __name__ == "__main__":
    unittest.main()
