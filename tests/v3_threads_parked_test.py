"""Parked threads, queued authorship, race edge cases, and systemic promises verification."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
from tempfile import TemporaryDirectory
import time
import unittest
from unittest import mock
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ROOT, isolated_env
from v3_product_test import load_script

SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(ROOT / 'scripts') not in sys.path:
    sys.path.append(str(ROOT / 'scripts'))

import beyin_entry as entry
import beyin_v3 as engine
import beyin_v3 as runtime
import beyin_v3_chat_backfill as backfill
import beyin_v3_checkpoint as checkpoint
import beyin_v3_compact as compact
from beyin_v3_compact import _compact_files
import beyin_v3_companion as companion
from beyin_v3_hygiene import save_inbox_settings, save_settings
from beyin_v3_learning import receipt_learning
from beyin_v3_sync import SyncEngine
import beyin_v3_triage as triage



COMPANION = '🔮 850-Companion'
NOW = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
FILLER = 'Ayrıntı burada uzun uzun anlatılıyor. ' * 12
PARKED = ('### Kitap çevirisi\n**Durum:** zerdali yayınevi yazın dönecek.\n\n'
          f'2026-01-05: {FILLER}\n\n2026-02-05: {FILLER}\n\n'
          f'### Balkon bahçesi\n2026-01-07: {FILLER}\n\n2026-02-07: {FILLER}\n\n')
ACTIVE = '### Site yenileme\n**Durum:** sürüyor.\n**Sonraki adım:** menüyü bitir.\n\n'
SPELLINGS = ('Beklemede', 'BEKLEMEDE', 'beklemede olan konular', 'BEKLEMEDE OLAN İŞLER', 'Beklemede (3)', 'Beklemede 3', 'Beklemede:', 'Parked', 'Parked Threads', 'On hold', 'On Hold (2027)')


def day(days):
    return (datetime.now() + timedelta(days=days)).date().isoformat()


def threads(heading='Beklemede', active=ACTIVE, parked=PARKED, closed='### Eski iş\nbitti\n'):
    return f'# Threads\n\n## Aktif\n{active}## {heading}\n{parked}## Kapanan\n{closed}'


class ThreadCase(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='beyin-parked-'))).resolve()
        self.vault, self.state = self.base / 'Kasa', self.base / 'state'
        self.folder = self.vault / COMPANION
        self.folder.mkdir(parents=True)
        (self.folder / 'Core.md').write_text('# Ortak\nKısa kimlik.\n', encoding='utf-8')
        self.path = self.folder / 'Threads.md'
        self.sync = SyncEngine(self.vault, self.state)

    def write(self, text, sync=True):
        self.path.write_bytes(text.encode('utf-8'))
        if sync:
            self.sync.sync()
        return text

    def edited(self):
        event = {'hook_event_name': 'PostToolUse', 'tool_input': {'file_path': str(self.path)}}
        return companion.hook_limit_notice(self.vault, self.state, event, 'claude')


class ParkedThreadsTest(ThreadCase):
    def opening(self):
        return companion.context(engine.MemoryStore(self.state, self.vault, read_only=True), 8000, '0' * 24, 'claude')

    def test_the_opening_names_the_count_and_spends_nothing_on_the_topics(self):
        for heading in SPELLINGS:
            for newline in ('\n', '\r\n'):
                with self.subTest(heading=heading, newline=newline):
                    text = threads(heading).replace('\n', newline)
                    shown = companion.excerpt('Threads.md', text)
                    self.assertNotIn('Kitap çevirisi', shown)
                    self.assertNotIn('Balkon', shown)
                    self.assertIn('Site yenileme', shown)
                    self.assertIn('2 topic(s) not shown', shown)
                    self.assertLess(len(shown), len(ACTIVE) + 100)
        self.write(threads())
        opening = self.opening()
        self.assertNotIn('Balkon bahçesi', opening)
        self.assertIn('2 topic(s) not shown', opening)
        self.write(threads(active=''.join(f'### Konu {i}\n**Durum:** {FILLER}\n\n' for i in range(40))))
        opening = self.opening()
        self.assertIn('[Thread overview', opening)
        self.assertIn('2 topic(s) not shown', opening)

    def test_without_such_a_section_the_excerpt_is_the_same_text(self):
        text = threads().replace('## Beklemede\n', '')
        self.assertEqual(companion.excerpt('Threads.md', text), text[text.index('## Aktif'):text.index('## Kapanan')])
        for heading in ('Beklemedekiler', 'Bekleyen işler', 'Parkur', 'Park planı', 'Waiting', 'Beklemede olmayan acil işler',
                        'Parked car', 'On hold değil'):
            text = threads(heading)
            self.assertEqual(companion.excerpt('Threads.md', text),
                             text[text.index('## Aktif'):text.index('## Kapanan')], heading)
        fenced = threads().replace('## Beklemede\n' + PARKED, '```\n## Beklemede\n### Örnek\n```\n')
        self.assertIn('### Örnek', companion.excerpt('Threads.md', fenced))

    def test_an_existing_section_only_hides_its_own_text(self):
        text = threads().replace('## Kapanan', '## Notlar\nBunu her oturumda gör.\n\n## Kapanan')
        shown = companion.excerpt('Threads.md', text)
        self.assertIn('Bunu her oturumda gör.', shown)
        self.assertNotIn('Eski iş', shown)
        bullets = companion.excerpt('Threads.md', threads(parked='- Ayşe dönecek\n- [x] bitti\n- Fatura\n\n'))
        self.assertIn('2 topic(s)', bullets)
        self.assertIn('1 topic(s)', companion.excerpt('Threads.md', threads(parked='Yazın bakılacak.\n\n')))
        self.assertNotIn('topic(s)', companion.excerpt('Threads.md', threads(parked='(yok)\n\n')))
        headless = companion.excerpt('Threads.md', '\ufeff# Threads\n' + ACTIVE + '## Beklemede\n' + PARKED)
        self.assertIn('Site yenileme', headless)
        self.assertNotIn('Balkon', headless)

    def test_any_text_in_the_section_leaves_a_trace(self):
        for parked in ('  - Vergi beyannamesi', '#### Vergi beyannamesi', '```\nvergi --yil 2026\n```', '- [x] vergi'):
            with self.subTest(parked=parked):
                text = self.write(threads(parked=parked + '\n\n'))
                self.assertNotIn('ergi', companion.excerpt('Threads.md', text))
                self.assertIn('1 topic(s) not shown', self.opening())
                self.assertEqual(companion.hygiene(self.vault, self.state)['files']['Threads.md']['parked'], 1)

    def ask(self, query, harness='claude'):
        store = engine.MemoryStore(self.state, self.vault, read_only=True)
        self.addCleanup(store.close)
        return companion.context(store, 8000, '0' * 24, harness, query='nerede kalmıştık, ' + query)

    def test_without_a_parked_section_opening_never_repeats_the_file(self):
        self.write(threads().replace('## Beklemede\n', ''))
        self.assertNotIn('[Related source: ' + SOURCE + ']', self.ask('balkon bahçesi ne oldu'))

    def test_a_topic_whose_own_date_is_near_or_past_is_named(self):
        parked = (f'### Vergi\n**Son tarih:** {day(2)}\n\n### Pasaport\nTeslim: {day(-30)}\n\n'
                  f'### Tatil\nSon tarih: {day(60)}\n\n### Not\n{day(1)}: konuşuldu, tarih yok\n\n')
        shown = companion.excerpt('Threads.md', threads(parked=parked))
        self.assertIn(f'4 topic(s) not shown; due: Vergi ({day(2)}), Pasaport ({day(-30)}); read source]', shown)

    def due(self, parked):
        shown = companion.excerpt('Threads.md', threads(parked=parked))
        return shown.partition('not shown')[2].partition('; read source]')[0]

    def test_the_next_date_is_named_however_many_are_overdue(self):
        card = lambda name, days: f'### {name}\nSon tarih: {day(days)}\n\n'
        late = ''.join(card(f'Eski {i}', -i) for i in range(1, 21))
        self.assertEqual(self.due(late + card('Yarın', 1)),
                         f'; due: Yarın ({day(1)}), Eski 1 ({day(-1)}), Eski 2 ({day(-2)}) +18 more')
        soon = ''.join(card(f'Gün {i}', i) for i in (7, 6, 5, 4, 1))
        self.assertEqual(self.due(soon), f'; due: Gün 1 ({day(1)}), Gün 4 ({day(4)}), Gün 5 ({day(5)}) +2 more')

    def test_the_nearest_of_several_dates_counts(self):
        for dates, named in (((60, 2), 2), ((-90, 2), 2), ((2, 5), 2), ((-90, -3), -3), ((-5, 60), -5)):
            with self.subTest(dates=dates):
                parked = '### Vergi\n' + ''.join(f'Son tarih: {day(n)}\n' for n in dates) + '\n'
                self.assertEqual(self.due(parked), f'; due: Vergi ({day(named)})')

    def test_a_date_anywhere_in_plain_text_or_deeper_headings_counts(self):
        day = (datetime.now() + timedelta(days=2)).strftime('%Y-%m-%d')
        for first in ('Vergi beyannamesi', '#### Vergi beyannamesi'):
            with self.subTest(first=first):
                self.assertEqual(self.due(f'{first}\nMuhasebeci belge istedi.\n**Son tarih:** {day}\n\n'),
                                 f'; due: Vergi beyannamesi ({day})')

    def test_a_heading_line_is_matched_in_linear_time(self):
        started = time.process_time()
        for tail in ('x', ':x', ' (3x', ' 3 x'):
            self.assertIsNone(companion.PARKED_THREADS.match('## Beklemede' + ' ' * 40_000 + tail))
        self.assertLess(time.process_time() - started, 5)

    def test_a_question_adds_only_the_parked_section_of_the_opening_file(self):
        tax = '### Vergi beyannamesi\nMuhasebeci Nurhan belge istedi.\n\n'
        many = ''.join(f'### Etkin {i}\n{FILLER}\n\n' for i in range(18))
        waiting = ''.join(f'### Duran {i}\n{FILLER}\n\n' for i in range(30))
        project = self.vault / 'Proje/Threads.md'
        project.parent.mkdir()
        related = '[Related source: ' + COMPANION + '/Threads.md]\n'
        also = ACTIVE + '### Vergi iadesi\nVergi beyannamesi iadesi geldi.\n\n'
        for active, parked in ((ACTIVE, PARKED + tax), (many, tax), (ACTIVE, waiting + tax), (many, waiting + tax),
                               (also, waiting + tax)):
            self.write(threads(active=active, parked=parked))
            with self.subTest(active=len(active), parked=len(parked)):
                added = self.ask('vergi beyannamesi ne oldu').partition(related)[2]
                self.assertTrue(added.startswith('## Beklemede\n' + tax.strip()), added[:200])
                for not_asked in ('Etkin', 'Site yenileme', '## Aktif', 'Eski iş', 'iadesi geldi', 'Duran'):
                    self.assertNotIn(not_asked, added)
        for harness in ('codex', 'antigravity', 'hermes', 'opencode', 'omp', 'kiro', 'pi'):
            text = self.ask('vergi beyannamesi ne oldu', harness)
            self.assertIn('Muhasebeci Nurhan', text, harness)
            self.assertLessEqual(len(text), 8000)
        self.write(threads(active=also, parked='### Vergi dairesi\nadres değişti\n\n'))
        self.assertNotIn(related, self.ask('vergi beyannamesi iadesi geldi mi'))  # the opening already shows that topic
        # "menüsünü" stems to another word than the "menüsü" of the topic, which still counts once.
        menu = '### Fındık\nBaskı bekleniyor, menüsü onayda.\n\n'
        self.write(threads(parked=waiting + menu + '### Kafe\nmenüsünü sevdik, menüsü uzun, baskı yok\n\n'))
        self.assertTrue(self.ask('menüsünü beğendin mi').partition(related)[2].startswith('## Beklemede\n' + menu.strip()))
        project.write_text('# Proje\n\n## Aktif\n### Vergi beyannamesi\nProjede fatura kesildi.\n\n'
                           '## Beklemede\n### Başka\nsonra\n', encoding='utf-8')
        self.write(threads(parked=tax))
        self.assertIn('Projede fatura kesildi.', self.ask('vergi beyannamesi ne oldu'))

    def test_a_second_stem_counts_for_a_parked_topic_only_as_in_the_search(self):
        for wanted, other, question in (
                # "hangisini" also gives "hangi", which every question has.
                ('### Perde\nsalon için kumaş seçilecek\n\n', '### Boya\nhangi renk olacağı belirsiz, salon duvarı.\n\n',
                 'salon için kumaş hangisini aldık'),
                # "site" and "sitesini" are one word of the topic that says "site".
                ('### Depo\nkira bütçe sözleşme\n\n', '### Web\nsite bekliyor\n\n', 'site ve sitesini, depo kira'),
                # "kulübesini" gives the stem of "kulübe", which "kulüp" has too.
                ('### Köpek\nkulübe boyası, vernik\n\n', '### Spor\nkulüp üyeliği, vernik\n\n', 'kulübesini vernik')):
            with self.subTest(question):
                self.write(threads(parked=other + wanted))
                text = self.ask(question)
                self.assertIn(wanted.strip(), text)
                self.assertNotIn(other.strip(), text)

    def test_after_update_tells_existing_users(self):
        steps = json.loads((ROOT / 'after-update.json').read_text(encoding='utf-8'))['steps']
        step = next(step for step in steps if step['id'] == 'threads-parked-section')
        self.assertEqual(step['condition'], 'always')
        self.assertNotIn('component', step)  # a vault without our starter files can have the section too
        for name in ('## Beklemede', '## Parked', '## On hold'):
            self.assertIn(name, step['text'])

    def test_compaction_leaves_the_section_alone_wherever_it_stands(self):
        dated = ('### Site yenileme\n' + ''.join(f'2026-{m:02d}-01: {FILLER}{FILLER}\n\n' for m in range(1, 12)))
        section = '## Beklemede\n' + PARKED
        between = f'# Threads\n\n## Aktif\n{dated}{section}## Kapanan\n### Eski\nbitti\n'
        after = f'# Threads\n\n## Aktif\n{dated}## Kapanan\n### Eski\nbitti\n\n{section}'
        for text in (between, after, between.replace('\n', '\r\n')):
            self.write(text)
            report = compact.compact(self.vault, self.state, now=NOW)['files']['Threads.md']
            self.assertEqual(report['status'], 'compacted')
            self.assertTrue(report['within_limit_after'])
            live = self.path.read_bytes().decode('utf-8')
            kept = section.replace('\n', '\r\n') if '\r\n' in text else section
            self.assertIn(kept, live)
            archive = (self.folder / 'Arşiv/Threads-2026-12.md').read_text(encoding='utf-8')
            self.assertIn('bitti', archive)
            self.assertNotIn('Balkon', archive)

    def test_parked_text_does_not_push_the_file_over_its_limit(self):
        text = self.write(threads(parked=PARKED * 5))
        self.assertGreater(len(text), 8000)
        self.assertLess(companion.companion_chars('Threads.md', text), 300)
        self.assertEqual(companion.size(self.path), companion.companion_chars('Threads.md', text))
        self.assertEqual(companion.hygiene(self.vault, self.state)['over_limit'], [])
        self.assertEqual(companion.note_edit_limit_notice(self.vault, self.state, f'{COMPANION}/Threads.md', text), '')
        self.assertEqual(self.edited(), '')
        self.assertEqual(compact.compact(self.vault, self.state, now=NOW)['files']['Threads.md']['status'], 'within_limit')

    def test_a_checkpoint_writes_beside_the_section_never_into_it(self):
        self.write(threads())
        checkpoint.run_checkpoint(self.sync, self.vault, self.state,
                                  {'threads': [{'heading': 'Yeni konu', 'next_step': 'ilk adım'}]}, 'claude', 'a' * 24)
        text = self.path.read_text(encoding='utf-8')
        self.assertIn('Yeni konu', companion.excerpt('Threads.md', text))
        self.assertIn('## Beklemede\n' + PARKED, text)
        result = checkpoint.run_checkpoint(self.sync, self.vault, self.state,
                                           {'threads': [{'heading': 'Kitap çevirisi', 'next_step': 'devam'}]}, 'claude', 'b' * 24)
        self.assertEqual(result['steps']['threads']['status'], 'needs_attention')
        self.assertEqual(self.path.read_text(encoding='utf-8'), text)

    def test_a_carried_open_item_lands_in_the_active_part_and_parked_ones_are_not_repeated(self):
        self.write(threads(parked=PARKED + '- Açık: çeviri sözleşmesini iste\n\n## Notlar\n- Açık: faturayı öde\n\n'))
        card = ('## 2026-12-{:02d} 10:00 · iş · aaaaaaa{}\n**Açık:** {}\n' + FILLER * 4 + '\n\n')
        items = ('taze kart', 'çeviri sözleşmesini iste', 'faturayı öde', 'menü rengini seç')
        (self.folder / 'Last-Session.md').write_text(
            ''.join(card.format(20 - i, i, item) for i, item in enumerate(items)), encoding='utf-8')
        compact.compact(self.vault, self.state, now=NOW)
        text = self.path.read_text(encoding='utf-8')
        self.assertIn('menü rengini seç', companion.excerpt('Threads.md', text))
        self.assertEqual(text.count('çeviri sözleşmesini iste'), 1)
        self.assertEqual(text.count('faturayı öde'), 1)

    def test_search_doctor_and_triage_still_know_the_topics(self):
        self.write(threads())
        store = engine.MemoryStore(self.state, self.vault, read_only=True)
        for query, answer in (('zerdali yayınevi', 'zerdali'), ('beklemede ne var', 'Beklemede')):
            found = [r for r in store.context_for('claude', query, budget_chars=4000)['records']
                     if r['source'].endswith('Threads.md')]
            self.assertTrue(found and answer in found[0]['text'], query)
        self.assertEqual(companion.hygiene(self.vault, self.state)['files']['Threads.md']['parked'], 2)
        self.assertEqual(triage.scan_companion(self.vault, state=self.state)['active_threads'], 1)
        doctor = run_here(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, 'doctor'],
                          ROOT, isolated_env(self.base / 'home'))
        report = json.loads(doctor.stdout)
        self.assertEqual(report['companion_hygiene']['files']['Threads.md']['parked'], 2)
        self.assertIn('Threads.md içinde 2 konu, {} karakter'.format(len('## Beklemede\n' + PARKED)), entry.human_result(report, 'doctor'))
        self.assertNotIn('parked', companion.hygiene(self.vault, self.state)['files']['Core.md'])


# #1484: doctor and the edit warning agree about the longest open topic.
SOURCE = '🔮 850-Companion/Threads.md'
DETAIL = 'Ayrıntı burada uzun uzun anlatılıyor. '
SENTENCE = 'Longest topic: '


def headed(sizes, closed=''):
    return '# Threads\n\n## Aktif\n' + ''.join(
        f'### Konu {i}\n**Durum:** sürüyor.\n**Sonraki adım:** adım {i}.\n\n{DETAIL * n}\n\n'
        for i, n in enumerate(sizes)) + '## Kapanan\n' + closed


class LongestTopicTest(ThreadCase):
    def doctor(self):
        opening = companion.opening_report(engine.MemoryStore(self.state, self.vault, read_only=True), 8000)[1]
        return opening['files']['Threads.md'], [line for line in entry._human_texts().companion_opening_lines(opening) if 'Threads.md' in line]

    def test_both_name_the_same_topic_and_the_visible_characters(self):
        text = self.write(headed((5, 5, 220, 5), 'x' * 900 + '\n'))
        measured, lines = self.doctor()
        self.assertEqual(measured['longest_topic'], 'Konu 2')
        self.assertGreater(measured['longest_topic_chars'], 220 * len(DETAIL))
        self.assertLess(measured['visible_chars'], measured['chars'])
        self.assertEqual(len(lines), 1)
        self.assertIn('"Konu 2" ({} karakter)'.format(measured['longest_topic_chars']), lines[0])
        self.assertIn('{} karakterinden {} karakteri'.format(measured['chars'], measured['visible_chars']), lines[0])
        notice = self.edited()
        self.assertIn(SENTENCE + '"Konu 2"', notice)
        for key in ('longest_topic_chars', 'visible_chars', 'chars'):
            self.assertIn(str(measured[key]), notice)
        self.assertEqual(companion.note_edit_limit_notice(self.vault, self.state, SOURCE, text), notice.strip())

    def test_a_list_or_plain_lines_name_their_longest_entry_shortly(self):
        long_line = '**Rapor yazımı** ' + DETAIL * 110
        for prefix in ('- ', ''):
            lines = ['Kısa', long_line, 'Bir kısa satır daha.', DETAIL * 104]
            self.write('# Threads\n\n## Aktif\n' + ''.join(prefix + line + '\n' for line in lines))
            topic = self.doctor()[0]['longest_topic']
            self.assertTrue(topic.startswith('Rapor yazımı'), topic)
            self.assertLessEqual(len(topic), 60)

    def test_a_list_beside_headings_and_a_later_section_are_measured_apart(self):
        listed, card = '- Uzun liste maddesi ' + DETAIL * 200 + '\n', '### Kısa konu\n' + DETAIL * 90 + '\n\n'
        for text in (listed + card, card + '## Notlar\n' + listed, card + '# Ek\n' + listed):
            self.write('# Threads\n\n## Aktif\n' + text)
            measured = self.doctor()[0]
            self.assertTrue(measured['longest_topic'].startswith('Uzun liste maddesi'), measured['longest_topic'])
            self.assertLess(measured['longest_topic_chars'], len(listed) + 1)

    def test_nothing_is_said_when_nothing_is_cut(self):
        self.write(headed((5, 5), 'Kapanan satır.\n' * 700))
        measured, lines = self.doctor()
        self.assertNotIn('longest_topic', measured)
        self.assertEqual(lines, [])
        notice = self.edited()
        self.assertIn('Memory hygiene: Threads.md is ', notice)
        self.assertNotIn(SENTENCE, notice)

    def test_a_direct_edit_is_measured_before_the_next_sync(self):
        self.write(headed((5, 5)))
        self.write(headed((5, 260)), sync=False)
        self.assertIn(SENTENCE + '"Konu 1"', self.edited())

    def test_a_private_file_or_a_secret_never_reaches_the_notice(self):
        self.write(headed((5, 5)))
        self.write('---\nvisibility: private\n---\n' + headed((5, 260)), sync=False)
        self.assertNotIn('Konu', self.edited())
        self.assertNotIn(SENTENCE, companion.note_edit_limit_notice(
            self.vault, self.state, SOURCE, self.path.read_text(encoding='utf-8')))
        secret = 'AKIA' + 'SYNTHETICKEY0042'
        self.write(headed((5, 5)))
        self.write(headed((5, 260)).replace('### Konu 1', '### Konu ' + secret), sync=False)
        notice = self.edited()
        self.assertIn(SENTENCE, notice)
        self.assertNotIn(secret, notice)
        self.sync.sync()  # the index keeps the note as its user wrote it
        measured, lines = self.doctor()
        self.assertIn(SENTENCE, self.edited())
        self.assertNotIn(secret, self.edited() + str(measured) + ''.join(lines))




def load(path, **needs):
    """An optional pack's module under its own name; no bytecode, the packs are compared file by file."""
    with mock.patch.dict(sys.modules, needs), mock.patch.object(sys, 'dont_write_bytecode', True):
        return load_script(path)

