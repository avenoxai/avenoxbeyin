"""#354. A matching name can outweigh many incidental mentions."""
import unittest

from v3_strict_context_test import ROOT, SearchCase


class TitleMatchSearchTest(SearchCase):
    def ids(self, query, limit=5, strict=False):
        res = self.store.retrieve(query, limit=limit, strict=strict)
        return [r["id"] for r in res.get("records", [])]

    def first(self, query, expected, fallback=False):
        for options in ({"explicit": True}, {"strict": True}):
            with self.subTest(query=query, options=options):
                result = self.store.context_for("claude", query, **options)
                self.assertEqual(result["records"][0]["id"], expected)
        if fallback:
            self.assertEqual(self.ids(query, strict=True)[0], expected, query)

    def test_complete_topic_can_beat_a_broad_title_without_a_due_date(self):
        self.ingest("show", "Kuzey festivali sahne akışı ve kapı saatleri.",
                    "topics/index.md", title="Kuzey festivali")
        self.ingest("detail", "Kuzey festivali günü için piyano akordu planla.",
                    "topics/schedule.md")
        for query, expected in (("Kuzey festivali piyano akordu", "detail"),
                                ("Kuzey festivali piyano akordu hakkında bilgi ver", "detail"),
                                ("Kuzey festivali piyano akordu https://sample.example/notes/report", "detail"),
                                ("Kuzey festivali", "show"),
                                ("Kuzey festivali kapı saatleri", "show"),
                                ("Kuzey festivali servis saatleri", "show")):
            self.first(query, expected, fallback=True)

    def test_opening_words_do_not_turn_a_title_lookup_into_a_body_lookup(self):
        self.ingest("hub", "River survey overview and weather.", "topics/overview.md", title="River survey")
        self.ingest("echo", "Read river survey notes. Open the River survey file. "
                    "Show me the river survey document please. River survey camera tripod.", "topics/memo.md")
        for query in ("Open the River survey file", "Read river survey notes",
                      "Show me the river survey document please"):
            self.first(query, 'hub')
        self.ingest("atlas", "Atlas altyapısı ve hedefleri.", "topics/a.md", title="Atlas")
        self.ingest("snippet", "Atlas projesi notunu aç.", "topics/b.md")
        result = self.store.context_for("claude", "Atlas projesi notunu aç", explicit=True)
        self.assertEqual(result["records"][0]["id"], "atlas")

    def test_detail_coverage_counts_a_short_root_or_a_joined_form_once(self):
        self.ingest("program", "Kuzey festivali sahne akışı.", "topics/a.md", title="Kuzey festivali")
        self.ingest("piano", "Kuzey festivali için piyano boy ölçümü.", "topics/b.md")
        self.ingest("mail", "Kuzey festivali eposta adres doğrulama.", "topics/c.md")
        for query, expected in (("Kuzey festivali piyano boyum", "piano"),
                                ("Kuzey festivali e-posta doğrulama", "mail")):
            self.first(query, expected)

    def test_unavailable_complete_match_never_suppresses_a_title(self):
        self.ingest("hub", "River survey overview.", "topics/general.md", title="River survey")
        self.ingest("partial", "Camera tripod survey " * 5, "topics/other.md")
        self.ingest("missing", "River survey camera tripod", "topics/old.md")
        (self.vault / "topics/old.md").unlink()
        query = "River survey camera tripod"
        for options in ({"explicit": True}, {"strict": True}):
            result = self.store.context_for("claude", query, **options)
            self.assertNotIn("missing", {r["id"] for r in result["records"]})
        self.assertIn("hub", self.ids(query))

    def test_unmatched_filename_does_not_create_topic_candidate(self):
        self.ingest('actual', 'Toplanti icin not ve kararlar.', 'toplanti.md')
        self.ingest('other', 'Farkli konu ve icerik.', 'kisa-not.md')
        self.assertIn('actual', self.ids('notlar'))

    def test_the_length_of_a_file_name_changes_no_order(self):
        self.ingest('a', 'calculus geometry ' * 3, 'a.md')
        self.ingest('b', 'calculus geometry ' * 3, 'a-very-long-unrelated-filename.md')
        self.assertEqual(self.ids('calculus geometry'), ['a', 'b'])  # equal content: by id

    def test_generic_titles_do_not_receive_name_boost(self):
        self.ingest('generic', 'projelerin durumu', 'archive/DURUM.md', title='DURUM')
        self.ingest('current', 'projelerin durumu ' * 8, 'Guncel-Ozet.md', title='Guncel Ozet')
        self.assertEqual(self.ids('projelerin durumu')[0], 'current')

    def test_stock_rules_names_do_not_crowd_out_body_matches(self):
        for index in range(5):
            body = "# Kurallar\n\n## Kurallar ###\nFarklı proje ve ilgisiz içerik."
            if index % 2:
                body = body.replace("\n", "\r\n")
            self.ingest(
                f"stock-{index}", body,
                f"Project-{index}/Kurallar.md", title="Kurallar",
            )
        self.ingest(
            "actual", "Yedekleme için kural: haftalık denetim.",
            "Yedekleme.md", title="Yedekleme",
        )
        result = self.store.context_for("claude", "kural", limit=5, explicit=True)
        self.assertEqual([record["id"] for record in result["records"]], ["actual"])

    def test_seeded_person_template_is_found_by_name_not_by_its_helper_text(self):
        template = (ROOT / "template/📋 Templates/Kisi.md").read_text(encoding="utf-8")
        self.ingest("template", template.split("---\n", 2)[2], "📋 Templates/Kisi.md")
        self.ingest("person", "## Kaynaklar\n\nToplantı kaydı, kısa özet.", "notes/kisiler/ornek.md", title="Örnek Kişi")
        for strict in (False, True):
            for query in ("kaynaklar", "tarih kanal özet", "onay bekleyen çıkarım"):
                with self.subTest(query=query, strict=strict):
                    self.assertNotIn("template", self.ids(query, strict=strict))
                    if strict:
                        passages = self.store.context_for("claude", query, strict=True)["records"]
                        self.assertNotIn("template", [record["id"] for record in passages])
        self.assertIn("person", self.ids("kaynaklar"))
        self.assertIn("template", self.ids("kisi şablonu"))

    def test_seeded_person_template_is_a_note_once_something_is_written_in_it(self):
        from beyin_v3_sync import SyncEngine
        form = self.vault / "📋 Templates/Kisi.md"
        form.parent.mkdir()
        blank = (ROOT / "template/📋 Templates/Kisi.md").read_text(encoding="utf-8")

        def found(query):
            context = self.store.context_for
            return ["📋 Templates/Kisi.md" in [record["source"] for record in result["records"]] for result in (
                context("claude", query, explicit=True), context("claude", query, strict=True))]

        # The front matter's empty fields are indexed as facts; their names are no evidence either.
        for text, query, expected in (
                (blank, "kurum rol", False), (blank, "son temas", False),
                (blank + "\n## Doğum günü\n", "doğum günü", False),
                (blank.replace("## Temaslar\n", "## Temaslar\nEskişehir fuarında görüşüldü.\n"), "eskişehir fuarı", True),
                (blank.replace("---\n#\n", "---\n# Baran Tekin\n"), "baran tekin", True),
                (blank.replace("title:", "title: Baran Tekin"), "baran tekin", True),
                (blank.replace("aliases:", "aliases: [Baran Tekin]"), "baran tekin", True),
                (blank.replace("  kurum:", "  kurum: Tekin Matbaa"), "tekin matbaa", True)):
            with self.subTest(query=query, expected=expected):
                form.write_text(text, encoding="utf-8")
                SyncEngine(self.vault, self.state).sync()
                self.assertEqual(found(query), [expected, expected])
        from beyin_v3 import blank_person_form as blank_form
        self.assertTrue(blank_form({"source": "📋 Templates/Kisi.md", "text": "## Temaslar\n"}))
        self.assertFalse(blank_form({"source": "notes/kisiler/baran.md", "text": "## Temaslar\n"}))
        self.assertFalse(blank_form({"source": "📋 Templates/Kisi.md", "text": "## Temaslar\n" * 400}))

    def test_intentional_rules_queries_keep_content_and_specific_titles(self):
        self.ingest("rules-with-content", "## Mimari Kurallar\n\nKurallar: mimari kararlar belgelenir.",
                    "Falcon/Kurallar.md", title="Kurallar")
        self.ingest("specific-rules", "Uçuş kontrol sistemi.", "Falcon/Falcon Kuralları.md", title="Falcon Kuralları")
        self.assertIn("rules-with-content", self.ids("kurallar"))
        self.assertEqual(self.ids("Falcon kuralları")[0], "specific-rules")

    def test_project_names_beat_repetition(self):
        self.ingest('atlas', 'Atlas projesi mimari detayları ve hedefleri.', 'Atlas/Atlas.md', title='Atlas', status='rafta')
        self.ingest('hub', 'Atlas projesi ' * 20 + 'projesi genel durumu ' * 30, 'MOC/Projects.md', title='Projeler MOC')
        self.ingest('kob', 'KOB oyun motoru ve tasarımı.', 'KOB/KOB.md', title='KOB', status='aktif')
        self.ingest('archive', 'oyunun durumu harika bir oyun ve oyun durumu ' * 10, '900-Archive/eski-oyunlar.md')
        self.ingest('laya', 'Laya mimari yapısı ve modülleri.', 'Laya/Laya.md', title='Laya', status='pasif')
        self.ingest('plan', 'ne aşamada olduğu ve gelecek aşama planları ' * 15, 'Planning/Q3.md')
        self.ingest('falcon', 'Falcon uçuş kontrol sistemi.', '020-Projects/01-Falcon.md', title='')
        self.ingest('doc', 'Falcon kontrol sistemleri hakkında genel bir doküman.', 'docs/systems.md')
        for query, expected in [('Atlas projesi neydi', 'atlas'), ('Atlas', 'atlas'), ('KOB oyununun durumu', 'kob'),
                                ('Laya ne aşamada', 'laya'), ('Falcon projesi neydi', 'falcon')]:
            self.assertEqual(self.ids(query)[0], expected, query)

    def test_unicode_number_prefixes(self):
        self.ingest('other', 'Claude mem kurulumu. ' * 8, 'notes/index.md')
        text = 'Claude mem kurulumu için sentetik bakım kararı. ' + 'Başka açıklama. ' * 20
        for dash in '-‐‑‒–—―﹣－':
            with self.subTest(dash=dash):
                source = f'notes/001{dash}claude-mem.md'
                self.ingest(dash, text, source, title='')
                before = {p: p.read_bytes() for p in self.vault.rglob('*.md')}
                self.assertEqual(self.ids('claude-mem', limit=1, strict=True), [dash])
                result = self.store.context_for('claude', 'claude-mem', strict=True, budget_chars=2000)
                self.assertEqual([r['id'] for r in result['records']], [dash, 'other'])
                self.assertEqual(result['records'][0]['source'], source)
                self.assertEqual(before, {p: p.read_bytes() for p in self.vault.rglob('*.md')})
                (self.vault / source).unlink()

    def test_only_a_numbered_title_matches_an_open_by_name_request(self):
        for prefix in ('001.', '001−', '001—'):
            self.ingest(prefix, 'Yaz okulu takvimi.', f'notes/{prefix}Yaz-Okulu.md')
        self.assertEqual(self.ids('Yaz Okulu notunu aç', strict=True), ['001—'])

    def test_specific_titles_and_aliases(self):
        self.ingest('base', 'Atlas temel kütüphanesi.', 'Atlas.md', title='Atlas')
        self.ingest('project', 'Atlas Projesi yol haritası ve takvimi.', 'Atlas-Projesi.md', title='Atlas Projesi')
        self.assertEqual(self.ids('Atlas projesi neydi')[:2], ['project', 'base'])
        self.assertEqual(self.ids('Atlas')[0], 'base')
        self.ingest('hermes', 'Mesajlaşma omurgası.', 'knowledge/hermes.md',
                    title='Hermes İletişim Protokolü', aliases=['Hermes Core', 'Hermes'])
        self.ingest('other', 'Hermes protokolü burada da geçer.', 'notes/other.md', title='Diğer Not')
        self.assertEqual(self.ids('Hermes')[0], 'hermes')


if __name__ == "__main__":
    unittest.main()
