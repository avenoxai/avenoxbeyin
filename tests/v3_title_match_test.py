"""Title matching, surfaces, short subjects, term dictionary, plain words, and numbered labels."""
import ast
from datetime import date
import importlib.util
from itertools import combinations
import json
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest import mock
from unittest.mock import patch

from tests import v3_passage_test
from v3_in_process import run_here
from v3_package_helpers import isolated_env
from v3_strict_context_test import ROOT, SearchCase, runtime

SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(ROOT / 'scripts') not in sys.path:
    sys.path.insert(0, str(ROOT / 'scripts'))

import beyin_v3 as core
import beyin_v3_audit as audit
import beyin_v3_homepages as homepages
import beyin_v3_lint as lint
import beyin_v3_recap as recap
import beyin_v3_search
import beyin_v3_sync
import beyin_v3_triage as triage
import beyin_v3_web as web
from beyin_v3_sync import parse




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




STEM = 'dosya-adi'
TOP_H1 = ('context', 'homepage')                      # an H1 that opens the note
FIRST_H1 = ('audit', 'moc')                           # the first H1 anywhere
HEADING = ('recap', 'triage', 'digest')               # the first heading of any level
SURFACES = TOP_H1 + FIRST_H1 + HEADING + ('web',)     # web: the first line with text

# (name, note, title everywhere, {surface: its own answer})
TABLE = (
    ('tags above the H1', '#görev #acil\n\n# Faturayı öde\n', 'Faturayı öde', {}),
    ('Turkish and nested tags', '#iş/Şifre #İstanbul #çok-acil\n# Müşteri Arşivi\n', 'Müşteri Arşivi', {}),
    ('empty title, tags, H1', '---\ntitle: ""\n---\n#etiket\n\n# Başlık\n', 'Başlık', {}),
    ('quoted title wins', '---\ntitle: "Toplantı \\"önemli\\""\n---\n# Başka\n', 'Toplantı "önemli"', {}),
    ('word that JSON reads as a number', '---\ntitle: Infinity\n---\n# Başka\n', 'Infinity', {}),
    ('frontmatter comment', '---\n# yorum\ntags: [a]\n---\n# Başlık\n', 'Başlık', {}),
    ('byte order mark above the H1', '\ufeff# Başlık\r\n\r\nmetin\r\n', 'Başlık', {}),
    ('byte order mark above tags', '\ufeff#görev\n\n# Başlık\n', 'Başlık', {}),
    ('closing hashes', '# Başlık ##\n', 'Başlık', {}),
    ('name that ends in a hash', '# Neden C#\n', 'Neden C#', {}),
    ('heading without text above the H1', '#\n\n# Başlık\n', 'Başlık', dict.fromkeys(TOP_H1, STEM)),
    ('only tags', '#görev #acil\n', STEM, {}),
    ('no space after the hash', '#Faturayı öde\nmetin\n', STEM, {'web': '#Faturayı öde'}),
    ('hash inside the text', 'C# notları\nmetin\n', STEM, {'web': 'C# notları'}),
    ('comment in a fence', '```sh\n# yorum\n```\n\n# Başlık\n', 'Başlık',
     {'context': STEM, 'homepage': STEM, 'web': '```sh'}),
    ('H2 only', '#etiket\n## Alt başlık\n', 'Alt başlık', dict.fromkeys(TOP_H1 + FIRST_H1, STEM)),
    ('no heading', 'Düz metin\n', STEM, {'web': 'Düz metin'}),
)


class _Store:
    @staticmethod
    def _superseded_ids():
        return frozenset()

    @staticmethod
    def task_screen():
        return lambda record: record


