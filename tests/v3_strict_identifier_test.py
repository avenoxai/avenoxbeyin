"""Identifiers in prompts, file names and bodies."""
import unittest
from v3_strict_context_test import SearchCase

NOTES = {
    "kararlar": "# Kararlar\n\nD-68 kararı: kuvars gözlemevi kalibrasyonu haftalık yapılır.\n\nD-69 kararı: arşiv sayfası yeniden adlandırılır.",
    "yazim": "Kısa yazım notu: D68 kodu başka bir listede bitişik yazılmıştır, kuvars ile ilgisi yok.",
    "adr": "ADR-0007 mimari kararı: kuyruk sağlayıcısı değiştirilmez, tablo grafik rapor notları.",
    "genel": "Genel d notu: 68 kalem listesi ve tablo grafik rapor.",
}
LONG = " ".join(f"dolgu{i} kelime{i % 7} satir{i % 11}." for i in range(120))
NOTES["uzun"] = "Uzun kayıt. " + LONG + " Karar D-71 burada kayıtlıdır. " + LONG
NOTES.update({f"filler{n}": f"Sentetik dolgu notu {n}: bütçe fatura tahsilat iade kargo palet stok sayım {n}." for n in range(12)})


class StrictIdentifierTest(SearchCase):
    def setUp(self):
        super().setUp()
        self.add(**NOTES)

    def test_codes_and_turkish_suffixes(self):
        for query in ("D-68", "D-68'i", "D-68’e bak", "D68", "tamam D-68'e geç"):
            self.assertIn("kararlar", self.ids(query), query)
        self.assertNotIn("genel", self.ids("D-68"))
        self.assertIn("yazim", self.ids("D-68"))
        self.assertIn("adr", self.ids("tamam ADR-0007 üzerinde ilerle"))
        self.assertNotIn("kararlar", self.ids("D-70"))

    def test_exact_codes_clear_a_high_floor(self):
        self.ingest("uzun_not", "Uzun kayıt. " + LONG + " Karar ADR0007 burada kayıtlıdır. " + LONG)
        self.config.write_text('{"strict_floor": 2.0}', encoding="utf-8")
        self.assertIn("uzun_not", self.ids("ADR-0007"))
        self.check([("D-71", ["uzun"]), ("kuvars gözlemevi kalibrasyonu", [])])

    def test_codes_that_share_only_their_last_letter_do_not_match(self):
        self.ingest("cozum", "ÇÖZÜM-10 kaydı: mercek hizası yenilendi.")
        self.ingest("surum", "SÜRÜM-10 kaydı: tarayıcı desteği eklendi.")
        self.ingest("api", "APİ-42 anahtarı her ay döner.")
        self.check([("ÇÖZÜM-10", ["cozum"]), ("cozum-10", ["cozum"]), ("SÜRÜM-10", ["surum"]), ("APİ-42", ["api"])])

    def test_an_identifier_after_the_date_or_project_of_a_file_name_is_found(self):
        cases = [("GÖREV-42", "2026-12-01-GÖREV-42"), ("GÖREV-43 bitti mi", "20261201-GÖREV-43"),
                 ("cozum-44", "01-12-2026-ÇÖZÜM-44"), ("İŞ-45'i aç", "proje-İŞ-45"),
                 ("ADR-0046'ya bak", "2026-12-02-ADR-0046")]
        self.add(**{name: "Cuma günü kapandı." for _, name in cases})
        self.check((query, [name]) for query, name in cases)

    def test_case_number_in_a_question_keeps_the_right_appointment(self):
        self.ingest("su", "# Pınar su 2026/213\n\n2 adet steril. 19.01.2027 14.20 laboratuvara numune teslimi")
        self.ingest("depo", "# Poyraz depo 2026/481\n\nfotolar kaç tane eksik?")
        self.ingest("eski", "# Geçen yıl 2025/213\n\nDuruşma ertelendi.")
        self.ingest("telefon", "2026/213 saat kaçta kaç tane lazım?", visibility="private")
        self.check([("2026/213 saat kaçta kaç tane lazım?", ["su"]), ("2026/213", ["su"])])

    def test_short_case_number_is_not_just_a_year(self):
        self.ingest("vadi", "# Vadi miras 2026/89\n\n17.30 veraset evrakını tarayıcıya ver")
        self.ingest("diger", "2026/890 16.00 imza")
        self.check([("2026/89 bugün ne zamana kadar?", ["vadi"]), ("2026/89", ["vadi"]), ("2026/98", [])])

    def test_school_year_and_month_do_not_name_another_case(self):
        self.ingest("lale", "Lale okul 2025/418\nFişi taşıma şirketi kesti.")
        self.ingest("tarife", "2026/2027 servis ücreti, 2026/12 ödemesi")
        for prompt in ("2025/418 için 2026/2027 servis ücreti", "2025/418 için 2026/12 ödemesi"):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.ids(prompt), ["lale"])

    def test_archive_reference_keeps_its_letter_and_both_numbers(self):
        self.ingest("dilekce", "5 Mayıs 1927, K.12/34. Giriş damgası 8 Mayıs.")
        self.ingest("teslim", "K.1/234, K.12/345 ve D.12/34 teslim edildi.")
        self.ingest("esas", "Duruşma E.2026/481 dosyasında.")
        self.ingest("ozel", "K.12/34 görüşme notu", visibility="private")
        self.ingest("madde", "Kira artışı TBK 344. maddeye göre yapılır.")
        for query, found in (("K.12/34", "dilekce"), ("k.12/34 dün telefonda ne dediler", "dilekce"), ("K.1/234'ü bul", "teslim"),
                             ("2026/481", "esas"), ("kira artışı m.344/1", "madde")):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), [found])
        self.assertEqual(self.ids("K.12/3"), [])

    def test_multi_letter_and_long_number_identifiers_match_catenated_notes(self):
        self.ingest("not_a", "Kayıt: ADR0007 kararı kuyruk sistemini sabitler.")
        self.ingest("not_b", "Mimari ADR listesinde ADR0007 kaydı yer alır.")
        self.ingest("not_c", "Genel ADR listesi: başka bir mimari not.")
        self.ingest("not_d", "Güvenlik bülteni: CVE2026109619 açığı kapatıldı.")
        self.ingest("not_e", "Kayıt: K100 numaralı test tamamlandı.")

        for query in ("ADR-0007", "tamam ADR-0007 üzerinde ilerle", "ADR-0007 veya ADR0007"):
            with self.subTest(query=query):
                hits = self.ids(query)
                self.assertIn("not_a", hits)
                self.assertIn("not_b", hits)
                self.assertNotIn("not_c", hits)

        for query in ("CVE-2026-109619", "CVE-2026-109619 yaması"):
            with self.subTest(query=query):
                self.assertIn("not_d", self.ids(query))

        self.assertIn("not_e", self.ids("K-100"))

    def test_a_long_prompt_keeps_a_rare_catenated_identifier(self):
        self.ingest("optik", "AB12 mercek prizma yansıma.")
        self.ingest("katalog", "AB bileşen kataloğu ve radar denetimi.")
        tail = " mercek prizma yansıma radar " + "varsayımsal " * 150
        self.assertIn("optik", self.ids("AB-12" + tail))
        self.assertNotIn("optik", self.ids("AB-13" + tail))

        self.assertEqual(self.ids("AB-12" + " varsayımsal" * 150), ["optik"])


if __name__ == "__main__":
    unittest.main()
