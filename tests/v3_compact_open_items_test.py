"""A card's open work survives compaction: it reaches Threads.md before the card is archived (#1400).

The archive is private and stays out of search and the opening, so an open item written only
on its card would otherwise reach no later session. Synthetic data only.
"""
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) in sys.path:
    sys.path.remove(str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_compact as compact_module  # noqa: E402
import beyin_v3_companion as companion_module  # noqa: E402

COMPANION = '🔮 850-Companion'
HEADING = "### Last-Session'dan taşınan açık işler"
NOW = datetime(2026, 9, 25, 4, 30, tzinfo=timezone.utc)
FILLER = 'Yapılan işin ayrıntısı, gerekçesi ve kaynak bağlantısı burada anlatılıyor. '
THREADS = '# Threads\n\n## Active Threads\n### Örnek konu\n**Durum:** sürüyor.\n\n## Closed Threads\n### Eski konu\nbitti\n'


def card(day, hour, key, *lines):
    return (f'## 2026-09-{day:02d} {hour:02d}:00 · iş {key} · {key}\n' + ''.join(line + '\n' for line in lines)
            + FILLER * 6 + '\n\n')


class OpenItemCarryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='compact-open-items-')
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name).resolve() / 'vault'
        self.directory = self.vault / COMPANION
        self.directory.mkdir(parents=True)
        self.state = Path(tmp.name) / 'state'
        companion_module.save_limits(self.state, {'Last-Session.md': 1000})
        self.last = self.directory / 'Last-Session.md'
        self.threads = self.directory / 'Threads.md'
        self.archive = self.directory / 'Arşiv' / 'Last-Session-2026-09.md'

    def write(self, path, text):
        path.write_bytes(text.encode('utf-8'))

    def compact(self, **kwargs):
        return compact_module.compact(self.vault, self.state, now=NOW, **kwargs)

    def cards(self):
        return ('# Son oturum\n\n'
                + card(24, 18, 'a0000001', '**Açık:** NEWEST_OPEN stays on the live card.')
                + card(23, 10, 'b0000002', '- **Açık:** OPEN_B render the second shot again.',
                       '**Açıklama:** NOT_OPEN_B is an explanation, not open work.',
                       '```', '**Açık:** FENCED_B is an example.', '```')
                + card(22, 9, 'c0000003', '**Açık iş:** OPEN_C send the draft to the editor.')
                + card(21, 8, 'd0000004', '**Open**: OPEN_D check the exported audio levels.')
                + card(1, 8, 'e0000005', '**Açık:** STALE_E is older than the carry window.'))

    def test_a_card_its_session_replaced_carries_no_open_work_or_decision(self):
        # A line a person typed keeps the replaced card (checkpoint). The words stay, but its open item is done
        # and its decision stands in the newer card, so neither may come back as current.
        from beyin_v3_checkpoint import run_checkpoint
        from beyin_v3_sync import SyncEngine
        self.write(self.last, '# Son oturum\n')
        self.write(self.threads, THREADS)
        sync = SyncEngine(self.vault, self.state)

        def checkpoint(day, session, body):
            request = {'card': {'label': 'Teklif', 'body': body}, 'now': f'2026-09-{day}T10:00:00'}
            self.assertEqual(run_checkpoint(sync, self.vault, self.state, request, session=session)['steps']['card'], 'written')
        decision = '**Karar:** Fiyat 100 kalsın.'
        checkpoint(23, 'one', decision + '\n**Açık:** Kapora iste.')
        self.write(self.last, self.last.read_text(encoding='utf-8').replace('Kapora iste.\n', 'Kapora iste.\nElle not.\n'))
        checkpoint(23, 'one', decision + '\nKapora alındı.\n**Açık:** Faturayı kes.')
        self.assertEqual(self.last.read_text(encoding='utf-8').count('Elle not.'), 1)
        checkpoint(24, 'two', 'Yeni gün. ' + FILLER * 12)
        self.compact()
        self.assertNotIn('Elle not.', self.last.read_text(encoding='utf-8'))
        self.assertIn('**Açık:** Kapora iste.\nElle not.\n', self.archive.read_text(encoding='utf-8'))
        threads = self.threads.read_text(encoding='utf-8')
        self.assertIn('Faturayı kes.', threads)
        self.assertNotIn('Kapora iste.', threads)
        self.assertEqual((self.directory / 'Kararlar.md').read_text(encoding='utf-8').count('Fiyat 100 kalsın.'), 1)

    def test_replaced_cards_of_a_running_session_do_not_hold_the_file_over_its_limit(self):
        # An editor that trims a line makes every checkpoint keep the replaced card; only the live one is in use.
        from beyin_v3_checkpoint import run_checkpoint
        from beyin_v3_sync import SyncEngine
        self.write(self.last, '# Son oturum\n')
        self.write(self.threads, THREADS)
        sync = SyncEngine(self.vault, self.state)
        running = set()
        with mock.patch('beyin_v3_parallel.active_session_keys', return_value=running):
            for turn in range(6):  # each checkpoint also compacts
                request = {'card': {'label': 'Teklif', 'body': f'Adım {turn}.  \n' + FILLER * 5}, 'now': f'2026-09-24T1{turn}:00:00'}
                run_checkpoint(sync, self.vault, self.state, request, session='one')
                live = self.last.read_text(encoding='utf-8')
                self.assertEqual((live.count(f'Adım {turn}.'), live.count('/beyin-checkpoint:')), (1, 1))
                running.add(live.split(' <!-- beyin-checkpoint:')[0][-8:])
                self.write(self.last, live.replace('.  \n', '.\n'))
        for turn in range(5):
            self.assertIn(f'Adım {turn}.', self.archive.read_text(encoding='utf-8'))

    def test_open_item_of_a_moved_card_reaches_threads_before_the_card_leaves(self):
        self.write(self.last, self.cards())
        self.write(self.threads, THREADS)
        result = self.compact()
        report = result['files']['Last-Session.md']
        self.assertEqual(report['status'], 'compacted')
        live = self.last.read_text(encoding='utf-8')
        archive = self.archive.read_text(encoding='utf-8')
        threads = self.threads.read_text(encoding='utf-8')
        for marker in ('OPEN_B', 'OPEN_C', 'OPEN_D', 'STALE_E'):
            self.assertNotIn(marker, live)
            self.assertIn(marker, archive, 'the card itself still moves verbatim')
        self.assertIn('NEWEST_OPEN', live)
        active, closed = threads.split('## Closed Threads', 1)
        self.assertIn(HEADING + '\n', active, 'carried items open in the active section')
        self.assertIn('### Örnek konu\n**Durum:** sürüyor.\n', active, 'existing topics are untouched')
        self.assertIn('### Eski konu\nbitti\n', closed)
        archive_path = f'{COMPANION}/Arşiv/Last-Session-2026-09.md'
        self.assertIn('- Açık: OPEN_B render the second shot again. '
                      f'(kart: 2026-09-23 10:00 · iş b0000002 · b0000002; arşiv: `{archive_path}`)\n', active)
        self.assertIn('- Açık: OPEN_C send the draft to the editor.', active)
        self.assertIn('- Açık: OPEN_D check the exported audio levels.', active)
        for absent in ('NEWEST_OPEN', 'NOT_OPEN_B', 'FENCED_B', 'STALE_E'):
            self.assertNotIn(absent, threads)
        self.assertEqual(report['open_items_carried'], 3)

    def test_a_task_box_before_the_label_keeps_open_work_and_decisions(self):
        cards = ('# Son oturum\n\n' + card(24, 18, 'a0000001', 'En yeni kart.')
                 + card(23, 10, 'b0000002', '- [ ] **Açık:** BOXED_OPEN render the second shot again.',
                        '- [x] **Açık:** TICKED_DONE was finished.', '- [ ] **Açık:** yok',
                        '- [ ] **Karar:** BOXED_DECISION keep the first take.',
                        '- [x] **Decision:** TICKED_DECISION use the short intro.')
                 + card(22, 9, 'c0000003', '* [ ] **Open**: HELD_OPEN is in Threads already.'))
        self.write(self.last, cards)
        self.write(self.threads, THREADS.replace('**Durum:** sürüyor.\n',
                                                 '**Durum:** sürüyor.\n- [ ] HELD_OPEN is in Threads already.\n'))
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual((report['open_items_carried'], report['decisions_added']), (1, 2))
        threads = self.threads.read_text(encoding='utf-8')
        self.assertIn('- Açık: BOXED_OPEN render the second shot again. (kart:', threads)
        self.assertNotIn('TICKED_DONE', threads)
        self.assertNotIn('yok', threads)
        self.assertEqual(threads.count('HELD_OPEN'), 1)
        ledger = (self.directory / 'Kararlar.md').read_text(encoding='utf-8')
        self.assertIn('- [ ] **Karar:** BOXED_DECISION', ledger)
        self.assertIn('- [x] **Decision:** TICKED_DECISION', ledger)

    def test_a_boxed_label_inside_an_open_list_neither_ends_nor_repeats_it(self):
        cards = ('# Son oturum\n\n' + card(24, 18, 'a0000001', 'En yeni kart.')
                 + card(23, 10, 'b0000002', '**Açık:**', '- [ ] ITEM_ONE', '- [ ] **Açık:** ITEM_TWO', '  - alt not',
                        '- [ ] ITEM_THREE', '- [x] ITEM_DONE', '  - [ ] **Açık:** ITEM_FOUR', '- [ ] ITEM_FIVE'))
        self.write(self.last, cards)
        report = self.compact()['files']['Last-Session.md']
        threads = self.threads.read_text(encoding='utf-8')
        for item in ('ITEM_ONE', 'ITEM_TWO', 'ITEM_THREE', 'ITEM_FOUR', 'ITEM_FIVE'):
            self.assertEqual(threads.count(item), 1, item)
        self.assertNotIn('ITEM_DONE', threads)
        self.assertEqual(report['open_items_carried'], 5)

    def test_a_nested_boxed_label_whose_text_is_on_the_next_line_is_not_lost(self):
        cards = ('# Son oturum\n\n' + card(24, 18, 'a0000001', 'En yeni kart.')
                 + card(23, 10, 'b0000002', '**Açık:**', '- [x] Site', '  - [ ] **Açık:**', '    LOGO_ITEM', '- [ ] ITEM_B'))
        self.write(self.last, cards)
        self.compact()
        threads = self.threads.read_text(encoding='utf-8')
        self.assertEqual((threads.count('LOGO_ITEM'), threads.count('ITEM_B')), (1, 1))

    def test_a_carried_item_is_not_a_dated_entry_that_threads_compaction_would_move(self):
        line = ('- Açık: OPEN_B render the second shot again. '
                '(kart: 2026-09-23 10:00 · iş b0000002 · b0000002; arşiv: `a.md`)')
        self.assertIsNone(compact_module.stamp(line))

    def test_open_items_below_a_standalone_label_remain_searchable(self):
        from beyin_v3_sync import SyncEngine

        recent = card(24, 18, 'a0000001')
        listed = card(23, 10, 'b0000002', '**Açık:**',
                      '- Calibrate the quartz coil.',
                      '- Replace the amber valve.',
                      '',
                      '**Sonuç:** previous checks passed.',
                      '- Closed checklist entry.',
                      '```', '**Açık:**', '- Fenced sample entry.', '```')
        self.write(self.last, '# Son oturum\n\n' + recent + listed)
        self.write(self.threads, THREADS)
        sync = SyncEngine(self.vault, self.state)
        query = 'calibrate quartz coil'
        sync.sync()
        self.assertEqual([r['source'] for r in sync.store.retrieve(query)['records']],
                         [f'{COMPANION}/Last-Session.md'])

        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'compacted')
        self.assertNotIn(listed, self.last.read_text(encoding='utf-8'))
        self.assertIn(listed, self.archive.read_text(encoding='utf-8'))
        sync.sync()
        self.assertEqual([r['source'] for r in sync.store.retrieve(query)['records']],
                         [f'{COMPANION}/Threads.md'])
        self.assertEqual(report['open_items_carried'], 2)
        threads = self.threads.read_text(encoding='utf-8')
        self.assertIn('- Açık: Replace the amber valve.', threads)
        self.assertNotIn('Closed checklist entry.', threads)
        self.assertNotIn('Fenced sample entry.', threads)

    def test_a_wrapped_or_nested_item_does_not_cut_the_standalone_list_short(self):
        recent = card(24, 18, 'a0000001')
        listed = card(23, 10, 'b0000002', '**Açık:**',
                      '- Replace the amber valve',
                      '  and measure the pressure.',
                      '- Check the first relay.',
                      '  - Nested detail stays in the archive.',
                      '    with its wrapped line.',
                      '- Order the spare fuse.')
        self.write(self.last, '# Son oturum\n\n' + recent + listed)
        self.write(self.threads, THREADS)

        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'compacted')
        self.assertIn(listed, self.archive.read_text(encoding='utf-8'))
        self.assertEqual(report['open_items_carried'], 3)
        threads = self.threads.read_text(encoding='utf-8')
        self.assertIn('- Açık: Replace the amber valve and measure the pressure. (kart:', threads)
        self.assertIn('- Açık: Check the first relay. (kart:', threads)
        self.assertIn('- Açık: Order the spare fuse. (kart:', threads)
        self.assertNotIn('Nested detail', threads)
        self.assertNotIn('wrapped line', threads)

    def test_code_or_a_line_wrapped_to_the_margin_does_not_cut_the_standalone_list_short(self):
        for name, detail, first in (
                ('block', ('- Replace the valve.', '  ```sh', '  - npm test', '  ```', '  Then look again.'), 'Replace the valve.'),
                ('block on a nested line', ('- Replace the valve.', '  - ```sh', '    npm test', '    ```'), 'Replace the valve.'),
                ('margin', ('- Replace the valve,', 'but not before noon.'), 'Replace the valve, but not before noon.')):
            with self.subTest(name):
                self.write(self.last, '# Son oturum\n\n' + card(24, 18, 'a0000001')
                           + card(23, 10, 'b0000002', '**Açık:**', *detail, '- Order the fuse.', '', 'Done for today.'))
                self.write(self.threads, THREADS)
                self.assertEqual(self.compact()['files']['Last-Session.md']['open_items_carried'], 2)
                threads = self.threads.read_text(encoding='utf-8')
                self.assertIn(f'- Açık: {first} (kart:', threads)
                self.assertIn('- Açık: Order the fuse. (kart:', threads)
                self.assertNotIn('npm test', threads)

    def test_empty_open_label_in_a_list_does_not_carry_its_sibling(self):
        recent = card(24, 18, 'a0000001')
        sibling = '- **Sonuç:** this is a sibling list item.'
        listed = card(23, 10, 'b0000002', '- **Açık:**', sibling, FILLER * 2)
        self.write(self.last, '# Son oturum\n\n' + recent + listed)
        self.write(self.threads, THREADS)

        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'compacted')
        self.assertIn(listed, self.archive.read_text(encoding='utf-8'))
        self.assertEqual(self.threads.read_bytes(), THREADS.encode('utf-8'))

    def test_the_list_nested_below_a_listed_open_label_is_carried(self):
        for lines, expected in (
                (('- **Açık:**', '  - Teklifi gönder', '  - [ ] Faturayı kes', '- **Sonuç:** Kardeş madde'),
                 ['Teklifi gönder', '[ ] Faturayı kes']),
                (('* **Açık:**', '\t- Teklifi gönder', '- [ ] Kardeş madde'), ['Teklifi gönder']),
                (('- [ ] **Açık:**', '  1. Teklifi gönder', '- Kardeş madde'), ['Teklifi gönder']),
                (('- **Açık:** [x] Bitti', '  - [ ] Faturayı kes', '  - [x] Teklif gitti', '- [ ] Kardeş madde'),
                 ['[ ] Faturayı kes']),
                (('- **Açık:**', '  - yok', '- Kardeş madde'), [])):
            with self.subTest(lines=lines):
                self.write(self.last, '# Son oturum\n\n' + card(24, 18, 'a0000001') + card(23, 10, 'b0000002', *lines))
                self.write(self.threads, THREADS)
                report = self.compact()['files']['Last-Session.md']
                self.assertEqual(report['status'], 'compacted')
                carried = [line for line in self.threads.read_text(encoding='utf-8').splitlines() if line.startswith('- Açık: ')]
                self.assertEqual([line[len('- Açık: '):].partition(' (kart:')[0] for line in carried], expected)

    def test_items_already_in_threads_and_retries_add_nothing(self):
        self.write(self.last, self.cards())
        self.write(self.threads, THREADS.replace('**Durum:** sürüyor.',
                                                 '**Durum:** sürüyor. OPEN_C send the draft to the editor.'))
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['open_items_carried'], 2)
        threads = self.threads.read_text(encoding='utf-8')
        self.assertEqual(threads.count('OPEN_C send the draft to the editor.'), 1)
        # Same items in a second run (e.g. a retry or a card copied back): nothing is added.
        found = [('## 2026-09-23 10:00 · iş b0000002 · b0000002', 'OPEN_B render the second shot again.')]
        self.assertEqual(compact_module._carry_open_items(self.directory, self.vault, found, 'x.md'), 0)
        self.assertEqual(self.threads.read_text(encoding='utf-8'), threads)

    def test_later_runs_append_under_the_same_topic(self):
        self.write(self.threads, THREADS)
        first = [('## 2026-09-23 10:00 · a · b0000002', 'FIRST item.')]
        second = [('## 2026-09-24 10:00 · b · c0000003', 'SECOND item.')]
        self.assertEqual(compact_module._carry_open_items(self.directory, self.vault, first, 'x.md'), 1)
        self.assertEqual(compact_module._carry_open_items(self.directory, self.vault, second, 'x.md'), 1)
        threads = self.threads.read_text(encoding='utf-8')
        self.assertEqual(threads.count(HEADING), 1)
        topic = threads.split(HEADING, 1)[1].split('## Closed Threads', 1)[0]
        self.assertLess(topic.index('FIRST item.'), topic.index('SECOND item.'))

    def test_a_closed_carry_topic_stays_closed_and_a_new_one_opens(self):
        closed_topic = HEADING + '\n- Açık: DONE item. (kart: eski)\n'
        self.write(self.threads, THREADS + closed_topic)
        found = [('## 2026-09-23 10:00 · a · b0000002', 'FRESH item.')]
        self.assertEqual(compact_module._carry_open_items(self.directory, self.vault, found, 'x.md'), 1)
        active, closed = self.threads.read_text(encoding='utf-8').split('## Closed Threads', 1)
        self.assertIn(HEADING + '\n- Açık: FRESH item.', active)
        self.assertNotIn('FRESH item.', closed)
        self.assertIn(closed_topic, closed)

    def test_missing_threads_file_starts_from_the_starter_without_its_placeholder(self):
        self.write(self.last, self.cards())
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['open_items_carried'], 3)
        threads = self.threads.read_text(encoding='utf-8')
        self.assertNotIn('Henüz açık bir konu kaydedilmedi.', threads)
        self.assertLess(threads.index(HEADING), threads.index('## Closed Threads'))

    def test_crlf_threads_keep_their_line_endings(self):
        self.write(self.last, self.cards())
        self.write(self.threads, THREADS.replace('\n', '\r\n'))
        self.compact()
        raw = self.threads.read_bytes().decode('utf-8')
        self.assertIn('OPEN_B', raw)
        self.assertNotIn('\n', raw.replace('\r\n', ''))

    def test_dry_run_plans_the_carry_and_writes_nothing(self):
        self.write(self.last, self.cards())
        self.write(self.threads, THREADS)
        report = self.compact(dry_run=True)['files']['Last-Session.md']
        self.assertEqual(report['open_items_planned'], 3)
        self.assertEqual(self.threads.read_text(encoding='utf-8'), THREADS)
        self.assertFalse(self.archive.exists())

    def test_checkpoint_dry_run_counts_open_items_against_its_threads_preview(self):
        import beyin_v3_checkpoint as checkpoint

        last = self.cards()
        self.write(self.last, last)
        self.write(self.threads, THREADS)
        request = {'now': NOW.isoformat(), 'threads': [
            {'heading': 'Örnek konu', 'next_step': 'OPEN_B render the second shot again.'},
        ]}
        reports = []

        def capture_preview(*args, **kwargs):
            preview = compact_module.compact(*args, **kwargs)
            reports.append(preview['files']['Last-Session.md'])
            return preview

        with mock.patch.object(checkpoint, 'companion_compact', side_effect=capture_preview):
            result = checkpoint.run_checkpoint(None, self.vault, self.state, request,
                                               session='threads-preview', dry_run=True)

        self.assertEqual(result['steps'], {'threads': 'planned', 'compact': 'planned'})
        report, = reports
        self.assertEqual(report['open_items_planned'], 2)
        self.assertEqual(self.last.read_bytes(), last.encode('utf-8'))
        self.assertEqual(self.threads.read_bytes(), THREADS.encode('utf-8'))
        self.assertFalse(self.archive.exists())

    def test_card_stays_live_when_threads_cannot_be_written(self):
        text = self.cards()
        self.write(self.last, text)
        self.write(self.threads, THREADS)
        original = compact_module._write

        def failing(path, content):
            if Path(path).name == 'Threads.md':
                raise OSError('simulated write failure')
            original(path, content)

        with mock.patch.object(compact_module, '_write', failing):
            report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'needs_attention')
        self.assertEqual(self.last.read_text(encoding='utf-8'), text, 'the card is not removed without its open item')
        self.assertEqual(self.threads.read_text(encoding='utf-8'), THREADS)
        archived = self.archive.read_text(encoding='utf-8')
        # The next run reuses the archived copy and finishes the carry.
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'compacted')
        self.assertEqual(report['open_items_carried'], 3)
        self.assertEqual(self.archive.read_text(encoding='utf-8'), archived, 'the retry writes no second archive copy')
        self.assertIn('OPEN_B', self.threads.read_text(encoding='utf-8'))
        self.assertNotIn('OPEN_B', self.last.read_text(encoding='utf-8'))

    def test_private_last_session_carries_nothing_into_threads(self):
        self.write(self.last, '---\n{"visibility":"private"}\n---\n' + self.cards())
        self.write(self.threads, THREADS)
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'compacted')
        self.assertNotIn('open_items_carried', report)
        self.assertEqual(self.threads.read_text(encoding='utf-8'), THREADS)


