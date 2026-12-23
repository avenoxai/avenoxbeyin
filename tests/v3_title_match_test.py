#!/usr/bin/env python3
"""#354: Note title and filename salience boost in lexical search and retrieval."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
import beyin_v3  # noqa: E402


class TitleMatchSearchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="v3-title-match-")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / "vault"
        self.vault.mkdir()
        self.state = root / "state"
        self.state.mkdir()
        self.store = beyin_v3.MemoryStore(self.state, self.vault)
        self.addCleanup(self.store.close)

    def ingest(self, ident, text, source, title="", status="active", aliases=None):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        record = {
            "id": ident,
            "kind": "note",
            "status": status,
            "visibility": "internal",
            "text": text,
            "facts": {},
            "source": source,
            "title": title,
            "aliases": aliases or [],
            "updated_at": "2026-10-14T10:00:00Z"
        }
        self.store.ingest(record)

    def ids(self, query, limit=5, strict=False):
        res = self.store.retrieve(query, limit=limit, strict=strict)
        return [r["id"] for r in res.get("records", [])]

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
            for path in ("explicit", "passages", "fallback"):
                with self.subTest(query=query, path=path):
                    result = (self.store.context_for("claude", query, explicit=True) if path == "explicit"
                              else self.store.context_for("claude", query, strict=True) if path == "passages"
                              else self.store.retrieve(query, strict=True))
                    self.assertEqual(result["records"][0]["id"], expected)

    def test_opening_words_do_not_turn_a_title_lookup_into_a_body_lookup(self):
        self.ingest("hub", "River survey overview and weather.", "topics/overview.md", title="River survey")
        self.ingest("echo", "Read river survey notes. Open the River survey file. "
                    "Show me the river survey document please. River survey camera tripod.", "topics/memo.md")
        for query in ("Open the River survey file", "Read river survey notes",
                      "Show me the river survey document please"):
            for options in ({"explicit": True}, {"strict": True}):
                with self.subTest(query=query, options=options):
                    result = self.store.context_for("claude", query, **options)
                    self.assertEqual(result["records"][0]["id"], "hub")
        self.ingest("atlas", "Atlas altyapısı ve hedefleri.", "topics/a.md", title="Atlas")
        self.ingest("snippet", "Atlas projesi notunu aç.", "topics/b.md")
        result = self.store.context_for("claude", "Atlas projesi notunu aç", explicit=True)
        self.assertEqual(result["records"][0]["id"], "atlas")

    def test_detail_coverage_counts_a_short_root_or_a_joined_form_once(self):
        self.ingest("program", "Kuzey festivali sahne akışı.", "topics/a.md", title="Kuzey festivali")
        self.ingest("piano", "Kuzey festivali için piyano boy ölçümü.", "topics/b.md")
        self.ingest("mail", "Kuzey festivali eposta adres doğrulama.", "topics/c.md")
        for query, expected in (("Kuzey festivali piyano boyum", "piano"),
                                ("Kuzey festivali e-posta doğrulama", "mail"),
                                ("Kuzey festivali boyum boyun", "program")):
            for options in ({"explicit": True}, {"strict": True}):
                with self.subTest(query=query, options=options):
                    result = self.store.context_for("claude", query, **options)
                    self.assertEqual(result["records"][0]["id"], expected)

    def test_unavailable_complete_match_never_suppresses_a_title(self):
        self.ingest("hub", "River survey overview.", "topics/general.md", title="River survey")
        self.ingest("partial", "Camera tripod survey " * 5, "topics/other.md")
        self.ingest("missing", "River survey camera tripod", "topics/old.md")
        (self.vault / "topics/old.md").unlink()
        query = "River survey camera tripod"
        for options in ({"explicit": True}, {"strict": True}):
            result = self.store.context_for("claude", query, **options)
            self.assertEqual(result["records"][0]["id"], "hub")
            self.assertNotIn("missing", {r["id"] for r in result["records"]})

    def test_unmatched_filename_does_not_create_topic_candidate(self):
        self.ingest('actual', 'Toplanti icin not ve kararlar.', 'toplanti.md')
        self.ingest('other', 'Farkli konu ve icerik.', 'kisa-not.md')
        self.assertEqual(self.ids('notlar'), ['actual'])

    def test_unrelated_filename_lengths_do_not_change_existing_bm25_order(self):
        self.ingest('a', 'calculus geometry ' * 3, 'a.md')
        self.ingest('b', 'calculus geometry ' * 3, 'a-very-long-unrelated-filename.md')
        # Equal content keeps the existing stable id tiebreak, independent of path length.
        self.assertEqual(self.ids('calculus geometry'), ['b', 'a'])

    def test_generic_titles_do_not_receive_name_boost(self):
        for title in ('DURUM', 'Proje', 'Notlar', 'Kararlar'):
            record = {'title': title, 'source': title + '.md'}
            self.assertEqual(beyin_v3._name_match_score(record, beyin_v3._tokens('projelerin durumu kararlar notlar')), 0)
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
        # As sync indexes it: the text without the front matter.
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
        blank_form = beyin_v3.blank_person_form
        self.assertTrue(blank_form({"source": "📋 Templates/Kisi.md", "text": "## Temaslar\n"}))
        # Any other note made of headings stays searchable, and a long file is no longer the seed.
        self.assertFalse(blank_form({"source": "notes/kisiler/baran.md", "text": "## Temaslar\n"}))
        self.assertFalse(blank_form({"source": "📋 Templates/Kisi.md", "text": "## Temaslar\n" * 400}))

    def test_intentional_rules_queries_keep_content_and_specific_titles(self):
        self.ingest(
            "rules-with-content", "## Mimari Kurallar\n\nKurallar: mimari kararlar belgelenir.",
            "Falcon/Kurallar.md", title="Kurallar",
        )
        self.ingest(
            "specific-rules", "Uçuş kontrol sistemi.",
            "Falcon/Falcon Kuralları.md", title="Falcon Kuralları",
        )
        self.assertIn("rules-with-content", self.ids("kurallar"))
        self.assertEqual(self.ids("Falcon kuralları")[0], "specific-rules")

    def test_project_note_outranks_hub_with_frequent_mentions(self):
        """<A>/<A>.md outranks a MOC mentioning <A> and 'projesi' 30+ times (#354)."""
        self.ingest(
            "atlas-note",
            "Atlas projesi mimari detayları ve hedefleri.",
            "Atlas/Atlas.md",
            title="Atlas",
            status="rafta"
        )
        self.ingest(
            "projects-moc",
            ("Atlas projesi " * 20) + ("projesi genel durumu " * 30),
            "MOC/Projects.md",
            title="Projeler MOC"
        )
        # Query: Atlas projesi neydi
        results = self.ids("Atlas projesi neydi")
        self.assertIn("atlas-note", results)
        self.assertEqual(results[0], "atlas-note")

    def test_single_word_query_prefers_exact_title(self):
        """Single-word query '<A>' ranks note titled '<A>' at #1."""
        self.ingest(
            "atlas-note",
            "Atlas notu kısa içerik.",
            "Atlas/Atlas.md",
            title="Atlas"
        )
        self.ingest(
            "distractor-hub",
            "Atlas " * 50,
            "hub.md",
            title="Genel Hub"
        )
        results = self.ids("Atlas")
        self.assertEqual(results[0], "atlas-note")

    def test_abbreviation_name_beats_archive_distractor(self):
        """3-letter abbreviation project note beats archive note with repeated distractor words (#354)."""
        self.ingest(
            "kob-note",
            "KOB oyun motoru ve tasarımı.",
            "KOB/KOB.md",
            title="KOB",
            status="aktif"
        )
        self.ingest(
            "archive-distractor",
            ("oyunun durumu harika bir oyun ve oyun durumu " * 10),
            "900-Archive/eski-oyunlar.md",
            title="Eski Oyunlar",
            status="active"
        )
        # Query: KOB oyununun durumu
        results = self.ids("KOB oyununun durumu")
        self.assertIn("kob-note", results)
        self.assertEqual(results[0], "kob-note")

    def test_short_note_with_only_name_match_in_query(self):
        """Small 1.2 KB note (<C>/<C>.md) ranks #1 even if query contains extra terms (#354)."""
        self.ingest(
            "laya-note",
            "Laya mimari yapısı ve modülleri.",
            "Laya/Laya.md",
            title="Laya",
            status="pasif"
        )
        self.ingest(
            "planning-note",
            ("ne aşamada olduğu ve gelecek aşama planları " * 15),
            "Planning/Q3.md",
            title="Q3 Planlama"
        )
        results = self.ids("Laya ne aşamada")
        self.assertIn("laya-note", results)
        self.assertEqual(results[0], "laya-note")

    def test_numbered_prefix_filename_salience(self):
        """Files named '020-Projects/01-Falcon.md' match 'Falcon' query."""
        self.ingest(
            "falcon-note",
            "Falcon uçuş kontrol sistemi.",
            "020-Projects/01-Falcon.md",
            title=""  # empty title, relies on filename stem
        )
        self.ingest(
            "generic-doc",
            "Falcon kontrol sistemleri hakkında genel bir doküman.",
            "docs/systems.md",
            title="Sistemler"
        )
        results = self.ids("Falcon projesi neydi")
        self.assertEqual(results[0], "falcon-note")

    def test_unicode_dash_numbered_prefix_matches_ascii_candidates(self):
        expected = beyin_v3._name_candidates({'source': 'notes/001-claude-mem.md'})
        for dash in ('-', '\u2010', '\u2011', '\u2012', '\u2013', '\u2014', '\u2015', '\ufe63', '\uff0d'):
            with self.subTest(dash=dash):
                record = {'source': f'notes/001{dash}claude-mem.md'}
                self.assertEqual(beyin_v3._name_candidates(record), expected)
                self.assertEqual(beyin_v3._name_match_score(record, beyin_v3._tokens('claude-mem')), 2)

    def test_dash_normalization_does_not_expand_prefix_or_name_matching(self):
        for source in ('001.claude-mem.md', '001:claude-mem.md', '001\u2212claude-mem.md',
                       'v001-claude-mem.md', 'unrelated\u2014claude-mem.md'):
            with self.subTest(source=source):
                self.assertEqual(beyin_v3._name_match_score({'source': source},
                                 beyin_v3._tokens('claude-mem')), 0)
        self.assertEqual(beyin_v3._name_candidates({'source': 'notes/001-claude-mem.md'}),
                         ['001 claude mem', 'claude mem'])
        self.assertEqual(beyin_v3._name_candidates({'source': 'notes/claude-mem.md'}), ['claude mem'])
        self.assertEqual(beyin_v3._name_match_score({'source': '001\u2014claude-mem.md'},
                         beyin_v3._tokens('claude')), 0)

    def test_unicode_prefix_real_strict_retrieval_matches_ascii(self):
        for dash in ('-', '\u2010', '\u2011', '\u2013', '\u2014'):
            with self.subTest(dash=dash), tempfile.TemporaryDirectory(prefix='title-dash-') as td:
                root = Path(td); vault = root / 'vault'; vault.mkdir()
                store = beyin_v3.MemoryStore(root / 'state', vault)
                try:
                    for ident, source, text in (
                        ('target', f'notes/001{dash}claude-mem.md',
                         'Claude mem kurulumu için sentetik bakım kararı. ' + 'Başka açıklama. ' * 20),
                        ('other', 'notes/index.md', 'Claude mem kurulumu. ' * 8),
                    ):
                        path = vault / source; path.parent.mkdir(exist_ok=True)
                        path.write_text(text, encoding='utf-8')
                        store.ingest(dict(id=ident, source=source, text=text, title='', kind='note',
                                          status='active', visibility='internal',
                                          updated_at='2026-10-01T00:00:00Z'))
                    before = {p: p.read_bytes() for p in vault.rglob('*.md')}
                    results = store.retrieve('claude-mem', strict=True)
                    self.assertEqual([r['id'] for r in results['records']], ['target', 'other'])
                    context = store.context_for('claude', 'claude-mem', strict=True, budget_chars=2000)
                    self.assertEqual([r['id'] for r in context['records']], ['target', 'other'])
                    self.assertEqual(context['records'][0]['source'], f'notes/001{dash}claude-mem.md')
                    self.assertEqual(before, {p: p.read_bytes() for p in vault.rglob('*.md')})
                finally:
                    store.close()

    def test_more_specific_title_outranks_general_title(self):
        """More specific note title ('Atlas Projesi') ranks before shorter ('Atlas') for specific query."""
        self.ingest(
            "atlas-base",
            "Atlas temel kütüphanesi.",
            "Atlas.md",
            title="Atlas"
        )
        self.ingest(
            "atlas-project",
            "Atlas Projesi yol haritası ve takvimi.",
            "Atlas-Projesi.md",
            title="Atlas Projesi"
        )
        # Query matches both words of 'Atlas Projesi'
        results = self.ids("Atlas projesi neydi")
        self.assertEqual(results[0], "atlas-project")
        self.assertEqual(results[1], "atlas-base")

        # Single-word query matches only 'Atlas'
        results_single = self.ids("Atlas")
        self.assertEqual(results_single[0], "atlas-base")

    def test_alias_salience_boost(self):
        """Aliases provide the same salience boost as title."""
        self.ingest(
            "hermes-note",
            "Mesajlaşma omurgası.",
            "knowledge/hermes.md",
            title="Hermes İletişim Protokolü",
            aliases=["Hermes Core", "Hermes"]
        )
        self.ingest(
            "other-note",
            "Hermes protokolü burada da geçer.",
            "notes/other.md",
            title="Diğer Not"
        )
        results = self.ids("Hermes")
        self.assertEqual(results[0], "hermes-note")


if __name__ == "__main__":
    unittest.main()
