"""#1284. Parked threads stay searchable and out of both the opening and the archive."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

from v3_in_process import run_here
from v3_package_helpers import isolated_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as engine  # noqa: E402
import beyin_v3_checkpoint as checkpoint  # noqa: E402
import beyin_v3_compact as compact  # noqa: E402
import beyin_v3_companion as companion  # noqa: E402
import beyin_v3_triage as triage  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

sys.path.append(str(ROOT / 'scripts'))
import beyin_entry as entry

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


if __name__ == '__main__':
    unittest.main()