class OpenItemCarryGuardTest(unittest.TestCase):
    """Review follow-ups: no silent loss, no broader egress policy, no sync-rejected destination."""

    setUp, write, compact = OpenItemCarryTest.setUp, OpenItemCarryTest.write, OpenItemCarryTest.compact

    def short_cards(self, front=''):
        return (front + '# Son oturum\n\n'
                + card(24, 18, 'a0000001', '**Açık:** NEWEST_OPEN stays on the live card.')
                + card(23, 10, 'b0000002', '**Açık:** deploy')
                + card(22, 9, 'c0000003', '**Sonraki:** yok.')
                + card(21, 8, 'd0000004', '**Sonraki:** yok.'))

    def test_a_word_inside_another_sentence_is_not_the_same_item(self):
        self.write(self.last, self.short_cards())
        self.write(self.threads, THREADS.replace('**Durum:** sürüyor.', '**Durum:** deploy sonrası bakılacak.'))
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['open_items_carried'], 1)
        self.assertIn('- Açık: deploy (kart: 2026-09-23 10:00', self.threads.read_text(encoding='utf-8'))
        for existing in ('- deploy', '**Açık:** deploy', '1. deploy  ', 'Bitti. deploy'):
            self.assertTrue(compact_module._known_open_item('x\n' + existing + '\ny', 'deploy'), existing)

    def test_local_only_last_session_does_not_feed_a_remote_allowed_threads(self):
        self.write(self.last, self.short_cards('---\n{"remote_allowed": false}\n---\n'))
        self.write(self.threads, THREADS)
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'compacted')
        self.assertNotIn('open_items_carried', report)
        self.assertEqual(self.threads.read_text(encoding='utf-8'), THREADS)
        self.assertIn('**Açık:** deploy', self.archive.read_text(encoding='utf-8'))

    def test_local_only_threads_still_receives_a_local_only_item(self):
        self.write(self.last, self.short_cards('---\n{"remote_allowed": false}\n---\n'))
        self.write(self.threads, '---\n{"remote_allowed": false}\n---\n' + THREADS)
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['open_items_carried'], 1)

    def test_threads_with_merge_markers_keeps_the_card_live(self):
        text = self.short_cards()
        self.write(self.last, text)
        conflicted = THREADS.replace('**Durum:** sürüyor.\n', '<<<<<<< HEAD\nbir\n=======\niki\n>>>>>>> diğer\n')
        self.write(self.threads, conflicted)
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'needs_attention')
        self.assertEqual(self.last.read_text(encoding='utf-8'), text)
        self.assertEqual(self.threads.read_text(encoding='utf-8'), conflicted)
        self.assertFalse(self.archive.exists())

    def test_checkpoint_card_keeps_its_date_through_a_body_heading(self):
        owner, revision = '1' * 64, '2' * 64
        checkpoint = (f'## 2026-09-23 10:00 · iş · 11111111 <!-- beyin-checkpoint:{owner}:{revision} -->\n'
                      + FILLER * 6 + '\n\n## Notlar\n\n**Açık:** OPEN_CHECKPOINT render the cut again.\n'
                      + f'<!-- /beyin-checkpoint:{owner} -->\n\n')
        self.write(self.last, '# Son oturum\n\n' + card(24, 18, 'a0000001', 'newest') + checkpoint
                   + card(22, 9, 'c0000003', 'older') + card(21, 8, 'd0000004', 'oldest'))
        self.write(self.threads, THREADS)
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'compacted')
        self.assertNotIn('OPEN_CHECKPOINT', self.last.read_text(encoding='utf-8'))
        threads = self.threads.read_text(encoding='utf-8')
        self.assertIn('- Açık: OPEN_CHECKPOINT render the cut again. (kart: 2026-09-23 10:00 · iş · 11111111; arşiv:',
                      threads)
        self.assertNotIn('beyin-checkpoint', threads, 'the writer marker stays on the archived card')


