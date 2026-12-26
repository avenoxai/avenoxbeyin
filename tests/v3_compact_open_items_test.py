"""A card's open work survives compaction: it reaches Threads.md before the card is archived.

The archive is private and stays out of search and the opening, so an open item written only
on its card would otherwise reach no later session. Synthetic data only.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) in sys.path:
    sys.path.remove(str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_checkpoint as checkpoint_module  # noqa: E402
import beyin_v3_compact as compact_module  # noqa: E402
import beyin_v3_companion as companion_module  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

COMPANION = '🔮 850-Companion'
HEADING = "### Last-Session'dan taşınan açık işler"
NOW = datetime(2026, 9, 25, 4, 30, tzinfo=timezone.utc)
FILLER = 'Yapılan işin ayrıntısı, gerekçesi ve kaynak bağlantısı burada anlatılıyor. '
THREADS = ('# Threads\n\n## Active Threads\n### Örnek konu\n**Durum:** sürüyor.\n\n'
           '## Closed Threads\n### Eski konu\nbitti\n')
LOCAL_ONLY = '---\n{"remote_allowed": false}\n---\n'
CARRIED = re.compile(r'^- Açık: (.*) \(kart: .*\)\r?$', re.MULTILINE)
# str.splitlines() breaks at these too; Markdown, the carry and the opening read `\n` lines.
SEPARATORS = ('\u2028', '\u2029', '\x0c', '\x0b', '\x85', '\x1c', '\x1d', '\x1e', '\r')
USER_TOPIC = '### USERTOPIC ödeme takibi\n**Durum:** fatura bekleniyor.\n\n'


def card(day, hour, key, *lines, label=None):
    return (f'## 2026-09-{day:02d} {hour:02d}:00 · iş {key} · {label or key}\n'
            + ''.join(line + '\n' for line in lines) + FILLER * 6 + '\n\n')


def in_topic(text):
    """Threads.md with this text in its open topic."""
    return THREADS.replace('**Durum:** sürüyor.\n', text + '\n')


class CarryBase(unittest.TestCase):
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

    def read(self, path):
        return path.read_bytes().decode('utf-8')

    def compact(self, now=NOW, **kwargs):
        return compact_module.compact(self.vault, self.state, now=now, **kwargs)['files']['Last-Session.md']

    def carry(self, *lines, threads=THREADS, front='', label=None):
        """Compact a newest card and one with these lines; the open items that reached Threads.md."""
        self.write(self.last, front + '# Son oturum\n\n' + card(24, 18, 'a0000001', 'En yeni kart.')
                   + card(23, 10, 'b0000002', *lines, label=label))
        self.write(self.threads, threads)
        self.report = self.compact()
        self.assertEqual(self.report['status'], 'compacted')
        after = self.read(self.threads)
        new = CARRIED.findall(after)
        for item in CARRIED.findall(threads):
            new.remove(item)
        self.assertEqual(self.report.get('open_items_carried', 0), len(new))
        if not new:
            self.assertEqual(after, threads)
        return new


class OpenItemCarryTest(CarryBase):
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
        self.write(self.last, '# Son oturum\n')
        self.write(self.threads, THREADS)
        sync = SyncEngine(self.vault, self.state)

        def checkpoint(day, session, body):
            request = {'card': {'label': 'Teklif', 'body': body}, 'now': f'2026-09-{day}T10:00:00'}
            result = checkpoint_module.run_checkpoint(sync, self.vault, self.state, request, session=session)
            self.assertEqual(result['steps']['card'], 'written')
        decision = '**Karar:** Fiyat 100 kalsın.'
        checkpoint(23, 'one', decision + '\n**Açık:** Kapora iste.')
        self.write(self.last, self.read(self.last).replace('Kapora iste.\n', 'Kapora iste.\nElle not.\n'))
        checkpoint(23, 'one', decision + '\nKapora alındı.\n**Açık:** Faturayı kes.')
        self.assertEqual(self.read(self.last).count('Elle not.'), 1)
        checkpoint(24, 'two', 'Yeni gün. ' + FILLER * 12)
        self.compact()
        self.assertNotIn('Elle not.', self.read(self.last))
        self.assertIn('**Açık:** Kapora iste.\nElle not.\n', self.read(self.archive))
        self.assertEqual(CARRIED.findall(self.read(self.threads)), ['Faturayı kes.'])
        self.assertEqual(self.read(self.directory / 'Kararlar.md').count('Fiyat 100 kalsın.'), 1)

    def test_replaced_cards_of_a_running_session_do_not_hold_the_file_over_its_limit(self):
        # An editor that trims a line makes every checkpoint keep the replaced card; only the live one is in use.
        self.write(self.last, '# Son oturum\n')
        self.write(self.threads, THREADS)
        sync = SyncEngine(self.vault, self.state)
        running = set()
        with mock.patch('beyin_v3_parallel.active_session_keys', return_value=running):
            for turn in range(6):  # each checkpoint also compacts
                request = {'card': {'label': 'Teklif', 'body': f'Adım {turn}.  \n' + FILLER * 5},
                           'now': f'2026-09-24T1{turn}:00:00'}
                checkpoint_module.run_checkpoint(sync, self.vault, self.state, request, session='one')
                live = self.read(self.last)
                self.assertEqual((live.count(f'Adım {turn}.'), live.count('/beyin-checkpoint:')), (1, 1))
                running.add(live.split(' <!-- beyin-checkpoint:')[0][-8:])
                self.write(self.last, live.replace('.  \n', '.\n'))
        for turn in range(5):
            self.assertIn(f'Adım {turn}.', self.read(self.archive))

    def test_open_item_of_a_moved_card_reaches_threads_before_the_card_leaves(self):
        for newline in ('\n', '\r\n'):
            with self.subTest(newline=newline):
                self.write(self.last, self.cards())
                self.write(self.threads, THREADS.replace('\n', newline))
                report = self.compact()
                self.assertEqual((report['status'], report['open_items_carried']), ('compacted', 3))
                raw = self.read(self.threads)
                self.assertEqual(raw.count('\n'), raw.count(newline))
                self.assertEqual(CARRIED.findall(raw), [
                    'OPEN_B render the second shot again.', 'OPEN_C send the draft to the editor.',
                    'OPEN_D check the exported audio levels.'])
                live, archive = self.read(self.last), self.read(self.archive)
                for marker in ('OPEN_B', 'OPEN_C', 'OPEN_D', 'STALE_E'):
                    self.assertNotIn(marker, live)
                    self.assertIn(marker, archive, 'the card itself still moves verbatim')
                self.assertIn('NEWEST_OPEN', live)
                active, closed = raw.replace(newline, '\n').split('## Closed Threads', 1)
                self.assertIn(HEADING + '\n', active, 'carried items open in the active section')
                self.assertIn('### Örnek konu\n**Durum:** sürüyor.\n', active, 'existing topics are untouched')
                self.assertIn('### Eski konu\nbitti\n', closed)
                line = ('- Açık: OPEN_B render the second shot again. (kart: 2026-09-23 10:00 · iş b0000002 · '
                        f'b0000002; arşiv: `{COMPANION}/Arşiv/Last-Session-2026-09.md`)')
                self.assertIn(line + '\n', active)
                # It is no dated entry that the compaction of Threads.md would move.
                self.assertIsNone(compact_module.stamp(line))

    def test_open_items_below_a_standalone_label_remain_searchable(self):
        def sources():
            sync.sync()
            return [r['source'] for r in sync.store.retrieve('calibrate quartz coil')['records']]

        lines = ('**Açık:**', '- Calibrate the quartz coil.', '- Replace the amber valve.', '',
                 '**Sonuç:** previous checks passed.', '- Closed checklist entry.',
                 '```', '**Açık:**', '- Fenced sample entry.', '```')
        self.write(self.last, '# Son oturum\n\n' + card(23, 10, 'b0000002', *lines))
        self.write(self.threads, THREADS)
        sync = SyncEngine(self.vault, self.state)
        self.assertEqual(sources(), [f'{COMPANION}/Last-Session.md'])
        self.assertEqual(self.carry(*lines), ['Calibrate the quartz coil.', 'Replace the amber valve.'])
        self.assertNotIn('Calibrate', self.read(self.last))
        self.assertIn(card(23, 10, 'b0000002', *lines), self.read(self.archive))
        self.assertEqual(sources(), [f'{COMPANION}/Threads.md'])

    def test_a_task_box_before_the_label_keeps_open_work_and_decisions(self):
        found = self.carry('- [ ] **Açık:** BOXED_OPEN render the second shot again.',
                           '- [x] **Açık:** TICKED_DONE was finished.', '- [ ] **Açık:** yok',
                           '- [ ] **Karar:** BOXED_DECISION keep the first take.',
                           '- [x] **Decision:** TICKED_DECISION use the short intro.',
                           '* [ ] **Open**: HELD_OPEN is in Threads already.',
                           threads=in_topic('- [ ] HELD_OPEN is in Threads already.'))
        self.assertEqual(found, ['BOXED_OPEN render the second shot again.'])
        self.assertEqual(self.report['decisions_added'], 2)
        ledger = self.read(self.directory / 'Kararlar.md')
        self.assertIn('- [ ] **Karar:** BOXED_DECISION', ledger)
        self.assertIn('- [x] **Decision:** TICKED_DECISION', ledger)

    def test_later_runs_append_under_the_same_topic(self):
        def carry(text):
            found = [('## 2026-09-23 10:00 · a · b0000002', text)]
            return compact_module._carry_open_items(self.directory, self.vault, found, 'x.md')

        closed_topic = HEADING + '\n- Açık: DONE item. (kart: eski)\n'  # a closed carry topic stays closed
        self.write(self.threads, THREADS + closed_topic)
        self.assertEqual([carry('FIRST item.'), carry('SECOND item.'), carry('FIRST item.')], [1, 1, 0])
        active, closed = self.read(self.threads).split('## Closed Threads', 1)
        self.assertEqual(active.count(HEADING), 1)
        self.assertEqual(CARRIED.findall(active), ['FIRST item.', 'SECOND item.'])
        self.assertIn(closed_topic, closed)
        self.assertEqual(CARRIED.findall(closed), ['DONE item.'])

    def test_missing_threads_file_starts_from_the_starter_without_its_placeholder(self):
        self.write(self.last, self.cards())
        self.assertEqual(self.compact()['open_items_carried'], 3)
        threads = self.read(self.threads)
        self.assertNotIn('Henüz açık bir konu kaydedilmedi.', threads)
        self.assertLess(threads.index(HEADING), threads.index('## Closed Threads'))

    def test_heading_and_placeholder_are_found_in_the_other_unicode_form(self):
        found = [('## 2026-12-25 10:00 · Yeni · abcd1234', 'yeni iş')]
        placeholder = 'Henüz açık bir konu kaydedilmedi.'
        self.assertEqual(compact_module.OPEN_HEADING, HEADING)
        for text, below in ((HEADING, '\n- Açık: eski iş (kart: Önceki; arşiv: `a.md`)\n'), (placeholder, '\n')):
            with self.subTest(text):
                nfd = unicodedata.normalize('NFD', text)
                self.assertNotEqual(nfd, text)
                self.write(self.threads, '# Threads\n\n## Active Threads\n\n' + nfd + below)
                self.assertEqual(compact_module._carry_open_items(self.directory, self.vault, found, 'x.md'), 1)
                threads = unicodedata.normalize('NFC', self.read(self.threads))
                self.assertEqual((threads.count(HEADING), threads.count(placeholder)), (1, 0))
                self.assertIn('- Açık: yeni iş', threads)

    def test_dry_run_plans_the_carry_and_writes_nothing(self):
        self.write(self.last, self.cards())
        self.write(self.threads, THREADS)
        self.assertEqual(self.compact(dry_run=True)['open_items_planned'], 3)
        # A checkpoint counts them against its own Threads preview.
        request = {'now': NOW.isoformat(), 'threads': [
            {'heading': 'Örnek konu', 'next_step': 'OPEN_B render the second shot again.'}]}
        reports = []

        def capture_preview(*args, **kwargs):
            preview = compact_module.compact(*args, **kwargs)
            reports.append(preview['files']['Last-Session.md']['open_items_planned'])
            return preview

        with mock.patch.object(checkpoint_module, 'companion_compact', side_effect=capture_preview):
            result = checkpoint_module.run_checkpoint(None, self.vault, self.state, request, session='s', dry_run=True)
        self.assertEqual(result['steps'], {'threads': 'planned', 'compact': 'planned'})
        self.assertEqual(reports, [2])
        self.assertEqual((self.read(self.last), self.read(self.threads)), (self.cards(), THREADS))
        self.assertFalse(self.archive.exists())

    def test_card_stays_live_when_threads_cannot_be_written(self):
        self.write(self.last, self.cards())
        self.write(self.threads, THREADS)
        original = compact_module._write

        def failing(path, content):
            if Path(path).name == 'Threads.md':
                raise OSError('simulated write failure')
            original(path, content)

        with mock.patch.object(compact_module, '_write', failing):
            self.assertEqual(self.compact()['status'], 'needs_attention')
        self.assertEqual((self.read(self.last), self.read(self.threads)), (self.cards(), THREADS))
        archived = self.read(self.archive)
        # The next run reuses the archived copy and finishes the carry.
        report = self.compact()
        self.assertEqual((report['status'], report['open_items_carried']), ('compacted', 3))
        self.assertEqual(self.read(self.archive), archived, 'the retry writes no second archive copy')
        self.assertIn('OPEN_B', self.read(self.threads))
        self.assertNotIn('OPEN_B', self.read(self.last))

    def test_threads_with_merge_markers_keeps_the_card_live(self):
        self.write(self.last, self.cards())
        conflicted = in_topic('<<<<<<< HEAD\nbir\n=======\niki\n>>>>>>> diğer')
        self.write(self.threads, conflicted)
        self.assertEqual(self.compact()['status'], 'needs_attention')
        self.assertEqual((self.read(self.last), self.read(self.threads)), (self.cards(), conflicted))
        self.assertFalse(self.archive.exists())

    def test_a_private_or_local_card_does_not_feed_a_threads_note_that_may_leave(self):
        last, threads = f'{COMPANION}/Last-Session.md', f'{COMPANION}/Threads.md'
        for name, front, threads_front, policy, carried in (
                ('private card', '---\n{"visibility":"private"}\n---\n', '', None, []),
                ('local card', LOCAL_ONLY, '', None, []),
                ('local card, local Threads', LOCAL_ONLY, LOCAL_ONLY, None, ['deploy']),
                ('card local by policy', '', '', {'local_only_files': [last]}, []),
                ('other case and Turkish i', '', '', {'local_only_files': [f'{COMPANION}/LAST-SESSİON.MD']}, []),
                ('invalid policy', '', '', {'local_only_files': 'not a list'}, []),
                ('both local by policy', '', '', {'local_only_folders': [COMPANION]}, ['deploy']),
                ('local card, Threads local by policy', LOCAL_ONLY, '', {'local_only_files': [threads]}, ['deploy']),
                ('unrelated policy', '', '', {'local_only_folders': ['Özel']}, ['deploy'])):
            with self.subTest(name):
                policy_file = self.vault / '.beyin-remote.json'
                policy_file.unlink(missing_ok=True)
                self.archive.unlink(missing_ok=True)
                if policy:
                    self.write(policy_file, json.dumps(policy))
                items = self.carry('**Açık:** deploy', threads=threads_front + THREADS, front=front)
                self.assertEqual(items, carried)
                self.assertEqual('open_items_carried' in self.report, bool(carried))
                self.assertIn('**Açık:** deploy', self.read(self.archive), 'the card itself still moves')

    def test_checkpoint_card_keeps_its_date_through_a_body_heading(self):
        owner, revision = '1' * 64, '2' * 64
        checkpoint = (f'## 2026-09-23 10:00 · iş · 11111111 <!-- beyin-checkpoint:{owner}:{revision} -->\n'
                      + FILLER * 6 + '\n\n## Notlar\n\n**Açık:** OPEN_CHECKPOINT render the cut again.\n'
                      + f'<!-- /beyin-checkpoint:{owner} -->\n\n')
        self.write(self.last, '# Son oturum\n\n' + card(24, 18, 'a0000001', 'newest') + checkpoint
                   + card(22, 9, 'c0000003', 'older') + card(21, 8, 'd0000004', 'oldest'))
        self.write(self.threads, THREADS)
        self.assertEqual(self.compact()['status'], 'compacted')
        self.assertNotIn('OPEN_CHECKPOINT', self.read(self.last))
        threads = self.read(self.threads)
        self.assertIn('- Açık: OPEN_CHECKPOINT render the cut again. (kart: 2026-09-23 10:00 · iş · 11111111; arşiv:',
                      threads)
        self.assertNotIn('beyin-checkpoint', threads, 'the writer marker stays on the archived card')


class OpenItemReadingTest(CarryBase):
    """Which lines of a card are open work, and which are already in Threads.md."""

    def test_the_items_of_a_card(self):
        for name, lines, items in (
                ('wrapped and nested', (
                    '**Açık:**', '- Replace the amber valve', '  and measure the pressure.',
                    '- Check the first relay.', '  - Nested detail stays in the archive.',
                    '    with its wrapped line.', '- Order the spare fuse.'),
                 ['Replace the amber valve and measure the pressure.', 'Check the first relay.',
                  'Order the spare fuse.']),
                ('code block', (
                    '**Açık:**', '- Replace the valve.', '  ```sh', '  - npm test', '  ```', '  Then look again.',
                    '- Order the fuse.', '', 'Done for today.'), ['Replace the valve.', 'Order the fuse.']),
                ('code block on a nested line', (
                    '**Açık:**', '- Replace the valve.', '  - ```sh', '    npm test', '    ```',
                    '- Order the fuse.', '', 'Done for today.'), ['Replace the valve.', 'Order the fuse.']),
                ('wrapped to the margin', (
                    '**Açık:**', '- Replace the valve,', 'but not before noon.', '- Order the fuse.', '',
                    'Done for today.'), ['Replace the valve, but not before noon.', 'Order the fuse.']),
                ('after a blank line', ('**Açık:**', '', '- Calibrate the quartz coil.', '- Replace the amber valve.'),
                 ['Calibrate the quartz coil.', 'Replace the amber valve.']),
                ('card fields after a blank line', (
                    '**Açık:**', '', '- **Dosyalar:** a.py, b.py', '- **Sonuç:** testler geçti.', '* * *',
                    '- Sonraki kartın maddesi.'), []),
                ('one card field after a blank line', (
                    '**Açık:**', '', '- **Dosyalar:** a.py, b.py', '- Not open work.'), []),
                ('a bold word without a colon is no field', (
                    '**Açık:**', '- **Önemli** valfi değiştir.', '- Rölesi ölçülecek.'),
                 ['**Önemli** valfi değiştir.', 'Rölesi ölçülecek.']),
                ('empty label beside a sibling', ('- **Açık:**', '- **Sonuç:** this is a sibling list item.'), []),
                ('wrapped value', ('**Açık:** Teklifi gönder,', 'ama onay gelmeden gönderme.'),
                 ['Teklifi gönder, ama onay gelmeden gönderme.']),
                ('wrapped value in a list', (
                    '- **Açık:** Yedeği al ve', '  sonra eskisini sil.', '  Geri yüklemeyi dene.'),
                 ['Yedeği al ve sonra eskisini sil. Geri yüklemeyi dene.']),
                ('value above a field', ('**Açık:** Teklifi gönder,', '**Dosyalar:** a.py'), ['Teklifi gönder,']),
                ('no value, wrapped', ('- **Açık:** yok', '  bütün işler bitti.'), [])):
            with self.subTest(name):
                self.assertEqual(self.carry(*lines), items)

    def test_the_boxes_of_a_card(self):
        for name, lines, items in (
                ('checked', (
                    '**Açık:**', '- [x] DONE_LOWER taslağı gönder.', '- [X] DONE_UPPER sesi denetle.',
                    '- [ ] OPEN_BOX kapağı seç.', '- [x](https://example.com) OPEN_LINK sayfasını oku.', '',
                    '- **Açık:** [x] DONE_INLINE yedeği al.', '**Açık iş:** OPEN_INLINE kurguyu bitir.'),
                 ['[ ] OPEN_BOX kapağı seç.', '[x](https://example.com) OPEN_LINK sayfasını oku.',
                  'OPEN_INLINE kurguyu bitir.']),
                ('open after a checked one', (
                    '**Açık:** [x] yedeği al, [ ] MIXED_INLINE kapağı seç.', '', '**Açık:**',
                    '- [x] sesi denetle, [ ] MIXED_ITEM müziği seç.', '- [x] DONE_ONLY taslağı gönder.'),
                 ['[x] yedeği al, [ ] MIXED_INLINE kapağı seç.', '[x] sesi denetle, [ ] MIXED_ITEM müziği seç.']),
                ('open child of a checked item', (
                    '**Açık:**', '- [x] videoyu yükle.', '  - [ ] CHILD_ONE kapağı', '    seç.',
                    '  - [x] DONE_CHILD başlığı', '    yaz.', '  - [ ] CHILD_TWO açıklamayı yaz.',
                    '- [x] DONE_PARENT sesi denetle.', '  - [x] DONE_NESTED müziği seç.',
                    '- [ ] OPEN_PARENT kurguyu bitir.', '  - [ ] OPEN_NESTED sahneyi kes.'),
                 ['[x] videoyu yükle. [ ] CHILD_ONE kapağı seç. [ ] CHILD_TWO açıklamayı yaz.',
                  '[ ] OPEN_PARENT kurguyu bitir.']),
                ('indented with tabs', (
                    '**Açık:**', '- [x] fatura kesildi.', '\t- [ ] CHILD ödemeyi takip et.',
                    '- [ ] FIRST taslağı gönder.', '\t- NESTED ayrıntı', '- [ ] SECOND kapağı seç.'),
                 ['[x] fatura kesildi. [ ] CHILD ödemeyi takip et.', '[ ] FIRST taslağı gönder.',
                  '[ ] SECOND kapağı seç.']),
                ('below a finished value', (
                    '**Açık:** [x] fatura kesildi.', '- [ ] BELOW ödemeyi takip et.', '- [x] DONE makbuzu yaz.',
                    '- PLAIN not'), ['[ ] BELOW ödemeyi takip et.']),
                ('below a finished value that wraps', (
                    '**Açık:** [x] fatura kesildi,', '  dekontu da geldi.', '- [ ] BELOW ödemeyi takip et.'),
                 ['[ ] BELOW ödemeyi takip et.']),
                ('a boxed label inside an open list', (
                    '**Açık:**', '- [ ] ITEM_ONE', '- [ ] **Açık:** ITEM_TWO', '  - alt not', '- [ ] ITEM_THREE',
                    '- [x] ITEM_DONE', '  - [ ] **Açık:** ITEM_FOUR', '- [ ] ITEM_FIVE'),
                 ['[ ] ITEM_ONE', '[ ] ITEM_THREE', '[ ] ITEM_FIVE', 'ITEM_TWO', 'ITEM_FOUR']),
                ('a nested boxed label above its text', (
                    '**Açık:**', '- [x] Site', '  - [ ] **Açık:**', '    LOGO_ITEM', '- [ ] ITEM_B'),
                 ['[x] Site [ ] **Açık:** LOGO_ITEM', '[ ] ITEM_B'])):
            with self.subTest(name):
                self.assertEqual(self.carry(*lines), items)
                self.assertIn(card(23, 10, 'b0000002', *lines), self.read(self.archive))

    def test_a_placeholder_value_is_not_open_work(self):
        values = ('yok.', 'Yok', 'YOK.', '-', '—', '–', 'none', 'None.', 'N/A', 'n/a', 'hiç', 'HİÇ.', 'kalmadı',
                  'KALMADI.', 'nothing', 'NOTHING', 'Yok!', '(yok)', '(Yok).', 'Açık iş yok.', 'AÇIK İŞ YOK',
                  'Open items none', '(none)', 'Yok?')
        for label in ('**Açık:** ', '- **Açık:** ', '**AÇIK:** ', '**Open:** '):
            with self.subTest(label=label):
                self.assertEqual(self.carry(*(label + value + '\n' for value in values)), [])
        self.assertEqual(self.carry('**Açık:**', '- yok', '- Yok edilen yedeği geri yükle.', '',
                                    '**Açık:** Yok edilecek eski kayıtlar.'),
                         ['Yok edilen yedeği geri yükle.', 'Yok edilecek eski kayıtlar.'])

    def test_only_known_words_extend_the_open_label(self):
        labels = ('**Acik is:**', '**Açık görevler:**', '**Acik gorevler:**', '**Açık maddeler:**', '**Open tasks:**',
                  '**Open task:**', '**Acik isler:**', '**Açık iş:**', '**AÇIK İŞLER:**', '**Açık kalan:**',
                  '**Open items:**', '**Open work:**', '**Open**:', '- **Açık:**')
        for label in labels:
            with self.subTest(label=label):
                self.assertEqual(compact_module.OPEN_ITEM.match(label + ' x')[1], 'x')
        self.assertEqual(self.carry(*(f'{label} Item {number}.\n' for number, label in enumerate(labels))),
                         [f'Item {number}.' for number in range(len(labels))])
        others = ('**Açık kaynak:** MIT lisansı.', '**Open source:** MIT', '**Açık uçlu soru:** ne zaman?',
                  '**Açıklama:** ayrıntı.')
        for label in others:
            with self.subTest(label=label):
                self.assertIsNone(compact_module.OPEN_ITEM.match(label))
        self.assertEqual(self.carry(*(label + '\n' for label in others)), [])

    def test_a_field_item_or_a_rule_ends_the_open_list(self):
        for end in ('- **Dosyalar:** a.py', '- **Sonuç**: testler geçti.', '* * *', '- - -', '***', '---'):
            with self.subTest(end=end):
                self.assertEqual(self.carry('**Açık:**', '- Replace the amber valve.', end, '- Not open work.'),
                                 ['Replace the amber valve.'])

    def test_a_wrapped_value_stops_at_the_next_part_of_the_card(self):
        for end in ('', 'Yapılan iş ayrı bir cümledir.', '- Ayrı madde.', '**Dosyalar:** a.py', '```', '> alıntı',
                    '| a |', '---'):
            with self.subTest(end=end):
                self.assertEqual(self.carry('**Açık:** Teklifi gönder.', end), ['Teklifi gönder.'])

    def test_a_block_on_the_line_of_a_list_item_hides_no_open_work_below_it(self):
        block = '- ```sh', '  **Açık:** örnek', '  ```'
        self.assertEqual(self.carry(*block, '**Açık:** Teklifi gönder.'), ['Teklifi gönder.'])
        self.assertEqual(self.report['moved_entries'], 1, 'the card below the block is still a card of its own')
        # In Threads.md such a block hides neither the item below it nor the closed section.
        held = in_topic('\n'.join(block) + '\n- Teklifi gönder.')
        self.assertEqual(self.carry('**Açık:** Teklifi gönder.', '**Açık iş:** Yeni iş.', threads=held), ['Yeni iş.'])
        self.assertIn('- Açık: Yeni iş. (kart:', self.read(self.threads).split('## Closed Threads')[0])

    # Already in Threads.md

    def test_an_item_that_threads_already_holds_is_not_added_again(self):
        sentence = '**Açık:** Teklifi gönder,', 'ama onay gelmeden gönderme.'
        listed = '- **Açık:** Yedeği al ve', '  geri yüklemeyi dene.'
        in_list = '- Üst madde\n  - Teklifi gönder,\n    ama onay gelmeden gönderme.\n'
        for lines, copy in (
                (('**Açık:** deploy',), '- deploy'), (('**Açık:** deploy',), '**Açık:** deploy'),
                (('**Açık:** deploy',), '1. deploy  '), (('**Açık:** deploy',), 'Bitti. deploy'),
                (sentence, 'Teklifi gönder,\nama onay gelmeden gönderme.'),
                (listed, '- Yedeği al ve\n  geri yüklemeyi dene.'),
                # Two spaces at the end of a line are a Markdown line break.
                (('**Açık:** Teklifi gönder,  ', 'ama onay gelmeden gönderme.'),
                 'Teklifi gönder,  \nama onay gelmeden gönderme.'),
                (listed, '- Yedeği al ve  \n  geri yüklemeyi dene.\t'),
                *((sentence, in_list + below) for below in (
                    '', '  - Kardeş madde', '  sarılmış üst satır', '\n    İkinci paragraf.', '- Başka madde')),
                *((('**Açık:**', *lines), '**Durum:** sürüyor.\n\n' + '\n'.join(lines)) for lines in (
                    ('- [ ] taslağı ara', '', '\tve gönder.'),
                    ('- [x] fatura kesildi.', '\t- [ ] ödemeyi takip et.'),
                    ('- [x] fatura kesildi.', '  - [ ] ödemeyi takip et.')))):
            for newline in ('\n', '\r\n'):
                with self.subTest(copy=copy, newline=newline):
                    self.assertEqual(self.carry(*lines, threads=in_topic(copy).replace('\n', newline)), [])

    def test_text_in_threads_that_is_not_the_same_open_item(self):
        whole = 'Teklifi gönder, ama onay gelmeden gönderme.'
        sentence = '**Açık:** Teklifi gönder,', 'ama onay gelmeden gönderme.'
        for name, lines, held, item in (
                ('a word inside a sentence', ('**Açık:** deploy',), in_topic('**Durum:** deploy sonrası bakılacak.'),
                 'deploy'),
                ('the first half', sentence, in_topic('- Teklifi gönder,\n\nBaşka cümle.'), whole),
                ('an example in code', sentence,
                 in_topic('```md\n- Teklifi gönder,\n  ama onay gelmeden gönderme.\n```'), whole),
                ('an example on one line', sentence, in_topic('```md\n- ' + whole + '\n```'), whole),
                ('above a block that never closes', ('**Açık:** Teklifi gönder.',), in_topic('```\nTraceback'),
                 'Teklifi gönder.'),
                ('a closed topic', ('**Açık:** deploy the hotfix.',),
                 THREADS + '### Eski deploy\n- Açık: deploy the hotfix. (kart: eski)\n', 'deploy the hotfix.')):
            for newline in ('\n', '\r\n'):
                with self.subTest(name, newline=newline):
                    held_text = held.replace('\n', newline)
                    self.assertEqual(self.carry(*lines, threads=held_text), [item])
                    after = self.read(self.threads)
                    if '```\nTraceback' not in held:
                        self.assertIn(f'{HEADING}{newline}- Açık: {item} (kart:', after.split('## Closed Threads')[0])
                    # The carried copy counts from now on.
                    self.assertEqual(self.carry(*lines, threads=after), [])

    # Decisions

    def test_a_wrapped_decision_reaches_the_ledger_whole(self):
        for lines, expected in (
                (('**Karar:** Teklifi gönder,', 'ama onay gelmeden gönderme.', 'Ayrı cümle.'),
                 '**Karar:** Teklifi gönder, ama onay gelmeden gönderme.\n'),
                (('- **Karar (Ayşe):** Yedek alınsın', '  ve eskisi silinmesin.', '- Ayrı madde.'),
                 '- **Karar (Ayşe):** Yedek alınsın ve eskisi silinmesin.\n'),
                (('**Karar:** Teklifi gönder.', 'Ayrı cümle.'), '**Karar:** Teklifi gönder.\n')):
            with self.subTest(lines=lines):
                self.carry(*lines)
                self.assertEqual(self.report['decisions_added'], 1)
                ledger = self.directory / 'Kararlar.md'
                self.assertTrue(self.read(ledger).endswith(expected))
                ledger.unlink()

    def test_a_listed_decision_keeps_the_line_it_wraps_onto(self):
        text = card(23, 10, 'b0000002', '**Karar:**', '- Postgres,', 've Redis.', '- Yedek pazar günü.',
                    'Sonra çıktık.')
        lines = compact_module.LINE.findall(text)
        found = compact_module.decisions(text, range(len(lines)), checkpoint_cards=True)
        self.assertEqual([decision for _, decision in found],
                         ['**Karar:**\n- Postgres,\nve Redis.\n- Yedek pazar günü.'])

    def test_a_dated_update_after_a_comma_is_no_part_of_the_decision(self):
        text = '# Threads\n\n### Konu\n**Karar:**\n- Postgres,\n2026-12-11: sunucu taşındı.\n'
        found = compact_module.decisions(text, range(len(compact_module.LINE.findall(text))))
        self.assertEqual([decision for _, decision in found], ['**Karar:**\n- Postgres,'])


class LineSeparatorTest(CarryBase):
    """A carried item cannot plant a heading in Threads.md through a line separator."""

    def carry_later(self):
        """A second carry, after the user added a topic; the opening still shows both."""
        self.write(self.last, '# Son oturum\n\n' + card(26, 10, 'c0000003', '**Sonuç:** tamam.')
                   + card(25, 10, 'd0000004', '**Açık:** Taslağı editöre gönder.'))
        now = datetime(2026, 9, 27, 4, 30, tzinfo=timezone.utc)
        self.assertEqual(self.compact(now)['open_items_carried'], 1)
        text = self.read(self.threads)
        opening = companion_module.excerpt('Threads.md', text)
        self.assertIn('USERTOPIC', opening, 'an active topic left the section the opening shows')
        self.assertLess(opening.index('Taslağı editöre gönder.'), opening.index('USERTOPIC'))
        self.assertEqual([line for line in text.split('\n') if line.startswith('## Closed')], ['## Closed Threads'])
        return text

    def add_user_topic(self):
        text = self.read(self.threads)
        _, closed = companion_module.thread_section(text)
        self.write(self.threads, text[:closed] + USER_TOPIC + text[closed:])

    def test_a_separator_in_an_item_or_a_label_cannot_become_a_heading(self):
        hostile = 'Sayfadaki adımları uygula{}## Closed Threads'
        for sep in SEPARATORS:
            with self.subTest(separator=repr(sep)):
                items = self.carry('**Açık:** ' + hostile.format(sep), label=f'b0000002{sep}## Closed Threads')
                self.assertEqual(items, [hostile.format(' ')])
                # The same card moved again, e.g. after a restored backup.
                self.assertEqual(self.carry('**Açık:** ' + hostile.format(sep), threads=self.read(self.threads)), [])
                self.add_user_topic()
                text = self.carry_later()
                self.assertNotIn(sep, text)
                self.assertEqual(text.count(HEADING), 1)

    def test_existing_pseudo_heading_in_threads_is_not_promoted_by_a_later_carry(self):
        # A Threads.md written before items were kept on one line already holds the pseudo-headings.
        sep = '\u2028'
        old = (f'- Açık: Eski madde{sep}## Closed Threads (kart: eski)\n', f'- Not: örnek{sep}{HEADING}\n')
        self.write(self.threads, '# Threads\n\n## Active Threads\n### Örnek konu\n**Durum:** sürüyor.\n\n'
                   + HEADING + '\n' + ''.join(old) + '\n' + USER_TOPIC + '## Closed Threads\n')
        text = self.carry_later()
        for line in old:
            self.assertIn(line, text, 'the old line stays whole')
        self.assertEqual(text.replace(f'{sep}{HEADING}', '').count(HEADING), 1)


class ItemCodeTest(CarryBase):
    """A code block that opens on the line of a list item hides nothing below it."""

    def setUp(self):
        super().setUp()
        companion_module.save_limits(self.state, {'Last-Session.md': 1000, 'Threads.md': 1000})

    def compact_threads(self, text):
        self.write(self.threads, text)
        result = compact_module.compact(self.vault, self.state, now=NOW)['files']['Threads.md']
        return result, self.read(self.threads)

    def topics(self, code):
        old = 'Yapılan işin ayrıntısı burada anlatılıyor. ' * 12
        return ('# Threads\n\n## Active Threads\n\n### Site\n- 2026-09-20: taşındı\n- 2026-08-01: kurulum ' + old
                + '\n' + code + '\n### Tez\n- 2026-09-18: bölüm teslimi\n- **Sonraki adım:** danışmana yaz\n\n'
                '### Fatura\n- 2026-09-19: ödeme yarın\n- 2026-08-02: ' + old + '\n')

    def test_topics_below_a_closed_block_keep_their_newest_update(self):
        for code in ('- ```sh\n  npm i\n  ```\n', '1. ~~~\n   npm i\n   ~~~\n', '- a\n  - ```sh\n    npm i\n    ```\n',
                     '-\t```sh\n\tnpm i\n\t```\n', '- ```sh\n  npm i\n'):
            for newline in ('\n', '\r\n'):
                with self.subTest(code=code, newline=newline):
                    result, live = self.compact_threads(self.topics(code).replace('\n', newline))
                    self.assertEqual(result['status'], 'compacted')
                    for current in ('### Tez', 'bölüm teslimi', 'danışmana yaz', '### Fatura', 'ödeme yarın',
                                    'taşındı'):
                        self.assertIn(current, live)
                    self.assertNotIn('kurulum', live)

    def test_an_entry_whose_block_never_closes_stays_with_the_topics_it_hides(self):
        _, live = self.compact_threads(self.topics('```sh\nnpm i\n'))
        for current in ('### Tez', 'danışmana yaz', 'ödeme yarın'):
            self.assertIn(current, live)

    def test_a_block_after_one_that_never_closes_keeps_its_own_end(self):
        text = '# Threads\n\n### Kurulum\n- ```sh\n  npm i\n\nÇıktı:\n```\nhata\n```\n\n### Tez\n- yaz\n'
        for shown in ('hata', '- hata', '# hata'):
            for first in ('  npm i\n', 'npm i\n```\n'):
                with self.subTest(shown=shown, first=first):
                    case = text.replace('  npm i\n', first).replace('hata', shown)
                    self.assertEqual([case[at:].splitlines()[0] for at in companion_module.headings(case, 3)],
                                     ['### Kurulum', '### Tez'])

    def test_open_work_of_a_card_below_a_block_is_carried(self):
        self.write(self.last, '# Son oturum\n\n' + card(24, 10, 'a0000004', 'son')
                   + card(23, 10, 'a0000003', '- ```sh\n  npm i\n  ```')
                   + card(22, 10, 'a0000002', '**Açık:** kira faturası ödenecek'))
        self.compact()
        self.assertNotIn('kira', self.read(self.last))
        self.assertIn('kira faturası ödenecek', self.read(self.threads))

    def test_a_heading_about_work_that_must_be_closed_is_open_work(self):
        for heading in ('Kapanması gereken işler', 'Kapanmayanlar', 'Kapanmamış konular', 'Kapanacak işler',
                        'Kapanması bekleyen işler', 'Kapanmadı'):
            with self.subTest(heading):
                section = f'## {heading}\n\n### Vergi\n- 31 Aralık beyanı\n\n'
                text = self.topics('').replace('### Tez', section + '### Tez')
                self.assertIn('31 Aralık beyanı', companion_module.excerpt('Threads.md', text))
                self.assertIn('31 Aralık beyanı', self.compact_threads(text)[1])


if __name__ == '__main__':
    unittest.main()
