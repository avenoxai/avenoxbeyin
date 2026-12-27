#!/usr/bin/env python3
"""What an explicit search puts first: names and titles, dates, misspelled words and the dominant project.

The last part is one table for every surface that names a note without a usable frontmatter title.
"""
from datetime import date
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_audit as audit  # noqa: E402
import beyin_v3_homepages as homepages  # noqa: E402
import beyin_v3_lint as lint  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402
import beyin_v3_recap as recap  # noqa: E402
import beyin_v3_triage as triage  # noqa: E402
import beyin_v3_web as web  # noqa: E402
from beyin_v3_sync import SyncEngine, parse  # noqa: E402


class Vault:
    """A temporary vault and its store."""

    def __init__(self, cleanup):
        tmp = tempfile.TemporaryDirectory(prefix='v3-ranking-')
        cleanup(tmp.cleanup)
        self.path, self.state = Path(tmp.name) / 'vault', Path(tmp.name) / 'state'
        self.path.mkdir()
        self.store = runtime.MemoryStore(self.state, self.path)
        cleanup(self.store.close)

    def note(self, id, text, source, **extra):
        path = self.path / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        self.store.ingest({'id': id, 'kind': 'note', 'status': 'active', 'visibility': 'internal', 'text': text,
                           'facts': {}, 'source': source, 'updated_at': '2026-09-01T10:00:00Z', **extra})

    def configure(self, value):
        (self.state / 'retrieval.json').write_text(json.dumps(value), encoding='utf-8')

    def ids(self, query, **options):
        return [record['id'] for record in self.store.retrieve(query, **options)['records']]

    def context(self, query, **options):
        return [record['id'] for record in self.store.context_for('claude', query, **options)['records']]


class VaultTest(unittest.TestCase):
    def setUp(self):
        self.vault = Vault(self.addCleanup)
        self.note, self.ids, self.context = self.vault.note, self.vault.ids, self.vault.context


# Notes of one vault as (id, text, source, title, more fields), then {question: the ids that come first, in order}.
NAMED = (
    # A project's own note outranks a hub that names it many times (#354).
    ((('atlas', 'Atlas projesi mimari detayları ve hedefleri.', 'Atlas/Atlas.md', 'Atlas', {'status': 'rafta'}),
      ('moc', 'Atlas projesi ' * 20 + 'projesi genel durumu ' * 30, 'MOC/Projects.md', 'Projeler MOC', {})),
     {'Atlas projesi neydi': ['atlas']}),
    ((('atlas', 'Atlas notu kısa içerik.', 'Atlas/Atlas.md', 'Atlas', {}),
      ('hub', 'Atlas ' * 50, 'hub.md', 'Genel Hub', {})),
     {'Atlas': ['atlas']}),
    ((('kob', 'KOB oyun motoru ve tasarımı.', 'KOB/KOB.md', 'KOB', {'status': 'aktif'}),
      ('archive', 'oyunun durumu harika bir oyun ve oyun durumu ' * 10, '900-Archive/eski-oyunlar.md',
       'Eski Oyunlar', {})),
     {'KOB oyununun durumu': ['kob']}),
    ((('laya', 'Laya mimari yapısı ve modülleri.', 'Laya/Laya.md', 'Laya', {'status': 'pasif'}),
      ('planning', 'ne aşamada olduğu ve gelecek aşama planları ' * 15, 'Planning/Q3.md', 'Q3 Planlama', {})),
     {'Laya ne aşamada': ['laya']}),
    # Without a title the file name counts, without its number.
    ((('falcon', 'Falcon uçuş kontrol sistemi.', '020-Projects/01-Falcon.md', '', {}),
      ('generic', 'Falcon kontrol sistemleri hakkında genel bir doküman.', 'docs/systems.md', 'Sistemler', {})),
     {'Falcon projesi neydi': ['falcon']}),
    # The more specific title comes first where the question names it.
    ((('base', 'Atlas temel kütüphanesi.', 'Atlas.md', 'Atlas', {}),
      ('project', 'Atlas Projesi yol haritası ve takvimi.', 'Atlas-Projesi.md', 'Atlas Projesi', {})),
     {'Atlas projesi neydi': ['project', 'base'], 'Atlas': ['base']}),
    ((('hermes', 'Mesajlaşma omurgası.', 'knowledge/hermes.md', 'Hermes İletişim Protokolü',
       {'aliases': ['Hermes Core', 'Hermes']}),
      ('other', 'Hermes protokolü burada da geçer.', 'notes/other.md', 'Diğer Not', {})),
     {'Hermes': ['hermes']}),
    ((('rules', '## Mimari Kurallar\n\nKurallar: mimari kararlar belgelenir.', 'Falcon/Kurallar.md', 'Kurallar', {}),
      ('specific', 'Uçuş kontrol sistemi.', 'Falcon/Falcon Kuralları.md', 'Falcon Kuralları', {})),
     {'Falcon kuralları': ['specific']}),
    # A generic title earns nothing.
    ((('generic', 'projelerin durumu', 'archive/DURUM.md', 'DURUM', {}),
      ('current', 'projelerin durumu ' * 8, 'Guncel-Ozet.md', 'Guncel Ozet', {})),
     {'projelerin durumu': ['current']}),
    # Equal content keeps the stable id order, whatever the length of an unrelated file name.
    ((('a', 'calculus geometry ' * 3, 'a.md', '', {}),
      ('b', 'calculus geometry ' * 3, 'a-very-long-unrelated-filename.md', '', {})),
     {'calculus geometry': ['b', 'a']}),
    ((('actual', 'Toplanti icin not ve kararlar.', 'toplanti.md', '', {}),
      ('other', 'Farkli konu ve icerik.', 'kisa-not.md', '', {})),
     {'notlar': ['actual']}),
)


