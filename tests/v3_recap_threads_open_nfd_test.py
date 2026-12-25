"""Regression tests for macOS NFD Turkish text in recap._collect_thread_nexts()."""
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_recap as recap


class RecapThreadsOpenNfdTest(unittest.TestCase):
    def _make_vault(self, tmpdir: str, text: str) -> tuple[Path, Path]:
        vault = Path(tmpdir).resolve() / 'kasa-Şule'
        state = Path(tmpdir).resolve() / 'state'
        comp = vault / 'Companion'
        comp.mkdir(parents=True)
        state.mkdir(parents=True)
        (comp / 'Core.md').write_text('# Core\n', encoding='utf-8')
        (comp / 'Threads.md').write_text(text, encoding='utf-8')
        return vault, state

    def test_nfd_open_item_line_is_collected(self):
        nfd = lambda s: unicodedata.normalize('NFD', s)
        threads = (
            f"### {nfd('Görev Özeti')}\n"
            f"- **{nfd('Açık iş')}:** {nfd('Örnek çıktı kontrolü')}\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = self._make_vault(tmp, threads)
            items, unavailable = recap._collect_thread_nexts(vault, state)
            self.assertFalse(unavailable)
            self.assertEqual(len(items), 1)
            self.assertTrue(items[0].get('open'))
            self.assertEqual(unicodedata.normalize('NFC', items[0]['topic']), 'Görev Özeti')

    def test_nfd_carried_heading_and_open_items_are_collected(self):
        nfd = lambda s: unicodedata.normalize('NFD', s)
        carried_nfd = nfd("Last-Session'dan taşınan açık işler")
        threads = (
            f"### {carried_nfd}\n"
            f"- **{nfd('Açık iş')}:** {nfd('Çözüm doğrulama')} (kart: 2026-12-25)\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = self._make_vault(tmp, threads)
            items, unavailable = recap._collect_thread_nexts(vault, state)
            self.assertFalse(unavailable)
            self.assertEqual(len(items), 1)
            self.assertTrue(items[0].get('carried'))
            self.assertEqual(unicodedata.normalize('NFC', items[0]['next']), 'Çözüm doğrulama')


if __name__ == '__main__':
    unittest.main()