ozet = load(ROOT / 'extras/ruya/ozet.py')
weekly = load(ROOT / 'extras/ruya/weekly.py', ozet=ozet)
kapi = load(ROOT / 'extras/silme-kapisi/kapi.py', kabuk=load(ROOT / 'extras/silme-kapisi/kabuk.py'))

SAID = 'Devam et'
PHONE = {'textNotTyped': True, 'mayNotBeTyped': True}
MARKS = [
    ({}, True), (PHONE, True), ({'textNotTyped': False, 'mayNotBeTyped': False}, True),
    ({'textNotTyped': True}, False), ({'mayNotBeTyped': True}, False),
    ({'textNotTyped': True, 'mayNotBeTyped': 'false'}, False), ({'textNotTyped': 1, 'mayNotBeTyped': 1}, False),
    *(({flag: True, **extra}, False) for extra in ({}, PHONE)
      for flag in ('hostSaysNotTyped', 'isMeta', 'isSynthetic', 'isCompactSummary', 'isSidechain')),
]

def row(kind, second, **fields):
    return {'type': kind, 'timestamp': f'2026-12-23T12:00:{second:02}Z', 'sessionId': 's', 'cwd': '/v',
            'uuid': f'{kind}-{second}', **fields}

def said(text, second, role='user', **extra):
    return row(role, second, message={'role': role, 'content': text}, **extra)

