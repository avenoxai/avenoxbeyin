"""`recap` including local dates (#149, #229)."""
from datetime import date, datetime, timedelta, timezone, tzinfo
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import patch

from v3_product_test import InstalledVault, load_script
from v3_in_process import beyin_here, run_here
from v3_package_helpers import ROOT, run_python, snapshot

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

from beyin_v3 import MemoryStore
import beyin_v3_projections as projections
import beyin_v3_recap as recap

entry = load_script(ROOT / 'scripts/beyin_entry.py')
UTC = timezone.utc
PLUS3 = timezone(timedelta(hours=3))
DAY = date(2026, 9, 24)
STAMPS = {
    'prev-2359': '2026-09-23T20:59:00+00:00',   # 23 Sep 23:59 local
    'own-offset': '2026-09-24T00:30:00+03:00',  # 24 Sep 00:30 local, written with its own offset
    'day-0001': '2026-09-23T21:01:00+00:00',    # 24 Sep 00:01 local
    'day-noon': '2026-09-24T09:00:00+00:00',    # 24 Sep 12:00 local
    'day-2359': '2026-09-24T20:59:00+00:00',    # 24 Sep 23:59 local
    'next-0001': '2026-09-24T21:01:00+00:00',   # 25 Sep 00:01 local
}
TURKISH = 'Öğle: İstanbul ışığı, Şirket çağrısı'
COMPANION = '🔮 850-Companion'
DONE, PENDING, ATTENTION = 'Bugün yapılanlar', 'Bekleyenler', 'Sizden beklenen'
FORBIDDEN_JARGON = ('refs_withheld undated_omitted stale_count recent_missing_receipts open_tasks dead-weight '
                    'missing_source_omitted summary_withheld source_sync view_conflicts over_limit due_at').split()

def write_receipt(vault, event_id, summary, refs, created_at, session=None, harness='codex', visibility='internal'):
    metadata = {'kind': 'receipt', 'event_id': event_id, 'harness': harness, 'refs': refs,
                'visibility': visibility, 'created_at': created_at}
    if session is not None:
        metadata['session'] = session
    path = vault / 'receipts' / (hashlib.sha256(event_id.encode('utf-8')).hexdigest() + '.md')
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(('---\n' + json.dumps(metadata, ensure_ascii=False, indent=2) + '\n---\n' + summary + '\n').encode())
    return path

class ClockChange(tzinfo):
    SWITCH = datetime(2026, 3, 29, 1, 0)

    def fromutc(self, moment):
        naive = moment.replace(tzinfo=None)
        return (naive + timedelta(hours=2 if naive >= self.SWITCH else 1)).replace(tzinfo=self)

    def utcoffset(self, moment):
        return timedelta(hours=2 if moment.replace(tzinfo=None) >= datetime(2026, 3, 29, 3, 0) else 1)

    def dst(self, moment):
        return self.utcoffset(moment) - timedelta(hours=1)

    def tzname(self, moment):
        return 'CLK'