class OpenItemNoiseTest(unittest.TestCase):
    """Second review: no placeholder, card field or rule reaches Threads.md and a closed topic hides nothing."""

    setUp, write, compact = OpenItemCarryTest.setUp, OpenItemCarryTest.write, OpenItemCarryTest.compact

    def carry(self, *lines, threads=THREADS):
        self.write(self.last, '# Son oturum\n\n' + card(24, 18, 'a0000001') + card(23, 10, 'b0000002', *lines))
        self.write(self.threads, threads)
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'compacted')
        return report, self.threads.read_text(encoding='utf-8')

    def test_a_placeholder_value_is_not_open_work(self):
        for value in ('yok.', 'Yok', 'YOK.', '-', '—', '–', 'none', 'None.', 'N/A', 'n/a', 'hiç', 'HİÇ.',
                      'kalmadı', 'KALMADI.', 'nothing', 'NOTHING'):
            for label in ('**Açık:** ', '- **Açık:** ', '**AÇIK:** ', '**Open:** '):
                with self.subTest(label=label, value=value):
                    report, threads = self.carry(label + value)
                    self.assertEqual(report.get('open_items_carried', 0), 0)
                    self.assertEqual(threads, THREADS)
        report, threads = self.carry('**Açık:**', '- yok', '- Yok edilen yedeği geri yükle.')
        self.assertEqual(report['open_items_carried'], 1)
        self.assertIn('- Açık: Yok edilen yedeği geri yükle. (kart:', threads)
        self.assertNotIn('- Açık: yok (kart:', threads)

    def test_a_checked_box_is_not_open_work(self):
        report, threads = self.carry('**Açık:**', '- [x] DONE_LOWER taslağı gönder.', '- [X] DONE_UPPER sesi denetle.',
                                     '- [ ] OPEN_BOX kapağı seç.', '- [x](https://example.com) OPEN_LINK sayfasını oku.',
                                     '', '- **Açık:** [x] DONE_INLINE yedeği al.', '**Açık iş:** OPEN_INLINE kurguyu bitir.')
        self.assertEqual(report['open_items_carried'], 3)
        self.assertNotIn('DONE_', threads)
        for item in ('[ ] OPEN_BOX', '[x](https://example.com) OPEN_LINK', 'OPEN_INLINE'):
            self.assertIn('- Açık: ' + item, threads)
        archived = (self.directory / 'Arşiv' / 'Last-Session-2026-09.md').read_text(encoding='utf-8')
        self.assertIn('- [x] DONE_LOWER taslağı gönder.', archived)

    def test_an_open_box_after_a_checked_one_is_still_carried(self):
        report, threads = self.carry('**Açık:** [x] yedeği al, [ ] MIXED_INLINE kapağı seç.', '',
                                     '**Açık:**', '- [x] sesi denetle, [ ] MIXED_ITEM müziği seç.',
                                     '- [x] DONE_ONLY taslağı gönder.')
        self.assertEqual(report['open_items_carried'], 2)
        self.assertIn('- Açık: [x] yedeği al, [ ] MIXED_INLINE kapağı seç. (kart:', threads)
        self.assertIn('- Açık: [x] sesi denetle, [ ] MIXED_ITEM müziği seç. (kart:', threads)
        self.assertNotIn('DONE_ONLY', threads)

    def test_an_open_child_of_a_checked_item_is_still_carried(self):
        report, threads = self.carry('**Açık:**', '- [x] videoyu yükle.',
                                     '  - [ ] CHILD_ONE kapağı', '    seç.',
                                     '  - [x] DONE_CHILD başlığı', '    yaz.',
                                     '  - [ ] CHILD_TWO açıklamayı yaz.',
                                     '- [x] DONE_PARENT sesi denetle.', '  - [x] DONE_NESTED müziği seç.',
                                     '- [ ] OPEN_PARENT kurguyu bitir.', '  - [ ] OPEN_NESTED sahneyi kes.')
        self.assertEqual(report['open_items_carried'], 2)
        self.assertIn('- Açık: [x] videoyu yükle. [ ] CHILD_ONE kapağı seç. [ ] CHILD_TWO açıklamayı yaz. (kart:',
                      threads)
        self.assertIn('- Açık: [ ] OPEN_PARENT kurguyu bitir. (kart:', threads)
        for left_in_archive in ('DONE_', 'OPEN_NESTED'):
            self.assertNotIn(left_in_archive, threads)

    def test_a_list_indented_with_tabs_is_read_like_one_with_spaces(self):
        report, threads = self.carry('**Açık:**', '- [x] fatura kesildi.', '\t- [ ] CHILD ödemeyi takip et.',
                                     '- [ ] FIRST taslağı gönder.', '\t- NESTED ayrıntı', '- [ ] SECOND kapağı seç.')
        self.assertEqual(report['open_items_carried'], 3)
        self.assertIn('- Açık: [x] fatura kesildi. [ ] CHILD ödemeyi takip et. (kart:', threads)
        self.assertIn('- Açık: [ ] FIRST taslağı gönder. (kart:', threads)
        self.assertIn('- Açık: [ ] SECOND kapağı seç. (kart:', threads)
        self.assertNotIn('NESTED', threads)

    def test_open_boxes_below_a_finished_value_are_still_carried(self):
        report, threads = self.carry('**Açık:** [x] fatura kesildi.', '- [ ] BELOW ödemeyi takip et.',
                                     '- [x] DONE makbuzu yaz.', '- PLAIN not')
        self.assertEqual(report['open_items_carried'], 1)
        self.assertIn('- Açık: [ ] BELOW ödemeyi takip et. (kart:', threads)
        for left_in_archive in ('DONE', 'PLAIN', 'fatura'):
            self.assertNotIn(left_in_archive, threads)

    def test_open_boxes_below_a_finished_value_that_wraps_are_still_carried(self):
        report, threads = self.carry('**Açık:** [x] fatura kesildi,', '  dekontu da geldi.', '- [ ] BELOW ödemeyi takip et.')
        self.assertEqual(report['open_items_carried'], 1)
        self.assertIn('- Açık: [ ] BELOW ödemeyi takip et. (kart:', threads)

    def test_a_copy_in_threads_is_found_with_tabs_and_below_a_finished_item(self):
        for lines in (('- [ ] taslağı ara', '', '\tve gönder.'), ('- [x] fatura kesildi.', '\t- [ ] ödemeyi takip et.'),
                      ('- [x] fatura kesildi.', '  - [ ] ödemeyi takip et.')):
            with self.subTest(lines=lines):
                self.write(self.last, '# Son oturum\n\n' + card(24, 18, 'a0000001') + card(23, 10, 'b0000002', '**Açık:**', *lines))
                self.write(self.threads, THREADS.replace('**Durum:** sürüyor.\n', '**Durum:** sürüyor.\n\n' + '\n'.join(lines) + '\n'))
                before = self.threads.read_bytes()
                self.assertEqual(self.compact()['files']['Last-Session.md']['status'], 'compacted')
                self.assertEqual(self.threads.read_bytes(), before)

    def test_card_fields_after_a_blank_line_are_not_open_work(self):
        report, threads = self.carry('**Açık:**', '', '- **Dosyalar:** a.py, b.py', '- **Sonuç:** testler geçti.',
                                     '* * *', '- Sonraki kartın maddesi.')
        self.assertEqual(report.get('open_items_carried', 0), 0)
        self.assertEqual(threads, THREADS)

    def test_a_field_item_or_a_rule_ends_the_open_list(self):
        for end in ('- **Dosyalar:** a.py', '- **Sonuç**: testler geçti.', '* * *', '- - -', '***', '---'):
            with self.subTest(end=end):
                report, threads = self.carry('**Açık:**', '- Replace the amber valve.', end, '- Not open work.')
                self.assertEqual(report['open_items_carried'], 1)
                self.assertIn('- Açık: Replace the amber valve. (kart:', threads)
                self.assertNotIn('Not open work', threads)
                self.assertNotIn('a.py', threads)
                self.assertNotIn('testler', threads)
        report, threads = self.carry('**Açık:**', '- **Önemli** valfi değiştir.', '- Rölesi ölçülecek.')
        self.assertEqual(report['open_items_carried'], 2, 'a bold word without a colon is not a field')

    def test_a_closed_topic_with_the_same_text_does_not_swallow_a_new_open_item(self):
        closed = THREADS + '### Eski deploy\n- Açık: deploy the hotfix. (kart: eski)\n'
        report, threads = self.carry('**Açık:** deploy the hotfix.', threads=closed)
        self.assertEqual(report['open_items_carried'], 1)
        active, rest = threads.split('## Closed Threads', 1)
        self.assertIn(HEADING + '\n- Açık: deploy the hotfix. (kart:', active)
        self.assertIn('### Eski deploy\n- Açık: deploy the hotfix. (kart: eski)\n', rest)
        report, again = self.carry('**Açık:** deploy the hotfix.', threads=threads)
        self.assertEqual(report.get('open_items_carried', 0), 0, 'the active copy still counts')
        self.assertEqual(again, threads)

    def test_a_wrapped_value_is_carried_whole(self):
        for lines, expected in (
                (('**Açık:** Teklifi gönder,', 'ama onay gelmeden gönderme.'), 'Teklifi gönder, ama onay gelmeden gönderme.'),
                (('- **Açık:** Yedeği al ve', '  sonra eskisini sil.', '  Geri yüklemeyi dene.'),
                 'Yedeği al ve sonra eskisini sil. Geri yüklemeyi dene.')):
            with self.subTest(lines=lines):
                report, threads = self.carry(*lines)
                self.assertEqual(report['open_items_carried'], 1)
                self.assertIn('- Açık: ' + expected + ' (kart:', threads)

    def test_a_wrapped_value_stops_at_the_next_part_of_the_card(self):
        for end in ('', 'Yapılan iş ayrı bir cümledir.', '- Ayrı madde.', '**Dosyalar:** a.py', '```', '> alıntı', '| a |', '---'):
            with self.subTest(end=end):
                report, threads = self.carry('**Açık:** Teklifi gönder.', end)
                self.assertEqual(report['open_items_carried'], 1)
                self.assertIn('- Açık: Teklifi gönder. (kart:', threads)
        report, threads = self.carry('- **Açık:** yok', '  bütün işler bitti.')
        self.assertEqual(report.get('open_items_carried', 0), 0)
        report, threads = self.carry('**Açık:** Teklifi gönder,', '**Dosyalar:** a.py')
        self.assertIn('- Açık: Teklifi gönder, (kart:', threads)

    def test_an_item_threads_already_holds_wrapped_is_not_added_again(self):
        for lines, copy in ((('**Açık:** Teklifi gönder,', 'ama onay gelmeden gönderme.'), 'Teklifi gönder,\nama onay gelmeden gönderme.'),
                            (('- **Açık:** Yedeği al ve', '  geri yüklemeyi dene.'), '- Yedeği al ve\n  geri yüklemeyi dene.'),
                            # Two spaces at the end of a line are a Markdown line break.
                            (('**Açık:** Teklifi gönder,  ', 'ama onay gelmeden gönderme.'), 'Teklifi gönder,  \nama onay gelmeden gönderme.'),
                            (('- **Açık:** Yedeği al ve', '  geri yüklemeyi dene.'), '- Yedeği al ve  \n  geri yüklemeyi dene.\t')):
            for newline in ('\n', '\r\n'):
                with self.subTest(copy=copy, newline=newline):
                    held = THREADS.replace('**Durum:** sürüyor.\n', copy + '\n').replace('\n', newline)
                    report, _ = self.carry(*lines, threads=held)
                    self.assertEqual(report.get('open_items_carried', 0), 0)
                    self.assertEqual(self.threads.read_bytes().decode('utf-8'), held)
        # Only the first half of it is there: the whole item still goes.
        report, threads = self.carry('**Açık:** Teklifi gönder,', 'ama onay gelmeden gönderme.',
                                     threads=THREADS.replace('**Durum:** sürüyor.\n', '- Teklifi gönder,\n\nBaşka cümle.\n'))
        self.assertIn('- Açık: Teklifi gönder, ama onay gelmeden gönderme. (kart:', threads)

    def test_an_example_in_a_code_block_of_threads_is_not_the_open_item(self):
        for example in ('- Teklifi gönder,\n  ama onay gelmeden gönderme.', '- Teklifi gönder, ama onay gelmeden gönderme.'):
            for newline in ('\n', '\r\n'):
                with self.subTest(example=example, newline=newline):
                    held = THREADS.replace('**Durum:** sürüyor.\n', '```md\n' + example + '\n```\n').replace('\n', newline)
                    lines = '**Açık:** Teklifi gönder,', 'ama onay gelmeden gönderme.'
                    report, threads = self.carry(*lines, threads=held)
                    self.assertEqual(report['open_items_carried'], 1)
                    self.assertIn('- Açık: Teklifi gönder, ama onay gelmeden gönderme. (kart:', threads)
                    report, again = self.carry(*lines, threads=threads)
                    self.assertEqual((report.get('open_items_carried', 0), again), (0, threads))

    def test_a_wrapped_copy_is_found_whatever_follows_it_in_its_list(self):
        for below in ('', '  - Kardeş madde', '  sarılmış üst satır', '\n    İkinci paragraf.', '- Başka madde'):
            for newline in ('\n', '\r\n'):
                with self.subTest(below=below, newline=newline):
                    copy = '- Üst madde\n  - Teklifi gönder,\n    ama onay gelmeden gönderme.\n' + below
                    held = THREADS.replace('**Durum:** sürüyor.\n', copy + '\n').replace('\n', newline)
                    report, _ = self.carry('**Açık:** Teklifi gönder,', '  ama onay gelmeden gönderme.', threads=held)
                    self.assertEqual(report.get('open_items_carried', 0), 0)
                    self.assertEqual(self.threads.read_bytes().decode('utf-8'), held)

    def test_a_block_on_the_line_of_a_list_item_hides_no_open_work_below_it(self):
        block = '- ```sh', '  **Açık:** örnek', '  ```'
        report, threads = self.carry(*block, '**Açık:** Teklifi gönder.')
        self.assertEqual(report['moved_entries'], 1, 'the card below the block is still a card of its own')
        self.assertEqual(report['open_items_carried'], 1)
        self.assertIn('- Açık: Teklifi gönder. (kart:', threads)
        self.assertNotIn('örnek (kart:', threads)
        # In Threads.md such a block hides neither the item below it nor the closed section.
        held = THREADS.replace('**Durum:** sürüyor.\n', '\n'.join(block) + '\n- Teklifi gönder.\n')
        report, threads = self.carry('**Açık:** Teklifi gönder.', '**Açık iş:** Yeni iş.', threads=held)
        self.assertEqual(report['open_items_carried'], 1)
        self.assertIn('- Açık: Yeni iş. (kart:', threads.split('## Closed Threads')[0])

    def test_a_line_carried_below_a_block_that_never_closes_is_not_added_again(self):
        held = THREADS.replace('**Durum:** sürüyor.\n', '```\nTraceback\n')
        report, threads = self.carry('**Açık:** Teklifi gönder.', threads=held)
        self.assertEqual(report['open_items_carried'], 1)
        report, again = self.carry('**Açık:** Teklifi gönder.', threads=threads)
        self.assertEqual((report.get('open_items_carried', 0), again), (0, threads))

    def test_a_wrapped_decision_reaches_the_ledger_whole(self):
        for lines, expected in (
                (('**Karar:** Teklifi gönder,', 'ama onay gelmeden gönderme.', 'Ayrı cümle.'), '**Karar:** Teklifi gönder, ama onay gelmeden gönderme.\n'),
                (('- **Karar (Ayşe):** Yedek alınsın', '  ve eskisi silinmesin.', '- Ayrı madde.'), '- **Karar (Ayşe):** Yedek alınsın ve eskisi silinmesin.\n'),
                (('**Karar:** Teklifi gönder.', 'Ayrı cümle.'), '**Karar:** Teklifi gönder.\n')):
            with self.subTest(lines=lines):
                report, _ = self.carry(*lines)
                self.assertEqual(report['decisions_added'], 1)
                ledger = self.directory / 'Kararlar.md'
                self.assertTrue(ledger.read_text(encoding='utf-8').endswith(expected))
                ledger.unlink()

    def test_a_listed_decision_keeps_the_line_it_wraps_onto(self):
        text = card(23, 10, 'b0000002', '**Karar:**', '- Postgres,', 've Redis.', '- Yedek pazar günü.', 'Sonra çıktık.')
        lines = compact_module.LINE.findall(text)
        found = compact_module.decisions(text, range(len(lines)), checkpoint_cards=True)
        self.assertEqual([decision for _, decision in found],
                         ['**Karar:**\n- Postgres,\nve Redis.\n- Yedek pazar günü.'])

    def test_a_dated_update_after_a_comma_is_no_part_of_the_decision(self):
        text = '# Threads\n\n### Konu\n**Karar:**\n- Postgres,\n2026-12-11: sunucu taşındı.\n'
        found = compact_module.decisions(text, range(len(compact_module.LINE.findall(text))))
        self.assertEqual([decision for _, decision in found], ['**Karar:**\n- Postgres,'])

    def test_only_known_words_extend_the_open_label(self):
        for label in ('**Açık kaynak:** MIT lisansı', '**Open source:** MIT', '**Açık uçlu soru:** ne zaman?'):
            with self.subTest(label=label):
                self.assertIsNone(compact_module.OPEN_ITEM.match(label))
        for label in ('**Açık iş:** x', '**AÇIK İŞLER:** x', '**Açık kalan:** x', '**Open items:** x',
                      '**Open work:** x', '**Open**: x', '- **Açık:** x'):
            with self.subTest(label=label):
                self.assertEqual(compact_module.OPEN_ITEM.match(label)[1], 'x')