def queued(text=SAID, second=5, origin='human', on_attachment=(), on_row=()):
    attachment = {'type': 'queued_command', 'prompt': text, **dict(on_attachment)}
    if origin:
        attachment['origin'] = {'kind': origin}
    return row('attachment', second, attachment=attachment, **dict(on_row))

class QueuedAuthorshipTest(unittest.TestCase):
    def read(self, rows):
        """{reader: texts it takes for the person's}, whether backfill leaves the whole session out, and
        {Rüya reader: replies it keeps}."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ozet, 'motor', return_value=None):
            root = Path(tmp).resolve()
            project = root / 'project'
            project.mkdir()
            path = project / 'session.jsonl'
            path.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')
            daily = list(ozet.mesajlar(datetime(2026, 1, 1, tzinfo=timezone.utc), project.name, root))
            week = weekly.preview(project, root / 'state', enabled=True, now=datetime(2026, 12, 24, tzinfo=timezone.utc))
            session = backfill._session(path, set(), True, str(root / 'state'), collect=True)
            texts = {'daily': [text for _, part in daily for _, role, text in part if role == 'KULLANICI'],
                     'weekly': [m['text'] for m in week['messages'] if m['role'] == 'user'],
                     'backfill': [m['text'] for m in session['messages'] if m['role'] == 'user']}
            self.assertEqual(session['human_turns'], len(texts['backfill']))
            replies = {'daily': [text for _, part in daily for _, role, text in part if role == 'ASISTAN'],
                       'weekly': [m['text'] for m in week['messages'] if m['role'] == 'assistant']}
            return texts, session['suppressed'], replies

    def test_text_no_person_typed_never_comes_out_of_the_queue_as_theirs(self):
        rows = [(queued(on_attachment=marks), typed) for marks, typed in MARKS]
        rows += [(queued(on_row=marks), typed) for marks, typed in MARKS]
        # The two marks of the phone belong together on one level.
        rows += [(queued(on_attachment={'textNotTyped': True}, on_row={'mayNotBeTyped': True}), False),
                 (queued(on_attachment=PHONE, on_row={'isSidechain': True}), False), (queued(on_attachment=PHONE, on_row=PHONE), True)]
        rows += [(queued(origin=origin), False) for origin in ('agent', 'task', 'task-notification', 'peer', 'coordinator', 'channel', None)]
        for record, typed in rows:
            with self.subTest(record=record), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 's.jsonl'
                path.write_text(json.dumps(record) + '\n', encoding='utf-8')
                self.assertEqual(list(kapi.kullanici_sozleri(path)), [SAID] * typed)
                texts, *_ = self.read([said('Kule çiz', 0), record])
                self.assertEqual(texts, dict.fromkeys(texts, ['Kule çiz'] + [SAID] * typed))

    def test_a_mark_in_text_an_agent_wrote_leaves_nothing_out(self):
        mark = '[kaydetme] Ara sonuç'
        machine = [queued(mark, origin=origin) for origin in ('agent', 'task', 'task-notification', 'peer', 'coordinator')]
        machine += [queued(mark, **{level: {flag: True}}) for level in ('on_attachment', 'on_row')
                    for flag in ('isMeta', 'isSynthetic', 'isCompactSummary', 'isSidechain')]
        unsure = [queued(mark, origin=origin) for origin in ('human', 'channel', None)]
        unsure += [queued(mark, on_attachment=marks) for marks in ({'textNotTyped': True}, {'mayNotBeTyped': True}, PHONE)]
        for record in machine + unsure:
            with self.subTest(record=record):
                texts, left_out, replies = self.read([said('Kule çiz', 0), record, said('Çizdim', 9, 'assistant')])
                self.assertEqual((texts['backfill'][0], left_out), ('Kule çiz', record in unsure))
                # Rüya leaves out the message and its reply, not the session.
                self.assertEqual((texts['daily'], texts['weekly']), (['Kule çiz'],) * 2)
                self.assertEqual(replies, dict.fromkeys(replies, [] if record in unsure else ['Çizdim']))

    def test_a_message_added_while_the_agent_answers_a_marked_one_does_not_end_the_mark(self):
        added, copy = queued('bir de saat ekle', 5), said('bir de saat ekle', 6)
        for start in (said('[kaydetme] Kemal ile görüşme', 1), queued('[kaydetme] Kemal ile görüşme', 1),
                      queued('[kaydetme] Kemal ile görüşme', 1, origin=None)):
            for between in ([added], [added, copy], [queued('bir de saat ekle', 5, on_attachment=PHONE)], [added, queued('yer de yaz', 6)]):
                with self.subTest(start=start, between=between):
                    texts, _, replies = self.read([said('Kule çiz', 0), start, said('Takvime bakıyorum', 3, 'assistant'), *between,
                                                   said('Kemal ile salı 14.00', 8, 'assistant'), said('Teşekkürler', 20),
                                                   said('Rica ederim', 21, 'assistant')])
                    self.assertEqual((texts['daily'], texts['weekly']), (['Kule çiz', 'Teşekkürler'],) * 2)
                    self.assertEqual(replies, dict.fromkeys(replies, ['Rica ederim']))
        texts, _, replies = self.read([said('Kule çiz', 0), said('Çiziyorum', 3, 'assistant'), added, said('Çizdim', 8, 'assistant')])
        self.assertEqual((texts['daily'], texts['weekly']), (['Kule çiz', 'bir de saat ekle'],) * 2)
        self.assertEqual(replies, dict.fromkeys(replies, ['Çiziyorum', 'Çizdim']))

    def test_two_rows_of_one_message_count_once_and_a_repeated_message_every_time(self):
        def user(second, text=SAID, **extra):
            return said(text, second, **extra)
        later = queued(second=59)
        for name, rows, times in (
                ('queue, then turn', [queued(second=5), user(5)], 1), ('turn, then queue', [user(5), queued(second=6)], 1),
                ('a pair, then the same text again', [user(1), queued(second=2), user(3)], 2),
                ('the same text, then a pair', [queued(second=1), queued(second=2), user(2)], 2),
                ('two pairs', [user(1), queued(second=1), user(2), queued(second=2)], 2),
                ('typed again while the agent starts', [user(1), later], 2), ('typed twice', [user(1), user(2)], 2),
                ('queued twice', [queued(second=1), queued(second=2)], 2),
                ('two sessions', [queued(second=5), user(5, sessionId='other')], 2),
                ('not typed, then typed', [queued(second=5, on_attachment={'textNotTyped': True}), user(5)], 1)):
            with self.subTest(name):
                texts, *_ = self.read(rows)
                self.assertEqual({reader: len(found) for reader, found in texts.items()}, dict.fromkeys(texts, times))

    def test_a_mark_inside_a_reminder_is_not_the_persons_mark(self):
        reminder = '<system-reminder>[kaydetme] örnek, IBAN TR00</system-reminder>'
        answer = said('Çizdim', 9, 'assistant')
        for rows, own, kept in (([said('Kule çiz', 0), said(reminder, 1), answer], ['Kule çiz'], ['Çizdim']),
                                ([said(reminder + '\nKule çiz', 0), answer], ['Kule çiz'], ['Çizdim']),
                                ([said('Kule çiz', 0), queued(reminder, 1, origin=None), answer], ['Kule çiz'], ['Çizdim']),
                                ([said(reminder + '\n[kaydetme] Kule çiz', 0), answer, said('Devam', 20)], ['Devam'], [])):
            with self.subTest(rows=rows):
                texts, left_out, replies = self.read(rows)
                self.assertEqual((texts['daily'], texts['weekly'], left_out), (own, own, not kept))
                self.assertEqual(replies, dict.fromkeys(replies, kept))



class CleanupRaceTest(unittest.TestCase):
    def test_failed_settings_save_preserves_the_replace_error(self):
        for save, settings in ((save_settings, {'max_words': 100}), (save_inbox_settings, {'enabled': True})):
            for error in (FileNotFoundError, PermissionError):
                with self.subTest(save=save.__name__, cleanup=error), TemporaryDirectory() as folder:
                    with patch('os.replace', side_effect=PermissionError('replace locked')), \
                            patch('os.unlink', side_effect=error('cleanup failed')) as unlink:
                        with self.assertRaisesRegex(PermissionError, 'replace locked'):
                            save(Path(folder), settings)
                        unlink.assert_called()

    def test_archive_cleanup_after_a_concurrent_edit(self):
        read, unlink = Path.read_bytes, os.unlink
        now = datetime(2023, 10, 1, tzinfo=timezone.utc)
        for error in (FileNotFoundError, PermissionError):
            with self.subTest(cleanup=error), TemporaryDirectory() as folder:
                vault = Path(folder).resolve()
                target = vault / 'companion'
                archive = target / 'Arşiv/Last-Session-2023-10.md'
                archive.parent.mkdir(parents=True)
                live = target / 'Last-Session.md'
                original = b'## Previous\n2023-10-01 12:00: Test entry\n'
                live.write_bytes(original)
                attempts = []

                def changed(path):
                    return b'edited' if path == live and archive.exists() else read(path)

                def cleanup(path, **kwargs):
                    if Path(path) == archive:
                        attempts.append(path)
                        raise error('cleanup failed')
                    unlink(path, **kwargs)

                limits = {live.name: 10, 'Threads.md': 1000}
                with patch.object(Path, 'read_bytes', changed), patch('os.unlink', cleanup):
                    result = _compact_files(vault, target, limits, dry_run=False, now=now)
                self.assertEqual(result['files'][live.name]['status'], 'conflict')
                self.assertEqual(len(attempts), 1)
                self.assertEqual(live.read_bytes(), original)




class PromisesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-promise-test-')
        self.addCleanup(tmp.cleanup)
        self.vault, self.state = Path(tmp.name) / 'vault', Path(tmp.name) / 'state'
        self.vault.mkdir()

    def write(self, name, text, **fields):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        header = ''.join(f'{key}: {value}\n' for key, value in fields.items())
        path.write_text(f'---\n{header}---\n{text}\n', encoding='utf-8')

    def sync(self):
        engine = SyncEngine(self.vault, self.state)
        try:
            self.assertEqual(engine.sync()['status'], 'succeeded')
        finally:
            engine.store.close()

    def found(self, query, **options):
        store = runtime.MemoryStore(self.state, self.vault)
        try:
            return store.context_for('claude', query, **options)['records']
        finally:
            store.close()

    def test_a_lost_state_is_rebuilt_from_markdown_alone(self):
        self.write('tasks/task-001.md', 'Bu görev Türkçe karakterler içerir: ğüşiöç ĞÜŞİÖÇ.', id='task-001',
                   kind='task',
                   title='Türkçe Başlık: Güvenlik İncelemesi', status='in_progress', priority='high', project='serai')
        self.write('knowledge/concepts/architecture.md', 'Kritik mimari karar detayları.', id='note-001', kind='note',
                   title='Mimari Karar: Event-Driven Queue', project='serai')
        self.sync()
        before = self.found('Güvenlik', project='serai')
        self.assertEqual([record['id'] for record in before], ['task-001'])
        self.state.rename(self.vault.parent / 'lost state')
        self.sync()
        self.assertEqual(self.found('Güvenlik', project='serai'), before)
        self.assertIn('note-001', [record['id'] for record in self.found('mimari karar', project='serai')])

    def test_sync_and_search_never_connect_to_the_network(self):
        self.write('notes/a.md', 'Yerel test notu.', id='a')
        with patch.object(socket.socket, 'connect', side_effect=AssertionError('network used')) as connect:
            self.sync()
            self.assertEqual(len(self.found('test')), 1)
        connect.assert_not_called()

    def test_a_task_and_a_note_need_no_evidence_unless_they_ask_for_it(self):
        task = {'id': 'lenient-task', 'title': 'Normal Task', 'kind': 'task'}
        self.write('tasks/lenient-task.md', 'No strict contract declared.', status='in_progress', **task)
        self.sync()
        self.write('tasks/lenient-task.md', 'Done without any evidence.', status='done', **task)
        self.write('knowledge/concepts/claim.md', 'Zero proof.', id='claim', kind='note', title='The earth is hollow')
        self.sync()
        self.assertEqual([record['id'] for record in self.found('hollow')], ['claim'])
        self.assertEqual(self.found('Done without any evidence')[0]['status'], 'done')

    def test_a_search_without_a_project_returns_every_project(self):
        for project in ('serai', 'sentinel'):
            self.write(f'projects/{project}/secret.md', f'{project} JWT Token', id=project, project=project,
                       kind='note')
        self.sync()
        self.assertEqual({record['project'] for record in self.found('JWT')}, {'serai', 'sentinel'})

    def test_the_session_card_keeps_its_pointer_to_the_archive(self):
        text = ('## 2026-10-18 10:00 · latest-session · 87654321\n- **Ne yapıldı:** En son çalışma yapıldı.\n\n'
                '## Önceki oturumlar\nArşivlenen metin: 🔮 850-Companion/Arşiv/Last-Session-2026-10.md\n')
        excerpt = companion.excerpt('Last-Session.md', text)
        for part in ('latest-session', 'Önceki oturumlar', 'Arşivlenen metin'):
            self.assertIn(part, excerpt)

    def test_a_receipt_that_says_nothing_was_learned_declares_no_learning(self):
        receipt = '## 2026-10-18 11:00 · feature · abcdef12\n- **Ne yapıldı:** Büyük bir refactor yapıldı.\n'
        self.assertNotEqual(receipt_learning(receipt + '- **Öğrenilen:** yok (rutin kontrol)\n')[0], 'declared')
        for line in ('- **Ders:** yok', '- **Öğrenilenler:** hiçbiri', '- **Learned:** none', '- **Öğrenilen:** -'):
            with self.subTest(line=line):
                self.assertNotEqual(receipt_learning(line)[0], 'declared')



if __name__ == '__main__':
    unittest.main()