class NameTest(VaultTest):
    def test_the_note_a_question_names_comes_first(self):
        for notes, questions in NAMED:
            vault = Vault(self.addCleanup)
            for id, text, source, title, extra in notes:
                vault.note(id, text, source, title=title, **extra)
            for query, expected in questions.items():
                with self.subTest(query=query, notes=[note[0] for note in notes]):
                    self.assertEqual(vault.ids(query)[:len(expected)], expected)
        self.assertEqual(vault.ids('notlar'), ['actual'])  # a file name the question does not name brings nothing

    def assert_first(self, *cases):
        """Each (question, first id) in the explicit search and in what a prompt hook delivers."""
        for query, expected in cases:
            for options in ({'explicit': True}, {'strict': True}):
                with self.subTest(query=query, options=options):
                    self.assertEqual(self.context(query, **options)[0], expected)

    def test_complete_topic_can_beat_a_broad_title_without_a_due_date(self):
        self.note('show', 'Kuzey festivali sahne akışı ve kapı saatleri.', 'topics/index.md', title='Kuzey festivali')
        self.note('detail', 'Kuzey festivali günü için piyano akordu planla.', 'topics/schedule.md')
        cases = (('Kuzey festivali piyano akordu', 'detail'),
                 ('Kuzey festivali piyano akordu hakkında bilgi ver', 'detail'),
                 ('Kuzey festivali piyano akordu https://sample.example/notes/report', 'detail'),
                 ('Kuzey festivali', 'show'), ('Kuzey festivali kapı saatleri', 'show'),
                 ('Kuzey festivali servis saatleri', 'show'))
        self.assert_first(*cases)
        for query, expected in cases:
            with self.subTest(query=query):
                self.assertEqual(self.ids(query, strict=True)[0], expected)

    def test_opening_words_do_not_turn_a_title_lookup_into_a_body_lookup(self):
        self.note('hub', 'River survey overview and weather.', 'topics/overview.md', title='River survey')
        self.note('echo', 'Read river survey notes. Open the River survey file. '
                  'Show me the river survey document please. River survey camera tripod.', 'topics/memo.md')
        self.assert_first(('Open the River survey file', 'hub'), ('Read river survey notes', 'hub'),
                          ('Show me the river survey document please', 'hub'))
        self.note('atlas', 'Atlas altyapısı ve hedefleri.', 'topics/a.md', title='Atlas')
        self.note('snippet', 'Atlas projesi notunu aç.', 'topics/b.md')
        self.assertEqual(self.context('Atlas projesi notunu aç', explicit=True)[0], 'atlas')

    def test_detail_coverage_counts_a_short_root_or_a_joined_form_once(self):
        self.note('program', 'Kuzey festivali sahne akışı.', 'topics/a.md', title='Kuzey festivali')
        self.note('piano', 'Kuzey festivali için piyano boy ölçümü.', 'topics/b.md')
        self.note('mail', 'Kuzey festivali eposta adres doğrulama.', 'topics/c.md')
        self.assert_first(('Kuzey festivali piyano boyum', 'piano'), ('Kuzey festivali e-posta doğrulama', 'mail'),
                          ('Kuzey festivali boyum boyun', 'program'))

    def test_unavailable_complete_match_never_suppresses_a_title(self):
        self.note('hub', 'River survey overview.', 'topics/general.md', title='River survey')
        self.note('partial', 'Camera tripod survey ' * 5, 'topics/other.md')
        self.note('missing', 'River survey camera tripod', 'topics/old.md')
        (self.vault.path / 'topics/old.md').unlink()
        for options in ({'explicit': True}, {'strict': True}):
            found = self.context('River survey camera tripod', **options)
            self.assertEqual(found[0], 'hub')
            self.assertNotIn('missing', found)

    def test_rules_files_answer_by_their_content_not_by_their_stock_name(self):
        for title in ('DURUM', 'Proje', 'Notlar', 'Kararlar'):
            record = {'title': title, 'source': title + '.md'}
            self.assertEqual(runtime._name_match_score(record, runtime._tokens('projelerin durumu kararlar notlar')), 0)
        for index in range(5):
            body = '# Kurallar\n\n## Kurallar ###\nFarklı proje ve ilgisiz içerik.'
            self.note(f'stock-{index}', body.replace('\n', '\r\n') if index % 2 else body,
                      f'Project-{index}/Kurallar.md', title='Kurallar')
        self.note('actual', 'Yedekleme için kural: haftalık denetim.', 'Yedekleme.md', title='Yedekleme')
        self.assertEqual(self.context('kural', limit=5, explicit=True), ['actual'])
        self.note('rules', '## Mimari Kurallar\n\nKurallar: mimari kararlar belgelenir.', 'Falcon/Kurallar.md',
                  title='Kurallar')
        self.assertIn('rules', self.ids('kurallar'))

    def test_seeded_person_template_is_found_by_name_not_by_its_helper_text(self):
        template = (ROOT / 'template/📋 Templates/Kisi.md').read_text(encoding='utf-8')
        # As sync indexes it: the text without the front matter.
        self.note('template', template.split('---\n', 2)[2], '📋 Templates/Kisi.md')
        self.note('person', '## Kaynaklar\n\nToplantı kaydı, kısa özet.', 'notes/kisiler/ornek.md', title='Örnek Kişi')
        for query in ('kaynaklar', 'tarih kanal özet', 'onay bekleyen çıkarım'):
            with self.subTest(query=query):
                self.assertNotIn('template',
                                 self.ids(query) + self.ids(query, strict=True) + self.context(query, strict=True))
        self.assertIn('person', self.ids('kaynaklar'))
        self.assertIn('template', self.ids('kisi şablonu'))

    def test_seeded_person_template_is_a_note_once_something_is_written_in_it(self):
        name = '📋 Templates/Kisi.md'
        form = self.vault.path / name
        form.parent.mkdir()
        blank = (ROOT / 'template' / name).read_text(encoding='utf-8')
        # The front matter's empty fields are indexed as facts; their names are no evidence either.
        for text, query, expected in (
                (blank, 'kurum rol', False), (blank, 'son temas', False),
                (blank + '\n## Doğum günü\n', 'doğum günü', False),
                (blank.replace('## Temaslar\n', '## Temaslar\nEskişehir fuarında görüşüldü.\n'), 'eskişehir fuarı',
                 True),
                (blank.replace('---\n#\n', '---\n# Baran Tekin\n'), 'baran tekin', True),
                (blank.replace('title:', 'title: Baran Tekin'), 'baran tekin', True),
                (blank.replace('aliases:', 'aliases: [Baran Tekin]'), 'baran tekin', True),
                (blank.replace('  kurum:', '  kurum: Tekin Matbaa'), 'tekin matbaa', True)):
            form.write_text(text, encoding='utf-8')
            SyncEngine(self.vault.path, self.vault.state).sync()
            for options in ({'explicit': True}, {'strict': True}):
                with self.subTest(query=query, options=options):
                    records = self.vault.store.context_for('claude', query, **options)['records']
                    self.assertEqual(name in [record['source'] for record in records], expected)
        self.assertTrue(runtime.blank_person_form({'source': name, 'text': '## Temaslar\n'}))
        # Any other note made of headings stays searchable, and a long file is no longer the seed.
        self.assertFalse(runtime.blank_person_form({'source': 'notes/kisiler/baran.md', 'text': '## Temaslar\n'}))
        self.assertFalse(runtime.blank_person_form({'source': name, 'text': '## Temaslar\n' * 400}))

    def test_every_dash_ends_a_number_prefix_and_nothing_else_does(self):
        terms = runtime._tokens('claude-mem')
        for dash in ('-', '\u2010', '\u2011', '\u2012', '\u2013', '\u2014', '\u2015', '\ufe63', '\uff0d'):
            with self.subTest(dash=dash):
                record = {'source': f'notes/001{dash}claude-mem.md'}
                self.assertEqual(runtime._name_candidates(record), ['001 claude mem', 'claude mem'])
                self.assertEqual(runtime._name_match_score(record, terms), 2)
        self.assertEqual(runtime._name_candidates({'source': 'notes/claude-mem.md'}), ['claude mem'])
        for source in ('001.claude-mem.md', '001:claude-mem.md', '001\u2212claude-mem.md',
                       'v001-claude-mem.md', 'unrelated\u2014claude-mem.md'):
            with self.subTest(source=source):
                self.assertEqual(runtime._name_match_score({'source': source}, terms), 0)
        self.assertEqual(runtime._name_match_score({'source': '001\u2014claude-mem.md'}, runtime._tokens('claude')), 0)

    def test_a_unicode_dash_in_a_file_name_ranks_like_the_ascii_one(self):
        for dash in ('-', '\u2010', '\u2011', '\u2013', '\u2014'):
            with self.subTest(dash=dash):
                vault = Vault(self.addCleanup)
                vault.note('target', 'Claude mem kurulumu için sentetik bakım kararı. ' + 'Başka açıklama. ' * 20,
                           f'notes/001{dash}claude-mem.md')
                vault.note('other', 'Claude mem kurulumu. ' * 8, 'notes/index.md')
                before = {path: path.read_bytes() for path in vault.path.rglob('*.md')}
                self.assertEqual(vault.ids('claude-mem', strict=True), ['target', 'other'])
                records = vault.store.context_for('claude', 'claude-mem', strict=True, budget_chars=2000)['records']
                self.assertEqual([record['id'] for record in records], ['target', 'other'])
                self.assertEqual(records[0]['source'], f'notes/001{dash}claude-mem.md')
                self.assertEqual(before, {path: path.read_bytes() for path in vault.path.rglob('*.md')})