class OpenItemThirdReviewTest(unittest.TestCase):
    """Third review: a blank line, a wider label or a punctuated placeholder does not drop real work."""

    setUp, write, compact = OpenItemCarryTest.setUp, OpenItemCarryTest.write, OpenItemCarryTest.compact
    carry = OpenItemNoiseTest.carry

    def test_a_list_after_a_blank_line_is_carried_and_card_fields_are_not(self):
        report, threads = self.carry('**Açık:**', '', '- Calibrate the quartz coil.', '- Replace the amber valve.')
        self.assertEqual(report['open_items_carried'], 2)
        self.assertIn('- Açık: Calibrate the quartz coil. (kart:', threads)
        self.assertIn('- Açık: Replace the amber valve. (kart:', threads)
        report, threads = self.carry('**Açık:**', '', '- **Dosyalar:** a.py, b.py', '- Not open work.')
        self.assertEqual(report.get('open_items_carried', 0), 0)
        self.assertEqual(threads, THREADS)

    def test_task_and_ascii_labels_carry_and_other_words_do_not(self):
        for label in ('**Acik is:**', '**Açık görevler:**', '**Acik gorevler:**', '**Açık maddeler:**',
                      '**Open tasks:**', '**Open task:**', '**Acik isler:**'):
            with self.subTest(label=label):
                report, threads = self.carry(label + ' Calibrate the quartz coil.')
                self.assertEqual(report['open_items_carried'], 1)
                self.assertIn('- Açık: Calibrate the quartz coil. (kart:', threads)
        for label in ('**Açık kaynak:** MIT lisansı.', '**Açıklama:** ayrıntı.'):
            with self.subTest(label=label):
                report, threads = self.carry(label)
                self.assertEqual(report.get('open_items_carried', 0), 0)
                self.assertEqual(threads, THREADS)

    def test_a_punctuated_or_labelled_placeholder_is_not_open_work(self):
        for value in ('Yok!', '(yok)', '(Yok).', 'Açık iş yok.', 'AÇIK İŞ YOK', 'Open items none',
                      '(none)', 'Yok?'):
            with self.subTest(value=value):
                report, threads = self.carry('**Açık:** ' + value)
                self.assertEqual(report.get('open_items_carried', 0), 0)
                self.assertEqual(threads, THREADS)
        report, threads = self.carry('**Açık:** Yok edilecek eski kayıtlar.')
        self.assertEqual(report['open_items_carried'], 1)
        self.assertIn('- Açık: Yok edilecek eski kayıtlar. (kart:', threads)


if __name__ == '__main__':
    unittest.main()
