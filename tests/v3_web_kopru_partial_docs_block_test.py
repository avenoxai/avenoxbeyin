"""Google Docs may wrap only some fields or prepend an example tag."""
import unittest

from tests.v3_extras_web_kopru_test import bridge


class WebKopruPartialDocsBlockTest(unittest.TestCase):
    def parse(self, raw):
        notes, _ = bridge.parse_beyin_notu_blocks(raw, "partial.md")
        self.assertEqual(len(notes), 1, notes)
        self.assertEqual(notes[0]["trust"], "untrusted")
        return notes[0]

    def test_partially_collapsed_3line_gdocs_block_preserves_all_fields(self):
        note = self.parse(
            r"\[BEYIN-NOTU\] tarih: 2026-12-11 proje: OSS tur: durum baslik: PR \#42"
            "\nozet:\n- FastAPI \\+ PostgreSQL\n"
            r"kararlar: - yok sonraki\_adim: Takip et ilgili\_not: yok \[/BEYIN-NOTU\]"
        )
        self.assertEqual(note, dict(tarih="2026-12-11", proje="OSS", tur="durum", baslik="PR #42",
                                    ozet=["FastAPI + PostgreSQL"], kararlar=["yok"], sonraki_adim="Takip et",
                                    ilgili_not="yok", kaynak="partial.md", trust="untrusted"))

    def test_partially_collapsed_unescaped_3line_block(self):
        note = self.parse(
            "[BEYIN-NOTU] tarih: 2026-12-15 proje: Demo tur: karar baslik: Mimari Secim\n"
            "ozet:\n- Ilk madde\n- Ikinci madde\n"
            "kararlar: - Onaylandi sonraki_adim: Uygula ilgili_not: mimari-not [/BEYIN-NOTU]"
        )
        self.assertEqual(note["proje"], "Demo")
        self.assertEqual(note["baslik"], "Mimari Secim")
        self.assertEqual(note["sonraki_adim"], "Uygula")
        self.assertEqual(note["ilgili_not"], "mimari-not")

    def test_tag_and_field_mentions_stay_text(self):
        cases = (
            ("Ornek etiket: [BEYIN-NOTU] tarih: YYYY-MM-DD\n\n", "- Madde 1"),
            ("", "- [BEYIN-NOTU] satir ici ornek olarak gecti"),
            ("", "proje: Gamma ve baslik: Kontrol degerleri onaylandi"),
        )
        for prefix, item in cases:
            with self.subTest(item=item):
                sep = "\n" if item.startswith("- ") else " "
                note = self.parse(prefix + "[BEYIN-NOTU]\ntarih: 2026-12-26\nproje: Gamma\ntur: karar\n"
                                  f"baslik: Kontrol\nozet:{sep}{item}\nkararlar:\n- Devam\n[/BEYIN-NOTU]\n")
                self.assertEqual(note["tarih"], "2026-12-26")
                self.assertEqual(note["proje"], "Gamma")
                self.assertEqual(note["baslik"], "Kontrol")
                self.assertEqual(note["ozet"], [item.removeprefix("- ")])
