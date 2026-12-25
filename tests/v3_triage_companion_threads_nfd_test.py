"""Regression tests for macOS NFD Turkish headings in triage.scan_companion()."""
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_triage as triage


class TriageCompanionThreadsNfdTest(unittest.TestCase):
    def _make_vault(self, tmpdir: str, threads_text: str) -> Path:
        vault = Path(tmpdir) / 'kasa-Şule'
        comp = vault / 'Companion'
        comp.mkdir(parents=True)
        (comp / 'Core.md').write_text('# Core\n', encoding='utf-8')
        (comp / 'Threads.md').write_text(threads_text, encoding='utf-8')
        return vault

    def test_nfd_active_and_archived_sections(self):
        nfd = lambda s: unicodedata.normalize('NFD', s)
        threads = (
            f"## {nfd('Açık Konular')}\n"
            f"### {nfd('İlk Aktif Konu')}\n"
            "- durum: aktif\n\n"
            f"## {nfd('Arşiv')}\n"
            f"### {nfd('Eski Arşiv Konusu')}\n"
            "- durum: kapali\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            vault = self._make_vault(tmp, threads)
            info = triage.scan_companion(vault)
            self.assertEqual(info['active_threads'], 1)

    def test_nfd_closed_section_without_active_header(self):
        nfd = lambda s: unicodedata.normalize('NFD', s)
        threads = (
            f"### {nfd('Çalışan Konu')}\n"
            "- devam ediyor\n\n"
            f"## {nfd('Önceki Konular')}\n"
            f"### {nfd('Kapanmış Konu')}\n"
            "- bitti\n\n"
            f"## {nfd('Arşiv')}\n"
            f"### {nfd('Eski Kayıt')}\n"
            "- kapali\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            vault = self._make_vault(tmp, threads)
            info = triage.scan_companion(vault)
            self.assertEqual(info['active_threads'], 1)

    def test_nfc_sections_unchanged(self):
        threads = (
            "## Açık Konular\n"
            "### Birinci Konu\n"
            "### İkinci Konu\n\n"
            "## Arşiv\n"
            "### Eski Konu\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            vault = self._make_vault(tmp, threads)
            info = triage.scan_companion(vault)
            self.assertEqual(info['active_threads'], 2)


if __name__ == '__main__':
    unittest.main()
