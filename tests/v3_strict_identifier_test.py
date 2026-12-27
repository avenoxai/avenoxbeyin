"""Identifiers (D-68, ADR-0007, 2026/213) are terms of their own in the strict passage path, on both sides."""
from pathlib import Path
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402

NOTES = {
    "knowledge/kararlar.md": "# Kararlar\n\nD-68 kararı: kuvars gözlemevi kalibrasyonu haftalık yapılır.\n\nD-69 kararı: arşiv sayfası yeniden adlandırılır.",
    "knowledge/yazim.md": "Kısa yazım notu: D68 kodu başka bir listede bitişik yazılmıştır, kuvars ile ilgisi yok.",
    "knowledge/adr.md": "ADR-0007 mimari kararı: kuyruk sağlayıcısı değiştirilmez, tablo grafik rapor notları.",
    "knowledge/genel.md": "Genel d notu: 68 kalem listesi ve tablo grafik rapor.",
}
LONG = " ".join(f"dolgu{i} kelime{i % 7} satir{i % 11}." for i in range(120))
NOTES["knowledge/uzun.md"] = "Uzun kayıt. " + LONG + " Karar D-71 burada kayıtlıdır. " + LONG
NOTES.update({f"knowledge/filler{n}.md": f"Sentetik dolgu notu {n}: bütçe fatura tahsilat iade kargo palet stok sayım {n}." for n in range(12)})


def codes(text):
    words = passage._folded_identifiers(runtime._fold(text))
    return {word for word in words if not re.fullmatch(r"\d+\.[a-z]+", word)}  # a day is no code


class StrictIdentifierTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="v3-identifier-")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / "vault"
        (self.vault / "knowledge").mkdir(parents=True)
        self.store = runtime.MemoryStore(root / "state", self.vault)
        self.addCleanup(self.store.close)
        for source, text in NOTES.items():
            (self.vault / source).write_text(text, encoding="utf-8")
            self.store.ingest({"id": Path(source).stem, "source": source, "text": text, "facts": {}, "kind": "note",
                               "status": "active", "visibility": "internal", "updated_at": "2026-10-11T10:00:00Z"})

    def sources(self, query):
        return [r["source"] for r in self.store.context_for("claude", query, strict=True)["records"]]

    def test_a_bare_identifier_finds_its_note(self):
        self.assertIn("knowledge/kararlar.md", self.sources("D-68"))
        self.assertNotIn("knowledge/genel.md", self.sources("D-68"))

    def test_a_turkish_apostrophe_suffix_is_stripped(self):
        self.assertIn("knowledge/kararlar.md", self.sources("D-68'i"))
        self.assertIn("knowledge/kararlar.md", self.sources("D-68’e bak"))

    def test_the_catenated_spelling_matches_in_both_directions(self):
        self.assertIn("knowledge/yazim.md", self.sources("D-68"))   # note writes D68
        self.assertIn("knowledge/kararlar.md", self.sources("D68")) # note writes D-68

    def test_one_exact_identifier_satisfies_the_two_term_rule(self):
        self.assertIn("knowledge/adr.md", self.sources("tamam ADR-0007 üzerinde ilerle"))
        self.assertIn("knowledge/kararlar.md", self.sources("tamam D-68'e geç"))

    def test_an_exact_identifier_clears_the_floor(self):
        # The floor is calibrated for fuzzy lexical matches; a rare exact identifier is the strongest evidence a prompt can
        # give (a bare D-68 passage in a long rules note weighs just under the default 0.20). Ordinary words keep the floor.
        (self.store.state_dir / "retrieval.json").write_text('{"strict_floor": 2.0}', encoding="utf-8")
        self.assertEqual(self.sources("D-71"), ["knowledge/uzun.md"])
        self.assertEqual(self.sources("kuvars gözlemevi kalibrasyonu"), [])

    def test_another_identifier_does_not_match(self):
        self.assertNotIn("knowledge/kararlar.md", self.sources("D-70"))

    def test_a_code_is_one_word(self):
        self.assertEqual(codes("bkz. D-68'i ve ADR-0007; 2026-11-17 tarihli"), {"d68", "adr0007"})
        self.assertEqual(codes("CVE-2026-109619 ve utf-8, gpt-4, e-posta"), {"cve2026109619"})

    def test_a_turkish_letter_stays_inside_the_identifier(self):
        for text, code in (("GÖREV-42", "gorev-42"), ("APİ-42", "api-42"), ("ÇÖZÜM-10", "cozum-10"), ("SÜRÜM-10", "surum-10"),
                           ("IŞIK-15'i", "isik-15"), ("I\u0307Ş-77", "is-77"), ("görev‑42", "gorev-42")):
            with self.subTest(text=text):
                self.assertEqual(codes(text), {code.replace("-", "")})

    def test_codes_that_share_only_their_last_letter_do_not_match(self):
        self._add_note("knowledge/cozum.md", "ÇÖZÜM-10 kaydı: mercek hizası yenilendi.")
        self._add_note("knowledge/surum.md", "SÜRÜM-10 kaydı: tarayıcı desteği eklendi.")
        self._add_note("knowledge/api.md", "APİ-42 anahtarı her ay döner.")
        self.assertEqual(self.sources("ÇÖZÜM-10"), ["knowledge/cozum.md"])
        self.assertEqual(self.sources("cozum-10"), ["knowledge/cozum.md"])
        self.assertEqual(self.sources("SÜRÜM-10"), ["knowledge/surum.md"])
        self.assertEqual(self.sources("APİ-42"), ["knowledge/api.md"])

    def test_an_identifier_after_the_date_or_project_of_a_file_name_is_found(self):
        for name in ("2026-12-01-GÖREV-42", "20261201-GÖREV-43", "01-12-2026-ÇÖZÜM-44", "proje-İŞ-45", "2026-12-02-ADR-0046"):
            self._add_note(f"knowledge/{name}.md", "Cuma günü kapandı.")
        for query, name in (("GÖREV-42", "2026-12-01-GÖREV-42"), ("GÖREV-43 bitti mi", "20261201-GÖREV-43"), ("cozum-44", "01-12-2026-ÇÖZÜM-44"),
                            ("İŞ-45'i aç", "proje-İŞ-45"), ("ADR-0046'ya bak", "2026-12-02-ADR-0046")):
            with self.subTest(query=query):
                self.assertEqual(self.sources(query), [f"knowledge/{name}.md"])
        for text, found in (("2026-12-01-GÖREV-42-not", {"gorev42"}), ("2026-12-01-ADR-7", set()),
                            ("2026-12-01-15 claude-mem", set())):
            with self.subTest(text=text):
                self.assertEqual(codes(text), found)

    def _add_note(self, source, text, visibility="internal"):
        (self.vault / source).write_text(text, encoding="utf-8")
        self.store.ingest({"id": Path(source).stem, "source": source, "text": text, "facts": {}, "kind": "note",
                           "status": "active", "visibility": visibility, "updated_at": "2026-10-11T10:00:00Z"})

    def test_case_number_in_a_question_keeps_the_right_appointment(self):
        self._add_note("knowledge/su.md", "# Pınar su 2026/213\n\n2 adet steril. 19.01.2027 14.20 laboratuvara numune teslimi")
        self._add_note("knowledge/depo.md", "# Poyraz depo 2026/481\n\nfotolar kaç tane eksik?")
        self._add_note("knowledge/eski.md", "# Geçen yıl 2025/213\n\nDuruşma ertelendi.")
        self._add_note("knowledge/telefon.md", "2026/213 saat kaçta kaç tane lazım?", visibility="private")
        for prompt in ("2026/213 saat kaçta kaç tane lazım?", "2026/213"):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.sources(prompt), ["knowledge/su.md"])

    def test_short_case_number_is_not_just_a_year(self):
        self._add_note("knowledge/vadi.md", "# Vadi miras 2026/89\n\n17.30 veraset evrakını tarayıcıya ver")
        self._add_note("knowledge/diger.md", "2026/890 16.00 imza")
        self.assertEqual(self.sources("2026/89 bugün ne zamana kadar?"), ["knowledge/vadi.md"])
        self.assertEqual(self.sources("2026/89"), ["knowledge/vadi.md"])
        self.assertEqual(self.sources("2026/98"), [])

    def test_school_year_and_month_do_not_name_another_case(self):
        self._add_note("knowledge/lale.md", "Lale okul 2025/418\nFişi taşıma şirketi kesti.")
        self._add_note("knowledge/tarife.md", "2026/2027 servis ücreti, 2026/12 ödemesi")
        for prompt in ("2025/418 için 2026/2027 servis ücreti", "2025/418 için 2026/12 ödemesi"):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.sources(prompt), ["knowledge/lale.md"])

    def test_archive_reference_keeps_its_letter_and_both_numbers(self):
        self._add_note("knowledge/dilekce.md", "5 Mayıs 1927, K.12/34. Giriş damgası 8 Mayıs.")
        self._add_note("knowledge/teslim.md", "K.1/234, K.12/345 ve D.12/34 teslim edildi.")
        self._add_note("knowledge/esas.md", "Duruşma E.2026/481 dosyasında.")
        self._add_note("knowledge/ozel.md", "K.12/34 görüşme notu", visibility="private")
        self._add_note("knowledge/madde.md", "Kira artışı TBK 344. maddeye göre yapılır.")
        for query, found in (("K.12/34", "dilekce"), ("k.12/34 dün telefonda ne dediler", "dilekce"), ("K.1/234'ü bul", "teslim"),
                             ("2026/481", "esas"), ("kira artışı m.344/1", "madde")):
            with self.subTest(query=query):
                self.assertEqual(self.sources(query), [f"knowledge/{found}.md"])
        self.assertEqual(self.sources("K.12/3"), [])

    def test_multi_letter_and_long_number_identifiers_match_catenated_notes(self):
        self._add_note("knowledge/not_a.md", "Kayıt: ADR0007 kararı kuyruk sistemini sabitler.")
        self._add_note("knowledge/not_b.md", "Mimari ADR listesinde ADR0007 kaydı yer alır.")
        self._add_note("knowledge/not_c.md", "Genel ADR listesi: başka bir mimari not.")
        self._add_note("knowledge/not_d.md", "Güvenlik bülteni: CVE2026109619 açığı kapatıldı.")
        self._add_note("knowledge/not_e.md", "Kayıt: K100 numaralı test tamamlandı.")

        for query in ("ADR-0007", "tamam ADR-0007 üzerinde ilerle", "ADR-0007 veya ADR0007"):
            with self.subTest(query=query):
                hits = self.sources(query)
                self.assertIn("knowledge/not_a.md", hits)
                self.assertIn("knowledge/not_b.md", hits)
                self.assertNotIn("knowledge/not_c.md", hits)

        for query in ("CVE-2026-109619", "CVE-2026-109619 yaması"):
            with self.subTest(query=query):
                self.assertIn("knowledge/not_d.md", self.sources(query))

        self.assertIn("knowledge/not_e.md", self.sources("K-100"))

    def test_catenated_match_of_multi_letter_identifier_clears_the_floor(self):
        self._add_note("knowledge/uzun_not.md", "Uzun kayıt. " + LONG + " Karar ADR0007 burada kayıtlıdır. " + LONG)
        (self.store.state_dir / "retrieval.json").write_text('{"strict_floor": 2.0}', encoding="utf-8")
        self.assertIn("knowledge/uzun_not.md", self.sources("ADR-0007"))

    def test_a_long_prompt_keeps_a_rare_catenated_identifier(self):
        self._add_note("knowledge/optik.md", "AB12 mercek prizma yansıma.")
        self._add_note("knowledge/katalog.md", "AB bileşen kataloğu ve radar denetimi.")
        tail = " mercek prizma yansıma radar " + "varsayımsal " * 150
        self.assertIn("knowledge/optik.md", self.sources("AB-12" + tail))
        self.assertNotIn("knowledge/optik.md", self.sources("AB-13" + tail))

    def test_a_code_is_enough_in_a_long_prompt_too(self):
        self._add_note("knowledge/optik.md", "AB12 mercek prizma yansıma.")
        self._add_note("knowledge/katalog.md", "kuvars gözlemevi kalibrasyon zirkon.")
        padding = " varsayımsal" * 150
        self.assertIn("knowledge/optik.md", self.sources("AB-12"))
        self.assertEqual(self.sources("AB-12" + padding), ["knowledge/optik.md"])



if __name__ == "__main__":
    unittest.main()