class RecencyTest(unittest.TestCase):
    """Obsidian's own date fields break a tie, and stay out of what is written back."""
    BODY = 'Nebula calibration toplanti kararlari owner Synthetic Reviewer.\n'

    def setUp(self):
        self.vault = Vault(self.addCleanup)
        self.engine = SyncEngine(self.vault.path, self.vault.state)
        self.addCleanup(self.engine.store.close)

    def write(self, name, frontmatter):
        path = self.vault.path / name
        path.parent.mkdir()
        path.write_text(f'---\n{frontmatter}\nproject: nebula\n---\n{self.BODY}', encoding='utf-8')
        return path

    def ranked(self):
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        return self.engine.store.retrieve('Nebula calibration toplanti kararlari', project='nebula',
                                          limit=10)['records']

    def test_the_newest_date_comes_first_whichever_field_holds_it(self):
        # The ids sort opposite to the dates, so an empty recency key ranks them the other way round.
        dated = (('a', 'updated_at: 20.12.2026', None), ('b', 'modified: 2026-09-18', '2026-09-18'),
                 ('c', 'updated_at: 2026-01-02\nmodified: 2019-05-05\nupdated: 2018-03-04', '2026-01-02'),
                 ('d', 'date_modified: 2011-01-01\nmodified: 2022-02-02\nlast_modified: 2033-03-03', '2022-02-02'),
                 ('e', 'updated: 2020-01-01', '2020-01-01'),
                 # Prose, and a bare year that the mini YAML parser hands back as an int, are no dates.
                 ('f', 'modified: 18 September 2026\nupdated: 2026', None))
        paths = [self.write(f'{id}/note.md', f'id: {id}\n{fields}') for id, fields, _ in dated]
        before = [path.read_bytes() for path in paths]
        ranked = self.ranked()
        self.assertEqual([record['id'] for record in ranked], list('abcdef'))
        for record, (id, _, updated_at) in zip(ranked[1:], dated[1:]):
            with self.subTest(id=id):
                self.assertEqual(record.get('updated_at'), updated_at)
        self.assertEqual((ranked[-1]['modified'], ranked[-1]['updated']), ('18 September 2026', 2026))
        self.engine.sync()
        self.assertEqual([path.read_bytes() for path in paths], before)

    def test_task_update_round_trip_keeps_the_alias_out_of_frontmatter(self):
        path = self.write('tasks/nebula.md', 'id: nebula-task\nkind: task\nrevision: 1\nstatus: active\n'
                                             'owner: Synthetic Reviewer\nmodified: 2026-09-18')
        self.assertEqual([record['updated_at'] for record in self.ranked()], ['2026-09-18'])
        updated = self.engine.update_task('nebula-task', 1, {'status': 'waiting'})
        self.assertEqual((updated['status'], updated['updated_at']), ('waiting', '2026-09-18'))
        metadata, body = parse(path.read_text(encoding='utf-8'))
        self.assertEqual(metadata['modified'], '2026-09-18')
        self.assertNotIn('updated_at', metadata)
        self.assertEqual(body, self.BODY)