class ProjectionCase(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE receipts(id TEXT PRIMARY KEY, payload TEXT NOT NULL)')

    def add(self, ident, stamp, summary=None):
        self.db.execute('INSERT INTO receipts VALUES (?,?)', (ident, json.dumps(
            {'event_id': ident, 'created_at': stamp, 'summary': summary or ident, 'refs': ['notes/source.md']})))

    def names(self, result):
        return [item['summary'] for item in result['items']]

class RecentReceiptsTest(ProjectionCase):
    def test_utc_window_order_limit_and_source(self):
        self.add('old', '2026-09-18T23:59:59+00:00', 'Older outcome')
        self.add('first', '2026-09-19T10:00:00+00:00', 'First outcome')
        self.add('latest', '2026-09-25T00:10:00+02:00', 'Previous UTC day')
        self.add('newest', '2026-09-25T12:00:00Z', 'Newest outcome')
        result = projections.recent_receipts(self.db, days=7, limit=2, today=date(2026, 9, 25))
        self.assertEqual((result['from'], result['through']), ('2026-09-19', '2026-09-25'))
        self.assertEqual(result['total'], 3)
        self.assertEqual([item['summary'] for item in result['items']], ['Newest outcome', 'Previous UTC day'])
        self.assertTrue(result['truncated'])
        self.assertTrue(result['items'][0]['source'].startswith('receipts/'))
        self.assertEqual(result['items'][0]['refs'], ['notes/source.md'])

    def test_legacy_missing_timestamp_is_explicitly_omitted(self):
        self.db.execute('INSERT INTO receipts VALUES (?,?)',
                        ('legacy', json.dumps({'event_id': 'legacy', 'summary': 'Old format'})))
        result = projections.recent_receipts(self.db, today=date(2026, 9, 25))
        self.assertEqual((result['items'], result['undated_omitted']), ([], 1))
        self.assertIn('not independently verified', result['meaning'])
        self.assertIn('tarihsiz', entry.human_result(result, 'recap'))

    def test_invalid_bounds_rejected(self):
        for days, limit in ((0, 20), (367, 20), (7, 0), (7, 101)):
            with self.subTest(days=days, limit=limit), self.assertRaises(ValueError):
                projections.recent_receipts(self.db, days=days, limit=limit)

    def test_human_output_neutralizes_terminal_controls(self):
        result = {'from': '2026-09-25', 'through': '2026-09-25', 'items': [{
            'created_at': '2026-09-25T12:00:00+00:00', 'source': 'receipts/x.md',
            'summary': 'ilk\n\x1b[2J\x1b]52;c;ZWNobw==\x07‮ters Şirket',
            'refs': ['notes/\x1b[31mref.md'], 'refs_withheld': {'private': 1, 'missing': 0}}],
            'truncated': False, 'undated_omitted': 0}
        text = entry.human_result(result, 'recap')
        self.assertFalse(any(ch in text for ch in '\x1b\x07‮'))
        self.assertIn('ilk / ?[2J', text)
        self.assertIn('Şirket', text)
        self.assertIn('özel kaynak bağlantısı gizlendi', text)

class RecapRangeProjectionTest(ProjectionCase):
    def setUp(self):
        super().setUp()
        for ident, stamp in STAMPS.items():
            self.add(ident, stamp)

    def recap(self, zone=PLUS3, **bounds):
        with patch.object(projections, '_local_zone', lambda: zone):
            return projections.recent_receipts(self.db, limit=100, **bounds)

    def test_one_date_in_both_bounds_is_that_local_day_through_its_last_minute(self):
        result = self.recap(since=DAY, until=DAY)
        self.assertEqual(self.names(result), ['day-2359', 'day-noon', 'own-offset', 'day-0001'])
        self.assertEqual((result['from'], result['through'], result['timezone']), ('2026-09-24', '2026-09-24', 'local'))
        self.assertEqual({item['day'] for item in result['items']}, {'2026-09-24'})
        self.assertEqual(result['items'][-1]['created_at'], '2026-09-23T21:01:00+00:00')
        self.assertEqual(self.names(self.recap(zone=UTC, since=DAY, until=DAY)), ['next-0001', 'day-2359', 'day-noon'])

    def test_offset_and_fractional_bounds_end_on_the_local_day(self):
        cli = load_script(ROOT / 'scripts/beyin_v3.py')
        for stamp in ('2026-09-25T02:31+05:30', '2026-09-24T21:01:00.000000Z'):
            instant = cli.recap_bound(stamp)
            self.assertEqual(instant.isoformat(), STAMPS['next-0001'])
            self.assertEqual(self.recap(until=instant)['through'], '2026-09-25')

    def test_since_alone_ends_with_today(self):
        self.add('tomorrow', '2026-09-25T21:01:00+00:00')  # 26 Sep 00:01 local
        with patch.object(projections, '_local_zone', lambda: PLUS3):
            result = projections.recent_receipts(self.db, since=date(2026, 9, 25), today=date(2026, 9, 25))
        self.assertEqual(self.names(result), ['next-0001'])
        self.assertEqual((result['from'], result['through']), ('2026-09-25', '2026-09-25'))

    def test_a_day_with_a_clock_change_is_still_one_whole_day(self):
        # Local 29 March runs from 28 March 23:00 UTC to 29 March 22:00 UTC: 23 hours. A window built
        # as "midnight plus 24 hours" would run an hour into 30 March and take 'next' with it.
        for ident, stamp in (('before', '2026-03-28T22:59:00+00:00'), ('first', '2026-03-28T23:01:00+00:00'),
                             ('after-gap', '2026-03-29T01:30:00+00:00'), ('last', '2026-03-29T21:59:00+00:00'),
                             ('next', '2026-03-29T22:01:00+00:00')):
            self.add(ident, stamp)
        day = date(2026, 3, 29)
        result = self.recap(zone=ClockChange(), since=day, until=day)
        self.assertEqual(self.names(result), ['last', 'after-gap', 'first'])
        for beside, names in ((date(2026, 3, 30), ['next']), (date(2026, 3, 28), ['before'])):
            self.assertEqual(self.names(self.recap(zone=ClockChange(), since=beside, until=beside)), names)

    def test_stamp_with_no_local_day_is_counted_never_given_an_invented_day(self):
        self.add('edge', '0001-01-01T00:00:00+00:00')  # one day west of UTC it has no calendar date
        result = self.recap(zone=timezone(timedelta(hours=-5)), until=DAY)
        self.assertNotIn('edge', self.names(result))
        self.assertEqual(result['undated_omitted'], 1)
        self.assertEqual(self.recap(until=DAY)['undated_omitted'], 0)  # east of UTC the same instant has a day

class InstalledRecapRangeTest(InstalledVault):
    FILES = {'notes/source.md': '# Source\n'}

    def setUp(self):
        super().setUp()
        # UTC+3 crosses a date boundary on POSIX. Windows uses the local zone.
        if hasattr(time, 'tzset'):
            self.env['TZ'] = 'RCP-3'
        self.stamps = {}
        for name, offset, hour, minute in [('prev-2359', -1, 23, 59), ('day-0001', 0, 0, 1), (TURKISH, 0, 12, 0),
                                           ('day-2359', 0, 23, 59), ('next-0001', 1, 0, 1)]:
            zone = PLUS3 if hasattr(time, 'tzset') else None
            wall = datetime(2026, 9, 24 + offset, hour, minute, tzinfo=zone)
            stamp = self.stamps[name] = wall.astimezone(UTC).isoformat()
            write_receipt(self.vault, 'range-' + name, name, ['notes/source.md'], stamp)

    def recap(self, *args, run=run_here):
        tzset = getattr(time, 'tzset', None)
        try:
            options = {'prepare': tzset} if run is run_here else {}
            return run(self.vault / 'beyin.py', ['recap', *args], self.vault, self.env, **options)
        finally:
            if tzset:
                tzset()

    def result(self, *args, **options):
        return json.loads(self.done(self.recap(*args, '--json', **options)).stdout)

    def test_local_day_matches_the_daily_file(self):
        args = '--since', DAY, '--until', DAY
        result = self.result(*args, run=run_python)
        expected = ['day-2359', TURKISH, 'day-0001']
        self.assertEqual([item['summary'] for item in result['items']], expected)
        self.assertEqual([item['created_at'] for item in result['items']], [self.stamps[name] for name in expected])
        view = (self.vault / 'daily/v3/2026-09-24.md').read_text(encoding='utf-8')
        self.assertEqual({name for name, stamp in self.stamps.items() if '## ' + stamp in view}, set(expected))
        lines = self.done(self.recap(*args, '--human')).stdout.decode().splitlines()
        self.assertIn('yerel gün', lines[0])
        self.assertEqual([line for line in lines if line[:4] == '2026'], ['2026-09-24  ' + name for name in expected])

    def test_open_and_inclusive_bounds(self):
        noon = datetime.fromisoformat(self.stamps[TURKISH])
        since = noon.astimezone(timezone(timedelta(hours=-5))).isoformat()
        until = self.stamps['next-0001'].replace('+00:00', 'Z')
        after = (noon + timedelta(seconds=1)).isoformat()
        for args, expected in [(('--until', '2026-09-23'), ['prev-2359']), (('--since', '2026-09-25'), ['next-0001']),
            (('--since', since, '--until', until), ['next-0001', 'day-2359', TURKISH]),
            (('--since', since, '--until', since), [TURKISH]),
            (('--since', after, '--until', DAY), ['day-2359']), (('--since', DAY, '--until', since), [TURKISH, 'day-0001']),
        ]:
            result = self.result(*args)
            self.assertEqual([r['summary'] for r in result['items']], expected, args)
            if args[0] == '--until':
                self.assertIsNone(result['from'])
        self.assertIn('başlangıç sınırı yok', self.done(self.recap('--until', DAY, '--human')).stdout.decode())

    def test_usage_errors_exit_2_on_stderr_with_empty_stdout_and_touch_nothing(self):
        cases = [('--since', '2026-W39-4'), ('--since', '２０２６-09-24'), ('--since', '20260924'),
            ('--since', '2026-09-24 12:00:00+03:00'),
            ('--since', '2026-09-24T12:00:00+0300'), ('--until', '0001-01-01T00:00:00+14:00'),
            ('--since', 'nonsense', '--json'), ('--until', '2026-02-30', '--human'),
            ('--since', '2026-09-24T12:00:00', '--json'), ('--until', '2026-09-24T00:15:00+02:60', '--json'),
            ('--days', 3, '--since', DAY, '--human'), ('--days', 3, '--until', DAY, '--json'),
            ('--since', '2026-09-25', '--until', DAY), ('--since', '2026-09-26T12:00Z', '--until', DAY),
            ('--since', DAY, '--until', '2026-09-22T12:00Z'),
            ('--since', '2026-09-24T09:00Z', '--until', '2026-09-24T08:00Z'),]
        before = snapshot(self.vault), snapshot(self.state)
        for number, args in enumerate(cases):
            with self.subTest(args=args):
                done = self.recap(*args, run=run_python if not number else run_here)
                self.assertEqual((done.returncode, done.stdout), (2, b''), done.stderr)
                if args[0] == '--days':
                    error = '--days: not allowed with argument --since/--until'
                elif '--until' in args[2:]:
                    error = '--since: must not be after --until'
                else:
                    error = f'{args[0]}: invalid date format: {args[1]!r}'
                self.assertIn(error.encode(), done.stderr)
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

class ThreadNextsNfdTest(unittest.TestCase):
    def test_nfd_open_and_carried_items_are_collected(self):
        # macOS tools can store Turkish letters decomposed.
        for heading, line, found in (
                ('Görev Özeti', '- **Açık iş:** Örnek çıktı kontrolü\n', {'topic': 'Görev Özeti', 'open': True}),
                ("Last-Session'dan taşınan açık işler", '- **Açık iş:** Çözüm doğrulama (kart: 2026-12-25)\n',
                 {'next': 'Çözüm doğrulama', 'carried': True})):
            with self.subTest(heading=heading), tempfile.TemporaryDirectory() as tmp:
                vault, state = Path(tmp).resolve() / 'kasa-Şule', Path(tmp).resolve() / 'state'
                (vault / 'Companion').mkdir(parents=True)
                state.mkdir()
                (vault / 'Companion/Core.md').write_text('# Core\n', encoding='utf-8')
                (vault / 'Companion/Threads.md').write_text(
                    unicodedata.normalize('NFD', f'### {heading}\n{line}'), encoding='utf-8')
                items, unavailable = recap._collect_thread_nexts(vault, state)
                self.assertFalse(unavailable)
                self.assertEqual(len(items), 1)
                for key, value in found.items():
                    shown = items[0].get(key)
                    self.assertEqual(unicodedata.normalize('NFC', shown) if isinstance(shown, str) else shown, value)

class DailySummaryTest(InstalledVault):
    # #970 through an installed vault.
    def setUp(self):
        super().setUp()
        self.now = datetime.now().astimezone()

    def human(self, *flags, **options):
        text = self.output('recap', '--human', *flags, **options)
        for term in FORBIDDEN_JARGON:
            self.assertNotIn(term, text)
        return text

    def section(self, text, heading):
        following = {DONE: PENDING, PENDING: ATTENTION}.get(heading)
        rest = text[text.index(heading) + len(heading):]
        return rest[:rest.index(following)] if following else rest

    def pending(self, threads):
        self.seed(COMPANION + '/Threads.md', threads)
        return self.section(self.human(), PENDING)

    def task(self, title, *fields, status='active', body='Gövde.', folder='tasks'):
        name = hashlib.sha256(title.encode('utf-8')).hexdigest()[:12]
        self.seed(f'{folder}/{name}.md', '\n'.join(
            ['---', 'kind: task', 'title: ' + title, 'status: ' + status, *fields, '---', body, '']))

    def receipt(self, event_id, summary, refs, stamp=None, **fields):
        return write_receipt(self.vault, event_id, summary, refs, (stamp or self.now).isoformat(), **fields)

    def test_a_recorded_receipt_comes_back_without_private_and_missing_sources(self):
        self.seed('notes/source.md', 'Source evidence.\n')
        self.seed('notes/diary.md', '---\nvisibility: private\n---\nPrivate.\n')
        for ident, refs in (('plain', ['notes/source.md']), ('kept', ['notes/source.md', 'notes/diary.md']),
                            ('dropped', ['notes/source.md'])):
            saved = self.output('receipt', '--harness', 'codex', '--event-id', ident, '--summary', 'Outcome ' + ident,
                                *(arg for ref in refs for arg in ('--ref', ref)))
        (self.vault / json.loads(saved)['source']).rename(self.vault.parent / 'dropped.md')
        shown = self.output('recap', '--days', '1', '--json')
        result = json.loads(shown)
        self.assertEqual((result['total'], result['missing_source_omitted'], result['truncated']), (2, 1, False))
        withheld, plain = result['items']
        self.assertEqual((plain['summary'], plain['refs']), ('Outcome plain', ['notes/source.md']))
        self.assertEqual((withheld['summary'], withheld['refs']), (projections.WITHHELD_SUMMARY, ['notes/source.md']))
        self.assertIs(withheld['summary_withheld'], True)
        self.assertEqual(withheld['refs_withheld'], {'private': 1, 'missing': 0})
        self.assertNotIn('diary', shown)
        self.assertNotIn('Outcome kept', shown)

    def test_three_plain_turkish_headings(self):
        self.seed('notes/rapor.md', '# Rapor\n\nHaftalık rapor taslağı.\n')
        self.seed('notes/plan.md', '# Plan\n\nQ4 hedefleri.\n')
        self.seed('notes/bozuk-not.md', '---\nrevision: invalid\n---\nBozuk not metni.\n')
        self.seed('notes/Sezon.md', '# Sezon\n\nBirinci sezon.\n')
        self.seed('notes/Sezon 2.md', '# Sezon 2\n\nİkinci sezon.\n')
        self.receipt('ev-sess-1', 'Rapor taslağı güncellendi', ['notes/rapor.md'],
                     self.now.replace(hour=0, minute=0, second=0), session='sess-alpha')
        self.receipt('ev-sess-2', 'Plan hedefleri netleştirildi', ['notes/plan.md'], session='sess-beta')
        task = dict(id='task-teklif-1', title='Teklif dosyasını gönder', kind='task', revision=1,
                    status='active', owner='kullanici', visibility='internal')
        request = dict(source='tasks/teklif.md', text='Teklifi kontrol et.', metadata=task)
        self.output('task-create', '--file', self.seed('task.json', json.dumps(request)), process=True)

        text = self.human(process=True)
        finished = self.section(text, DONE)
        for wanted in ('Rapor taslağı güncellendi', 'notes/rapor.md', 'Plan hedefleri netleştirildi', 'notes/plan.md'):
            self.assertIn(wanted, finished)
        self.assertNotIn(' / (', finished)
        self.assertIn('Teklif dosyasını gönder', self.section(text, PENDING))
        self.assertIn('notes/bozuk-not.md', self.section(text, ATTENTION))
        self.assertNotIn('Sezon 2.md', self.section(text, ATTENTION))
        self.assertNotIn('Bozuk not metni', text)

    def test_empty_vault_has_a_calm_sentence_below_each_heading(self):
        text = self.human()
        for heading in (DONE, PENDING, ATTENTION):
            self.assertTrue(self.section(text, heading).strip(), heading)
        self.assertNotIn('Dosya uzunluklarının tamamı kontrol edilemedi.', text)  # nothing was left unchecked (#1243)

    def test_same_session_receipts_grouped_and_evidence_status_privacy_safe(self):
        self.seed('notes/acik.md', '# Açık\n\nAçık kayıt.\n')
        self.seed('notes/gizli.md', '---\nvisibility: private\n---\nGizli içerik.\n')
        noon = self.now.replace(hour=12, minute=30)
        for event, summary, ref, minutes, session in (('ev-g1', 'İlk adım tamamlandı', 'notes/acik.md', 10, 'sess-same'),
                ('ev-g2', 'İkinci adım eklendi', 'notes/acik.md', 2, 'sess-same'),
                ('ev-priv', 'Gizli özet sızmamalı', 'notes/gizli.md', 1, 'sess-priv'),
                ('ev-miss', 'Silinmiş kaynakla iş', 'notes/artik-yok.md', 0, 'sess-miss')):
            self.receipt(event, summary, [ref], noon - timedelta(minutes=minutes), session=session)
        text = self.human()
        finished = self.section(text, DONE)
        bullets = [line for line in finished.splitlines() if line.strip().startswith('- ')]
        self.assertEqual(len(bullets), 3, finished)  # one line for each session
        merged = next(line for line in bullets if 'İlk adım tamamlandı' in line)
        self.assertIn('İkinci adım eklendi', merged)
        for hidden in ('Gizli özet sızmamalı', 'notes/gizli.md', 'Summary withheld'):
            self.assertNotIn(hidden, text)
        self.assertIn('özel kaynak', finished.lower())
        self.assertIn('bulunamıyor', finished.lower())

    def test_same_session_reports_exact_count_when_multiple_receipts_are_withheld(self):
        self.seed('notes/acik.md', '# Açık\n\nAçık kayıt.\n')
        self.seed('notes/gizli.md', '---\nvisibility: private\n---\nGizli içerik.\n')
        noon = self.now.replace(hour=12, minute=30)
        self.receipt('m-open', 'Çoklu oturum işi', ['notes/acik.md'], noon - timedelta(minutes=10), session='sess-multi')
        self.receipt('m-priv-1', 'Gizli 1', ['notes/gizli.md'], noon - timedelta(minutes=9), session='sess-multi')
        self.receipt('m-priv-2', 'Gizli 2', ['notes/gizli.md'], noon - timedelta(minutes=8), session='sess-multi')
        self.receipt('s-open', 'Tekli oturum işi', ['notes/acik.md'], noon - timedelta(minutes=5), session='sess-single')
        self.receipt('s-priv-1', 'Gizli 3', ['notes/gizli.md'], noon - timedelta(minutes=4), session='sess-single')
        finished = self.section(self.human(), DONE)
        lines = [line for line in finished.splitlines() if line.strip().startswith('- ')]
        multi = next(line for line in lines if 'Çoklu oturum işi' in line)
        single = next(line for line in lines if 'Tekli oturum işi' in line)
        self.assertIn('ayrıca 2 kayıt gizlendi', multi)
        self.assertNotIn('ayrıca bir kayıt gizlendi', multi)
        self.assertIn('ayrıca bir kayıt gizlendi', single)

    def test_threads_next_inbox_over_limit_and_overdue_task(self):
        self.seed(COMPANION + '/Threads.md', '# Threads\n\n## Active Threads\n### Bütçe Planlaması\n**Status:** Aktif\n'
                  '**Next:** Yönetici onayını al ve tabloyu paylaş\n\n'
                  '```markdown\n### Fenced Example\n**Next:** Bu örnek satır görünmemeli\n```\n\n'
                  '## Closed Threads\n### Eski Konu\n**Next:** Kapalı konu görünmemeli\n')
        self.seed(COMPANION + '/Last-Session.md', '# Last Session\n\n' + 'Uzun oturum kartı metni. ' * 200 + '\n')
        self.seed('inbox/ham-fikir.md', '# Ham fikir\n\nSonra işlenecek.\n')
        self.seed('inbox/islenmis.md', '---\ntur: yakala\ndurum: islendi\n---\nİşlenmiş kaynak.\n')
        self.seed('inbox/private.md', '---\nvisibility: private\n---\nPrivate')
        self.seed('inbox/Müşteriler/one.md', 'Sensitive')
        self.task('Fatura ödemesini tamamla', 'id: task-overdue-1', 'due_at: 2020-01-15', 'revision: 1',
                  'visibility: internal')
        self.task('Kapalı eski görev', 'id: task-closed-1', 'due_at: 2020-01-10', 'revision: 1',
                  'visibility: internal', status='done')
        text = self.human()
        pending, attention = self.section(text, PENDING), self.section(text, ATTENTION)
        for wanted in ('Bütçe Planlaması', 'Yönetici onayını al ve tabloyu paylaş', '1 not'):
            self.assertIn(wanted, pending)
        for wanted in ('Last-Session.md', 'karakter', 'Fatura ödemesini tamamla', '2020-01-15'):
            self.assertIn(wanted, attention)
        for hidden in ('Bu örnek satır görünmemeli', 'Kapalı konu görünmemeli', 'Kapalı eski görev'):
            self.assertNotIn(hidden, text)

    def test_the_form_of_a_task_is_no_open_task(self):
        self.task('KALIP', folder='📋 Templates')
        self.task('Fatura', 'due_at: 2020-01-01', folder='📋 Templates')
        self.task('Teklif', folder='Projeler/Şablonlar')
        text = self.human()
        self.assertNotIn('KALIP', text)
        for kept in ('Fatura', 'Teklif'):
            self.assertIn(kept, text)

    def test_a_later_open_status_supersedes_the_old_body_closure(self):
        self.task('Geçiş', 'due_at: 2020-01-01', body='Status: done\n**Status:** active')
        self.task('İnceleme', status='waiting', body='Status: Bitti\nStatus: Bekliyor')
        self.task('Ödeme', body='Status: waiting\nStatus: done')
        self.task('Teslim', body='Status: done\n```yaml\nStatus: active\n```')
        self.task('Kapanış', status='done', body='Status: active')
        text = self.human()
        self.assertIn('"Geçiş" görevinin son tarihi 2020-01-01 idi', self.section(text, ATTENTION))
        self.assertIn('"İnceleme"', self.section(text, PENDING))
        for closed in ('Ödeme', 'Teslim', 'Kapanış'):
            self.assertNotIn(closed, text)

    def test_the_map_moc_writes_into_a_task_folder_is_no_open_task(self):
        for folder in ('tasks', 'Görevler'):
            self.task(folder + ' kira', 'updated: 2026-12-20', folder=folder)
        # The reader's own task keeps its place, whatever its name.
        self.seed('Görevler/Harita/MOC.md', '---\nkind: task\ntitle: Haritayı düzenle\nstatus: active\n'
                                            'updated: 2026-12-20\n---\nGövde.\n')
        for args in (['--folder', 'tasks'], ['--folder', 'Görevler', '--file', 'Liste.md']):
            self.output('moc', *args)
        pending = self.section(self.human(), PENDING)
        self.assertEqual(sorted(re.findall(r'Açık görev: "([^"]+)"', pending)),
                         ['Görevler kira', 'Haritayı düzenle', 'tasks kira'])
        tasks = json.loads(self.output('triage'))['tasks']
        self.assertEqual((tasks['open_count'], tasks['undated_tasks']), (3, []))

    def test_a_due_date_that_is_no_date_is_named_instead_of_ignored(self):
        self.task('Aidat', 'due_at: 24.12.2020')
        self.assertIn('geciken görevler aşağıda', self.section(self.human(), PENDING))
        for title, field in (('Kira öde', 'due_at: 24.13.2020'), ('Dişçiyi ara', 'due: 24 Aralık 2020'),
                             ('Balkonu boya', 'due_at: yakında'), ('Rafı tak', 'due_at:'),
                             ('Şablon', 'due_at: "{{date:YYYY-MM-DD}}"'), ('Pasaport', 'due_at: 2999-01-31'),
                             ('Vize', 'due_at: <% tp.date.now("YYYY-MM-DD", 7) %>'), ('Sigorta', 'due: 24.12.2020')):
            self.task(title, field)
        attention = self.section(self.human(), ATTENTION)
        self.assertIn('"Kira öde" görevinin son tarihi okunamıyor (24.13.2020)', attention)
        self.assertIn('"Dişçiyi ara" görevinin son tarihi okunamıyor (24 Aralık 2020)', attention)
        self.assertEqual(attention.count('okunamıyor'), 2, attention)
        self.assertNotIn('bir sorun görünmüyor', attention)
        for title in ('Aidat', 'Sigorta'):  # a day-first date is read
            self.assertIn(f'"{title}" görevinin son tarihi 2020-12-24 idi', attention)

    def test_a_key_in_the_title_of_a_task_is_masked_as_in_context(self):
        key = 'gh' + 'p_' + 'A1b2' * 9
        self.output('preferences', '--secret-filter', 'on')
        self.task('Kira ' + key, 'due_at: 2020-01-15')
        self.seed('tasks/modem.md', '---\nkind: task\nstatus: active\n---\n# Modem ' + key + '\n')
        text = self.human()
        self.assertNotIn(key, text)
        self.assertIn('"Modem [REDACTED]"', self.section(text, PENDING))
        self.assertIn('"Kira [REDACTED]" görevinin son tarihi', self.section(text, ATTENTION))

    def test_tasks_of_one_day_follow_the_turkish_alphabet(self):
        words = ['Ada', 'Çilek', 'Demir', 'Işık', 'İzmir', 'Öneri', 'Zeytin']
        for due in ('2020-01-15', '2999-01-15'):
            for word in reversed(words):
                self.task(f'{word} {due[:4]}', 'due_at: ' + due, 'revision: 1')
        text = self.human()
        store = MemoryStore(self.state, self.vault, read_only=True)
        self.addCleanup(store.close)
        with store._connect() as db:
            report = recap.collect_daily_summary(self.vault, self.state, store, db, {}, None,
                                                 recap.source_filter(self.vault, self.state), today=date(2020, 1, 15))
        self.assertEqual(sum(t['due_today'] for t in report['open_tasks']), len(words))
        for year in ('2020', '2999'):
            self.assertEqual(re.findall(r'"(\w+) ' + year + '"', text), words, year)

    def test_unavailable_thread_source_does_not_report_empty_pending_work(self):
        (self.state / 'companion-bootstrap.json').write_text('{broken', encoding='utf-8')
        pending = self.section(self.human(), PENDING)
        self.assertIn('Açık konular kontrol edilemedi.', pending)
        self.assertNotIn('bir açık konu, görev ya da gelen kutusu notu görünmüyor', pending)

    def test_days_n_flag_and_json_backward_compatibility(self):
        self.seed('notes/kaynak.md', '# Kaynak\n\nMetin.\n')
        self.receipt('ev-old', 'Üç gün önceki çalışma', ['notes/kaynak.md'], self.now - timedelta(days=3))
        self.receipt('ev-now', 'Bugünkü çalışma', ['notes/kaynak.md'])
        today = self.human()
        self.assertIn('Bugünkü çalışma', self.section(today, DONE))
        self.assertNotIn('Üç gün önceki çalışma', today)
        five_days = self.human('--days', '5')
        for wanted in ('Son 5 günde yapılanlar', 'Bugünkü çalışma', 'Üç gün önceki çalışma'):
            self.assertIn(wanted, five_days)
        direct = run_here(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, '--json',
                                                        'recap', '--human'], self.vault, self.env)
        self.assertEqual(direct.returncode, 0, direct.stderr)
        for output in (self.output('recap'), self.output('recap', '--json'), direct.stdout):
            payload = json.loads(output)
            self.assertEqual((payload['status'], payload['timezone'], payload['total']), ('ok', 'UTC', 2))
            self.assertNotIn('daily_summary', payload)
            self.assertEqual(sorted(payload['items'][0]), ['created_at', 'refs', 'source', 'summary'])

    def test_write_is_rejected_before_touching_notes(self):
        daily = self.vault / 'daily' / f'{datetime.now().date()}.md'
        daily.parent.mkdir()
        daily.write_bytes(b'# Before\r\n<!-- beyin-recap:start -->\nPersonal text\n<!-- beyin-recap:end -->\n# After')
        before = snapshot(self.vault), snapshot(self.state)
        for flags in ([], ['--human'], ['--json'], ['--human', '--json']):
            with self.subTest(flags=flags):
                result = beyin_here(self.vault, self.env, 'recap', *flags, '--write')
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(b'--write', result.stderr)
                self.assertEqual(result.stdout, b'')
                self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    def test_display_leaves_flat_vault_intact_and_defers_journal_replay(self):
        self.output('preferences', '--daily-layout', 'flat')
        self.seed('notes/visible.md', 'Visible')
        self.receipt('new', 'Public work', ['notes/visible.md'])
        self.seed('daily/2020-01-01.md', 'My own daily note.')
        self.receipt('authored', 'Authored work', ['daily/2020-01-01.md'])
        # A reference to a managed view also exercises durable quarantine markers.
        self.receipt('derived', 'Derived work', ['daily/v3/2026-01-01.md'])
        before = snapshot(self.vault)
        text = self.human(env=dict(self.env, BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1'))
        self.assertIn('Public work', text)
        self.assertIn('Authored work', text)
        self.assertNotIn('Derived work', text)
        self.assertEqual(snapshot(self.vault), before)
        journal = self.state / 'markdown-journal/pending.json'
        journal.write_text(json.dumps({'source': 'notes/new.md', 'old_hash': None,
                                       'kind': 'note', 'content': 'User draft'}), encoding='utf-8')
        result = beyin_here(self.vault, self.env, 'recap', '--human')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'sync', result.stderr)
        self.assertEqual(snapshot(self.vault), before)
        self.assertTrue(journal.is_file())
        self.output('sync')
        self.assertEqual((self.vault / 'notes/new.md').read_bytes(), b'User draft')
        self.assertTrue((self.vault / 'daily' / f'{datetime.now().date()}.md').exists())

    def test_an_ascii_terminal_and_control_characters(self):
        self.seed('notes/kaynak.md', '# Kaynak\n\nMetin.\n')
        self.receipt('ev-ctrl', 'Öz\x1b[31met\x07\u202e Şirket', ['notes/kaynak.md'])
        done = run_python(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, 'recap', '--human'],
                          self.vault, dict(self.env, PYTHONIOENCODING='ascii:strict'))
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        shown = done.stdout.decode('ascii')
        for wanted in ('Bugun yapilanlar', 'Bekleyenler', 'Sizden beklenen'):
            self.assertIn(wanted, shown)
        self.assertNotIn('\x1b', shown)
        self.assertNotIn('\x07', shown)
        text = self.human()
        self.assertFalse(any(char in text for char in '\x1b\x07\u202e'))
        self.assertIn('Şirket', text)
        # A stream that has no reconfigure(), and a recap an interrupted update left without its neighbours.
        with patch.dict(sys.modules, {'beyin_v3_patterns': None, 'beyin_v3_files': None}):
            alone = load_script(ROOT / 'template/.claude/scripts/beyin_v3_recap.py')
        written = io.BytesIO()
        stream = io.TextIOWrapper(written, encoding='ascii', errors='strict')
        alone.write_human_output('## Bugün yapılanlar\n- Şirket özeti.\n', stream=stream)
        stream.flush()
        self.assertIn('Bugun yapilanlar', written.getvalue().decode('ascii'))
        self.assertIn('Sirket ozeti', written.getvalue().decode('ascii'))

    @unittest.skipIf(os.name == 'nt', 'requires a POSIX pseudo-terminal')
    def test_installed_recap_transliterates_on_ascii_terminal(self):
        import errno
        import pty
        reader, writer = pty.openpty()
        with subprocess.Popen([sys.executable, str(self.vault / 'beyin.py'), 'recap', '--human'],
            cwd=self.vault, env=dict(self.env, PYTHONIOENCODING='ascii:strict'), stdout=writer, stderr=subprocess.PIPE,
        ) as process:
            os.close(writer)
            chunks = []
            try:
                while chunk := os.read(reader, 65536):
                    chunks.append(chunk)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
            finally:
                os.close(reader)
            _, stderr = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertIn(b'## Bugun yapilanlar', b''.join(chunks))

    def test_private_paths_and_private_receipt_body_never_enter_human_or_daily(self):
        self.seed('notes/private-path-marker.md', '---\nvisibility: private\nrevision: invalid\n---\nPRIVATE NOTE BODY\n')
        self.seed('notes/visible.md', '# Visible\n')
        self.seed(COMPANION + '/Last-Session.md', '---\nvisibility: private\n---\n' + 'PRIVATE COMPANION BODY\n' * 200)
        self.receipt('private-receipt', 'PRIVATE RECEIPT BODY', ['notes/visible.md'], visibility='private')
        for flags in ([], ['--since', self.now.date().isoformat()]):
            text = self.output('recap', '--human', *flags)
            if not flags:
                self.assertIn('Özet eksik olabilir.', text)
            for marker in ('private-path-marker', 'Last-Session.md', 'PRIVATE NOTE BODY',
                           'PRIVATE COMPANION BODY', 'PRIVATE RECEIPT BODY'):
                with self.subTest(flags=flags, marker=marker):
                    self.assertNotIn(marker, text)
            self.assertFalse((self.vault / 'daily').exists())

    def test_private_sources_do_not_consume_limit_or_supply_receipt_evidence(self):
        self.seed('notes/visible.md', 'Public')
        self.receipt('a-public', 'a-public', ['notes/visible.md'])
        private = self.receipt('z-private', 'z-private', ['notes/visible.md'], visibility='private')
        text = self.human('--limit', '1')
        self.assertIn('a-public', text)
        self.assertNotIn('z-private', text)
        nested = self.receipt('nested', 'HIDDEN RECEIPT CLAIM', [f'receipts/{private.name}'])
        self.receipt('indirect', 'INDIRECT PRIVATE CLAIM', [f'receipts/{nested.name}'])
        self.receipt('gone', 'UNVERIFIABLE CLAIM', ['notes/removed.md'])
        text = self.human()
        for marker in (private.stem, nested.stem, 'HIDDEN RECEIPT CLAIM', 'INDIRECT PRIVATE CLAIM', 'UNVERIFIABLE CLAIM'):
            self.assertNotIn(marker, text)
        (self.state / 'index.json').write_text('{broken', encoding='utf-8')
        refused = beyin_here(self.vault, self.env, 'recap', '--human')
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(refused.stdout, b'')

    def test_recap_human_surfaces_non_private_broken_frontmatter_and_hides_private_or_excluded(self):
        self.seed('notes/bozuk-yaml.md', '---\ntitle: "kapanmamis\n---\nGövde.\n')
        self.seed('notes/kapanmamis.md', '---\ntitle: Açık kalmış\nGövde satırı.\n')
        self.seed('notes/gizli-bozuk.md', '---\nvisibility: private\ntitle: "kapanmamis\n---\nGizli.\n')
        self.seed('notes/guvensiz-bozuk.md', '---\ntrusted: false\ntitle: "kapanmamis\n---\nGüvensiz.\n')
        self.seed('Kasa/kasa-bozuk.md', '---\ntitle: "kapanmamis\n---\nKasa.\n')
        self.seed('notes/normal-gizli.md', '---\nvisibility: private\n---\nGizli normal.\n')
        self.seed('notes/gizli-kapanmamis.md', '---\ntitle: "kapanmamis\ntags:\n- gizli\nGizli.\n')
        for encoding in ('utf-16', 'cp1254'):
            for name, mark in (('okunmaz', 'konu: şğı'), ('gizli', 'görünürlük: gizli'), ('guvensiz', 'konu: ş\ntrust: untrusted')):
                (self.vault / f'notes/{name}-{encoding}.md').write_bytes(f'---\n{mark}\ntitle: "x\n---\nG\n'.encode(encoding))
        text = self.human()
        attention = self.section(text, ATTENTION)
        for encoding in ('utf-16', 'cp1254'):
            self.assertIn(f'"notes/okunmaz-{encoding}.md" dosyası bozuk metin kodlaması', attention)
            self.assertNotIn(f'gizli-{encoding}', text)
            self.assertNotIn(f'guvensiz-{encoding}', text)
        for source in ('notes/bozuk-yaml.md', 'notes/kapanmamis.md'):
            self.assertIn(f'- "{source}" notunun üst bilgi bölümü okunamadı; dosyayı açıp başındaki "---" alanını düzeltin.', attention)
        for hidden in ('gizli-kapanmamis.md', 'gizli-bozuk.md', 'guvensiz-bozuk.md', 'kasa-bozuk.md', 'normal-gizli.md'):
            self.assertNotIn(hidden, text)
        allowed = recap.source_filter(self.vault, self.state)
        for hidden_source in ('notes/gizli-bozuk.md', 'notes/guvensiz-bozuk.md', 'Kasa/kasa-bozuk.md'):
            self.assertFalse(allowed(hidden_source, broken=True), hidden_source)
        self.assertFalse(allowed('notes/bozuk-yaml.md'))  # its text stays out, only its name is shown

    def test_recap_keeps_harness_sessions_distinct_and_labels_receipt_claims(self):
        self.seed('notes/visible.md', '# Visible\n')
        noon = self.now.replace(hour=12, minute=0, second=0)
        for harness in ('codex', 'claude'):
            self.receipt(harness, f'Çalışma {harness}', ['notes/visible.md'], noon, session='shared', harness=harness)
        yesterday = noon - timedelta(days=1)
        self.receipt('earlier', 'Dünkü iş', ['notes/visible.md'], yesterday, session='shared')
        text = self.human('--days', '2')
        for wanted in (f'{yesterday.date()} tarihinde: Dünkü iş (', 'tarihinde: Çalışma codex (',
                       'tarihinde: Çalışma claude (', 'Bağımsız olarak doğrulanmamıştır.'):
            self.assertIn(wanted, text)

    def test_turkish_thread_comparison_and_closed_task_status(self):
        self.seed(COMPANION + '/Threads.md', '## Active Threads\n### İŞ TAKİBİ\n**Next:** IŞIĞI AÇ\n'
                                             '### iş takibi\n**Next:** ışığı aç\n')
        self.task('BODY CLOSED MARKER', body='Status: BİTTİ')
        self.seed('tasks/elle.md', '# HAND WRITTEN DONE\n**Durum:** Tamamlandı (24.12.2026)\n')
        self.seed('tasks/ay.md', '# MONTH NAME DONE\nDurum: Bitti, 24 Aralık 2026\n')
        self.task('REOPENED', 'due_at: 2026-01-05', body='**Durum:** Tamamlandı')
        self.seed('tasks/bolum.md', '# TWO PARTS\n## Banyo\nDurum: Bitti\n## Mutfak\nDurum: Fayans bekleniyor\n')
        self.seed('tasks/cumle.md', '# SENTENCE\nDurum: eski vana sızdırıyor\n')
        self.seed('tasks/gelecek.md', '# DATED SENTENCE\nDurum: Fayans 24 Aralık 2026 gelecek\n')
        self.task('RETIRED MARKER', status='superseded')
        self.task('KAPALI ISARETI', status='kapalı')
        for name, indent in (('three', '    '), ('four', '\t')):
            self.task('EXAMPLE ' + name, 'due_at: 2026-01-05',
                      body=f'Şablonda şu satır olacak:\n\n{indent}status: done\n\nDaha yapılmadı.')
        text = self.human()
        self.assertIn('EXAMPLE three', text)
        for wanted in ('EXAMPLE four', 'REOPENED', 'TWO PARTS', 'SENTENCE', 'DATED SENTENCE'):
            self.assertIn(wanted, text)
        self.assertEqual(text.count('sıradaki adım'), 1, text)
        for closed in ('BODY CLOSED MARKER', 'HAND WRITTEN DONE', 'MONTH NAME DONE', 'RETIRED MARKER', 'KAPALI ISARETI'):
            self.assertNotIn(closed, text)

    def test_an_open_section_with_the_status_on_the_next_line_keeps_the_task_due(self):
        body = '## İlk teslim\nDurum: Bitti\n## İkinci teslim\n'
        self.task('Kargo', 'due_at: 2020-01-01', status='open', body=body + 'Durum:\nKurye bekleniyor.')
        self.task('Sipariş', 'due_at: 2020-01-01', status='open', body=body + 'Durum: Tamamlandı')
        attention = self.section(self.human(), ATTENTION)
        self.assertIn('"Kargo" görevinin son tarihi 2020-01-01 idi', attention)
        self.assertNotIn('Sipariş', attention)

    def test_a_fence_behind_a_line_separator_hides_no_topic(self):
        pending = self.pending('## Active Threads\n### Pompa\n- vana\u2028```\n\n### Kira\n**Next:** dekontu gönder\n')
        self.assertIn('"Kira" için sıradaki adım: dekontu gönder', pending)

    def test_open_work_lines_reach_the_summary(self):
        pending = self.pending('## Active Threads\n'
            '### Düz satır\nAçık: faturayı gönder\nAçık: ikinci satır\n'
            '### Kalın satır\n- **Açık iş:** tabloyu paylaş\n'
            '### İngilizce\n**Open**: call the bank\n'
            '### İki nokta dışarıda\n**Next step**: raporu yaz\n'
            '### İkisi de var\nAçık: gölgede kalan\n**Next:** asıl adım\n'
            '### Boş adım\n**Next:** yok\nAçık: gerçek iş\n'
            '### Bitmiş\n**Açık:** kalmadı.\n'
            '### Benzer sözcük\n**Açıklama:** bu bir iş değil\nAçık kaynak: MIT\n'
            '## Closed Threads\n### Eski\nAçık: kapalı konu\n')
        for wanted in ('faturayı gönder', 'tabloyu paylaş', 'call the bank', 'raporu yaz', 'asıl adım', 'gerçek iş'):
            self.assertIn(wanted, pending)
        for text in ('ikinci satır', 'gölgede kalan', 'Bitmiş', 'Benzer sözcük', 'kapalı konu'):
            self.assertNotIn(text, pending)

    def test_plural_and_checkbox_step_labels_reach_the_summary(self):
        pending = self.pending('## Active Threads\n### Liste\n**Sonraki adımlar:**\n- Vanayı ölç\n- Depoya sor\n'
            '### Tek satır\nSıradaki adımlar: teklifi oku\n### İngilizce\n**Next steps:** call the bank\n'
            '### Kutulu\n- [ ] **Sonraki adım:** formu gönder\n### Bitmiş kutu\n- [x] Sonraki adım: eski iş\n'
            '### Kutulu açık\n- [ ] Açık: kapıyı boya\n'
            '### Benzer\nSonraki adımlardan söz eden cümle: iş değil\n')
        for topic, step in (('Liste', 'Vanayı ölç'), ('Tek satır', 'teklifi oku'), ('İngilizce', 'call the bank'),
                            ('Kutulu', 'formu gönder')):
            self.assertIn(f'"{topic}" için sıradaki adım: {step}.', pending)
        self.assertIn('"Kutulu açık" için açık kalan iş: kapıyı boya.', pending)
        for text in ('eski iş', 'iş değil'):
            self.assertNotIn(text, pending)

    def test_step_labels_behind_an_emoji_reach_the_summary(self):
        pending = self.pending('## Active Threads\n### Balkon\n🟡 **Durum:** usta bekleniyor\n➡️ **Sonraki adım:** ustayı ara\n'
            '### Vize\n**📌 Durum:** sürüyor\n**👉 Sonraki adım:** fotoğraf çektir\n### Çatı\n- 🎯 Sıradaki adım: kiremit al\n'
            '### Su\n🔴 **Açık:** pompayı sor\n### Bitmiş\n✅ **Sonraki adım:** eski iş\n### Alıntı\n"Sonraki adım:" satırı yazılmamış\n')
        for topic, step in (('Balkon', 'ustayı ara'), ('Vize', 'fotoğraf çektir'), ('Çatı', 'kiremit al')):
            self.assertIn(f'"{topic}" için sıradaki adım: {step}.', pending)
        self.assertIn('"Su" için açık kalan iş: pompayı sor.', pending)
        for topic in ('Bitmiş', 'Alıntı'):
            self.assertNotIn(topic, pending)

    def test_top_level_archive_does_not_offer_old_steps(self):
        pending = self.pending('# Threads\n## Active Threads\n### Hazırlık\nNext: Ölçüyü al\n'
                               '# Arşiv\n### Eski\nNext: Eski siparişi ver\n'
                               '## Açık konular\n### Kontrol\nNext: Formu incele\n')
        self.assertIn('Ölçüyü al', pending)
        self.assertIn('Formu incele', pending)
        self.assertNotIn('Eski siparişi', pending)

    def test_a_topic_under_a_decorated_active_heading_reaches_the_summary(self):
        pending = self.pending('# Threads\n## 🟢 Aktif Konular\n### Taşınma\n**Next:** kolileri say\n'
                                '## 🔒 Kapalı Konular\n### Eski\n**Next:** kapalı konu\n')
        self.assertIn('"Taşınma" için sıradaki adım: kolileri say', pending)
        self.assertNotIn('kapalı konu', pending)

    def test_blank_paragraph_after_a_step_label_does_not_revive_an_older_item(self):
        pending = self.pending('## Active Threads\n'
            '### Teklif\n- Dosyayı hazırla\n\n**Sonraki adım:**\n\nMüşteriye gönder\n'
            '### Fatura\nAçık:\n  \nDekontu iste\n'
            '### Form\nNext:\n\n**Açık:** Formu doldur\n'
            '### Arşiv\nNext:\n\n#### Geçmiş\nEski işlem\n')
        self.assertIn('"Teklif" için sıradaki adım: Müşteriye gönder.', pending)
        self.assertIn('"Fatura" için açık kalan iş: Dekontu iste.', pending)
        self.assertIn('"Form" için açık kalan iş: Formu doldur.', pending)
        self.assertNotIn('Dosyayı hazırla', pending)
        self.assertNotIn('Eski işlem', pending)
        self.assertNotIn('Geçmiş', pending)
        self.assertNotIn('Arşiv', pending)

    def test_steps_below_a_label_that_stands_alone_reach_the_summary(self):
        pending = self.pending('## Active Threads\n'
            '### Kalın etiket\n**Durum:** 🟢 Aktif\n\n'
            '**Sonraki adım:**\n- Vanayı pazartesi\n  yeniden ölç\n- Depoya sor\n'
            '### Düz etiket\nSonraki adım:\n\n1. Teklifi oku\n2. Yanıtla\n'
            '### İki nokta dışarıda\n**Next**:\n* Call the bank\n'
            '### Açık liste\n**Açık:**\n- [x] Biten madde\n- [ ] Alan adını yenile\n'
            '### Alt satır\n**Sonraki adım:**\nFaturayı gönder\n'
            '### Madde etiket\n- **Sonraki adım:**\n\t- Raporu yaz\n- Komşu madde\n'
            '### Boş madde etiket\n- **Sonraki adım:**\n- Komşu not\n- **Açık:** gerçek iş\n'
            '### Boş adım\n**Sonraki adım:**\n\n**Açık:** formu düzelt\n'
            '### Yalnız etiket\n**Sonraki adım:**\n'
            '### Girintili liste\n**Sonraki adım:**\n    - Anahtarı al\n    - Kapıyı aç\n'
            '### Sekmeli liste\n**Sonraki adım:**\n\n\t- Boyayı seç\nNot: başka satır\n'
            '### Kalın sözcük\n**Sonraki adım:**\n- **Pompa** için ölçüm yap\n'
            '### Başka etiket\n**Next:**\nDurum: beklemede\n\n**Açık:**\n- **Dosyalar:** a.md\n'
            '### Başka bölüm\n**Next:**\n#### Geçmiş\n- 2026-12-01: ilk kayıt\n'
            '## Closed Threads\n### Eski\n**Next:**\n- kapalı adım\n')
        for wanted in ('Vanayı pazartesi yeniden ölç', 'Teklifi oku', 'Call the bank', 'Alan adını yenile',
                       'Faturayı gönder', 'Raporu yaz', 'Anahtarı al', 'Boyayı seç', 'Pompa için ölçüm yap',
                       'gerçek iş', 'formu düzelt'):
            self.assertIn(wanted, pending)
        for text in ('*', 'Biten madde', 'Komşu', 'Yalnız etiket', 'Başka etiket', 'Başka bölüm', 'kapalı adım'):
            self.assertNotIn(text, pending)

    def test_inline_finished_steps_leave_room_for_open_work(self):
        pending = self.pending('## Active Threads\n'
            '### Evrak\nNext: [x] Eskisini gönder\nNext: [ ] Yeniyi imzala\n'
            '### Kargo\n**Sonraki adım:** ~~Kurye çağır~~\nAçık: Şubeye git\n'
            '### Talep\nAçık: [-] Talebi büyüt\n'
            '### Fatura\nOpen: ✅ Ödendi\n')
        self.assertIn('"Evrak" için sıradaki adım: Yeniyi imzala.', pending)
        self.assertIn('"Kargo" için açık kalan iş: Şubeye git.', pending)
        for done in ('Eskisini', 'Kurye', 'Talebi', 'Ödendi'):
            self.assertNotIn(done, pending)

    def test_discarded_bullet_labels_do_not_return_as_plain_steps(self):
        pending = self.pending('## Active Threads\n'
            '### İşaretler\n- Next: [x](a.md) simgesini kontrol et\n'
            '### Görüşme\n- Tarihi seç\n- Next: [X] Eski davet\n- Açık: ~~Kapandı~~\n'
            '### Ödeme\nNext:\n✅ Havale tamamlandı\n')
        self.assertIn('[x](a.md) simgesini kontrol et', pending)
        self.assertIn('Tarihi seç', pending)
        for done in ('Eski davet', 'Kapandı', 'Havale'):
            self.assertNotIn(done, pending)

    def test_finished_items_below_step_labels_are_not_pending(self):
        pending = self.pending('## Active Threads\n'
            '### İptal\n**Next:**\n- [-] Vazgeçildi\n- [ ] Bankayı ara\n'
            '### Üstü çizili\nAçık:\n1. ~~Eski iş~~\n2. Formu gönder\n'
            '### Tamam\nSonraki adım:\n- ✅ Ölçüldü\n- [X] Bitti\n'
            '### Bağlantı\nNext:\n- [-](not.md) işaretini incele\n')
        for step in ('Bankayı ara', 'Formu gönder', '[-](not.md) işaretini incele'):
            self.assertIn(step, pending)
        for done in ('Vazgeçildi', 'Eski iş', 'Ölçüldü', 'Bitti'):
            self.assertNotIn(done, pending)

    def test_dates_on_unchecked_items_and_evening_times_are_not_log_entries(self):
        pending = self.pending('## Active Threads\n'
            '### Teklif\n- Taslak hazırlandı\n- [ ] 14.30 müşteriyle görüş\n'
            '### Teslim\n- [ ] 2026-12-31 paketi gönder\n- [x] 2026-12-30 kutuyu al\n'
            '### Toplantı\n- 16.45 sunumu yap\n'
            '### Geçmiş\n- 29.12.2026 görüşüldü\n- 24.12: eski işlem\n- 12/2026 ödeme alındı\n')
        for step in ('14.30 müşteriyle görüş', '2026-12-31 paketi gönder', '16.45 sunumu yap'):
            with self.subTest(step=step):
                self.assertIn(step, pending)
        for ignored in ('Taslak hazırlandı', 'kutuyu al', 'Geçmiş'):
            self.assertNotIn(ignored, pending)

    def test_plain_measurements_keep_their_own_step_without_reviving_calendar_entries(self):
        pending = self.pending('## Active Threads\n'
            '### İmar\n- Paftayı iste\n- 1/1000 ölçekli planı teslim et\n'
            '### Hesap\n- 3.14159 değerini kontrol et\n'
            '### Geçmiş\n- 9/2026 kayıt açıldı\n- 12.2026: kayıt kapandı\n')
        for step in ('1/1000 ölçekli planı teslim et', '3.14159 değerini kontrol et'):
            self.assertIn(step, pending)
        self.assertNotIn('Paftayı iste', pending)
        self.assertNotIn('Geçmiş', pending)

    def test_amounts_with_thousands_separators_are_not_dated_updates(self):
        pending = self.pending('## Active Threads\n'
            '### Kapora\n- Teklifi kontrol et\n- 12.500 TL kapora yatır\n'
            '### Aidat\n- [ ] 1.250,50 TL aidatı öde\n'
            '### Bütçe\n- 1.500.000 TL bütçeyi onayla\n'
            '### Geçmiş\n- 24.12.2026: ödeme alındı\n- 1/2/2026: hesap açıldı\n'
            '- 24.12: dekont geldi\n- 12/2026: hesap kapandı\n')
        for topic, step in (('Kapora', '12.500 TL kapora yatır'), ('Aidat', '1.250,50 TL aidatı öde'),
                            ('Bütçe', '1.500.000 TL bütçeyi onayla')):
            self.assertIn(f'"{topic}" için son madde: {step}.', pending)
        self.assertNotIn('Teklifi kontrol et', pending)
        self.assertNotIn('Geçmiş', pending)

    def test_the_step_checkpoint_wrote_reaches_the_summary(self):
        self.seed(COMPANION + '/Threads.md', '# Threads\n\n## Active Threads\n### Pompa\n- Vana sipariş edildi\n\n'
                  '### Yeni üstte\n- 2026-12-20: basınç ölçüldü\n- **12.12.2026:** vana söküldü\n- 1 Aralık 2026: arandı\n\n'
                  '### Etiketli\n**Next:** faturayı öde\n- Kapıda not var\n\n'
                  '### Yalnız kayıt\n- (yok)\n- 2026-12-01: ilk kayıt\n- [x] Biten madde\n- **Kaynak:** a.md\n'
                  '- ~~Eski iş~~\n- ✅ Arandı\n- [-] Vazgeçildi\n* * *\n')
        request = self.root / 'kontrol.json'
        request.write_text(json.dumps({'threads': [
            {'heading': 'Pompa', 'next_step': 'Vana değişsin'}, {'heading': 'Yeni üstte', 'next_step': 'Yeniden ölç'},
            {'heading': 'Kazan', 'next_step': 'Teklifi iste'}]}), encoding='utf-8')
        self.output('checkpoint', '--file', str(request), '--harness', 'claude', '--session', 'recap')
        pending = self.section(self.human(), PENDING)
        for topic, step in (('Pompa', 'Vana değişsin'), ('Yeni üstte', 'Yeniden ölç'), ('Kazan', 'Teklifi iste')):
            self.assertIn(f'- Açık konu "{topic}" için son madde: {step}.', pending)
        self.assertIn('"Etiketli" için sıradaki adım: faturayı öde.', pending)
        for text in ('sipariş', 'ölçüldü', 'arandı', 'Kapıda', 'Yalnız kayıt'):
            self.assertNotIn(text, pending)

    def test_every_item_companion_compact_carried_is_listed(self):
        carried = ''.join(f'- Açık: iş {n:02d} (ek: tablo) (kart: 2026-12-0{n % 9 + 1} 10:00; arşiv: `a/b.md`)\n'
                          for n in range(17))
        pending = self.pending("## Active Threads\n### Last-Session'dan taşınan açık işler\n" + carried)
        self.assertEqual(pending.count('- Önceki oturumdan açık kalan iş: iş '), 15, pending)
        self.assertIn('açık kalan iş: iş 00 (ek: tablo).', pending)
        self.assertIn('- Önceki oturumlardan 2 açık iş daha bulunuyor.', pending)
        self.assertNotIn('arşiv:', pending)

    def test_a_key_in_threads_is_masked_as_in_context(self):
        key_gh = 'gh' + 'p_' + 'A1b2' * 9
        key_aws = 'AKIA' + 'IOSFODNN7EXAMPLE'
        custom = 'Zx9CorpSecretLiteral99'
        (self.state / 'secret-patterns.txt').write_text(custom + '\n', encoding='utf-8')
        self.seed(COMPANION + '/Threads.md',
                  f'# Threads\n\n## Active Threads\n### Deploy {key_aws}\n'
                  f'**Next:** Token {key_gh} ve {custom} yenile\n')
        # Negative control: with secret_filter off (default), raw text stays unchanged.
        off_pending = self.section(self.human(), PENDING)
        self.assertIn(key_aws, off_pending)
        self.assertIn(key_gh, off_pending)

        self.output('preferences', '--secret-filter', 'on')
        pending = self.section(self.human(), PENDING)
        for secret in (key_aws, key_gh, custom):
            self.assertNotIn(secret, pending)
        self.assertIn('Açık konu "Deploy [REDACTED]" için sıradaki adım: Token [REDACTED] ve [REDACTED] yenile.', pending)
        # Damaged secret-patterns.txt fails closed instead of exposing unmasked thread items.
        (self.state / 'secret-patterns.txt').write_text('abc\n', encoding='utf-8')
        broken = self.output('recap', '--human', code=1)
        for secret in (key_aws, key_gh, custom):
            self.assertNotIn(secret, broken)
        self.assertIn('secret-patterns.txt', broken)

if __name__ == '__main__':
    unittest.main()