class TitleSurfacesTest(unittest.TestCase):
    def titles(self, note):
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory).resolve()
            old = '---\nupdated_at: 2026-01-01\n'
            for folder, text in (('knowledge', note),
                                 ('tasks', old + (note[4:] if note.startswith('---\n') else '---\n' + note))):
                (vault / folder).mkdir()
                (vault / folder / (STEM + '.md')).write_text(text, encoding='utf-8', newline='\n')
            path, source = vault / 'knowledge' / (STEM + '.md'), f'tasks/{STEM}.md'
            metadata, body = parse(note)
            record = dict(metadata, id='a', kind='task', source=source, text=body)
            db = sqlite3.connect(':memory:')
            self.addCleanup(db.close)
            db.execute('CREATE TABLE records(id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
            db.execute('INSERT INTO records(payload) VALUES (?)', (json.dumps(record),))
            now = time.time()
            return {
                'context': core._list_title(record),
                'homepage': homepages._source_title(source, metadata, body),
                'web': web._title(record),
                'recap': recap._collect_tasks(_Store(), db, date(2026, 12, 2), lambda _: True)[0][0]['title'],
                'triage': triage.scan_stale_tasks(vault, now)['stale_tasks'][0]['title'],
                'digest': triage.scan_knowledge_digest(vault, now)['items'][0]['title'],
                'audit': audit._candidate(path, f'knowledge/{STEM}.md', metadata, body)['title'],
                'moc': lint._note_title(path.stem, *lint._note_metadata(vault, path, include_content=True)),
            }

    def test_every_surface_reads_the_same_title(self):
        for name, note, title, own in TABLE:
            found = self.titles(note)
            for surface in SURFACES:
                with self.subTest(note=name, surface=surface):
                    self.assertEqual(found[surface], own.get(surface, title))

    def test_a_long_heading_is_cut_in_the_lists(self):
        record = {'text': '# ' + 'a' * 300, 'source': 'notes/a.md'}
        self.assertEqual((len(core._list_title(record)), len(web._title(record))), (160, 200))




passage = v3_passage_test.passage


class ShortSubjectTest(v3_passage_test.Vault):
    def seed(self, key='queue', name='MQTT', **fields):
        return self.ingest(key, f'{name} istemcisi olayları sırayla işler.', 'notes/' + key + '.md',
                           title=f'{name} istemcisi', **fields)

    def test_acronym_or_file_requested_by_name_returns_a_source_excerpt(self):
        for key, name, query in (
            ('queue', 'MQTT', "MQTT'yi kısaca açıklar mısın?"),
            ('report', 'R8', "Şimdi R8'e geçelim."),
            ('mobile', 'iPad', 'peki ya iPad?'),
            ('station', 'İETT', 'İETT hakkında bilgi verir misin?'),
            ('config', '.gitignore', ".gitignore'u güncelle"),
            ('fmt', 'guide.md', 'guide.md dosyasını düzelt'),
            ('chat', 'ChatGPT', "ChatGPT'yle ilgili bilgi ver"),
            ('summary', 'KasaÖzeti', "KasaÖzeti'ni göster"),
        ):
            with self.subTest(query=query):
                self.seed(key, name)
                context = self.strict(unicodedata.normalize('NFD', query))
                self.assertEqual([r['id'] for r in context['records']], [key])
                self.assertIn(name, context['records'][0]['text'])
                self.assertEqual(context['records'][0]['source'], 'notes/' + key + '.md')
                self.assertEqual(context.evidence[key]['source_sha256'], context['records'][0]['source_sha256'])
                self.assertEqual(context.evidence[key]['channel'], 'strict')

    def test_a_note_asked_for_by_its_file_name_is_found(self):
        for source, text in (('Ev/internet.md', 'Kurulum cuma sabah 9 oldu. Modem bizde kalacak.'),
                             ('Ev/Faturalar.md', 'internet eski ev 480, elektrik 642 lira. ' + 'Ödenen tutar yazıldı. ' * 60),
                             ('Ev/Alışveriş.md', 'İki ampul alınmış, çekmecede.'),
                             ('Ev/KVKK.md', 'Başvuru süresi otuz gün.'), ('Ev/Sigorta.md', 'Kasko şubatta.'), ('İş/Sigorta.md', 'Yenileme mayısta.')):
            self.ingest(source, text, source, title=source.rsplit('/', 1)[-1][:-3])
        self.ingest('gift', 'Sürpriz uçurtma.', 'Ev/Hediye.md', title='Hediye', visibility='private')
        for query, expected in (('internet notunu göster', ['Ev/internet.md']), ('alışveriş notum', ['Ev/Alışveriş.md']),
                                ('Faturalar notumu açar mısın?', ['Ev/Faturalar.md']), ('faturalar.md dosyasını aç', ['Ev/Faturalar.md']),
                                ('KVKK notunu göster', ['Ev/KVKK.md']), ('kvkk notunu göster', ['Ev/KVKK.md']),
                                ('Hediye notunu göster', []), ('sigorta notunu açar mısın', ['Ev/Sigorta.md', 'İş/Sigorta.md']), ('Modem notunu aç', []),
                                ('internet hızını ölç', []), ('internet göster', [])):
            with self.subTest(query=query):
                self.assertEqual(self.sources(query), expected)

    def test_real_second_topic_unknown_terms_and_urls_never_count_as_padding(self):
        self.seed()
        for query in ('MQTT kuantum', 'MQTT öneri maliyeti', 'MQTT HTTP', 'geçelim MQTT video',
                      'MQTT ile VaR hakkında bilgi ver', 'VaR ile MQTT hakkında bilgi ver',
                      'https://example.org/MQTT geçelim', 'MQTT göndermeyin', 'MQTT değil kısaca açıkla',
                      'MQTT x açıkla', 'MQTT 8 açıkla', 'MQTT 🐍 açıkla', 'MQTT こんにちは açıkla', 'MQTT + VPS', 'MQTT.org konusuna geçelim'):
            with self.subTest(query=query):
                self.assertEqual(self.sources(query), [])

    def test_the_only_note_of_that_name_and_no_partial_code(self):
        self.ingest('article', 'MQTT istemcisi olayları sırayla işler.', 'notes/one.md', title='Taşıma')
        self.ingest('mention', 'Genel içerik örneği.', 'notes/two.md', title='MQTT')
        self.seed('extra', 'MQTT-2')
        self.seed('site', 'MQTT.example')
        self.seed('pkg', 'MQTT_py')
        for n, code in enumerate((r'folder\MQTT', r'MQTT\cfg', 'MQTT‐2', 'MQTT‑2', 'MQTT́', 'MQTT．com')):
            self.seed('suffix' + str(n), code)
        self.assertEqual(self.sources("MQTT'yi kısaca açıklar mısın?"), ['notes/two.md'])

    def test_duplicate_titles_stay_ambiguous_even_with_a_one_record_budget(self):
        self.seed('in')
        self.seed('out')
        self.assertEqual(self.sources("MQTT'yi kısaca açıklar mısın?", limit=1), [])

    def test_no_visibility_project_lifecycle_or_weight_exception(self):
        self.seed('private', visibility='private')
        self.seed('removed', status='archived')
        self.seed('other', project='elsewhere')
        self.seed('ok', project='place')
        query = "MQTT'yi kısaca açıklar mısın?"
        self.assertEqual(self.sources(query, project='place'), ['notes/ok.md'])
        self.assertEqual(self.sources(query, project='missing'), [])
        self.assertEqual(self.sources(query, project='place', limit=0), [])
        self.configure(strict_floor=2.0)
        self.assertEqual(self.sources(query, project='place'), [])
        self.configure(strict_floor=0.2)
        (self.vault / 'notes/ok.md').write_text('Changed before sync.', encoding='utf-8')
        self.assertEqual(self.sources(query, project='place'), [])

    def test_body_and_heading_have_canonical_spelling_and_whole_name_boundaries(self):
        name = unicodedata.normalize('NFD', 'İETT')
        self.seed('bus', name)
        self.assertEqual(self.sources("İETT'yi kısaca açıkla"), ['notes/bus.md'])
        self.seed('mixed', 'I\u0307ŞLEM')
        self.assertEqual(self.sources("İŞLEM kısaca açıkla"), ['notes/mixed.md'])
        # Typed without Turkish letters, TXC may well be TXÇ.
        self.ingest('shadow', 'TXC' + chr(0x0327) + ' haberleri.', 'notes/other.md', title='TXC' + chr(0x0327) + ' haberleri')
        self.assertEqual(self.sources("TXC'yi kısaca açıkla"), ['notes/other.md'])

    def test_active_duplicate_with_a_longer_title_and_prefix_is_ambiguous(self):
        self.seed()
        self.ingest('another', 'MQTT farklı konu', 'notes/b.md', title='MQTT ' + 'tanım ' * 80)
        self.assertEqual(self.sources('MQTT kısaca açıkla'), [])

    def test_a_partially_normalized_second_title_is_also_ambiguous(self):
        self.seed('a', 'İŞLEM')
        query = 'İŞLEM kısaca açıkla'
        self.assertEqual(self.sources(query), ['notes/a.md'])
        self.seed('b', 'I\u0307ŞLEM')
        self.assertEqual(self.sources(query), [])

    def test_excluded_untrusted_retired_and_superseded_notes_are_not_alternatives(self):
        self.ingest('log', 'LDR saha raporu.', 'daily/2026-01-07.md', title='LDR raporu')
        self.seed('third_party', 'TQR', trust='untrusted')
        self.seed('archived', 'ZPK', status='archived')
        self.seed('closed', 'RJW', status='done', kind='task')
        self.seed('old', 'FWP')
        self.ingest('new', 'Başka karar.', 'notes/latest.md', supersedes=['old'])
        for name in ('LDR', 'TQR', 'ZPK', 'RJW', 'FWP'):
            with self.subTest(name=name):
                self.assertEqual(self.sources(name + ' kısaca açıkla'), [])

    def test_the_note_that_bears_the_name_goes_before_one_that_mentions_it(self):
        self.ingest('title', 'Protokol kararı ertelendi.', 'notes/one.md', title='MQTT')
        self.ingest('text', 'MQTT kullanılıyor.', 'notes/two.md', title='Uygulama')
        self.assertEqual(self.sources('MQTT kısaca açıkla')[:1], ['notes/one.md'])

    def test_a_name_that_looks_like_an_everyday_word(self):
        self.ingest('risk', 'VaR yüzde 95 güvenle günlük kayıptır.', 'notes/risk.md', title='VaR hesabı')
        self.ingest('home', 'Çekmecede iki ampul var.', 'notes/home.md', title='Evde ne var')
        for query in ('VaR hakkında bilgi ver', "VaR'ı kısaca açıkla", 'VaR nedir'):
            with self.subTest(query=query):
                self.assertEqual(self.sources(query), ['notes/risk.md'])
        self.assertEqual(self.sources('bugün ne var ne yok'), [])

    def test_empty_limit_and_noisy_or_unrecognized_wrappers_do_not_retry(self):
        self.seed()
        query = "MQTT'yi kısaca açıkla"
        self.assertEqual(self.sources(query, limit=0), [])
        for q in ('MQTT ikinci konu', 'Q7 S8 hakkında', 'worker.pyx ile devam', 'Kısaca Q1.1',
                  'ACME olağandışı', 'CORE-017 hakkında', "API'unknown kısaca anlat", 'teşekkürler',
                  'a' * 50000 + ' API hakkında', 'aç ' * 16 + 'K8', 'K8 ile HTTP hakkında',
                  'K8 yok', 'K8 hayır', 'K8 aç http://foo.test', 'k8 hakkında x'):
            with self.subTest(query=q[:40]):
                self.assertIsNone(passage._requested_name(q))

    def test_envelope_repack_cannot_remove_the_only_evidence(self):
        from beyin_v3 import render_context
        from beyin_v3_evidence import delivered_ranges
        body = 'dolgu ' * 130 + 'MQTT son metin.'
        self.ingest('last', body, 'notes/last.md', title='MQTT örneği')
        query = "MQTT'yi kısaca açıklar mısın?"
        context = self.strict(query)
        self.assertEqual([r['id'] for r in context['records']], ['last'])
        for room in (250, 500, 800, 1000, 1100, 1400, 2500):
            with self.subTest(room=room):
                for result in (self.strict(query, budget_chars=room),
                               render_context(context, room, prefix='intro ' * 32)[1]):
                    for record in result['records']:
                        self.assertIn('MQTT', record['text'])
                        ranges = delivered_ranges(result.evidence['last'], record)
                        self.assertTrue(any('MQTT' in body[a:b] for a, b in ranges))

    def test_an_intro_that_only_matches_the_title_cannot_cover_a_real_section(self):
        for number in range(26):
            self.seed(str(number), 'Neutral')
        body = 'Bir.\n\nMQTT aboneleri olayları sırayla alır. Burada hız ve bant genişliği anlatılıyor.'
        self.ingest('manual', body, 'notes/manual.md', title='MQTT protokolü')
        answer = self.strict("MQTT'yi kısaca açıklar mısın?")
        self.assertEqual([r['id'] for r in answer['records']], ['manual'])
        self.assertIn('aboneleri', answer['records'][0]['text'])

    def test_short_incidental_mentions_do_not_consume_the_only_named_slot(self):
        for number in range(26):
            self.seed(str(number), 'Neutral')
        for number in range(6):
            self.ingest('short' + str(number), 'MQTT', f'notes/copy{number}.md', title='Aktarım')
        self.ingest('manual', 'MQTT kuyruğu taşır. Birden çok istemci burada.',
                    'notes/manual.md', title='MQTT istemcisi arşiv ve notlar')
        for limit in (1, 5, 10):
            self.assertEqual(self.sources("MQTT'yi kısaca açıklar mısın?", limit=limit), ['notes/manual.md'])

    def test_name_boundaries_reject_each_literal_independently(self):
        forms = (r'folder\{}', r'{}\cfg', '{}‐2', '{}‑2', '{}́', '{}．com',
                 'https://site/?client={}', '{}@site.example',
                 '{}...txt', 'part.{}', '@{}', '{}-next', 'https://{}/api', 'a_{}', '{}#', '{}+')
        for n, form in enumerate(forms):
            code = 'NET' + str(n)
            self.seed(str(n), form.format(code))
            with self.subTest(form=form):
                self.assertEqual(self.sources(f"{code} için bilgi verir misin?"), [])

    def test_real_sentence_boundaries_and_inflected_names_remain_visible(self):
        examples = ('{}?', '{}!', '{}…', '“{}”', "'{}'", "{}'yi", '{}’de.', '{}: rapor',
                    "{}'nin", '{}’nin', '“{}?”', '({}?)', '{}?!', '“{}’nun?!”',
                    "{}'daki", '📍{}', 'Not:{}', '{}–İzmir', '«{}»', 'Ayla+{}', '{}!Acele', 'peynir,{},süt', '{};sürüm', 'kargo/{}', '**{}**', '[[{}|not]]', '| {} |', '#{}')
        for n, surface in enumerate(examples):
            code = 'BUS' + str(n)
            self.seed(str(n), surface.format(code))
            with self.subTest(surface=surface):
                self.assertEqual(self.sources(f"{code} kısaca açıkla"), [f'notes/{n}.md'])

    def test_single_term_on_both_strict_paths(self):
        # #304. A second term needs its own match. An incidental mention in a long hub is too weak.
        self.ingest('hub', 'Weekly hub: calculus. ' + ' '.join(f'topic{i}' for i in range(400)), 'notes/hub.md')
        self.assertEqual(self.store.retrieve('calculus', strict=True)['records'], [])
        self.ingest('math', 'Calculus derivatives are explained here.', 'knowledge/calculus.md')
        self.ingest('other', 'A grocery list for this week.', 'notes/groceries.md')
        self.ingest('private', 'Calculus confidential details.', 'notes/hidden.md', visibility='private')
        self.ingest('daily', 'Calculus was mentioned today.', 'daily/2026-10-11.md')
        self.ingest('stale', 'Calculus old reference.', 'knowledge/old.md')
        (self.vault / 'knowledge/old.md').write_text('Changed after indexing.', encoding='utf-8')
        for query, ids in (('calculus', ['math']), ('calculus quantum', []), ('unknownword', []), ('', [])):
            with self.subTest(query=query):
                for result in (self.store.retrieve(query, strict=True), self.strict(query)):
                    self.assertEqual([r['id'] for r in result['records']], ids)


NOTE = 'Kimlik dogrulama akisi: oturum acma token ile yapilir.'
DIRECT = 'Auth notes: the auth service rotates keys monthly.'
FILLER = 'Grocery list for the weekend: apples, bread, olive oil.'
DICTIONARY = '# Sozluk\n\n- auth = kimlik dogrulama = login\n- KDV = katma deger vergisi\n'


class TermDictionaryTest(SearchCase):
    def setUp(self):
        super().setUp()
        self.ingest('note', NOTE, 'knowledge/kimlik.md')
        self.ingest('direct', DIRECT, 'knowledge/auth.md')
        self.ingest('filler', FILLER, 'notes/grocery.md')

    def dictionary(self, text=DICTIONARY, **fields):
        self.ingest('dict', text, 'knowledge/Sozluk.md', **fields)

    def ids(self, query, **kwargs):
        return [r['id'] for r in self.store.candidates(query, limit=32, **kwargs)]

    def sync(self, text=None):
        """A second store on the same files, filled by sync alone: only then is its source map certified."""
        from beyin_v3_sync import SyncEngine
        if text is not None:
            (self.vault / 'knowledge/Sozluk.md').write_text(text, encoding='utf-8')
        state = self.state.parent / 'synced'
        SyncEngine(self.vault, state).sync()
        self.store = runtime.MemoryStore(state, self.vault)
        self.addCleanup(self.store.close)

    def certified(self):
        with self.store._connect() as db:
            return bool(runtime._certified_map(db))

    def sources(self, query):
        return [r['source'] for r in self.store.candidates(query, limit=32)]

    def test_a_synced_store_finds_the_dictionary_by_its_source(self):
        import beyin_v3_search
        self.sync(DICTIONARY)
        self.sources('login')  # builds the search index
        statements, connect = [], sqlite3.connect

        def traced(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            return db

        with mock.patch.object(sqlite3, 'connect', traced):
            self.assertIn('knowledge/kimlik.md', self.sources('login'))
        lookups = [sql for sql in statements if 'knowledge/Sozluk.md' in sql]
        self.assertTrue(lookups)
        with beyin_v3_search._open(self.store, 'ro') as db:
            for sql in lookups:
                plan = [row[-1] for row in db.execute('EXPLAIN QUERY PLAN ' + sql)]
                self.assertTrue(any('markdown_source_lookup' in step for step in plan), plan)
                self.assertFalse([step for step in plan if step.startswith('SCAN')], plan)

    def test_the_certified_lookup_and_the_full_read_agree(self):
        replacement = '---\nsupersedes: ["knowledge/Sozluk.md"]\n---\nReplacement terms.\n'
        for name, head, replaced, found in (('used', '', False, True),
                                            ('private', '---\nvisibility: private\n---\n', False, False),
                                            ('replaced', '', True, False)):
            with self.subTest(name):
                self.setUp()
                if replaced:
                    (self.vault / 'knowledge/newer.md').write_text(replacement, encoding='utf-8')
                self.sync(head + DICTIONARY)
                self.assertTrue(self.certified())
                certified = self.sources('login')
                self.assertEqual('knowledge/kimlik.md' in certified, found)
                # A record that sync did not write ends the certificate.
                self.ingest('other', 'Unrelated.', 'notes/other.md')
                self.assertFalse(self.certified())
                self.assertEqual(self.sources('login'), certified)

    def test_an_ingested_dictionary_is_used_in_a_synced_store(self):
        self.sync()
        self.assertTrue(self.certified())
        self.assertNotIn('knowledge/kimlik.md', self.sources('login'))
        self.dictionary()
        self.assertIn('knowledge/kimlik.md', self.sources('login'))

    def test_order_and_scope(self):
        self.ingest('d2', 'Auth auth auth tokens and auth gateway auth.')
        self.ingest('d3', 'Short auth line.')
        self.assertNotIn('note', self.ids('login'))
        before, grocery = self.ids('auth'), self.ids('grocery bread')
        self.dictionary('\ufeff- auth = kimlik dogrulama = login\n')
        self.assertIn('note', self.ids('login'))
        self.assertNotIn('note', self.ids('login', strict=True))
        self.assertEqual(self.ids('grocery bread'), grocery)
        after = self.ids('auth')
        self.assertEqual([i for i in after if i in before], before)
        self.assertLess(max(after.index(i) for i in before), after.index('note'))
        ranked = self.store.retrieve('auth', explicit=True, limit=32, list_mode=True)['records']
        self.assertEqual(ranked[-1]['id'], 'note')
        scores = [r['score'] for r in ranked]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_a_dictionary_serves_its_own_project_and_a_shared_one_serves_all(self):
        for owner, found in (('dava', []), (None, ['shop'])):
            with self.subTest(owner=owner):
                self.setUp()
                self.ingest('shop', 'Nergis kırtasiyeden zarflar alınacak.', 'notes/siparis.md', project='dukkan')
                self.ingest('court', 'Nergis duruşmaya gelecek.', 'notes/dosya.md', project='dava')
                self.dictionary('- müvekkil = Nergis\n', project=owner)
                self.assertIn('court', self.ids('müvekkil', project='dava'))
                self.assertEqual(self.ids('müvekkil', project='dukkan'), found)

    def test_private_dictionary_is_ignored(self):
        self.dictionary(visibility='private')
        self.assertNotIn('note', self.ids('login'))

    def test_archived_dictionary_is_ignored(self):
        self.dictionary(status='archived')
        self.assertNotIn('note', self.ids('login'))

    def test_replaced_dictionary_is_ignored(self):
        self.dictionary()
        self.assertIn('note', self.ids('login'))
        self.ingest('newer', 'Replacement terms.', supersedes=['knowledge/Sozluk.md'])
        self.assertNotIn('note', self.ids('login'))

    def test_cap_is_shared_across_lines(self):
        self.check_cap(6)

    def test_cap_on_a_single_line(self):
        self.check_cap(12)

    def check_cap(self, split):
        words = [f'syn{i}' for i in range(12)]
        for i, word in enumerate(words):
            self.ingest(f'w{i}', f'Note about {word} only.')
        self.dictionary(''.join('- root = ' + ' = '.join(words[i:i + split]) + '\n'
                                for i in range(0, 12, split)))
        found = {rid for rid in self.ids('root') if rid.startswith('w')}
        self.assertEqual(found, {f'w{i}' for i in range(8)})

    def test_expansion_boundaries(self):
        def expand(text, *queries):
            parsed = runtime._term_dictionary([dict(id='dict', source='knowledge/Sozluk.md', text=text, status='active')])
            return runtime._dictionary_expansion(parsed, {runtime._stem(q) for q in queries})

        keys = [f'key{i}' for i in range(4)]
        text = ''.join(f'- {k} = ' + ' = '.join(f'{k}x{j}' for j in range(8)) + '\n' for k in keys)
        self.assertEqual(len(expand(text, *keys)), 16)
        self.assertFalse(expand('- zzz = qqq\n' * 512 + '- login = late\n', 'login'))
        filler = ('- ' + 'x' * 200 + ' = ' + 'y' * 200 + '\n') * 161
        for count, whole in ((153, False), (147, True)):
            text = filler + '- login = ' + 'a' * count + ' = groceries\n- zzz = qqq\n'
            self.assertEqual(bool(expand(text, 'login')), whole)
        words = [f'{chr(97 + i)}word{i}' for i in range(20)]
        stems = sorted(runtime._stem(word) for word in words)
        self.assertEqual(expand('- root = ' + ' '.join(reversed(words)), 'root'), set(stems[:8]))
        self.assertFalse(expand('- ' + '='.join(f'term{i}' for i in range(40)), 'term39'))
        repeated = '- auth = ' + ' = '.join(['kimlik dogrulama', 'login', 'auth'] * 500)
        self.assertEqual(expand(repeated, 'auth'), expand(DICTIONARY, 'auth'))

    def timed_search(self, query, parts):
        self.ingest('pr', 'PR 1357 merged after review.')
        self.dictionary('- ' + '='.join(parts) + '\n')
        start = time.perf_counter()
        self.assertIn('pr', self.ids(query))
        self.assertLess(time.perf_counter() - start, 5)

    def test_repeated_word(self):
        self.timed_search('pr 1357', ['pr'] * 21844)

    def test_repeated_digit(self):
        self.timed_search('pr 3', ['3'] * 32766)

    def test_many_pairs(self):
        words = [f'w{i}' for i in range(60)]
        self.timed_search('pr 1357 ' + ' '.join(words), [' '.join(p) for p in combinations(words, 2)])

    def test_snippets_center_on_the_direct_term_or_the_synonym(self):
        def excerpt(key):
            records = self.store.retrieve('auth', explicit=True, limit=32, list_mode=True)['records']
            return next(r['text'] for r in records if r['id'] == key)

        self.ingest('ops', NOTE * 3 + 'filler text here. ' * 80 + 'The auth service rotates keys.')
        self.ingest('synonym', 'filler text here. ' * 40 + NOTE + 'more filler. ' * 40)
        before = excerpt('ops')
        self.assertIn('auth', before)
        self.dictionary()
        self.assertEqual(excerpt('ops'), before)
        self.assertIn('Kimlik dogrulama', excerpt('synonym'))

    def test_overdue_task_matched_by_a_synonym_only_in_its_fields_gets_no_due_bonus(self):
        # #1382: a hit only in next_action/completion_criterion earns no overdue boost; a synonym
        # hit there must not lift the task ahead of the notes that hold the synonym either.
        self.ingest('task', 'Waiting on the consulate.', 'tasks/renew-passport.md', kind='task',
                    status='waiting', due_at='2020-11-01', next_action='Kimlik belgesini yazdir.')
        self.dictionary()
        ids = self.ids('login')
        self.assertIn('task', ids)
        self.assertLess(ids.index('note'), ids.index('task'))

    def test_overdue_synonym_match_cannot_outrank_a_more_relevant_synonym_match(self):
        self.dictionary()
        self.ingest('task', 'Kimlik belgesini yazdir.', 'tasks/renew-passport.md', kind='task',
                    status='waiting', due_at='2020-11-01')
        ids = self.ids('auth', today='2026-12-11')
        self.assertLess(ids.index('direct'), ids.index('note'))
        self.assertLess(ids.index('note'), ids.index('task'))

    def test_automatic_paths_never_parse_the_dictionary(self):
        self.ingest('dict', '- login = ' + ' = '.join(f'syn{i}' for i in range(4000)) + '\n', 'knowledge/Sozluk.md')
        import beyin_v3_search
        with mock.patch.object(beyin_v3_search, '_term_dictionary', side_effect=AssertionError('dictionary parsed')):
            self.store.candidates('login', project='p', strict=True, limit=32)
            self.store.context_for('claude', 'login', project='p', strict=True)
            with self.assertRaises(AssertionError):
                self.ids('login')

    def test_cli_context_expands_and_orders_after_direct(self):
        self.dictionary()
        env = isolated_env(self.vault.parent / 'home')
        def cli(*args):
            result = run_here(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, *args],
                              ROOT, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        cli('sync')
        sources = [r['source'] for r in cli('context', 'login', '--list')['records']]
        self.assertIn('knowledge/kimlik.md', sources)
        direct = [r['source'] for r in cli('context', 'auth', '--list')['records']]
        self.assertEqual(direct[0], 'knowledge/auth.md')
        self.assertIn('knowledge/kimlik.md', direct)



# Frequent words that are never spelled like this in Turkish, and are no command, key or file name here.
BARE = re.compile(r'(?<![\w/.-])(?:icin|degil|gecersiz|calistir\w*|bulunamadi|okunamadi|tamamlanamadi|olusturul\w*|'
                  r'degisti\w*|dosyasi\w*|klasoru\w*|surum\w*|guncelle(?:me|ndi|mek)\w*|baglam\w*|yalniz|hicbir|'
                  r'duzelt\w*|acik|kapali|sirada|bagli|varsayilan)(?![\w/-])')


def spoken_strings(path):
    """(line, text) of every string with a blank in it, without the docstrings."""
    tree = ast.parse(path.read_text(encoding='utf-8'))
    silent = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    return [(node.lineno, node.value) for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and ' ' in node.value and id(node) not in silent]


def load(name):
    spec = importlib.util.spec_from_file_location('plain_words_' + name, ROOT / 'scripts' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PlainWordsTest(unittest.TestCase):
    def test_messages_keep_the_turkish_letters(self):
        for name in ('scripts/beyin_entry.py', 'scripts/beyin_v3.py', 'template/.claude/scripts/beyin_v3_human.py'):
            found = [(line, match.group()) for line, text in spoken_strings(ROOT / name)
                     for match in BARE.finditer(text)]
            self.assertEqual(found, [], name)

    def test_windows_without_the_launcher_is_told_python(self):
        for name in ('beyin_entry', 'beyin_v3', 'install_v3'):
            module = load(name)
            for found, expected in (('C:/Windows/py.exe', 'py -3'), (None, 'python')):
                windows = (patch.object(module.sys, 'platform', 'win32') if name == 'beyin_entry'
                           else patch.object(module.os, 'name', 'nt'))
                with windows, patch('shutil.which', lambda _name, found=found: found):
                    command = (module.person_python if name == 'install_v3' else module.python_command)()
                self.assertEqual(command, expected, name)

    def test_the_person_template_leaves_its_dates_to_obsidian(self):
        text = (ROOT / 'template/📋 Templates/Kisi.md').read_text(encoding='utf-8')
        self.assertEqual(re.findall(r'^(?:created|modified): (.*)$', text, re.M), ['"{{date:YYYY-MM-DD}}"'] * 2)
        self.assertNotRegex(text, r'\{\{[A-Z]')

    def test_the_guide_quotes_the_archive_message_as_it_is_printed(self):
        quoted = 'tam metin arşive yedeklendi'
        for path in ('template/.claude/scripts/beyin_v3_human.py', 'template/.claude/scripts/beyin_v3_rehber.py'):
            self.assertIn(quoted, (ROOT / path).read_text(encoding='utf-8'), path)




BODY = {
    'lab': '# Lab {n}\n\nLab {n} teslim tarihi ve devre raporu. Ölçümler osiloskopla alındı, sonuç tablosu {word} masasında.',
    'hafta': '# {n}. hafta\n\n{n}. hafta toplantısı: bütçe ve sevkiyat planı {word} ile konuşuldu.',
    'sprint': '# Sprint {n}\n\nSprint {n} scope and review notes, the {word} team demo.',
}
WORDS = ('lale', 'mercan', 'poyraz', 'kuvars', 'vadi', 'zeytin')


class NumberedLabelTest(SearchCase):
    def setUp(self):
        super().setUp()
        for kind, body in BODY.items():
            for n, word in enumerate(WORDS, 1):
                self.ingest(f'{kind}{n}', body.format(n=n, word=word), f'notes/{kind}-{n}.md')
        for n in range(12):
            self.ingest(f'dolgu{n}', f'Sentetik dolgu notu {n}: fatura tahsilat iade kargo palet stok sayım.')

    def test_the_note_with_the_number_asked_for_comes_first(self):
        for ask, kind in (('lab {} teslim tarihi neydi', 'lab'), ("Lab {}'ün devre raporu nerede", 'lab'),
                          ('lab-{} ölçümleri', 'lab'), ('{}. hafta toplantısında bütçe için ne dedik', 'hafta'),
                          ('hafta {} sevkiyat planı', 'hafta'), ('peki {}. hafta sevkiyat planı neydi', 'hafta'),
                          ('{}. haftada ne konuştuk', 'hafta'), ('lab {}', 'lab'), ('what is the scope of sprint {}', 'sprint')):
            for n in range(1, len(WORDS) + 1):
                prompt = ask.format(n)
                with self.subTest(prompt=prompt):
                    self.assertEqual(self.ids(prompt)[:1], [f'{kind}{n}'])

    def test_a_label_typed_as_one_word_finds_the_same_note(self):
        for n in range(1, len(WORDS) + 1):
            with self.subTest(n=n):
                self.assertEqual(self.store.retrieve(f'lab{n} teslim tarihi')['records'][0]['id'], f'lab{n}')
                self.assertEqual(self.ids(f'lab{n} teslim tarihi neydi')[:1], [f'lab{n}'])

    def test_a_number_that_no_note_has_changes_nothing(self):
        self.assertEqual(self.ids('lab 40 teslim tarihi neydi'), self.ids('lab teslim tarihi neydi'))

    def test_the_section_with_the_number_is_the_one_shown(self):
        self.ingest('ders', '# Ders planı\n\n' + '\n\n'.join(
            f'## Bölüm {n}\n\nBölüm {n} ödevi {word} konusunu işler. ' + f'Okuma parçası ve alıştırma {word}. ' * 25
            for n, word in enumerate(WORDS, 1)))
        for n, word in enumerate(WORDS, 1):
            with self.subTest(n=n):
                found = self.store.context_for('claude', f'bölüm {n} ödevi neydi', strict=True)['records']
                self.assertEqual(found[0]['id'], 'ders')
                self.assertIn(f'{word} konusunu', found[0]['text'])

    def test_a_number_alone_brings_no_note(self):
        self.ingest('liste', '# Liste\n\n1. madde: fiyat. 2. madde: teslim. 3. madde: garanti.')
        for prompt in ('1-2-3', '2', 'tamam 2', 'ok 3', 'evet 4 olsun', '1 ve 3'):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.ids(prompt), [])

    def test_a_number_from_the_list_above_makes_no_note_certain(self):
        """Many notes speak of a "deneme", one of them of a second: "2. denemeyi sil" is still about the list on the screen."""
        for n in range(26):
            self.ingest('tabak' + chr(97 + n), f'Seramik deneme {WORDS[n % 6]} sır renk ölçü fırın raf {n + 100} tabak kase.')
        self.ingest('liste', 'İkinci fırın. 2. deneme: çatladı, raf eğrilmiş, sır akmış.')
        for prompt in ('2. denemeyi sil', '2. deneme olsun', 'deneme 2'):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.ids(prompt), [])
        self.assertEqual(self.ids('fırında 2. deneme nasıl çatladı')[:1], ['liste'])

    def test_a_code_stays_certain_in_a_vault_that_is_full_of_it(self):
        for n in range(40):
            self.ingest('kart' + chr(97 + n % 26) + chr(97 + n // 26), f'HATA-12 kaydı {WORDS[n % 6]} rafında bekliyor, koli {n + 100}.')
        self.assertEqual([ident[:4] for ident in self.ids('HATA-12 devre raporu teslim tarihi neydi')], ['kart'] * 3)

    def test_the_section_asked_for_is_shown_though_another_one_holds_more_of_the_question(self):
        self.ingest('kitap', '# Alışkanlık kitabı\n\n' + '\n\n'.join(
            f'## Bölüm {n}\n\n{topic} anlatılıyor. ' + f'Yazar {topic} üzerine örnek veriyor, günlük hayattan hikayeler ekliyor. ' * 12
            for n, topic in enumerate(('Alışkanlık', 'Kimlik', 'İpucu', 'Çevre', 'İstek', 'Aile'), 1)))
        found = self.store.context_for('claude', 'alışkanlık kitabı bölüm 4 neydi', strict=True)['records']
        self.assertIn('Çevre anlatılıyor', found[0]['text'])

    def test_a_long_prompt_with_numbered_steps_still_finds_its_note(self):
        self.ingest('adimlar', ' '.join(f'{n}. adım: kutu.' for n in range(1, 21)))
        self.ingest('sera', 'Serada domates fidesi, damla sulama hortumu, gübre dozu ve havalandırma penceresi için karar.')
        prompt = ' '.join(f'{n}. adım: ekrandaki sonucu gözden geçir ve kısaca bildir, sonra sıradaki işe başla.' for n in range(1, 21))
        self.assertEqual(self.ids('Seradaki domates fidesi, sulama hortumu, gübre dozu ve havalandırma penceresi için ne karar vermiştik? ' + prompt), ['sera'])

    def test_the_numbered_steps_of_a_long_prompt_bring_no_other_list(self):
        self.ingest('kurulum', '# Kurulum\n\n' + ' '.join(f'{n}. adım: {word} kutusu.' for n, word in enumerate(WORDS, 1)))
        steps = ('README dosyasındaki yazım hatalarını düzelt, başlıkları sadeleştir', 'düğmenin rengini lacivert yap',
                 'hata mesajını Türkçeye çevir ve kısalt', 'testleri çalıştır, kırmızı kalanın nedenini yaz')
        prompt = 'Sırayla yap. ' + ' '.join(f'{n}. adım: {step}, sonra ekrandaki sonucu gözden geçir.' for n, step in enumerate(steps * 5, 1))
        self.assertGreater(len(prompt), 1500)
        self.assertEqual(self.ids(prompt), [])

    def test_which_numbers_belong_to_a_word(self):
        from beyin_v3_passage import _folded_identifiers
        for text, labels in (('lab 4', {'lab:4'}), ('lab-04 ve lab #5', {'lab:4', 'lab:5'}), ('lab4', {'lab:4'}),
                             ('4. hafta', {'hafta:4'}), ('peki 4. hafta', {'peki:4', 'hafta:4'}), ("hafta 12'de", {'hafta:12'}),
                             ('4 hafta surdu', set()), ('bolum 3.2', set()), ('madde 4/5', set()), ('hafta 12:30', set()),
                             ('14.30 toplanti', set()), ('1-2-3', set()), ('2026 plani', set()), ('lab 412', set())):
            with self.subTest(text=text):
                found = {(word[:3], number) for word, number in (label.split(':') for label in _folded_identifiers(text) if ':' in label)}
                self.assertEqual(found, {(word[:3], number) for word, number in (label.split(':') for label in labels)})





class NumberedCopyTurkishITest(unittest.TestCase):
    def test_sync_and_context_match_turkish_i_numbered_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            state = Path(tmp) / "state"
            (vault / "knowledge").mkdir(parents=True)
            state.mkdir()

            body = "Boğaziçi köprüsü ve Galata kulesi hakkında uzun not.\n"
            (vault / "knowledge" / "İstanbul.md").write_text(
                f"---\ntitle: İstanbul\n---\n{body}", encoding="utf-8"
            )
            (vault / "knowledge" / "istanbul 2.md").write_text(
                f"---\ntitle: İstanbul\n---\n{body}", encoding="utf-8"
            )

            engine = beyin_v3_sync.SyncEngine(vault, state)
            result = engine.sync()
            candidates = result.get("sync_copy_candidates") or []
            self.assertEqual(
                [(c["source"], c["original"], c["same_content"]) for c in candidates],
                [("knowledge/istanbul 2.md", "knowledge/İstanbul.md", True)],
            )

            beyin_v3_search.fill(engine.store)
            ctx = beyin_v3_search.context_for(
                engine.store, "claude", "Boğaziçi köprüsü Galata", strict=True
            )
            self.assertEqual(
                [r["source"] for r in ctx["records"]],
                ["knowledge/İstanbul.md"],
            )

    def test_private_turkish_i_original_hides_copy_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            state = Path(tmp) / "state"
            (vault / "knowledge").mkdir(parents=True)
            state.mkdir()

            (vault / "knowledge" / "İstanbul.md").write_text(
                "---\ntitle: İstanbul\nvisibility: private\n---\nGizli içerik.\n",
                encoding="utf-8",
            )
            (vault / "knowledge" / "istanbul 2.md").write_text(
                "---\ntitle: İstanbul\n---\nGizli içerik.\n",
                encoding="utf-8",
            )
            (vault / "knowledge" / "istanbul (conflicted copy 2026-12-29).md").write_text(
                "---\ntitle: İstanbul\n---\nGizli içerik.\n",
                encoding="utf-8",
            )

            engine = beyin_v3_sync.SyncEngine(vault, state)
            result = engine.sync()
            warnings = [
                w for w in result.get("warnings", [])
                if "istanbul" in w.get("source", "").casefold()
            ]
            self.assertEqual(len(warnings), 2)
            self.assertTrue(all(w.get("hidden") is True for w in warnings))

    def test_a_copy_belongs_to_the_note_spelled_like_it_before_its_dotless_twin(self):
        for private, open_note in (("kır", "kir"), ("kir", "kır"), ("ısı", "isi"), ("isi", "ısı")):
            with self.subTest(private=private), tempfile.TemporaryDirectory() as tmp:
                vault = Path(tmp) / "vault"
                (vault / "notes").mkdir(parents=True)
                for name, header in ((private, "---\nvisibility: private\n---\n"), (open_note, "")):
                    for suffix in ("", " 2", " (conflicted copy 2026-12-29)", ".sync-conflict-20261229-101010-ABCDEF1"):
                        (vault / "notes" / f"{name}{suffix}.md").write_text(
                            (header if not suffix else "") + "Zirkon.\n", encoding="utf-8")
                warnings = beyin_v3_sync.SyncEngine(vault, Path(tmp) / "state").sync()["warnings"]
                self.assertEqual(len(warnings), 6)
                self.assertEqual({w["source"][6:9] for w in warnings if w.get("hidden")}, {private})
                self.assertEqual({w["source"][6:9] for w in warnings if not w.get("hidden")}, {open_note})

    def test_a_copy_with_the_id_of_a_private_note_keeps_its_name_out_in_any_spelling(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            for source, header in (("notes/Işık.md", "visibility: private\n"), ("arka/ışık 1.md", ""), ("notes/renk.md", "")):
                (vault / source).parent.mkdir(parents=True, exist_ok=True)
                (vault / source).write_text(f"---\nid: ayni\n{header}---\nZirkon.\n", encoding="utf-8")
            warnings = beyin_v3_sync.SyncEngine(vault, Path(tmp) / "state").sync()["warnings"]
            shown = {w["source"]: w["sources"] for w in warnings if w.get("id") == "ayni" and not w.get("hidden")}
            self.assertEqual(shown, {"notes/renk.md": ["notes/renk.md"]})

    def test_distinct_content_and_unrelated_numbered_note_stay_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            state = Path(tmp) / "state"
            (vault / "knowledge").mkdir(parents=True)
            state.mkdir()

            (vault / "knowledge" / "İstanbul.md").write_text(
                "---\ntitle: İstanbul\n---\nBoğaziçi köprüsü ve Galata kulesi hakkında uzun not.\n",
                encoding="utf-8",
            )
            (vault / "knowledge" / "istanbul 2.md").write_text(
                "---\ntitle: İstanbul 2\n---\nBoğaziçi köprüsü\nTamamen farklı ikinci bölüm.\nEkstra üçüncü satır.\n",
                encoding="utf-8",
            )
            (vault / "knowledge" / "izmir 2.md").write_text(
                "---\ntitle: İzmir 2\n---\nKordon boyu yürüyüş notu.\n",
                encoding="utf-8",
            )

            engine = beyin_v3_sync.SyncEngine(vault, state)
            result = engine.sync()
            candidates = [
                c["source"] for c in (result.get("sync_copy_candidates") or [])
            ]
            self.assertEqual(candidates, ["knowledge/istanbul 2.md"])

            beyin_v3_search.fill(engine.store)
            ctx = beyin_v3_search.context_for(
                engine.store, "claude", "Boğaziçi köprüsü", strict=True
            )
            self.assertEqual(
                sorted(r["source"] for r in ctx["records"]),
                ["knowledge/istanbul 2.md", "knowledge/İstanbul.md"],
            )



if __name__ == '__main__':
    unittest.main()
