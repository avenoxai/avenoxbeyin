#!/usr/bin/env python3
"""daily/v3 is named by the reader's local day while receipt stamps stay as written (#149, #1546); synthetic fixtures only."""
from datetime import datetime, timedelta, timezone
import json, os
from pathlib import Path
import sys, tempfile, time, unittest
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import beyin_v3_projections as projections
import beyin_v3_sync as sync_module
PLUS3 = timezone(timedelta(hours=3), 'UTC+3')
LATE_UTC = '2026-09-28T21:30:00+00:00'  # 00:30 on 2026-09-29 at UTC+3

class ReceiptDayTest(unittest.TestCase):
    def test_local_day_follows_zone_and_stamp_is_not_sliced(self):
        self.assertEqual(projections.receipt_day('2024-02-29T21:30:00Z', PLUS3), '2024-03-01')
        self.assertEqual(projections.receipt_day('2026-09-28T21:30:00', PLUS3), '2026-09-29')  # naive is UTC
        self.assertEqual(projections.receipt_day('2026-09-29T00:30:00+03:00', timezone.utc), '2026-09-28')
    def test_unreadable_stamp_has_no_day(self):
        for stamp in ('2026-13-45T00:00:00+00:00', '../../evil', '', 5, None):
            self.assertIsNone(projections.receipt_day(stamp, PLUS3), stamp)

class DailyLocalDayProjectionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='beyin-daily-day-')))
        self.vault = self.root / 'vault'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/task.md').write_text('# Task\n', encoding='utf-8')
        self.engine = sync_module.SyncEngine(self.vault, self.root / 'state')
        self.addCleanup(lambda: getattr(self.engine.store, 'close', lambda: None)())
        self.daily = self.vault / 'daily/v3'
    def zone(self, zone):
        return patch.object(projections, '_local_zone', lambda: zone)
    def receipt_file(self, event_id, created_at, summary):
        metadata = {'kind': 'receipt', 'event_id': event_id, 'harness': 'codex', 'refs': ['notes/task.md'],
                    'visibility': 'internal', 'created_at': created_at}
        receipts = self.vault / 'receipts'
        receipts.mkdir(exist_ok=True)
        (receipts / (sync_module._hash(event_id) + '.md')).write_bytes(
            sync_module.render(metadata, summary + '\n').encode())
    def days(self):
        return sorted(path.name for path in self.daily.glob('*.md'))
    def tracked(self):
        with self.engine.store._connect() as db:
            return sorted(row[0] for row in db.execute('SELECT path FROM receipt_views'))

    def test_file_name_is_the_local_day_the_bridge_calls_today(self):
        self.receipt_file('ev-late', LATE_UTC, 'Late night outcome.')
        with self.zone(PLUS3):
            report = self.engine.sync()
        self.assertEqual((report['conflicts'], self.days()), ([], ['2026-09-29.md']))
        view = (self.daily / '2026-09-29.md').read_text(encoding='utf-8')
        self.assertIn('## ' + LATE_UTC, view)  # the stamp itself stays as written
        outcomes = (self.vault / 'knowledge/v3/outcomes.md').read_text(encoding='utf-8')
        self.assertIn('- 2026-09-29: Late night outcome.', outcomes)
    def test_web_receipts_start_at_the_first_local_midnight(self):
        from beyin_v3_web import Core

        class Noon(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 9, 29, 12, tzinfo=tz)

        # September 16 is the first of the 14 days on both machines.
        self.receipt_file('early', '2026-09-15T21:30:00Z', 'Early')
        self.receipt_file('late', '2026-09-16T04:30:00Z', 'Late')
        self.receipt_file('current', '2026-09-29T09:00:00Z', 'Current')
        self.engine.sync()
        web = Core(self.vault, self.root / 'state')
        for hours, expected in ((3, ['Current', 'Late', 'Early']), (-5, ['Current'])):
            with self.subTest(hours=hours), self.zone(timezone(timedelta(hours=hours))), \
                    patch.object(projections, 'datetime', Noon), patch('datetime.datetime', Noon):
                result = web.receipts()
                self.assertEqual([item['ozet'] for item in result['makbuzlar']], expected)
                self.assertEqual(result['toplam'], len(expected))

    def test_untouched_utc_named_view_is_retired_so_no_outcome_is_listed_twice(self):
        self.receipt_file('ev-late', LATE_UTC, 'Late night outcome.')
        self.receipt_file('ev-noon', '2026-09-28T09:00:00+00:00', 'Noon outcome.')
        with self.zone(timezone.utc):  # the view as main named it before #149
            self.assertEqual(self.engine.sync()['conflicts'], [])
        self.assertEqual(self.days(), ['2026-09-28.md'])
        with self.zone(PLUS3):
            report = self.engine.sync()
        self.assertEqual((report['conflicts'], self.days()), ([], ['2026-09-28.md', '2026-09-29.md']))
        self.assertNotIn('Late night outcome.', (self.daily / '2026-09-28.md').read_text(encoding='utf-8'))
        self.assertIn('Late night outcome.', (self.daily / '2026-09-29.md').read_text(encoding='utf-8'))
    def test_day_left_without_outcomes_is_removed_file_and_tracking_row(self):
        self.receipt_file('ev-late', LATE_UTC, 'Late night outcome.')
        with self.zone(timezone.utc):
            self.engine.sync()
        self.assertEqual(self.tracked(), ['daily/v3/2026-09-28.md', 'knowledge/v3/outcomes.md'])
        with self.zone(PLUS3):
            report = self.engine.sync()
        self.assertEqual((report['conflicts'], self.days()), ([], ['2026-09-29.md']))
        self.assertEqual(self.tracked(), ['daily/v3/2026-09-29.md', 'knowledge/v3/outcomes.md'])
        with self.zone(timezone.utc):
            self.engine.sync()
        (self.daily / '2026-09-28.md').unlink()
        with self.zone(PLUS3):
            self.assertEqual(self.engine.sync()['conflicts'], [])
        self.assertEqual(self.days(), ['2026-09-29.md'])
    def test_edited_stale_view_is_never_removed_and_is_reported(self):
        self.receipt_file('ev-late', LATE_UTC, 'Late night outcome.')
        with self.zone(timezone.utc):
            self.engine.sync()
        stale = self.daily / '2026-09-28.md'
        edited = stale.read_text(encoding='utf-8') + '\nMy own note.\n'
        stale.write_text(edited, encoding='utf-8')
        with self.zone(PLUS3):
            report = self.engine.sync()
        self.assertIn({'source': 'daily/v3/2026-09-28.md',
                       'reason': 'manual receipt view edit preserved; view no longer generated', 'kind': 'receipt_view'}, report['warnings'])
        self.assertEqual((report['conflicts'], stale.read_text(encoding='utf-8')), ([], edited))
        self.assertTrue((self.daily / '2026-09-29.md').is_file())
        stale.rename(self.vault / 'notes/kept.md')
        with self.zone(PLUS3):
            self.assertEqual(self.engine.sync()['conflicts'], [])
        self.assertEqual((self.vault / 'notes/kept.md').read_text(encoding='utf-8'), edited)
        self.assertNotIn('daily/v3/2026-09-28.md', self.tracked())
    def test_unreadable_stamp_is_skipped_with_a_warning_not_given_an_invented_day(self):
        self.receipt_file('ev-ok', LATE_UTC, 'Readable.')
        with self.zone(PLUS3):
            self.engine.sync()
        with self.engine.store._connect() as db:  # an older runtime row; receipt files are validated on read
            db.execute('INSERT INTO receipts VALUES (?,?)', ('ev-bad', json.dumps(
                {'event_id': 'ev-bad', 'summary': 'Bad stamp.', 'refs': ['notes/task.md'], 'harness': 'codex',
                 'created_at': '2026-13-45T00:00:00+00:00'})))
        with self.zone(PLUS3):
            report = self.engine.sync()
        self.assertEqual((report['conflicts'], report['status']), ([], 'degraded'))
        self.assertIn({'source': 'receipts/' + sync_module._hash('ev-bad') + '.md',
                       'reason': 'unreadable receipt created_at; omitted from daily/v3'}, report['warnings'])
        self.assertEqual(self.days(), ['2026-09-29.md'])
        self.assertNotIn('Bad stamp.', (self.vault / 'knowledge/v3/outcomes.md').read_text(encoding='utf-8'))

    def system_zone(self, name):
        old = os.environ.get('TZ')

        def restore():
            if old is None:
                os.environ.pop('TZ', None)
            else:
                os.environ['TZ'] = old
            time.tzset()
        self.addCleanup(restore)
        os.environ['TZ'] = name
        time.tzset()
    def written(self, event_id):
        before = datetime.now(timezone.utc)
        self.engine.receipt(event_id, 'Outcome of ' + event_id + '.', ['notes/task.md'], 'codex')
        path = self.vault / 'receipts' / (sync_module._hash(event_id) + '.md')
        stamp = sync_module.parse(path.read_text(encoding='utf-8'))[0]['created_at']
        instant = datetime.fromisoformat(stamp)
        self.assertLessEqual(before, instant)
        self.assertLessEqual(instant, datetime.now(timezone.utc))
        return stamp
    def headings(self):
        return [line[3:] for path in sorted(self.daily.glob('*.md'))
                for line in path.read_text(encoding='utf-8').splitlines() if line.startswith('## ')]

    @unittest.skipUnless(hasattr(time, 'tzset'), 'time.tzset is POSIX only')
    def test_receipt_keeps_the_hour_of_the_place_it_was_written_in(self):
        old = '2026-09-28T09:00:00+00:00'
        self.receipt_file('ev-old', old, 'Written before the offset was stored.')
        self.system_zone('Etc/GMT-1')
        first = self.written('ev-berlin')
        self.assertTrue(first.endswith('+01:00'), first)
        self.system_zone('Etc/GMT-3')
        second = self.written('ev-istanbul')
        self.assertTrue(second.endswith('+03:00'), second)
        self.assertEqual(sorted(self.headings()), sorted([old, first, second]))
        self.system_zone('Etc/GMT+9')
        third = self.written('ev-alaska')
        self.assertTrue(third.endswith('-09:00'), third)
        report = self.engine.sync()
        self.assertEqual((report['conflicts'], report['warnings']), ([], []))
        self.assertEqual(self.headings(), [old, first, second, third])

    @unittest.skipUnless(hasattr(time, 'tzset'), 'time.tzset is POSIX only')
    def test_system_local_zone_is_used_by_default(self):
        self.system_zone('Etc/GMT-3')  # POSIX sign: three hours east of UTC
        self.receipt_file('ev-late', LATE_UTC, 'Late night outcome.')
        self.assertEqual((self.engine.sync()['conflicts'], self.days()), ([], ['2026-09-29.md']))

    @unittest.skipUnless(hasattr(time, 'tzset'), 'time.tzset is POSIX only')
    def test_a_conflict_copy_is_named_by_the_local_day(self):
        import beyin_v3_mutation as mutation

        class Late(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 31, 22, 5, tzinfo=timezone.utc)
        self.system_zone('Etc/GMT-3')
        (self.vault / 'notes/plan.md').write_text('# Plan\n', encoding='utf-8')
        with patch.object(mutation.datetime, 'datetime', Late):
            name = mutation.isolate_conflict(self.vault, {'source': 'notes/plan.md', 'payload': {'text': 'Metin.'}}, self.engine)
        self.assertRegex(name, r'^notes/plan\.sync-conflict-20270101-010500-[0-9a-f]{8}\.md$')
