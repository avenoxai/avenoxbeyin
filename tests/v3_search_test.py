"""The search (beyin_v3_search.py): right note, silence, privacy, and an index that repairs itself."""
from pathlib import Path
from contextlib import closing
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_search as core  # noqa: E402
from beyin_v3_evidence import delivered_ranges  # noqa: E402
from beyin_v3_learning import _ledger_lock  # noqa: E402

LONG = "\n".join(f"Satır {n}: bugün atölyede olağan işler, kayda değer bir şey yok." for n in range(60))
NOTES = {
    "a.md": "Kombi bakımı 14 Mart'ta, usta Selami, 1.800 lira tuttu.",
    "b.md": "Bisiklet zinciri yağlandı, arka fren balatası bitmek üzere.",
    "c.md": LONG + "\nYedek anahtar komşu Nermin'de duruyor.\n" + LONG,
    "gizli.md": "Kombi bakımı için gizli hesap parolası turkuaz.",
}


class SearchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="v3-search-")
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / "vault"
        self.vault.mkdir()
        self.store = runtime.MemoryStore(Path(self.tmp.name) / "state", self.vault)
        self.addCleanup(self.store.close)
        for source, text in NOTES.items():
            self.write(source, text, visibility="private" if source == "gizli.md" else "internal")

    def write(self, source, text, **fields):
        (self.vault / source).parent.mkdir(parents=True, exist_ok=True)
        (self.vault / source).write_text(text, encoding="utf-8")
        self.store.ingest({"id": source[:-3], "source": source, "text": text, "facts": {}, "kind": "note",
                           "status": "active", "updated_at": "2026-10-11T10:00:00Z", "visibility": "internal", **fields})

    def test_explicit_clip_keeps_distant_ranked_passage_and_local_match(self):
        for i in range(8):
            self.write(f"common{i}.md", "Orchid testing progress and verified feedback.")
        history = "## History\nOrchid verified a document."
        device = "## Device\nOrchid adapter pending."
        pad = 'Daily log. Routine "inventory" and afternoon checks.\n' * 250
        for i, (first, last) in enumerate(((history, device), (device, history))):
            self.write(f"lab{i}.md", first + "\n\n" + pad + "\n\n" + last, project="lab")
        query = "Orchid adapter verified"
        result = self.store.context_for("codex", query, explicit=True, project="lab", budget_chars=8000)
        self.assertEqual({r["id"] for r in result["records"]}, {"lab0", "lab1"})
        text = {r["id"]: r["text"] for r in result["records"]}
        self.assertIn("Orchid adapter pending.", text["lab0"])
        self.assertIn("Orchid verified a document.", text["lab0"])
        self.assertIn("Orchid adapter pending.", text["lab1"])
        self.assertLess(text["lab0"].index("verified"), text["lab0"].index("adapter"))
        self.assertIn("[…]", text["lab0"])
        self.assertEqual(result["used_chars"], sum(len(runtime._json(item)) for key in ("records", "citations")
                                                   for item in result[key]))
        self.assertLessEqual(result["used_chars"], 8000)

        narrow = self.store.context_for("codex", query, explicit=True, project="lab", budget_chars=1600)
        self.assertLessEqual(narrow["used_chars"], 1600)
        # One window only: around the passage with the rarer word, which is why the note was found.
        self.assertIn("Orchid adapter pending.", narrow["records"][0]["text"])
        self.assertNotIn("[…]", narrow["records"][0]["text"])

    def test_a_narrow_excerpt_reads_on_below_a_heading_that_ends_the_found_passage(self):
        """A paragraph is one line in many notes, so its heading stays at the end of the passage before it."""
        line = "Usta sabah uğradı, liste masanın üstünde duruyor. " * 13
        parts = {"Garanti": "iki yıl, belge KOD1", "Depozito": "iki kira, makbuz KOD2", "Sigorta": "yangın dahil, poliçe KOD3"}
        self.write("karavan.md", "# Karavan\n\n" + "".join(f"## {name}\n\n{line}{name} {fact}.\n\n" for name, fact in parts.items()))
        for name, fact in parts.items():
            for budget in (900, 2000):
                with self.subTest(name=name, budget=budget):
                    found = self.store.retrieve("karavan " + name.lower(), explicit=True, budget_chars=budget)["records"][0]
                    self.assertIn(fact, found["text"])

    def test_every_found_note_shows_its_matching_passage(self):
        rooms = {"salon": "KOD1", "mutfak": "KOD2", "banyo": "KOD3", "balkon": "KOD4"}
        for room, code in rooms.items():
            self.write(f"{room}.md", f"{LONG}\nPergola boyası için {room} tarafına usta geldi, iki kat sürdü, akşama kadar kurumasını "
                                     f"bekledi, masrafları tek tek deftere yazdı. Seçilen renk {code}.\n{LONG}")
        found = {r["id"]: r["text"] for r in self.store.retrieve("pergola boyası", explicit=True)["records"]}
        self.assertEqual({room: code in found[room] for room, code in rooms.items()}, dict.fromkeys(rooms, True))
        alone = self.store.retrieve("pergola boyası mutfak", explicit=True, limit=1)["records"][0]["text"]
        self.assertGreater(len(alone), 6000)  # the rest of the room still goes to the best note

    def test_an_excerpt_names_the_heading_it_stands_under(self):
        days = "\n\n".join(f"## 2026-{month:02}-05\n\n{LONG}\nPergola teklifi {month}0 bin lira.\n{LONG}" for month in (3, 9))
        self.write("pergola.md", days)
        text = self.store.retrieve("pergola teklifi", explicit=True, budget_chars=3000)["records"][0]["text"]
        for day, price in (("2026-03-05", "30 bin"), ("2026-09-05", "90 bin")):
            self.assertLess(text.index(day), text.index(price))
        self.assertLess(text.index("30 bin"), text.index("2026-09-05"))
        self.assertEqual(text.count("2026-"), 2)

    def test_a_row_of_a_long_table_comes_with_the_names_of_its_columns(self):
        for newline in ("\n", "\r\n"):
            rows = [f"| {room} {thing} {n} | {n * 7} | {n * 11} | {n % 9} |" for n in range(1, 50)
                    for room, thing in (("salon", "lambası"), ("bahçe", "feneri"), ("hol", "aynası"))]
            project = f"fiyat{len(newline)}"
            self.write(project + ".md", newline.join(["# Fiyatlar", "", "| Ürün | Alış | Satış | Stok |", "|---|--:|--:|--:|",
                                                      *rows, "", "Kargo ayrı.", LONG]), project=project)
            for options in (dict(strict=True, budget_chars=4000), dict(explicit=True, budget_chars=2000)):
                with self.subTest(newline=newline, **options):
                    text = self.store.retrieve("bahçe feneri 31 satışı", project=project, **options)["records"][0]["text"]
                    self.assertIn("| bahçe feneri 31 | 217 | 341 | 4 |", text)
                    self.assertLess(text.index("| Ürün | Alış | Satış | Stok |"), text.index("| bahçe feneri 31 |"))
        for text, row in (("Karar | not\n| a | b |\n| c | d |", "| c"), ("| a |\n\n| b |\n", "| b"), ("x\n| a |", "| a")):
            self.assertEqual(runtime.table_head(text, text.index(row)), "")

    def test_a_copy_of_the_question_in_a_diary_does_not_replace_the_answer(self):
        question = "Orkide için sulama ve gübre konusunda ne karar vermiştik"
        copy, answer = f'- (20:00) "{question}"\n', "Orkide sulama işinde gübre yerine KOD7000 seçildi."
        self.write("bir.md", copy + LONG * 3 + "\n- (11:40) " + answer, project="bir")
        self.assertIn("KOD7000", self.store.retrieve(question, explicit=True, project="bir")["records"][0]["text"])
        self.write("mesajlar.md", copy + "- (20:05) Kahve molası.", project="iki")
        self.write("orkide.md", answer + "\n" + LONG, project="iki")
        self.assertEqual(self.ids(question, project="iki"), ["mesajlar", "orkide"])

    def ids(self, query, strict=True, **options):
        found = self.store.context_for("claude", query, strict=strict, explicit=not strict, **options)
        return [r["id"] for r in found["records"]]

    def sql(self, *statements):
        with closing(sqlite3.connect(self.store.state_dir / core.INDEX)) as db, db:
            return [db.execute(statement).fetchall() for statement in statements]

    def test_long_note_is_tokenized_once_when_it_is_cut(self):
        text = '\n\n'.join(f'## Gün {i}\nMarket listesi, yürüyüş ve akşam notu {i}.' for i in range(400))
        text += '\n\n## Karar\nOrkide sulama işinde gübre yerine KOD7000 seçildi.'
        read, tokens = [], runtime._tokens
        with patch.object(runtime, '_tokens', side_effect=lambda value: read.append(len(value)) or tokens(value)):
            start, end, _ = runtime._locate_matching_passage(text, 'orkide sulama')
        self.assertIn('KOD7000', text[start:end])
        self.assertLess(sum(read), 1.5 * len(text))

    def test_plain_candidates_use_indexed_passages(self):
        self.assertEqual(core.fill(self.store), 0)
        with patch.object(core, "passages", wraps=core.passages) as split:
            self.assertEqual([r["id"] for r in self.store.candidates("yedek anahtar")], ["c"])
        self.assertEqual(split.call_count, 0)

    def test_the_right_note_first_and_silence_otherwise(self):
        self.assertEqual(self.ids("kombi bakımı ne zamandı"), ["a"])
        self.assertEqual(self.ids("KOMBİ BAKIMI kaça mal oldu"), ["a"])
        for prompt in ("tamam, devam", "teşekkürler", "bana bir python fonksiyonu yaz"):
            self.assertEqual(self.ids(prompt), [])

    def test_a_command_that_asks_for_rent_finds_the_note_called_my_rent(self):
        others = {"Salim": "Elektrikçi.", "Senem": "0533 111 22 33.", "Kerem": "Kuzen.", "Yapım": "Kısa film.", "Birim": "Destek ekibi.", "Kalem": "2B."}
        for name, text in {"Kiram": "Her ay 18.500 TL, Nurten Hanım'a.", "Arabam": "Clio, 2019.", "servis": "Araba servisi: Yılmaz Oto.",
                           "Kaskom": "Allianz.", "poliçe": "Kaskom martta bitiyor.", "Annem": "0505 123 12 12.", "Bütçem": "Aylık 42.000 TL.", **others}.items():
            self.write(name + ".md", text)
        for query, wanted in {"kira": ["Kiram"], "bütçe": ["Bütçem"], "araba": ["servis", "Arabam"], "kasko": ["Kaskom", "poliçe"],
                              "anne telefonu": ["Annem"]}.items():
            with self.subTest(query=query):
                self.assertEqual(self.ids(query, False), wanted)
        self.assertEqual(self.ids("kira"), [])
        for query in ("bu salı ne yapıyorum", "bu sene ne yaptım", "kaç kere", "yapı ruhsatı", "yapı", "biri aradı mı", "kale", "Sene'nin telefonu"):
            with self.subTest(query=query):
                self.assertFalse(others.keys() & self.ids(query, False))

    def test_a_request_not_to_use_my_notes_applies_only_to_this_automatic_turn(self):
        from beyin_v3_hook_main import prompt_context
        self.write("sergi.md", "Mavi Çınar sergisi cuma günü. Mavi Çınar sergisi daveti için baskı ücreti 2300 lira.")
        self.ids("sergi")  # brings the index up to date
        store = runtime.MemoryStore(self.store.state_dir, self.vault, read_only=True)
        self.addCleanup(store.close)
        ask = "Mavi Çınar sergisi daveti yaz"
        for prompt, notes in (
                *((prompt, False) for prompt in (
                    ask + ". Notlarımı kullanma.", "Notlarımı kullanma\r\n" + ask, "NOTLARIMA BAKMA! " + ask,
                    ask + "\nKayıtlarımdan bilgi alma", "Lütfen bu kez notlarımı kullanma. " + ask,
                    ask + ". Geçmiş çalışmalarımızdan veya kayıtlarımdan bilgi alma. İsimleri uydur.",
                    "Kişisel kayıtlarımı kullanma. " + ask, ask + ", notlarımı kullanma", "notlarımı kullanma, " + ask,
                    ask + " lütfen notlarıma bakma", ask + " (hiç notlarımdan yararlanma)", ask + "\n- kısa\n- notlarımı kullanma\n")),
                *((ask + ". " + rest, True) for rest in (
                    "Notlarımı kullan.", "Notlarımdan bilgi alma yöntemini anlat.", "“Notlarımı kullanma.” ifadesini de ekle.",
                    "Notlarıma bakma demedim.", "“Kısa yaz. Notlarımı kullanma. Sonra özetle.” metnini çevir.",
                    "Notlarımı kullanma hakkım var mı?", "Kayıtlarımdan bilgi al.", "Notlarımı kullanmadan önce yedekle.",
                    "Bu notları kullanma, şunları kullan.", "Eski notlarımı kullanma. Yenilere bak.", "Toplantı notlarımı kullanma.",
                    "Yalnız notlarımı kullanma, internete de bak.", "Notlarıma bakmadan cevap verme.",
                    "Notlarımı kullanma, yedekleme ve arama adımlarını yaz.", "```\nNotlarımı kullanma.\n```\ndosyasını düzelt"))):
            with self.subTest(prompt=prompt):
                self.assertIn("sergi", self.ids(prompt, strict=False))  # a command searches anyway
                turn = prompt_context(store, "claude", {"prompt": prompt}, 5000)
                self.assertEqual([r["id"] for r in turn.delivered["records"]], ["sergi"] if notes else [])

    def test_a_passage_with_its_place_in_the_note(self):
        found = self.store.context_for("claude", "yedek anahtar komşu kimde", strict=True)
        self.assertEqual([r["id"] for r in found["records"]], ["c"])
        self.assertIn("Nermin", found["records"][0]["text"])
        self.assertLess(len(found["records"][0]["text"]), 3 * core.PASSAGE + 10)
        ranges = delivered_ranges(found.evidence["c"], found["records"][0])
        self.assertEqual("".join(NOTES["c.md"][start:end] for start, end in ranges), found["records"][0]["text"])

    def test_a_diary_line_with_my_rent_does_not_hide_the_note_about_rent(self):
        for name, text in {"Kira": "Ev sahibi Nurettin Aksoy, 24.500 TL.", "Araba": "34 ABC 12, muayene mart ayında.",
                           "ilac": "Günde 3 kere bir ölçek.", "Kale": "Ankara gezisi.", "kirtasiye": "Kurşun kalem alınacak.",
                           "daily/2026-12-20": "Bugün kiramı yatırdım, arabamı yıkattım. Kerem aradı."}.items():
            self.write(name + ".md", text)
        for query, first in {"kiram ne kadar": "Kira", "arabam": "Araba", "kalem": "kirtasiye"}.items():
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), [first])
                self.assertEqual(self.ids(query, False)[:1], [first])
        self.assertEqual(self.ids("Kerem"), [])
        self.assertNotIn("Kale", self.ids("kalem", False))
        self.write("Ek.md", "Sözleşmenin eki.")
        self.write("daily/2026-10-02.md", "Ekim planı yapıldı.")
        self.assertEqual((self.ids("ekim"), self.ids("ekim", False)), ([], ["daily/2026-10-02"]))
        self.write("İz.md", "Karda ayı gördük.")
        self.write("Hacı.md", "Emlakçı, 0533 000 11 22.")
        for query in ("iznim ne kadar", "izin", "hacmi ne kadar"):  # my leave is no trace, and a volume no Hacı
            with self.subTest(query=query):
                self.assertEqual((self.ids(query), self.ids(query, False)), ([], []))

    def test_a_diary_line_with_a_name_does_not_bring_a_shorter_name(self):
        for name, text in {"Selma": "Terzi, 0544 222 33 44.", "Anne": "0505 123 12 12.", "Kira": "18.500 TL.", "Kedi": "Aşısı mart ayında.",
                           "Enişte": "0532 444 55 66.", "Proje": "Teslimi 14 Mayıs.",
                           "daily/2026-12-10": "Selman aradı. Annem, eniştem geldi. Kedim hasta. Kiramı yatırdım. Projem uzadı."}.items():
            self.write(name + ".md", text)
        self.assertEqual((self.ids("Selman'ın telefonu"), self.ids("Selman’ın telefonu", False)), ([], ["daily/2026-12-10"]))
        # Many people write Kedim'in, so an m with an apostrophe behind it is still "my".
        for query, wanted in {"Selma'nın telefonu": "Selma", "Annem'in telefonu": "Anne", "'kiram' ne kadar": "Kira", "Kedim'in aşısı ne zaman": "Kedi",
                              "Eniştem’in telefonu": "Enişte", "Projem'in teslimi ne zaman": "Proje"}.items():
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), [wanted])
        self.assertIn("Kira", self.ids("Kiram'ın tutarı ne kadar", False))

    def test_private_notes_need_the_private_audience(self):
        for strict in (True, False):
            self.assertNotIn("gizli", self.ids("kombi bakımı gizli parola", strict))
            self.assertIn("gizli", self.ids("kombi bakımı gizli parola", strict, audience="private"))

    def test_a_word_that_doubles_its_last_letter_finds_both_forms(self):
        for name, text in {"izin": "Yılda 14 gün hak.", "maas": "Ocak zammı yüzde 30.", "vize": "Konsolosluktan ret geldi.",
                           "otobus": "Eve giden hat 500T.", "roman": "Güzel bir his bıraktı."}.items():
            self.write(name + ".md", text)
        for query, wanted in {"zam": "maas", "reddi": "vize"}.items():
            for strict in (True, False):
                with self.subTest(query=query, strict=strict):
                    self.assertEqual(self.ids(query, strict), [wanted])
        for query, wanted in {"hakkım": "izin", "hakkımız": "izin", "hakkımızdan": "izin", "hattı": "otobus", "hissi": "roman"}.items():
            with self.subTest(query=query):
                self.assertEqual((self.ids(query, False), self.ids(query)), ([wanted], []))
        for query in ("hatta", "hisse", "hakkında", "hakkımızda yazısı", "Hakkınızda"):  # other words than hat, his and hak
            with self.subTest(query=query):
                self.assertEqual(self.ids(query, False), [])
        self.write("Zam.md", "Kira için Temmuz tablosu.")
        self.assertEqual(self.ids("zam", False), ["Zam"])  # the other spelling only where this one is missing
        self.write("borsa.md", "THYAO hisse 285 TL.")
        self.write("kisi.md", "Hakkı Bey salı arayacak.")
        for query, wanted in {"hisse": "borsa", "Hakkı": "kisi"}.items():
            with self.subTest(query=query):
                self.assertEqual((self.ids(query), self.ids(query, False)), ([wanted], [wanted]))

    def test_a_superseded_or_changed_note_is_not_delivered(self):
        self.write("yeni.md", "Kombi bakımı artık 20 Nisan'da.", supersedes="a")
        self.assertEqual(self.ids("kombi bakımı ne zamandı"), ["yeni"])
        (self.vault / "yeni.md").write_text("Başka bir şey.", encoding="utf-8")
        self.assertEqual(self.ids("kombi bakımı ne zamandı"), [])

    def test_a_later_note_is_not_dropped_for_being_weaker_than_the_old_decision(self):
        later = "Ketenim torba logosu 5 santime indi, film parası almadı."
        for expected, text, fields, day in (
                (["eski", "yeni"], later, {}, None),
                (["eski"], later, dict(updated_at="2026-03-28"), None),
                (["eski"], later, dict(visibility="private"), None),
                (["eski"], "Torba siparişi Ketenim için iki koli.", {}, None),  # later, and about something else
                # Without a date the day of the file counts, and a copied vault has one day for all its files.
                (["eski"], later, dict(updated_at=""), None),
                (["eski", "yeni"], later, dict(updated_at=""), 1.7e9)):
            with self.subTest(text=text, fields=fields, day=day):
                self.setUp()
                self.write("eski.md", "Bez torbalara Ketenim logosu 8 cm eninde, tam ortaya.", updated_at="2026-03-28")
                self.write("yeni.md", text, **{"updated_at": "2026-04-03", **fields})
                if day:
                    os.utime(self.vault / "eski.md", (day, day))
                self.assertEqual(self.ids("ketenim bez torba logosu kaç cm olacak"), expected)

    def test_a_later_named_note_is_not_dropped_for_being_weaker_than_the_old_decision(self):
        later = " ".join(f"madde{i}" for i in range(60)) + " Ketenim logosu 5 santime indi."
        for expected, updated_at, extra in (
                (["eski", "yeni"], "2026-04-03", {"title": "Ketenim logosu"}),
                (["eski", "yeni"], "2026-04-03", {"aliases": ["Ketenim logosu"]}),
                (["eski"], "2026-03-20", {"title": "Ketenim logosu"})):
            with self.subTest(updated_at=updated_at, extra=extra):
                self.setUp()
                for i in range(15):
                    self.write(f"diger{i}.md", f"Alakasız not {i}: bahçe sulama ve kargo takibi.", updated_at="2026-01-01")
                self.write("eski.md", "Ketenim logosu karar konuştuk: Ketenim logosu 8 cm olacak, tam ortaya basılacak diye karar konuştuk.",
                           updated_at="2026-03-28", title="Ketenim logosu")
                self.write("yeni.md", later, updated_at=updated_at, **extra)
                self.assertEqual(self.ids("ketenim logosu ne karar konuştuk"), expected)

    def test_a_later_day_of_the_diary_stands_behind_the_note_and_never_alone(self):
        question, changed = "ketenim bez torba logosu kaç cm olacak", "Ketenim torba logosu 5 santime indi, film parası almadı."
        old, day = ("eski.md", "Bez torbalara Ketenim logosu 8 cm eninde, tam ortaya."), "daily/2026-04-03.md"
        for expected, source, text, fields, settings in (
                (["eski", day[:-3]], day, changed, {}, {}),
                (["eski", day[:-3]], day, LONG + "\n" + changed + "\n" + LONG, {}, {}),
                (["eski"], "daily/2026-03-01.md", changed, {}, {}),
                (["eski"], day, "Torba siparişi Ketenim için iki koli.", {}, {}),
                (["eski"], day, changed, dict(visibility="private"), {}),
                (["eski"], day, changed, dict(trust="untrusted"), {}),
                (["eski"], day, changed, {}, dict(strict_exclude=["daily/"])),
                (["eski"], "receipts/2026-04-03.md", changed, {}, {})):
            with self.subTest(source=source, text=text[:50], fields=fields, settings=settings):
                self.setUp()
                self.write(source, text, updated_at="", **fields)
                (self.store.state_dir / "retrieval.json").write_text(json.dumps(settings), encoding="utf-8")
                self.assertEqual(self.ids(question), [])
                self.write(*old, updated_at="2026-03-28")
                found = self.store.context_for("claude", question, strict=True)["records"]
                self.assertEqual([r["id"] for r in found], expected)
                if len(expected) > 1:  # the rest of a day is about other things
                    self.assertIn("5 santime", found[-1]["text"])
                    self.assertLess(len(found[-1]["text"]), core.DAY + core.PASSAGE // 3)
                    self.assertEqual(found[-1].get("text_truncated", False), LONG in text)
                # Whoever ranks or sends the notes on asks without the diary.
                self.assertEqual([r["id"] for r in self.store.candidates(question, strict=True)], ["eski"])

    def test_a_later_diary_entry_stays_excluded_in_both_turkish_spellings(self):
        query = "Ketenim bez torba logosu kaç cm olacak"
        self.write("plan.md", "Bez torbalara Ketenim logosu 8 cm eninde, tam ortaya.", updated_at="2026-03-28")
        self.write("daily/Işık/2026-04-03.md", "Ketenim torba logosu 5 santime indi, film parası almadı.", updated_at="")
        self.assertEqual(self.ids(query), ["plan", "daily/Işık/2026-04-03"])
        for prefix in ("daily/ışık/", "daily/IŞIK/", "daily/Işık/"):
            with self.subTest(prefix=prefix):
                config = {"strict_exclude": [prefix]}
                (self.store.state_dir / "retrieval.json").write_text(json.dumps(config), encoding="utf-8")
                self.assertEqual(self.ids(query), ["plan"])
                self.assertIn("daily/Işık/2026-04-03", self.ids(query, False))

    def test_search_starts_with_the_previous_passage_module(self):
        import runpy
        from types import SimpleNamespace
        import beyin_v3_passage as passage
        old = SimpleNamespace(**vars(passage))
        del old._path_readings
        with patch.dict(sys.modules, beyin_v3_passage=old):
            search = runpy.run_path(core.__file__)
            result = search["context_for"](self.store, "claude", "kombi bakımı ne zamandı?", strict=True)
            self.assertEqual([row["id"] for row in result["records"]], ["a"])

    def test_a_diary_must_be_newer_than_the_decision_it_would_replace(self):
        query = "Yelken bahar şenliği ödül töreni hangi gün?"
        decision = "Yelken bahar şenliği ödül töreni pazar."
        for text, day, expected in ((decision, "2026-04-02", "son"), (decision, "2026-04-04", "son"),
                                    (decision, "2026-04-06", "daily/gun"),
                                    ("Yelken şenliği ödül töreni çiçekleri alındı.", "2026-04-02", "daily/gun")):
            with self.subTest(text=text, day=day):
                self.setUp()
                self.write("plan.md", "Yelken bahar şenliği ödül töreni. Yelken bahar şenliği ödül töreni cuma.",
                           updated_at="2026-04-01")
                self.write("son.md", text, updated_at="2026-04-04")
                self.write("daily/gun.md", "Yelken bahar şenliği ödül töreni cumartesi.", updated_at=day)
                self.assertEqual(self.ids(query, limit=2), ["plan", expected])
                self.assertEqual(self.ids(query, limit=1), ["plan"])

    def test_daily_excerpt_prefers_heading_and_topic_words_over_filler_chatter(self):
        self.write("eski.md", "Bez torbalara Ketenim logosu 8 cm eninde, tam ortaya.", updated_at="2026-03-28")
        diary = (
            "Günlük notlar\n\n"
            "Bugün çok güzel bir gün oldu. Her şey için bu konuyu da ekip ile konuştuk, "
            "ne kadar güzel bir ilerleme var, nasıl olacak bakalım.\n\n"
            "## Ketenim bez torba logosu\n\n"
            "Artık 5 santime indi, film parası almadı."
        )
        self.write("daily/2026-04-03.md", diary, updated_at="")
        result = self.store.context_for("claude", "Ketenim bez torba logosu için bu konu ne oldu, nasıl olacak?", strict=True)
        found = result["records"]
        self.assertEqual([r["id"] for r in found], ["eski", "daily/2026-04-03"])
        self.assertIn("5 santime", found[-1]["text"])
        self.assertNotIn("Bugün çok güzel", found[-1]["text"])
        ranges = delivered_ranges(result.evidence["daily/2026-04-03"], found[-1])
        self.assertIn("5 santime", "".join(diary[start:end] for start, end in ranges))

    def test_what_happens_while_it_searches_is_seen_before_delivery(self):
        def private():
            (self.vault / "private").mkdir()
            os.replace(self.vault / "konu", self.vault / "private/konu")
            try:
                os.symlink(self.vault / "private/konu", self.vault / "konu", target_is_directory=True)
            except OSError:
                pass  # no links here (Windows): the folder is just gone
        for name, change in (("deleted", lambda: (self.vault / "konu/k.md").unlink()), ("private", private),
                             ("repository", lambda: (self.vault / "konu/.git").mkdir())):
            with self.subTest(name):
                self.setUp()
                (self.vault / "konu").mkdir()
                self.write("konu/k.md", "Sauna sobası Oulu'dan geldi.")
                self.assertEqual(self.ids("sauna sobası oulu"), ["konu/k"])
                original, calls = self.store._eligible, []

                def eligible(*args, **kwargs):
                    result = original(*args, **kwargs)
                    if not calls:
                        change()
                    calls.append(1)
                    return result
                with patch.object(self.store, "_eligible", eligible):
                    self.assertEqual(self.ids("sauna sobası oulu"), [])
                self.assertGreater(len(calls), 1)

    def test_one_letter_wrong_in_the_explicit_search(self):
        self.assertEqual(self.ids("bisklet zinciri", False)[0], "b")

    def test_a_damaged_file_never_reaches_the_notes(self):
        wanted, index = self.ids("kombi bakımı ne zamandı"), self.store.state_dir / core.INDEX
        size = index.stat().st_size
        for turn, damage in enumerate((b"", b"no database", b"\xa5" * size, index.read_bytes()[:4096] + b"\xa5" * (size - 4096))):
            with self.subTest(turn):
                index.write_bytes(damage)
                self.write(f"d{turn}.md", f"Karavan{turn} aküsü değişti.")
                self.assertEqual(core.fill(self.store), 0)
                self.assertEqual(self.ids("kombi bakımı ne zamandı"), wanted)
                self.assertEqual(self.ids(f"karavan{turn} aküsü")[0], f"d{turn}")

    def test_a_damaged_schema_is_quoted_by_sqlite_and_no_text_any_more(self):
        wanted, index = self.ids("kombi bakımı ne zamandı"), self.store.state_dir / core.INDEX
        index.write_bytes(index.read_bytes().replace(b"PRIMARY KEY(word", b"PRIMARY KEY(wor\xb1"))
        self.assertTrue(core.missing(self.store))
        self.assertEqual(self.ids("kombi bakımı ne zamandı"), wanted)

    def test_an_index_of_other_notes_is_not_used(self):
        self.ids("kombi")
        other = (self.store.state_dir / core.INDEX).read_bytes()
        self.write("d.md", "Karavan aküsü değişti.")
        self.assertEqual(self.ids("karavan aküsü"), ["d"])
        self.write("e.md", "Sauna sobası.")
        self.assertEqual(self.ids("sauna sobası"), ["e"])
        (self.store.state_dir / core.INDEX).write_bytes(other)  # a backup put back beside newer notes
        self.assertEqual(self.ids("karavan aküsü"), ["d"])

    def test_private_notes_do_not_change_what_others_bring(self):
        self.write("n1.md", "Nilüfer: ayakkabı numarası 38.")
        self.write("n2.md", "Nilüfer mavi eşarp istedi.")
        before = self.ids("Nilüfer kaç numara giyiyordu")
        for n in range(60):
            self.write(f"g{n}.md", f"Bugün Nilüfer ile konuştuk, gün {n}.", visibility="private")
        self.assertEqual(self.ids("Nilüfer kaç numara giyiyordu"), before)

    def test_secrets_in_the_fields_of_a_task_are_masked(self):
        (self.vault / ".beyin-preferences.json").write_text('{"secret_filter": true}', encoding="utf-8")
        self.write("s.md", "Kumrular sigortası yenilenecek.", kind="task", next_action="password: Hunter2SuperGizli99")
        found = self.store.context_for("claude", "Kumrular sigortası", explicit=True)
        self.assertEqual([r["id"] for r in found["records"]], ["s"])
        self.assertNotIn("Hunter2", str(found))
        self.write("t.md", "Çınaraltı aidatı ödenecek.", kind="task", title="Aidat password: Hunter2SuperGizli99")
        for way in ({"explicit": True}, {"strict": True}):
            found = self.store.context_for("claude", "Çınaraltı aidatı", **way)
            self.assertIn("Aidat", found["records"][0]["title"])
            self.assertNotIn("Hunter2", str(found) + runtime.render_context(found, 8000)[0])
        self.assertEqual(self.ids("Hunter2SuperGizli99", strict=False), [])
        # A settings file that cannot be read counts as a filter that is on: the title is masked, not lost.
        (self.vault / ".beyin-preferences.json").write_text('{"secret_filter": true,}', encoding="utf-8")
        self.write("k.md", "Selami aranacak.", kind="task", title="Kombi bakımı password: Hunter2SuperGizli99",
                   next_action="Selami")
        found = self.store.context_for("claude", "kombi bakımı", explicit=True)
        self.assertEqual(found["records"][0]["id"], "k")
        self.assertIn("Kombi", found["records"][0]["title"])
        self.assertNotIn("next_action", found["records"][0])
        self.assertNotIn("Hunter2", str(found))

    def test_task_screen_spillover_does_not_leak_unscreened_more_records(self):
        (self.vault / ".beyin-preferences.json").write_text('{"secret_filter": true}', encoding="utf-8")
        for index in range(3):
            self.write(f"t{index}.md", "Deploy task.", kind="task", status="open",
                       next_action="password: Hunter2SuperGizli99")
        found = self.store.context_for("claude", "Hunter2SuperGizli99", explicit=True, limit=1)
        self.assertEqual(found["records"], [])
        self.assertNotIn("Hunter2", str(found))

    def test_two_pythons_share_one_index(self):
        self.assertEqual(core.fill(self.store), 0)
        found = subprocess.run([sys.executable, "-c", "import sys, unicodedata; unicodedata.unidata_version = '1.0'; "
                                "sys.path.insert(0, sys.argv[1]); import beyin_v3_search; print(beyin_v3_search.VERSION)",
                                str(ROOT / "template/.claude/scripts")], capture_output=True, text=True)
        self.assertEqual(found.stdout.strip(), core.VERSION, found.stderr)
        with core._open(self.store, "ro") as db:
            self.assertTrue(core._sound(db))
            self.assertEqual(core._waiting(db), [])

    def test_a_day_is_the_same_day_however_the_note_writes_it(self):
        promise = "Kamil ustaya balkon korkuluğu için söz verdik."
        for source, text in (("g.md", "Toplantı 2026-12-03. " + promise), ("g.md", "Toplantı 03.12.2026. " + promise),
                             ("2026-12-03 görüşme.md", "Toplantı notu. " + promise), ("g.md", "Toplantı 3 Aralık 2026. " + promise)):
            with self.subTest(source=source, text=text[:25]):
                self.setUp()
                self.write("aa.md", "Toplantı 2026-12-30. Nevin hanıma perde ölçüsü için söz verdik.")
                self.write("bb.md", "Toplantı 2026-11-03. Tarık beye zeytin siparişi için söz verdik.")
                self.write(source, text)
                for question in ("3 aralıkta kime söz vermiştik", "3 Aralık'taki toplantıda ne demiştik",
                                 "03.12.2026 tarihinde kime söz vermiştik"):
                    self.assertEqual(self.ids(question), [source[:-3]], question)

    def test_a_short_excerpt_selects_the_requested_date_instead_of_the_first_of_that_year(self):
        self.write("takvim.md", "2026-03-12 toplantı ertelendi.\n" + LONG + "\n2026-12-03 toplantı onaylandı.")
        for query in ("3 Aralıkta toplantı", "03.12.2026", "2026-12-03"):
            for mode in ({"list_mode": True}, {"budget_chars": 900}):
                with self.subTest(query=query, mode=mode):
                    found = self.store.retrieve(query, explicit=True, **mode)["records"][0]
                    self.assertIn("2026-12-03 toplantı onaylandı", found["text"])
                    self.assertNotIn("2026-03-12", found["text"])

    def test_a_day_written_in_words_scores_like_its_numeric_spelling_in_excerpts(self):
        start = "2026-12-03 arşiv taraması. 2026-03-12 eski teklif."
        meeting = "3 Aralık 2026 toplantı balkon korkuluğu için Kamil ustayla anlaşıldı."
        self.write("takvim.md", start + "\n" + LONG + "\n" + meeting)
        for query in ("2026-12-03 toplantı balkon korkuluğu", "03.12.2026 toplantı balkon korkuluğu"):
            for mode in ({"list_mode": True}, {"budget_chars": 900}):
                with self.subTest(query=query, mode=mode):
                    found = self.store.retrieve(query, explicit=True, **mode)["records"][0]
                    self.assertIn(meeting, found["text"])
                    self.assertNotIn("arşiv taraması", found["text"])

    def test_day_after_a_hyphen_in_the_file_name(self):
        self.write("Toplantı-2026-12-03.md", "Korkuluklar takılacak.")
        self.write("Rapor-04.12.2026.md", "Korkuluklar takılacak.")
        self.write("Sürüm-3.12.md", "Deneme yayını.")
        for day, expected in (("3 Aralık", "Toplantı-2026-12-03"), ("4 Aralık", "Rapor-04.12.2026")):
            with self.subTest(day=day):
                self.assertEqual(self.ids(day, strict=False)[:1], [expected])
                self.assertEqual(self.ids(day + "ta korkuluklar"), [expected])

    def test_a_hyphen_after_a_number_begins_no_day_and_a_second_note_of_a_day_keeps_it(self):
        self.write("Parça 88-2026-12-03.md", "Korkuluklar takılacak.")
        self.assertEqual(self.ids("3 Aralıkta korkuluklar"), [])
        self.write("2026-12-03.2.md", "Korkuluklar takılacak.")
        self.assertEqual(self.ids("3 Aralıkta korkuluklar"), ["2026-12-03.2"])

    def test_a_project_code_is_not_proof_of_a_case_number(self):
        self.write("right.md", "Dosya 2026/481. Zirkon duruşma.")
        self.write("other.md", "Dosya 2026/512. D-68 zirkon duruşma.")
        self.write("general.md", "D-68 zirkon duruşma.")
        for number, expected in (("2026/481", ["right"]), ("2026-999", ["general"])):
            with self.subTest(number=number, strict=True):  # no note of another case, but D-68 itself was asked for too
                self.assertEqual(self.ids(number + " D-68"), expected)
            for query, also in ((number + " D-68", None), (number, "D-68"), ("D-68", number)):
                with self.subTest(query=query, also=also):
                    self.assertEqual(self.ids(query, False, also=also), expected)
        self.assertEqual(set(self.ids("D-68")), {"other", "general"})

    def test_codes_names_and_grouped_numbers(self):
        self.write("2026-12-01-GÖREV-42.md", "Cuma günü kapandı.")
        self.write("karar.md", "D-68: vitrin mavi kalıyor.")
        self.write("teklif.md", "Çatı teklifi 18.500 lira.")
        self.assertEqual(self.ids("GÖREV-42 bitti mi"), ["2026-12-01-GÖREV-42"])
        self.assertEqual(self.ids("D-68'i hatırlat"), ["karar"])
        self.assertEqual(self.ids("d68 neydi"), ["karar"])
        self.assertEqual(self.ids("teklif 18500 müydü"), ["teklif"])

    def test_everyday_words_alone_bring_nothing(self):
        self.write("gun.md", "Bugün akşam geldim, sonra tamam dedim, yarın bakarım.")
        for prompt in ("bugün akşam geldim", "tamam sonra bakarım", "yarın gelsene akşam"):
            self.assertEqual(self.ids(prompt), [], prompt)

    def test_the_project_and_the_name_of_its_note(self):
        (self.vault / "bahce").mkdir()
        self.write("bahce/kararlar.md", "Çit yeşil boyanacak.", project="lale-bahce")
        self.assertEqual(self.ids("Lale Bahçe kararlar", project="lale-bahce"), ["bahce/kararlar"])
        self.assertEqual(self.ids("Lale Bahçe", project="lale-bahce"), [])

    def test_pasted_text_needs_more_than_common_words(self):
        for n in range(8):
            self.write(f"n{n}.md", f"rapor ekip toplantı bütçe karar tarih plan{n}")
        paste = "rapor ekip toplantı bütçe karar tarih " + " ".join(f"yapıştırılan{chr(97 + n % 26)}{n}" for n in range(130))
        self.assertEqual(self.ids(paste), [])
        self.assertEqual(self.ids(paste + " bisiklet zinciri arka fren balatası")[:1], ["b"])

    def test_a_spelling_never_tells_a_word_of_a_note_the_reader_may_not_see(self):
        self.write("x.md", "Zorblatex projesi.", visibility="private")
        self.write("y.md", "Zorblatey projesi.", project="garaj")
        for options in ({}, {"project": "ev"}):
            found = self.store.context_for("claude", "bisiklet zinciri zorblatec", explicit=True, **options)
            self.assertNotIn("zorblatex", str(found).lower())
        self.assertNotIn("zorblatey", str(found).lower())

    def test_a_changed_strong_note_does_not_let_a_weak_one_through(self):
        self.write("aku.md", "Karavan aküsü modeli seçildi: Varta 95 Ah, karavan aküsü modeli kesin.")
        self.write("tatil.md", LONG[:600] + " Karavan kiralamıştık, çocuklar tren modeli aldı.")
        question = "karavan aküsü modeli hangisi seçildi, faturaya ne yazacağım, garanti kaç yıl"
        self.assertEqual(self.ids(question)[0], "aku")
        (self.vault / "aku.md").write_text("Değişti.", encoding="utf-8")
        self.assertEqual(self.ids(question), [])

    def test_a_passage_carries_its_own_heading(self):
        text = "# Araba bakımı\n" + LONG[:800] + "\n```\n# eski ayar\n```\n## Dişçi\nDişçi randevusu Pelin hanımda, salı 15.30.\n"
        self.write("h.md", text)
        found = self.store.context_for("claude", "dişçi randevusu pelin", strict=True)["records"][0]["text"]
        self.assertIn("Dişçi randevusu", found)
        self.assertLessEqual(found.count("Araba bakımı"), 1)
        self.assertFalse(found.startswith("eski ayar"), found[:80])

    def test_a_release_that_knows_no_index_writes_and_the_index_follows(self):
        self.assertEqual(self.ids("kombi bakımı ne zamandı"), ["a"])
        self.write("d.md", "Kombi bakımı için yedek parça listesi: conta, sensör.")  # every release writes the event
        self.assertTrue(core.missing(self.store))
        self.assertIn("d", self.ids("kombi sensör conta"))
        with closing(sqlite3.connect(self.store.database)) as db, db:  # and one that writes none is seen by the number of notes
            db.execute("DELETE FROM records WHERE id='d'")
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall(), [])
        self.assertNotIn("d", self.ids("kombi sensör conta"))
        self.assertEqual(self.sql("SELECT count(*) FROM notes")[0], [(4,)])

    def test_a_damaged_index_is_built_again(self):
        wanted = self.ids("kombi bakımı ne zamandı")
        for damage in ("DROP TABLE postings", "DROP TABLE notes", "UPDATE state SET made_for='another'", "DELETE FROM state",
                       "UPDATE state SET sequence=99", "UPDATE state SET event='x 1'", "DELETE FROM notes WHERE id='a'"):
            with self.subTest(damage=damage):
                self.sql(damage)
                self.assertEqual(self.ids("kombi bakımı ne zamandı"), wanted)

    def test_a_reader_that_may_not_write_answers_from_memory(self):
        found = self.store.context_for("claude", "kombi bakımı ne zamandı", strict=True, write_passages=False)
        self.assertEqual([r["id"] for r in found["records"]], ["a"])
        self.assertFalse((self.store.state_dir / core.INDEX).exists())

    def test_a_command_finds_a_new_note_while_another_process_reads_the_index(self):
        self.ids("kombi")
        self.store.busy_timeout = 0
        with closing(sqlite3.connect(self.store.state_dir / core.INDEX)) as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM state").fetchall()
            self.write("e.md", "Ledün Matbaası katalog provası perşembe.")
            self.write("f.md", "Ledün Matbaası katalog provası iptal.", visibility="private")
            self.assertEqual(self.ids("Ledün Matbaası", False), ["e"])
            # One that may not write takes the index as it is, and says so.
            looked = runtime.MemoryStore(self.store.state_dir, self.vault, read_only=True)
            self.assertIn("incomplete", looked.context_for("claude", "Ledün Matbaası", explicit=True))
        self.assertEqual(self.ids("Ledün Matbaası", False), ["e"])
        self.assertNotIn("incomplete", looked.context_for("claude", "Ledün Matbaası", explicit=True))

    def test_a_companion_file_answers_once_something_is_written_in_it(self):
        from beyin_v3_companion import STARTERS
        for name, text in STARTERS.items():
            self.write("850-Companion/" + name, text.replace("\n", "\r\n") if name == "Core.md" else text)
        for question in ("çalışma biçimim nasıl olsun", "kaynak bağlantılarını nereye yazdık", "kullanıcının tercihleri"):
            self.assertEqual(self.ids(question, False), [], question)
        self.assertEqual(self.ids("threads", False), ["850-Companion/Threads"])
        self.store.close()
        self.setUp()
        self.write("850-Companion/Kurallar.md", STARTERS["Kurallar.md"] + "\n- Tarihleri gün ay yıl yaz.\n")
        self.assertEqual(self.ids("tarihleri nasıl yazayım", False), ["850-Companion/Kurallar"])

    def test_a_prompt_gets_the_note_and_not_its_sync_copy(self):
        text = "# Bakkal\nİzmir dükkanı için süt siparişi\nsalı günü {} koli\nödeme nakit\n"
        self.write("dukkan.md", text.format(7))
        self.write("dukkan 2.md", text.format(10))
        self.write("fatura.md", "# Fatura\nDoğalgaz faturası 640 lira\nson ödeme ayın dokuzu\notomatik talimat yok\n")
        self.write("Fatura 2.md", "# Fatura\nDoğalgaz faturası 580 lira\nson ödeme ayın dokuzu\notomatik talimat yok\n")
        self.write("perde.md", "Perde ölçüsü 240 santim.")
        self.write("perde-DESKTOP-4F7K2QX.md", "Perde ölçüsü 260 santim.")
        # A second note of the same meeting, and a copy whose note says nothing about the question.
        self.write("toplanti.md", "# Toplantı\nVeteriner toplantısı pazartesi.")
        self.write("toplanti 2.md", "# Toplantı\nVeteriner toplantısında mama markası seçildi.")
        self.write("kargo.md", "Desi fiyatı 42 lira.")
        self.write("kargo 2.md", "Kurye Tarık yarın gelecek.")
        for question, prompt, command in (
                ("İzmir dükkanı kaç koli süt", ["dukkan"], ["dukkan", "dukkan 2"]),
                ("doğalgaz faturası ne kadar", ["fatura"], ["Fatura 2", "fatura"]),
                ("perde ölçüsü kaç santim", ["perde"], ["perde", "perde-DESKTOP-4F7K2QX"]),
                ("veteriner toplantısı", ["toplanti", "toplanti 2"], ["toplanti", "toplanti 2"]),
                ("kurye Tarık ne zaman geliyor", ["kargo 2"], ["kargo 2"])):
            with self.subTest(question):
                self.assertEqual(sorted(self.ids(question)), prompt)
                self.assertEqual(sorted(self.ids(question, False)), command)

    def test_a_waiting_replacement_does_not_leave_the_old_note_in_use(self):
        self.ids("kombi")
        self.write("yeni.md", "Kombi bakımı artık 20 Nisan'da.", supersedes="a")
        found = self.store.context_for("claude", "kombi bakımı ne zamandı", strict=True, write_passages=False)
        self.assertEqual(found["records"], [])

    def test_while_a_large_index_is_built_the_command_says_so_and_the_hook_is_silent(self):
        self.ids("kombi")
        for n in range(20):
            self.write(f"n{n}.md", f"Karavan{n} aküsü değişti.")
        with patch.object(core, "fill", return_value=20):
            self.assertEqual(self.ids("kombi bakımı ne zamandı"), [])
            found = self.store.context_for("claude", "kombi bakımı ne zamandı", explicit=True)
            self.assertEqual((found["records"][0]["id"], found["incomplete"]), ("a", core.INCOMPLETE))
        self.assertEqual(self.ids("kombi bakımı ne zamandı"), ["a"])
        self.assertNotIn("incomplete", self.store.context_for("claude", "kombi bakımı", explicit=True))

    def test_the_worker_finishes_an_index_that_was_stopped_and_never_runs_twice(self):
        for n in range(30):
            self.write(f"n{n}.md", f"Karavan{n} aküsü değişti.")
        command = [sys.executable, str(ROOT / "template/.claude/scripts/beyin_v3_hook.py"), "--vault", str(self.vault), "--state",
                   str(self.store.state_dir), "--harness", "claude", "--worker", "--warm-passages"]

        def worker():
            done = subprocess.run(command, capture_output=True, text=True, timeout=60, env={**os.environ, "BEYIN_V3_INTERNAL": "1"})
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        with patch.object(core, "STEP", 0):
            core.fill(self.store, 0)  # stopped after its first part
        self.assertTrue(core.missing(self.store))
        with _ledger_lock(self.store.state_dir, lock_name="passage-warm.lock"):  # another one is at work
            worker()
        self.assertTrue(core.missing(self.store))
        worker()
        self.assertFalse(core.missing(self.store))
        self.assertEqual(self.ids("karavan29 aküsü")[0], "n29")

    def test_what_a_person_asks_for_in_few_words(self):
        for source, text in {"cm.md": "claude-mem kurulmayacak, sebep: her oturumda ayrı süreç açıyor.", "Klasörler.md": "Klasör düzeni: iş, ev, arşiv.",
                             "KVKK.md": "Başvuru süresi otuz gün.", "internet.md": "Kurulum cuma sabah 9 oldu.", "cpp.md": "C++ dersi salı akşamı.",
                             "c.not.md": "Vitamin C damla, sabah.", "dava.md": "Dosya 2026/481: duruşma 4 Mart.", "dava2.md": "Dosya 2026/512: duruşma 9 Mart.",
                             "kira.md": "Kira artışında m.344/1 uygulanır, tavan yıllık ortalama."}.items():
            self.write(source, text)
        for query, wanted in {"claude-mem kurulmalı mı": "cm", "klasör hakkında ne var": "Klasörler", "KVKK notunu göster": "KVKK",
                              "internet notunu göster": "internet", "2026/481 duruşma ne zaman": "dava", "m.344/1 ne diyordu": "kira"}.items():
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), [wanted])
        self.assertEqual(self.ids("C++", False)[:1], ["cpp"])
        self.assertEqual(self.ids("2026/999 duruşma ne zaman"), [])

    def test_alternate_wording_keeps_exact_note_names(self):
        self.write("notes/İş.md", "Vardiya pazartesi başlıyor.")
        self.write("sayaç.md", "Fatura ay sonunda.", title="Su")
        for name in ("İş", "İş notunu göster"):
            for query, also in ((name, "bisiklet zinciri"), ("bisiklet zinciri", name)):
                with self.subTest(query=query, also=also):
                    self.assertEqual(self.ids(query, False, also=also), ["notes/İş", "b"])
        self.assertEqual(set(self.ids("İş", False, also="Su")), {"notes/İş", "sayaç"})
        self.assertEqual(self.ids("İş", False, also="İş notunu göster"), ["notes/İş"])

    def test_a_name_made_of_stopwords(self):
        self.write("notes/İş.md", "Vardiya pazartesi başlıyor.")
        self.write("sayaç.md", "Fatura ay sonunda.", title="Su")
        self.write("ahır.md", "Eyer yenilendi.", aliases=["At"])
        self.write("Current Status.md", "Waiting for review.")
        self.write("başka.md", "İş, su, at, current status. Ders notunu göster.")
        for name, note in (("İş", "notes/İş"), ("Su", "sayaç"), ("At", "ahır"), ("Current Status", "Current Status")):
            with self.subTest(name):
                self.assertEqual(self.ids(name), [])
                self.assertEqual(self.ids(name, False), [note])
        for query, note, others in (("İş notunu göster", "notes/İş", ["başka"]), ("Su dosyasını aç", "sayaç", [])):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query, False), [note, *others])
                self.assertEqual(self.ids(query), [note])

    def test_note_name_requests_accept_oku_bul_getir(self):
        self.write("notes/İş.md", "Vardiya pazartesi başlıyor.")
        self.write("sayaç.md", "Fatura ay sonunda.", title="Su")
        self.write("KVKK.md", "Başvuru süresi otuz gün.", title="KVKK")
        self.write("notlar.md", "Log satırları ve hata sebebi.")
        for query, note in (
            ("İş notunu oku", "notes/İş"),
            ("İş notunu okur musun", "notes/İş"),
            ("İş notunu bul", "notes/İş"),
            ("İş notunu getir", "notes/İş"),
            ("Su dosyasını bulur musun", "sayaç"),
            ("Su notunu getirir misin", "sayaç"),
            ("KVKK notunu oku", "KVKK"),
            ("KVKK'yı oku", "KVKK"),
        ):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), [note])
                self.assertEqual(self.ids(query, False)[:1], [note])
        for prompt in ("log dosyasını oku", "hata sebebini bul"):
            with self.subTest(silent=prompt):
                self.assertEqual(self.ids(prompt), [])

    def test_note_name_requests_fold_turkish_uppercase_request_words(self):
        from beyin_v3_passage import note_name
        self.write("notes/İş.md", "Vardiya pazartesi başlıyor.")
        self.write("sayaç.md", "Fatura ay sonunda.", title="Su")
        self.write("KVKK.md", "Başvuru süresi otuz gün.", title="KVKK")
        for query, expected in (
            ("Su notunu GETİR", "Su"),
            ("İş notunu AÇABİLİR MİSİN", "İş"),
            ("KVKK notu İlgili", "KVKK"),
            ("Su notunu KISACA AÇIKLA", "Su"),
            ("PEKİ Su notunu GETİR", "Su"),
            ("SU NOTUNU GETIR", "SU"),
            ("Su notunu DEĞİŞTİR", None),
            ("Doktorun notu İYİ değil", None),
            ("Bu ay fatura notu GELDİ", None),
        ):
            with self.subTest(note_name=query):
                self.assertEqual(note_name(query), expected)
        for query, note in (
            ("Su notunu GETİR", "sayaç"),
            ("İş notunu AÇABİLİR MİSİN", "notes/İş"),
            ("KVKK notu İlgili", "KVKK"),
            ("PEKİ Su notunu KISACA AÇIKLA", "sayaç"),
        ):
            with self.subTest(strict=query):
                self.assertEqual(self.ids(query), [note])

    def test_only_visible_names_count_when_the_name_is_a_stopword(self):
        self.write("Su.md", "Sayaç değişti.")
        self.write("özel/Su.md", "Abone numarası.", visibility="private")
        self.write("eski/Su.md", "Eski fatura.", status="archived")
        self.assertEqual(self.ids("Su notunu göster"), ["Su"])
        self.assertEqual(self.ids("Şu", False), ["Su"])
        self.write("ikinci/Su.md", "Depo doldu.")
        self.assertEqual(self.ids("Su notunu göster"), [])
        for query in ("Su", "Su notunu göster"):
            self.assertEqual(sorted(self.ids(query, False)), ["Su", "ikinci/Su"])
        self.write("daily/At.md", "Bugünkü antrenman.")
        self.assertEqual(self.ids("At notunu göster"), [])

    def test_two_notes_of_the_name_that_was_asked_for_both_come(self):
        for project in ("Alfa", "Beta"):
            self.write(f"projeler/{project}/Toplantı planı.md", f"{project} ekibiyle salı toplantısı, bütçe ve takvim.")
        for query in ("Toplantı planı notuna bak", "Toplantı planı notunda ne yazıyor", "Toplantı planı dosyasından özetle", "Toplantı planı notunu aç"):
            with self.subTest(query=query):
                self.assertEqual(sorted(self.ids(query)), ["projeler/Alfa/Toplantı planı", "projeler/Beta/Toplantı planı"])

    def test_matching_note_names_are_not_lost_to_a_reminder_that_mentions_them(self):
        self.write("Alfa/Kira.md", "Ödeme günü cuma.")
        self.write("Beta/Kira.md", "Dekont bankada.")
        wanted = ["Alfa/Kira", "Beta/Kira"]
        self.assertEqual(sorted(self.ids("Kira notuna bak")), wanted)

        question = "Kira notunda ne yazıyor"
        self.write("Yapılacaklar.md", question + "?")
        self.assertEqual(sorted(self.ids(question)), wanted)
        self.assertIn("Yapılacaklar", self.ids(question, False))
        self.assertIn(self.ids(question, limit=1)[0], wanted)

    def test_a_name_of_more_notes_than_a_prompt_gets_and_a_stock_name_stay_questions(self):
        for n in range(4):
            self.write(f"P{n}/Bütçe.md", f"Toplam {n}00.000 TL.")
            self.assertEqual(len(self.ids("Bütçe notuna bak")), n + 1 if n < 3 else 0)
        for name in ("A", "B"):
            self.write(name + "/Kurallar.md", "Kural " + name)
        self.assertEqual(self.ids("Kurallar notuna bak"), [])

    def test_shared_note_names_keep_turkish_case_variants(self):
        for left, right in (("KITAP", "kitap"), ("İzmir", "IZMIR"), ("DİYARBAKIR", "Diyarbakır")):
            paths = ["A/" + left, "B/" + right]
            for path in paths:
                self.write(path + ".md", "Yeni kayıt.")
            for name in (left, right):
                with self.subTest(name=name):
                    self.assertEqual(sorted(self.ids(name + " notuna bak")), paths)

    def test_duplicate_name_check_uses_only_current_visible_titles_and_aliases(self):
        self.write("A/Ev.md", "Ödeme 1 Nisan.", title="Kira")
        self.write("B/Ofis.md", "Ödeme 5 Nisan.", aliases=["Kira"])
        self.write("Yapılacaklar.md", "Kira notunu aç?")
        self.write("C/Kira.md", "Eski dekont.")
        self.write("D/Kira.md", "Gizli.", visibility="private")
        (self.vault / "C/Kira.md").rename(self.vault / "C/Eski.md")
        self.assertEqual(sorted(self.ids("Kira notunu aç")), ["A/Ev", "B/Ofis"])

    def test_exact_title_limit_applies_after_project_filtering(self):
        for n in range(64):
            self.write(f"archive-{n}/Su.md", "Eski sayaç.", project="archive")
        self.write("shop/Su.md", "Yeni sayaç.", project="shop")
        for query, strict, also in (("Su", False, None), ("Su notunu göster", True, None),
                                    ("missingterm", False, "Su")):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query, strict, also=also, project="shop", limit=1), ["shop/Su"])

    def test_a_second_visible_title_after_the_first_batch_stays_ambiguous(self):
        self.write("a/Su.md", "Ön sayaç.", project="shop")
        for n in range(63):
            self.write(f"archive-{n}/Su.md", "Eski sayaç.", project="archive")
        self.write("z/Su.md", "Arka sayaç.", project="shop")
        self.assertEqual(self.ids("Su notunu göster", project="shop", limit=1), [])
        self.assertEqual(self.ids("Su", False, project="shop"), ["a/Su", "z/Su"])

    def test_exact_note_name_is_found_even_when_many_notes_mention_its_word(self):
        for index in range(70):
            self.write(f"n{index}.md", "Bu iş bitti, su içildi, diğer iş bekliyor, iş listesi tamam.")
        self.write("notes/İş.md", "Haftalık toplantılar, proje teslim tarihleri ve ekip görevleri burada takip edilir.\n" * 3,
                   title="İş")
        self.write("takip.md", "Aylık sayaç ve abonelik notları burada durur.\n" * 3, aliases=["Su"])
        self.assertEqual(self.ids("İş", False), ["notes/İş"])
        self.assertEqual(self.ids("İş notunu göster"), ["notes/İş"])
        self.assertEqual(self.ids("Su", False), ["takip"])
        self.assertEqual(self.ids("Su notunu göster"), ["takip"])

    def test_how_a_turkish_person_names_a_thing(self):
        """note: text of the note, then what brings it first. "?" before a question: the command, not the prompt hook."""
        for note, text, *asked in (
            ("site yönetimi", "Yönetici Türkan Hanım, aidat 850 TL.", "Türkan Hanım kim", "turkan hanim kimdi", "Türkan Hanım'ın numarası",
             "bu Türkan Hanım kimdi ya", "Türkan Hanım ile ne konuştuk"),
            ("servis", "Kazana bakan Necdet Bey 0532 111 22 33.", "Necdet Bey", "Necdet Bey nerede oturuyor", "necdetin telefonu"),
            ("köy", "Fındıkları Rasim topluyor, Makbule kurutuyor.", "Rasim dayı kim", "Makbule teyze", "Rasim Usta kim"),
            ("okul", "Tolunay Hoca, veli toplantısı perşembe.", "Tolunay Hoca kim", "tolunay hocanın numarası"),
            ("ustalar", "Muhasebeci:Sevgül 0532\nhocası=Nilgün\nDr.Aytekinhan salı\nAv.Perihan", "Sevgül kim", "sevgul kim", "Nilgün kim",
             "Aytekinhan kim", "doktor Aytekinhan", "avukat Perihan kim"),
            ("yazlık", "Bodrum'daki evin anahtarı Saniye'de.", "Bodrum", "Bodrum hakkında ne var", "Saniye kim"),
            ("rota", "Vapur İzmir–Datça arası. 📍Kartepe'deki kulübe.", "Datça", "Kartepe", "kartepedeki kulübe"),
            ("düğün", "Gülbahar+Feridun, 14 Haziran. Tunçay&Oylum gelecek.", "Feridun kim", "Oylum kim"),
            ("Kira sözleşmesi", "Ev sahibi Nurettin Aksoy. Kira 24.500 TL.", "kira ne kadar", "kiram ne kadar", "?kiram kaç lira", "?kiramız"),
            ("pasaport", "Vize için fotoğraf ve davetiye.", "?vizem için ne lazım"),
            ("aile", "Anne tarafı: hırka bedeni 44.", "?annem", "?annemin bedeni"),
            ("hukuk", "Dava dilekçesi 12 Ocakta verildi.", "?davam ne oldu"),
            ("nişan", "Nişan 21 Eylül, salon 300 kişilik.", "nişan ne zaman", "nişana kaç kişi geliyor", "nişanım"),
            ("Web sitesi", "Alan adı mart ayında yenilenecek.", "Web sitesi notunu göster", "web sitesi notumu aç", "?Web sitesi notumu aç"),
            ("Test planı", "Önce giriş, sonra ödeme.", "Test planı notumu aç", "Test planı dosyasını aç"),
            ("KVKK metni", "Avukat onayladı.", "KVKK notunu göster", "KVKK notuna bak", "KVKK notunda ne yazıyor", "KVKK dosyasından özetle"),
            ("Ekran kartı", "RTX olanı 32 bin liraydı.", "Ekran kartı notunu göster"),
            ("Genel notlar", "Ufak tefek şeyler.", "Genel notlar notunu göster"),
            ("Toplantı notları", "Notlar ve fikirler, notlar ve fikirler burada."),
            ("Fikirler", "Balkona limon ağacı.", "Fikirler notumu aç", "?Fikirler notumu aç", "Fikirler notuna bak",
             "?Fikirler notuna bak", "fikirler notumda ne var", "Fikirler notunda ne yazıyordu", "Fikirler notumda ne yazıyor", "Fikirler dosyasına bakar mısın"),
            ("2025-733 Esas", "Kiracı tahliye, Rıza Bey.", "2025/733", "2025-733", "?2025/733 dosyası ne durumda"),
            ("2025_812 icra", "Alacaklı banka.", "2025/812 kimin"),
            ("2025-944-kat-ihtari", "Yönetici aradı.", "2025/944", "?2025/944 dosyası ne durumda"),
            ("esas-2025-615", "Bilirkişi bekleniyor.", "2025/615", "2025-615", "?2025/615 dosyası ne durumda"),
            ("Müvekkil/2025-377-demir/keşif", "Bilirkişi geldi.", "2025/377", "?2025/377 keşfi ne zamandı"),
            ("Müvekkil/2024-518 Demir/duruşma", "Tanık listesi eksik.", "2024/518", "?2024/518 duruşma ne zaman"),
            ("istinaf", "Dosya no 2024 / 655, dilekçe verilecek.", "2024/655 ne zaman", "?2024/655 ne zaman"),
            ("merhaba", "Selam, günaydın, iyi akşamlar, kolay gelsin.", "merhaba notunu göster"),
            ("kural", "Kaydet, sonra aynen kopyala, pencereyi kapat. Anlaştık.")):
            self.write(note + ".md", text, title=note.split("/")[-1])
            self.asked = getattr(self, "asked", []) + [(question, note) for question in asked]
        self.write("mail.md", "tuncel@ornek.com, https://ornek.com/melisa/yazi, C:\\kayit\\orkun")
        for question, note in self.asked:
            with self.subTest(question):
                self.assertEqual(self.ids(question.lstrip("?"), question[0] != "?")[:1], [note])
        for prompt in ("merhaba", "selam", "günaydın", "iyi akşamlar", "kolay gelsin", "anlaştık", "aynen", "kaydet", "kopyala", "kapat",
                       "tuncel kim", "melisa kim", "orkun kim", "dilekçe ne zaman", "abi bana anahtar şablonu yaz",
                       "selam abi", "yenilenecek abi", "anahtarı hocam"):
            with self.subTest(prompt):
                self.assertEqual(self.ids(prompt), [])
        # No note of that number: the rest of the question still counts, but never the note of another case.
        found = self.ids("2025/734 dilekçesi, limon ağacı", False)
        self.assertEqual((found[0], "hukuk" in found, "istinaf" in found), ("Fikirler", True, False))

    def test_an_automatic_question_with_only_weak_matches_does_not_open_them_all(self):
        question = "zirkon panjur süpürge baklava mandalina fatura klima balkon portakal çikolata pergola iskonto"
        for i, word in enumerate(question.split()):
            self.write(f"parça{i}.md", word)
        self.assertEqual(core.fill(self.store), 0)
        with patch.object(self.store, "_source", wraps=self.store._source) as source:
            self.assertEqual(self.ids(question), [])
            self.assertEqual(source.call_count, 0)
        self.assertTrue(self.ids(question, strict=False))
        self.write("birlikte.md", question)
        self.assertEqual(self.ids(question), ["birlikte"])

    def test_notes_that_were_moved_away_do_not_have_their_folder_listed(self):
        for i in range(5):
            self.write(f"Çalışma/Şişe {i}.md", "Mavi Çınar sergisi.")
        self.write("sergi.md", "Mavi Çınar sergisi cuma günü saat 14.00'te açılıyor, salon Kadıköy'de.")
        self.assertEqual(core.fill(self.store), 0)
        (self.vault / "Çalışma").rename(self.vault.parent / "Çalışma")
        (self.vault / "Çalışma").mkdir()
        for strict in (True, False):
            with self.subTest(strict=strict), patch.object(runtime.os, "listdir", wraps=os.listdir) as listdir:
                self.assertEqual(self.ids("Mavi Çınar sergisi", strict), ["sergi"])
                self.assertEqual(listdir.call_count, 0)

    def test_a_missing_dotted_name_does_not_send_the_reader_through_the_whole_vault(self):
        question = "fatura palmiye baklava gazoz çikolata mandalina lamba süpürge otopark balkon"
        for i, word in enumerate(question.split() * 6):
            self.write(f"parça{i}.md", word)
        self.assertEqual(core.fill(self.store), 0)
        with patch.object(self.store, "_source", wraps=self.store._source) as source:
            self.assertEqual(self.ids(question + " safir.com"), [])
            self.assertLess(source.call_count, 60)

    def test_a_dotted_name_can_lift_a_weak_match(self):
        self.write("adres.md", "Müşteri paneli zirkon.com adresinde.")
        self.assertEqual(self.ids("zirkon.com faturası"), ["adres"])

    def test_a_very_long_prompt_is_read_once(self):
        # One word of 300,000 letters and a log full of numbers each took minutes, and the opening of the session with them.
        for pasted in ("x" * 300_000, "".join(f"satır {n}\n" for n in range(25_000))):
            started = time.process_time()
            self.ids("merhaba " + pasted)
            self.assertLess(time.process_time() - started, 10)

    def test_a_long_note_is_cut_around_the_form_that_was_found(self):
        filler = "\n\n".join(f"Balkon saksısı {n}: toprak, gübre, sulama takvimi." for n in range(300))
        for name, said, *asked in (("ev", "Kira 24.900 TL.", "kiram ne kadar", "24900"), ("aile", "Anne telefonu 555 12 34.", "annemin"),
                                   ("tasinma", "Yeni adres Moda.", "adresi"), ("gunluk", "2026-12-03: bütçe konuşuldu.", "3 aralıkta"),
                                   ("cati", "3 Aralık toplantısı: çatı onarılacak.", "3 aralıkta çatı ne oldu")):
            header = "Oluşturma: 2026-12-03, sürüm 3" if name == "cati" else ""
            self.write(name + ".md", f"{header}\n\n{filler}\n\n{said}\n\n{filler}")
            for question in asked:
                for listed in (False, True):
                    with self.subTest(question=question, listed=listed):
                        found = self.store.context_for("claude", question, explicit=True, list_mode=listed)["records"][0]
                        self.assertEqual((found["id"], said in found["text"]), (name, True))

    def test_short_excerpts_keep_the_whole_amount_instead_of_a_larger_one(self):
        for i, (number, written) in enumerate((("18500", "18.500"), ("18.500", "18.500"), ("18.500", "18500"))):
            self.write(f"teklif{i}.md", "Yenileme 18.500.000 TL.\n" + LONG + f"\nOnarım {written} TL.", project=f"ev{i}")
            for mode in ({"list_mode": True}, {"budget_chars": 900}):
                with self.subTest(number=number, written=written, mode=mode):
                    result = self.store.retrieve(number, explicit=True, project=f"ev{i}", **mode)
                    excerpt = result["records"][0]["text"]
                    self.assertIn(f"Onarım {written} TL", excerpt)
                    self.assertNotIn("18.500.000", excerpt)

    def test_short_excerpts_distinguish_prices_by_their_fractional_part(self):
        self.write("teklif.md", "Yenileme 18.500,00 TL.\n" + LONG + "\nKapı onarımı 18500,50 TL.")
        for query, expected in (("Kapı onarımı 18.500,50 TL", "18500,50"), ("18.500,50", "18500,50"),
                                ("18500,50", "18500,50")):
            for mode in ({"list_mode": True}, {"budget_chars": 900}):
                with self.subTest(query=query, mode=mode):
                    excerpt = self.store.retrieve(query, explicit=True, **mode)["records"][0]["text"]
                    self.assertIn(expected, excerpt)

    def test_a_whole_price_prefers_zero_cents_to_a_different_price(self):
        self.write("teklif.md", "Yenileme 18.500,50 TL.\n" + LONG + "\nKapı onarımı 18500,00 TL.")
        for query in ("Kapı onarımı 18500 TL", "18.500", "18.500,00"):
            for mode in ({"list_mode": True}, {"budget_chars": 900}):
                with self.subTest(query=query, mode=mode):
                    excerpt = self.store.retrieve(query, explicit=True, **mode)["records"][0]["text"]
                    self.assertIn("18500,00", excerpt)

    def test_a_number_alone_finds_notes_in_the_command(self):
        self.write("kat.md", "Depo 3 numarada.")
        self.assertEqual(self.ids("3", False)[:1], ["kat"])

    def test_short_excerpts_keep_the_requested_programming_language(self):
        for i, (asked, other) in enumerate((("C++", "C#"), ("C#", "C++"))):
            self.write(f"ders{i}.md", f"{other} dersi ertelendi.\n" + LONG + f"\n{asked} dersi perşembe.", project=f"kurs{i}")
            for mode in ({"list_mode": True}, {"budget_chars": 900}):
                with self.subTest(asked=asked, mode=mode):
                    result = self.store.retrieve(asked.lower() + " dersi", project=f"kurs{i}", explicit=True, **mode)
                    excerpt = result["records"][0]["text"]
                    self.assertIn(f"{asked} dersi perşembe.", excerpt)
                    self.assertNotIn(other, excerpt)

    def test_a_single_language_does_not_outweigh_the_requested_schedule(self):
        self.write("ders.md", "C++ kursu özet.\n" + LONG + "\nDers programı: perşembe 14.00, sınıf 204.")
        for mode in ({"list_mode": True}, {"budget_chars": 900}):
            with self.subTest(mode=mode):
                result = self.store.retrieve("C++ ders programı", explicit=True, **mode)
                self.assertIn("sınıf 204", result["records"][0]["text"])

    def test_repeated_languages_do_not_rescan_all_earlier_hits_for_each_block(self):
        import beyin_v3_passage as passage
        text = "C# dersleri.\n\n" + "C++ dersleri.\n\n" * 500 + "C++ atölyesi perşembe."
        comparisons = 0

        class Start(int):
            def __le__(self, other):
                nonlocal comparisons
                comparisons += 1
                return super().__le__(other)

            def __gt__(self, other):
                nonlocal comparisons
                comparisons += 1
                return super().__gt__(other)

        blocks = [(head, Start(start), end) for head, start, end in passage.split_blocks(text)]
        with patch.object(passage, "split_blocks", return_value=blocks):
            start, end, _ = runtime._locate_matching_passage(text, "C++ atölyesi")
        self.assertIn("perşembe", text[start:end])
        self.assertLess(comparisons, len(blocks) * 20)

    def test_a_command_reads_the_notes_it_may_show_and_only_counts_the_rest(self):
        for i in range(120):
            self.write(f"elma{i:03}.md", "Elma ağacı budandı. " + "Bahçede olağan işler. " * (i % 40), project="a" if i % 2 else "b")
        read, eligible = [], self.store._eligible

        def counted(*args, records=None, **options):
            read.extend(r["id"] for r in records)
            return eligible(*args, records=records, **options)
        with patch.object(self.store, "_eligible", counted):
            found = self.store.context_for("claude", "elma ağacı", explicit=True)
        self.assertLess(len(set(read)), 60)
        self.assertEqual((len(found["records"]), found["omitted_count"], found["truncated"]), (5, 115, True))
        # The index does not know projects: there every match is still looked at.
        self.assertEqual(self.store.context_for("claude", "elma ağacı", explicit=True, project="a")["omitted_count"], 55)
        for i in range(60):  # closed tasks match better and still come last
            self.write(f"tasks/elma{i}.md", "Elma ağacı elma ağacı." + " iş" * i, kind="task", status="done", title="Elma ağacı")
        self.assertEqual(self.ids("elma ağacı", strict=False), [r["id"] for r in found["records"]])

    def test_closed_tasks_leave_their_places_to_open_notes_in_a_prompt(self):
        for i in range(3):
            self.write(f"tasks/fener{i}.md", "Zirkon fener bakımı." + " iş" * i, kind="task", status="done", title=f"Zirkon fener {i}")
            self.write(f"fener{i}.md", "Zirkon fener bakımı bekliyor. " + "Olağan işler sürüyor. " * (i + 3))
        self.assertEqual(self.ids("zirkon fener ne zaman konuşmuştuk"), ["fener0", "fener1", "fener2"])

    def test_closed_tasks_do_not_fill_the_first_batch_before_open_notes(self):
        for i in range(24):
            self.write(f"tasks/fener{i}.md", "Zirkon fener bakımı.", kind="task", status="done", title=f"Zirkon fener {i}")
        self.write("bakım.md", "Zirkon fener bakımı bekliyor.")
        self.assertEqual(core.fill(self.store), 0)
        self.assertEqual(self.ids("zirkon fener", limit=1), ["bakım"])
        self.assertEqual([r["id"] for r in self.store.candidates("zirkon fener", limit=1)], ["bakım"])
        self.assertEqual(len(self.ids("zirkon fener", limit=3)), 3)
        self.assertEqual(self.ids("zirkon fener", statuses="done", limit=1), ["tasks/fener0"])

    def test_a_closed_task_can_still_confirm_the_topic_after_a_title_match(self):
        self.write("tasks/ad.md", "Zirkon fener bakım bedeli." + " iş" * 250, kind="task", status="done", title="Zirkon fener")
        self.write("tasks/eski.md", "Zirkon fener bakım bedeli.", kind="task", status="done", title="Önceki hesap")
        self.write("plan.md", "Zirkon fener bakımı bekliyor." + " iş" * 100)
        query = "zirkon fener ne kadar"
        self.assertEqual(self.ids(query, limit=2), ["plan", "tasks/ad"])
        self.assertEqual(self.ids(query, limit=1), ["plan"])

    def test_short_wording_rescues_a_service_date_from_household_chatter(self):
        self.write("ev.md", "Evde sıcak su kesilince önce vanaya baktım. Tesisatçı alt katta kaçak buldu.")
        self.write("duvar.md", "Usta evde su borusu değişimi için fiyat verdi.")
        spoken = "evde sıcak su için ne zaman usta çağırmıştık bakım için fiyat neydi"
        topic = "kombi bakımı"
        for first, other in ((spoken, topic), (topic, spoken)):
            with self.subTest(first=first):
                self.assertEqual(self.ids(first, False, also=other, limit=1), ["a"])

    def test_two_wordings_bring_the_notes_of_both(self):
        self.assertEqual(set(self.ids("bisiklet zinciri", False, also="kombi ustası")), {"a", "b"})
        self.write("dava.md", "Dosya 2026/481: zirkon kristal platin duruşma.")
        self.write("dava2.md", "Dosya 2026/512: duruşma 9 Mart.")
        self.write("vergi.md", "Vergi beyannamesi martta.", project="atlas")
        self.write("diger.md", "Başka not.", project="atlas")
        for query, also, project, wanted in (
                ("2026/999 duruşma", "hearing date", None, []), ("duruşma", "2026/999 duruşma", None, []),
                ("2026/481 duruşma", "hearing date", None, ["dava"]), ("2026/481", "zirkon kristal platin", None, ["dava"]),
                ("atlas vergi", "atlas", "atlas", ["vergi"])):
            with self.subTest(query=query, also=also):
                self.assertEqual(self.ids(query, False, also=also, project=project), wanted)

    def test_case_number_in_a_lower_scoring_passage_still_selects_its_note(self):
        self.write("hearing.md", "Dosya 2026/481.\n" + LONG + "\nzirkon kristal duruşma tutanak.")
        self.write("other.md", "Dosya 2026/512. Zirkon kristal duruşma tutanak.")
        self.write("general.md", "Zirkon kristal duruşma tutanak.")
        query = "2026/481 zirkon kristal duruşma tutanak"
        for strict in (True, False):
            with self.subTest(strict=strict):
                self.assertEqual(self.ids(query, strict), ["hearing"])

    def test_code_match_survives_a_higher_scoring_alternate_wording(self):
        self.write("hearing.md", "Dosya 2026/481.\n" + LONG + "\nzirkon kristal duruşma tutanak.")
        terms = "zirkon kristal duruşma tutanak"
        for query, also in (("2026/481", terms), (terms, "2026/481")):
            for mode in ({"list_mode": True}, {"budget_chars": 900}):
                with self.subTest(query=query, mode=mode):
                    result = self.store.retrieve(query, explicit=True, also=also, **mode)
                    self.assertEqual([r["id"] for r in result["records"]], ["hearing"])
                    self.assertIn("2026/481", result["records"][0]["text"])

    def test_requested_case_selects_the_excerpt_even_when_another_case_has_the_project_code(self):
        self.write("hearing.md", "D-68 2026/512 zirkon kristal duruşma tutanağı pazartesi.\n" + LONG + "\n2026/481 duruşma cuma.")
        for number in ("2026/481", "2026-481"):
            for query, options in ((number + " D-68 zirkon kristal duruşma tutanağı", {"strict": True}),
                                   (number, {"explicit": True, "also": "D-68", "list_mode": True}),
                                   ("D-68", {"explicit": True, "also": number})):
                with self.subTest(query=query, options=options):
                    result = self.store.retrieve(query, budget_chars=900, **options)
                    excerpt = result["records"][0]["text"]
                    self.assertIn("2026/481 duruşma cuma", excerpt)
                    self.assertNotIn("2026/512", excerpt)

    def test_short_excerpts_show_the_requested_case_even_with_more_terms_elsewhere(self):
        self.write("hearing.md", "Dosya 2026/512 zirkon kristal duruşma tutanak.\n" + LONG + "\nDosya 2026/481. Cuma.")
        for number in ("2026/481", "2026-481", "2026_481"):
            for mode in ({"list_mode": True}, {"budget_chars": 900}):
                with self.subTest(number=number, mode=mode):
                    result = self.store.retrieve(number + " zirkon kristal duruşma tutanak", explicit=True, **mode)
                    self.assertEqual([r["id"] for r in result["records"]], ["hearing"])
                    excerpt = result["records"][0]["text"]
                    self.assertIn("2026/481", excerpt)
                    self.assertNotIn("2026/512", excerpt)

    def test_case_excerpts_do_not_get_stuck_on_a_summary_or_title(self):
        # A note about one file only is still cut where most of the words are.
        cases = (("Dosya 2026/481 özet.", "Dosya 2026/481 zirkon kristal."),
                 ("Dosya 2026/481 özet. Dosya 2026/512.", "Dosya 2026/481 zirkon kristal."))
        for i, (start, answer) in enumerate(cases):
            self.write(f"hearing{i}.md", start + "\n" + "Not. " * 200 + "\n" + answer, project=f"trial{i}")
            for query in ("2026/481 zirkon kristal", "dosya 2026/481 zirkon kristal"):
                for mode in ({"list_mode": True}, {"budget_chars": 900}):
                    with self.subTest(start=start, query=query, mode=mode):
                        result = self.store.retrieve(query, explicit=True, project=f"trial{i}", **mode)
                        self.assertIn(answer, result["records"][0]["text"])

    def test_file_numbers_with_hyphen_or_underscore_stay_isolated(self):
        self.write("dava.md", "Dosya 2026/481: zirkon kristal duruşma 4 Mart.")
        self.write("dava2.md", "Dosya 2026/512: zirkon kristal duruşma 9 Mart.")
        self.write("genel.md", "Zirkon kristal duruşma hazırlık listesi.")
        for query in ("2026-999 zirkon duruşma", "2026_999 zirkon duruşma"):
            with self.subTest(strict=True, query=query):
                self.assertEqual(self.ids(query), [])
            with self.subTest(strict=False, query=query):
                self.assertEqual(self.ids(query, False), ["genel"])
        for query in ("2026-481 zirkon duruşma", "2026_481 zirkon duruşma"):
            with self.subTest(existing=query):
                self.assertEqual(self.ids(query, False), ["dava"])
        for query, also in (("2026-999 duruşma", "hearing date"), ("duruşma", "2026_999 duruşma")):
            with self.subTest(query=query, also=also):
                self.assertEqual(self.ids(query, False, also=also), ["genel"])
        # Dates and year spans are not case numbers and keep bringing matching case notes.
        for query in ("2026-12-03 zirkon duruşma", "2026-2027 zirkon duruşma"):
            with self.subTest(non_case=query):
                self.assertIn("dava", self.ids(query, False))

    def test_nobody_gets_an_untrusted_or_rejected_note_and_a_retired_one_only_by_its_status(self):
        self.write("u.md", "Teleferik ihalesi kazanıldı.", trust="untrusted")
        self.write("r.md", "Teleferik ihalesi kaybedildi.", kind="inference", status="rejected", rejected_at="2026-10-12")
        self.write("e.md", "Teleferik ihalesi ertelendi.", status="archived")
        for strict in (True, False):
            for audience in ("public", "internal", "private"):
                self.assertEqual(self.ids("teleferik ihalesi ne oldu", strict, audience=audience), [])
        self.assertEqual(self.ids("teleferik ihalesi", False, statuses=["archived"]), ["e"])
        self.assertEqual(self.sql("SELECT words FROM notes WHERE id IN ('u', 'r')")[0], [("1",), ("1",)])

    def test_the_search_files_of_older_releases_go(self):
        old = [self.store.state_dir / name for name in ("passages.sqlite3", "passages.sqlite3-journal", "passages.json", "token-counts.json")]
        for path in old:
            path.write_bytes(b"words of notes")
        self.assertEqual(core.fill(self.store), 0)
        self.assertFalse(any(path.exists() for path in old))

    def test_opening_the_index_leaves_its_last_byte(self):
        core.fill(self.store)
        index = self.store.state_dir / core.INDEX
        content = index.read_bytes()[:-1] + b"\x1a"  # the end of a text file for Windows
        index.write_bytes(content)
        with patch.object(core.sqlite3, "connect", side_effect=sqlite3.OperationalError), self.assertRaises(sqlite3.OperationalError):
            with core._open(self.store, "rwc"):
                pass
        self.assertEqual(index.read_bytes(), content)

    def test_the_words_of_a_deleted_note_leave_the_file(self):
        self.write("k.md", "Sauna sobası zorblatula markasıydı.")
        core.fill(self.store)
        index = self.store.state_dir / core.INDEX
        self.assertIn(b"zorblatul", index.read_bytes())
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute("DELETE FROM records WHERE id='k'")
        core.fill(self.store)
        self.assertNotIn(b"zorblatul", index.read_bytes())

    def test_deleting_8192_passage_chat_trace_leaves_no_ghost_postings_or_neighbor_loss(self):
        def make_store(label):
            root = Path(self.tmp.name) / label
            vault, state = root / "vault", root / "state"
            vault.mkdir(parents=True)
            store = runtime.MemoryStore(state, vault)
            self.addCleanup(store.close)
            return vault, state, store

        def drain(store):
            while core.fill(store) > 0:
                pass

        # Odd rowid (note=1): deleting an 8192-passage chat_trace must remove passages 1..8191.
        vault1, state1, store1 = make_store("odd-rowid")
        paras = ["p"] * (1 << core.BITS)
        paras[500] = "gizlikelime500"
        big_text = "\n\n".join(paras)
        (vault1 / "trace.md").write_text(big_text, encoding="utf-8")
        store1.ingest({"id": "trace", "source": "trace.md", "text": big_text, "facts": {}, "kind": "note",
                       "chat_trace": True, "status": "active", "updated_at": "2026-10-11T10:00:00Z",
                       "visibility": "private"})
        drain(store1)
        index1 = state1 / core.INDEX
        self.assertIn(b"gizlikelime500", index1.read_bytes())
        with closing(sqlite3.connect(store1.database)) as db, db:
            db.execute("DELETE FROM records WHERE id='trace'")
        drain(store1)
        self.assertNotIn(b"gizlikelime500", index1.read_bytes())
        (vault1 / "ic.md").write_text("Tek paragraf not.", encoding="utf-8")
        store1.ingest({"id": "ic", "source": "ic.md", "text": "Tek paragraf not.", "facts": {}, "kind": "note",
                       "status": "active", "updated_at": "2026-10-11T10:00:00Z", "visibility": "internal"})
        drain(store1)
        self.assertEqual(store1.context_for("claude", "gizlikelime500", explicit=True)["records"], [])
        self.assertEqual(store1.context_for("claude", "gizlikelime500", strict=True)["records"], [])

        # Even rowid (note=2): deleting an 8192-passage chat_trace must not delete note=3 passage 0.
        vault2, state2, store2 = make_store("even-rowid")
        paras2 = ["p"] * (1 << core.BITS)
        paras2[0] = "ortakkelime999"
        big_text2 = "\n\n".join(paras2)
        for name, text, extra in (
            ("n1.md", "ilk not", {}),
            ("n2.md", big_text2, {"chat_trace": True}),
            ("n3.md", "ortakkelime999 ucuncu notta", {}),
        ):
            (vault2 / name).write_text(text, encoding="utf-8")
            store2.ingest({"id": name[:-3], "source": name, "text": text, "facts": {}, "kind": "note",
                           "status": "active", "updated_at": "2026-10-11T10:00:00Z",
                           "visibility": "internal", **extra})
        drain(store2)
        self.assertEqual(sorted(r["id"] for r in store2.context_for("claude", "ortakkelime999", explicit=True)["records"]),
                         ["n2", "n3"])
        with closing(sqlite3.connect(store2.database)) as db, db:
            db.execute("DELETE FROM records WHERE id='n2'")
        drain(store2)
        self.assertEqual([r["id"] for r in store2.context_for("claude", "ortakkelime999", explicit=True)["records"]],
                         ["n3"])

    def test_limit_zero_returns_empty_without_leaking_unredacted_task_secrets(self):
        (self.vault / ".beyin-preferences.json").write_text(
            json.dumps({"secret_filter": True}), encoding="utf-8"
        )
        secret = "Hunter2SuperGizli99"
        self.write(
            "tasks/GizliGorev.md",
            "Görev açıklaması.",
            kind="task",
            title="GizliGorev",
            next_action=f"password: {secret}",
        )
        self.assertEqual(self.store.candidates("GizliGorev notunu göster", strict=True, limit=0), [])
        self.assertEqual(core.search(self.store, "GizliGorev notunu göster", strict=True, limit=0)[0], [])
        self.assertEqual(
            self.store.context_for("claude", "GizliGorev notunu göster", strict=True, limit=0)["records"], []
        )
        ctx = self.store.context_for("claude", "GizliGorev", strict=False, limit=0, explicit=True)
        self.assertEqual(ctx["records"], [])
        self.assertGreaterEqual(ctx["omitted_count"], 1)
        self.assertTrue(ctx["truncated"])
        shown = self.store.candidates("GizliGorev notunu göster", strict=True, limit=1)
        self.assertEqual(len(shown), 1)
        self.assertNotIn(secret, json.dumps(shown, ensure_ascii=False))

    def test_grouped_number_in_strict_query_finds_dotted_amount(self):
        self.write("knowledge/Fatura.md", "Toplam tutar 18.500 TL olarak belirlendi.", title="Fatura")
        self.write("knowledge/DigerFatura.md", "Toplam tutar 185000 TL olarak belirlendi.", title="DigerFatura")
        ctx = self.store.context_for("claude", "18500 TL ne kadardı?", strict=True)
        self.assertFalse(ctx["abstained"])
        self.assertEqual([r["source"] for r in ctx["records"]], ["knowledge/Fatura.md"])
        self.assertEqual(self.ids("500 TL neydi"), [])  # the end of 18.500 is no amount of its own


if __name__ == "__main__":
    unittest.main()
