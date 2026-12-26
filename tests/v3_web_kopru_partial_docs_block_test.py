"""Regression tests for partially collapsed Google Docs [BEYIN-NOTU] blocks
and unclosed/prose [BEYIN-NOTU] tags preceding a real note block.
"""

import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "extras/web-kopru/web_kopru.py"


def load_web_kopru():
    spec = importlib.util.spec_from_file_location("web_kopru_partial_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WebKopruPartialDocsBlockTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.wk = load_web_kopru()

    def test_partially_collapsed_3line_gdocs_block_preserves_all_fields(self):
        # Google Docs often collapses several fields onto line 1, wraps `ozet:` onto its own
        # line, and collapses trailing fields onto the `kararlar:` line.
        raw = (
            r"\[BEYIN-NOTU\] tarih: 2026-12-11 proje: OSS tur: durum baslik: PR \#42"
            "\n"
            "ozet:\n"
            "- FastAPI \\+ PostgreSQL\n"
            r"kararlar: - yok sonraki\_adim: Takip et ilgili\_not: yok \[/BEYIN-NOTU\]"
        )
        notes, _ = self.wk.parse_beyin_notu_blocks(raw, "gdocs-partial.md")
        self.assertEqual(len(notes), 1, notes)
        note = notes[0]
        self.assertEqual(note["tarih"], "2026-12-11")
        self.assertEqual(note["proje"], "OSS")
        self.assertEqual(note["tur"], "durum")
        self.assertEqual(note["baslik"], "PR #42")
        self.assertEqual(note["ozet"], ["FastAPI + PostgreSQL"])
        self.assertEqual(note["kararlar"], ["yok"])
        self.assertEqual(note["sonraki_adim"], "Takip et")
        self.assertEqual(note["ilgili_not"], "yok")
        self.assertEqual(note["trust"], "untrusted")

    def test_partially_collapsed_unescaped_3line_block(self):
        raw = (
            "[BEYIN-NOTU] tarih: 2026-12-15 proje: Demo tur: karar baslik: Mimari Secim\n"
            "ozet:\n"
            "- Ilk madde\n"
            "- Ikinci madde\n"
            "kararlar: - Onaylandi sonraki_adim: Uygula ilgili_not: mimari-not [/BEYIN-NOTU]"
        )
        notes, _ = self.wk.parse_beyin_notu_blocks(raw, "partial-plain.md")
        self.assertEqual(len(notes), 1, notes)
        self.assertEqual(notes[0]["proje"], "Demo")
        self.assertEqual(notes[0]["baslik"], "Mimari Secim")
        self.assertEqual(notes[0]["sonraki_adim"], "Uygula")
        self.assertEqual(notes[0]["ilgili_not"], "mimari-not")

    def test_unclosed_opening_tag_before_real_block_does_not_swallow_note(self):
        raw = (
            "Ornek etiket: [BEYIN-NOTU] tarih: YYYY-MM-DD\n\n"
            "[BEYIN-NOTU]\n"
            "tarih: 2026-12-26\n"
            "proje: Alpha\n"
            "tur: karar\n"
            "baslik: Gercek not\n"
            "ozet:\n"
            "- Madde 1\n"
            "[/BEYIN-NOTU]\n"
        )
        notes, _ = self.wk.parse_beyin_notu_blocks(raw, "prose-then-real.md")
        self.assertEqual(len(notes), 1, notes)
        self.assertEqual(notes[0]["tarih"], "2026-12-26")
        self.assertEqual(notes[0]["proje"], "Alpha")
        self.assertEqual(notes[0]["baslik"], "Gercek not")
        self.assertEqual(notes[0]["ozet"], ["Madde 1"])

    def test_inline_tag_mention_inside_valid_note_is_preserved(self):
        raw = (
            "[BEYIN-NOTU]\n"
            "tarih: 2026-12-26\n"
            "proje: Beta\n"
            "tur: ders\n"
            "baslik: Parser notu\n"
            "ozet:\n"
            "- [BEYIN-NOTU] satir ici ornek olarak gecti\n"
            "kararlar:\n"
            "- Korunmali\n"
            "[/BEYIN-NOTU]\n"
        )
        notes, _ = self.wk.parse_beyin_notu_blocks(raw, "inline-mention.md")
        self.assertEqual(len(notes), 1, notes)
        self.assertEqual(notes[0]["proje"], "Beta")
        self.assertEqual(notes[0]["ozet"], ["[BEYIN-NOTU] satir ici ornek olarak gecti"])

    def test_normal_multiline_with_real_headers_mentioned_in_value_not_collapsed(self):
        raw = (
            "[BEYIN-NOTU]\n"
            "tarih: 2026-12-26\n"
            "proje: Gamma\n"
            "tur: gorev\n"
            "baslik: Kontrol\n"
            "ozet: proje: Gamma ve baslik: Kontrol degerleri onaylandi\n"
            "kararlar:\n"
            "- Devam\n"
            "[/BEYIN-NOTU]\n"
        )
        notes, _ = self.wk.parse_beyin_notu_blocks(raw, "header-mention.md")
        self.assertEqual(len(notes), 1, notes)
        self.assertEqual(notes[0]["proje"], "Gamma")
        self.assertEqual(notes[0]["ozet"], ["proje: Gamma ve baslik: Kontrol degerleri onaylandi"])


if __name__ == "__main__":
    unittest.main()