class TypoTest(VaultTest):
    def test_a_misspelled_word_finds_the_note_through_every_gate(self):
        text = 'Takvim: sonraki Claude anketi 9 Kasım, belli bir saat yok.'
        self.note('calendar', text, 'knowledge/takvim.md')
        self.note('grocery', 'Hafta sonu alışveriş listesi: elma, ekmek, zeytinyağı.', 'notes/alisveris.md')
        self.note('board', 'Okul kurulu toplantısı cuma günü.', 'notes/kurul.md')
        for name, extra in (('private', {'visibility': 'private'}), ('untrusted', {'trust': 'untrusted'}),
                            ('archived', {'status': 'archived'}), ('stale', {})):
            self.note(name, text, f'notes/{name}.md', **extra)
        (self.vault.path / 'notes/stale.md').write_text('Replaced source.', encoding='utf-8')
        query = 'cluade ankeit zmana'
        for asked, options, expected in (
                ('cluade ankeit ne zmana', {}, ['knowledge/takvim.md']), (query, {}, ['knowledge/takvim.md']),
                ('kuantum fiziği ödevi', {}, []), ('kuralları', {}, []),  # a substituted letter is another word
                (query, {'strict': True}, []), (query, {'audience': 'public'}, [])):
            with self.subTest(query=asked, options=options):
                self.assertEqual([item['source'] for item in self.vault.store.retrieve(asked, **options)['citations']],
                                 expected)
        self.note('other', text, 'notes/other-project.md', project='other')
        self.assertEqual(self.ids(query, project='other'), ['other'])


