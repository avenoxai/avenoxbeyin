"""extras/web-kopru: a bullet written as "•" is a list item like one written as "-" or "*".

The parser already reads "•" as a bullet when the field names are spelled in Turkish
(özet:, kararlar:) but not when they are spelled as asked (ozet:, kararlar:): the list
items of the summary are then merged into one line and keep their bullet. The same
note must read the same whichever spelling the web AI used.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_extras_web_kopru_test import WebKopruCase  # noqa: E402

HEAD = "tarih: 2026-12-24\nproje: Sera\ntur: karar\nbaslik: Vana\n"
HEAD_TR = "tarih: 2026-12-24\nproje: Sera\ntür: karar\nbaşlık: Vana\n"


class DotBulletTest(WebKopruCase):
    def notes_of(self, block):
        return self.ayristir("[BEYIN-NOTU]\n" + block + "\n[/BEYIN-NOTU]\n")["notes"]

    def test_a_dot_bullet_is_a_list_item_like_a_dash(self):
        notes = self.notes_of(HEAD + "ozet:\n• Bir\n• İki\nkararlar:\n• Üç\n")
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["ozet"], ["Bir", "İki"])
        self.assertEqual(notes[0]["kararlar"], ["Üç"])

    def test_the_same_list_reads_the_same_whatever_the_field_names_are_spelled(self):
        for head in (HEAD, HEAD_TR):
            with self.subTest(head=head):
                notes = self.notes_of(head + "ozet:\n• Bir\n• İki\n")
                self.assertEqual(len(notes), 1)
                self.assertEqual(notes[0]["ozet"], ["Bir", "İki"])

    def test_a_dot_bullet_in_front_of_a_field_is_a_field(self):
        notes = self.notes_of("• tarih: 2026-12-24\n• proje: Sera\n• tur: karar\n"
                              "• baslik: Vana\n• ozet:\n• Bir\n")
        self.assertEqual(len(notes), 1)
        self.assertEqual((notes[0]["baslik"], notes[0]["ozet"]), ("Vana", ["Bir"]))


if __name__ == "__main__":
    unittest.main()
