"""web_kopru must normalize Turkish-cased field names before duplicate-field checks."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
WEB_KOPRU = ROOT / 'extras/web-kopru/web_kopru.py'
sys.path.insert(0, str(WEB_KOPRU.parent))
_prev_bytecode = sys.dont_write_bytecode
sys.dont_write_bytecode = True  # never leave __pycache__ inside the pack
try:
    spec = importlib.util.spec_from_file_location('web_kopru_turkish_dup_fields', WEB_KOPRU)
    web_kopru = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(web_kopru)
finally:
    sys.dont_write_bytecode = _prev_bytecode


class WebKopruTurkishDuplicateFieldsTest(unittest.TestCase):
    def test_multiline_turkish_case_duplicate_fields_are_rejected(self):
        cases = (
            "[BEYIN-NOTU]\nTARİH: 2026-12-01\ntarih: 2026-12-02\nproje: avenox\ntur: karar\nbaslik: Test\nozet:\n- Madde 1\n[/BEYIN-NOTU]",
            "[BEYIN-NOTU]\ntarih: 2026-12-01\nproje: avenox\ntur: karar\nbaslık: A\nbaslik: B\nozet:\n- Madde 1\n[/BEYIN-NOTU]",
        )
        for sample in cases:
            with self.subTest(sample=sample[:40]):
                rejected = []
                notes, _ = web_kopru.parse_beyin_notu_blocks(sample, 'test.md', rejected=rejected)
                self.assertEqual(notes, [])
                self.assertEqual(rejected, [{'file': 'test.md', 'reason': 'duplicate_field'}])

    def test_singleline_turkish_case_duplicate_field_is_rejected(self):
        sample = '[BEYIN-NOTU] TARİH: 2026-12-01 tarih: 2026-12-02 proje: p tur: t baslik: b ozet: o [/BEYIN-NOTU]'
        rejected = []
        notes, _ = web_kopru.parse_beyin_notu_blocks(sample, 'test.md', rejected=rejected)
        self.assertEqual(notes, [])
        self.assertTrue(rejected)

    def test_single_turkish_cased_field_parses_canonically(self):
        sample = "[BEYIN-NOTU]\nTARİH: 2026-12-01\nproje: avenox\ntur: karar\nbaslik: Test\nozet:\n- Madde 1\n[/BEYIN-NOTU]"
        rejected = []
        notes, _ = web_kopru.parse_beyin_notu_blocks(sample, 'test.md', rejected=rejected)
        self.assertEqual(rejected, [])
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]['tarih'], '2026-12-01')


if __name__ == '__main__':
    unittest.main()