TOPICS = ('laplace transform', 'transfer function', 'bode plot', 'root locus', 'state space',
          'nyquist criterion', 'pid tuning', 'step response', 'phase margin', 'gain margin',
          'sampling theorem', 'fourier series', 'z transform', 'convolution', 'impulse response',
          'filter design', 'stability test', 'pole placement', 'observer design', 'lead compensator')
QUERIES = ('deploy schedule', 'lasagna recipe tonight', 'garden update', 'recipe', 'reciep',
           'school deploy schedule', 'invoice archive', 'bode plot phase margin')
OPT_IN = {'unscoped_min_shared': 2, 'unscoped_dominant_weight': 0.25}


class UnscopedDominantProjectTest(unittest.TestCase):
    """Dominant-project demotion and two-word admission are off unless retrieval.json turns them on (#532)."""

    @classmethod
    def setUpClass(cls):
        cls.vault = vault = Vault(cls.addClassCleanup)  # the tests change only its retrieval.json
        # One course project holds 22 of 27 notes, far above half of the index.
        for i, topic in enumerate(TOPICS):
            vault.note(f'course{i}', f'Lecture notes on {topic}. Worked examples on {topic}.',
                       f'school/{topic.replace(" ", "-")}.md', project='school')
        vault.note('lab', 'Lab kit deploy schedule. Deploy schedule for the lab kits: deploy each '
                   'kit on schedule.', 'school/lab-kits.md', project='school')
        vault.note('ops', 'Production releases: we deploy on Fridays, see the schedule page. Rollback '
                   'owner, change window and a status page update.', 'knowledge/releases.md')
        vault.note('garden', 'Garden plan: tomatoes, basil and the watering rota.', 'projects/garden/garden.md',
                   project='garden')
        vault.note('weekly', 'Weekly update: hiring, offsite, travel budget.', 'notes/weekly.md')
        vault.note('cooking', 'Bread recipe: flour, water, salt, yeast.', 'notes/bread-recipe-card.md')
        # Two closed tasks; the one outside the course project matches the query more strongly.
        vault.note('closed-school', 'Invoice archive closed. Invoice archive.', 'school/old-invoice.md',
                   project='school', kind='task', status='done')
        vault.note('closed-home', 'Invoice archive closed, invoice archive done, invoice archive, invoice.',
                   'notes/old-invoice.md', kind='task', status='done')

    def setUp(self):
        (self.vault.state / 'retrieval.json').unlink(missing_ok=True)
        self.settings = self.vault.configure

    def ids(self, query, explicit=True, **options):
        return self.vault.ids(query, explicit=explicit, **options)

    def test_without_the_settings_an_explicit_search_ranks_like_a_plain_one(self):
        before = {query: self.ids(query, explicit=False) for query in QUERIES}
        self.assertEqual(before['deploy schedule'][:2], ['lab', 'ops'])
        self.assertEqual(before['invoice archive'][:2], ['closed-home', 'closed-school'])
        self.assertEqual((before['lasagna recipe tonight'], before['reciep']), (['cooking'], ['cooking']))
        for value in (None, {'strict_floor': 0.25}, {'unscoped_min_shared': 3, 'unscoped_dominant_weight': 0},
                      {'unscoped_min_shared': True, 'unscoped_dominant_weight': 1.5},
                      {'unscoped_min_shared': '2', 'unscoped_dominant_weight': '0.25'}):
            if value is not None:
                self.settings(value)
            for query in QUERIES:
                with self.subTest(settings=value, query=query):
                    self.assertEqual(self.ids(query), before[query])

    def test_settings_parse_the_opt_in_keys(self):
        store = self.vault.store
        self.assertEqual(store._unscoped_settings(), (1, 1.0))
        self.settings(dict(OPT_IN, strict_floor=0.3))
        self.assertEqual(passage.unscoped_settings(store.state_dir), {'min_shared': 2, 'dominant_weight': 0.25})
        self.assertEqual(passage.settings(store.state_dir)['floor'], 0.3)  # the strict keys still apply
        self.assertEqual(store._unscoped_settings(), (2, 0.25))
        self.settings({'unscoped_dominant_weight': 1})
        self.assertEqual(store._unscoped_settings(), (1, 1.0))

    def test_the_two_settings_demote_and_admit(self):
        demote, admit = {'unscoped_dominant_weight': 0.25}, {'unscoped_min_shared': 2}
        for value, query, first in (
                # By term frequency alone the lab note wins; demoted, it stays in the result.
                (demote, 'deploy schedule', ['ops', 'lab']), (demote, 'lasagna recipe tonight', ['cooking']),
                (admit, 'deploy schedule', ['lab', 'ops']),
                (OPT_IN, 'school deploy schedule', ['lab']),  # the question names the project
                # A closed task has a negative weight: scaling all of it would raise the demoted one.
                (OPT_IN, 'invoice archive', ['closed-home', 'closed-school'])):
            with self.subTest(settings=value, query=query):
                self.settings(value)
                self.assertEqual(self.ids(query)[:len(first)], first)
        # One word is enough where it is the whole question, also misspelled, or where it names the note's project.
        for query, expected in (('recipe', ['cooking']), ('reciep', ['cooking']), ('garden update', ['garden'])):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), expected)
        for value in (admit, OPT_IN):
            self.settings(value)
            result = self.vault.store.retrieve('lasagna recipe tonight', explicit=True)
            self.assertEqual((result['records'], result['abstained']), ([], True))
        with patch.object(self.vault.store, 'DOMINANT_PROJECT_MIN_RECORDS', 1000, create=True):
            self.assertEqual(self.ids('deploy schedule')[:2], ['lab', 'ops'])  # a small index has no dominant project

    def test_scoped_plain_and_strict_searches_are_unchanged(self):
        def results():
            store = self.vault.store
            return [self.ids('deploy schedule', project='school'), self.ids('deploy schedule', explicit=False),
                    self.ids('lasagna recipe tonight', explicit=False),
                    [record['id'] for record in store.candidates('lasagna recipe tonight')],
                    [record['id'] for record in store.candidates('deploy schedule', strict=True)]]
        before = results()
        self.settings(OPT_IN)
        self.assertEqual(results(), before)
        self.assertEqual([found[0] for found in before], ['lab', 'lab', 'cooking', 'cooking', 'lab'])

    def test_context_command_applies_the_rules_only_when_opted_in(self):
        def context(*args):
            done = run_here(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault.path, '--state', self.vault.state,
                                                           'context', *args, '--no-sync'], ROOT, inherited_env())
            self.assertEqual(done.returncode, 0, done.stderr)
            answer = json.loads(done.stdout)
            return [record['id'] for record in answer['records']], answer['abstained']
        self.assertEqual(context('lasagna recipe tonight'), (['cooking'], False))
        self.assertEqual(context('deploy schedule')[0][:2], ['lab', 'ops'])
        self.settings(OPT_IN)
        self.assertEqual(context('lasagna recipe tonight'), ([], True))
        self.assertEqual(context('deploy schedule')[0][:2], ['ops', 'lab'])
        self.assertEqual(context('deploy schedule', '--project', 'school')[0][0], 'lab')

    def test_scope_file_folder_decides_the_project(self):
        # Records without a project field belong to the project their folder maps to in
        # .beyin-projects.json; the folder name and the project id both name it.
        vault = Vault(self.addCleanup)
        for i, topic in enumerate(TOPICS):
            vault.note(f'ders{i}', f'Ders notu: {topic}. Örnek çözümler: {topic}.', f'Ödev Notları/{i:02d}.md')
        vault.note('lab', 'Lab kit deploy schedule. Deploy schedule for the lab kits: deploy each kit on schedule.',
                   'Ödev Notları/lab.md')
        vault.note('ops', 'Production releases: we deploy on Fridays, see the schedule page. Rollback owner.',
                   'knowledge/releases.md')
        vault.note('weekly', 'Weekly update: hiring, offsite, travel budget.', 'notes/weekly.md')
        (vault.path / '.beyin-projects.json').write_text(json.dumps({'folders': {'Ödev Notları': 'İşletme'}}),
                                                         encoding='utf-8')
        self.assertEqual(vault.ids('deploy schedule', explicit=True)[:2], ['lab', 'ops'])
        vault.configure({'unscoped_dominant_weight': 0.25})
        self.assertEqual(vault.ids('deploy schedule', explicit=True)[:2], ['ops', 'lab'])
        for named in ('ÖDEV deploy schedule', 'odev deploy schedule', 'İŞLETME deploy schedule', 'işletme deploy schedule'):
            with self.subTest(named):
                self.assertEqual(vault.ids(named, explicit=True)[0], 'lab')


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
                'context': runtime._list_title(record),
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
        self.assertEqual((len(runtime._list_title(record)), len(web._title(record))), (160, 200))



if __name__ == '__main__':
    unittest.main()
