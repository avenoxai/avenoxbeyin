"""`recap`: the bounded view over recorded outcomes, its date ranges and the plain Turkish daily summary.

A receipt stamp is one instant, kept in UTC. Its local day is the calendar date that instant shows on the
reader's clock, the rule daily/v3 file names follow (#149). No "midnight" instant is ever built, so a day on
which clocks change is 23 or 25 hours long and still belongs to one date. Synthetic fixtures only.
"""
import argparse
from datetime import date, datetime, timedelta, timezone, tzinfo
import hashlib
import importlib.util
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

from v3_in_process import beyin_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, install, isolated_env, run_python, snapshot

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_bytecode = sys.dont_write_bytecode
sys.dont_write_bytecode = True
try:
    import beyin_v3_projections as projections  # noqa: E402
    import beyin_v3_recap as recap  # noqa: E402
    cli = _load('v3_recap_cli', ROOT / 'scripts/beyin_v3.py')
    entry = _load('v3_recap_entry', ROOT / 'scripts/beyin_entry.py')
finally:
    sys.dont_write_bytecode = _bytecode

UTC = timezone.utc
PLUS3 = timezone(timedelta(hours=3))
DAY = date(2026, 9, 24)
# One minute inside and outside each edge of local day 2026-09-24 at UTC+3.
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
FORBIDDEN_JARGON = (
    'refs_withheld',
    'undated_omitted',
    'stale_count',
    'recent_missing_receipts',
    'open_tasks',
    'dead-weight',
    'missing_source_omitted',
    'summary_withheld',
    'source_sync',
    'view_conflicts',
    'over_limit',
    'due_at',
)


def write_receipt(vault, event_id, summary, refs, created_at, session=None, harness='codex', visibility='internal'):
    """A receipt source as another device's sync delivers it: the stamp is the receipt's own."""
    metadata = {'kind': 'receipt', 'event_id': event_id, 'harness': harness, 'refs': refs,
                'visibility': visibility, 'created_at': created_at}
    if session is not None:
        metadata['session'] = session
    path = vault / 'receipts' / (hashlib.sha256(event_id.encode('utf-8')).hexdigest() + '.md')
    path.parent.mkdir(exist_ok=True)
    path.write_text('---\n' + json.dumps(metadata, ensure_ascii=False, indent=2) + '\n---\n' + summary + '\n',
                    encoding='utf-8')
    return path


class ClockChange(tzinfo):
    """UTC+1 until 2026-03-29 01:00 UTC, UTC+2 from then on: local 29 March lasts 23 hours.

    Written out here so the test needs no zone database (Windows ships none)."""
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
        self.assertEqual([item['summary'] for item in result['items']],
                         ['Newest outcome', 'Previous UTC day'])
        self.assertTrue(result['truncated'])
        self.assertTrue(result['items'][0]['source'].startswith('receipts/'))
        self.assertEqual(result['items'][0]['refs'], ['notes/source.md'])

    def test_legacy_missing_timestamp_is_explicitly_omitted(self):
        self.db.execute('INSERT INTO receipts VALUES (?,?)',
                        ('legacy', json.dumps({'event_id': 'legacy', 'summary': 'Old format'})))
        result = projections.recent_receipts(self.db, today=date(2026, 9, 25))
        self.assertEqual(result['items'], [])
        self.assertEqual(result['undated_omitted'], 1)
        self.assertIn('not independently verified', result['meaning'])
        self.assertIn('tarihsiz', entry.human_result(result, 'recap'))

    def test_invalid_bounds_rejected(self):
        for days, limit in ((0, 20), (367, 20), (7, 0), (7, 101)):
            with self.subTest(days=days, limit=limit):
                with self.assertRaises(ValueError):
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


class ReceiptCommandTest(unittest.TestCase):
    def test_a_recorded_receipt_comes_back_without_private_and_missing_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            vault, state, moved = Path(temp) / 'vault', Path(temp) / 'state', Path(temp) / 'moved'
            (vault / 'notes').mkdir(parents=True)
            moved.mkdir()
            (vault / 'notes/source.md').write_text('Source evidence.\n', encoding='utf-8')
            (vault / 'notes/diary.md').write_text('---\nvisibility: private\n---\nPrivate.\n', encoding='utf-8')
            env = isolated_env(Path(temp) / 'home')

            def run(*args, **options):
                done = run_python(ROOT / 'scripts/beyin_v3.py', ['--vault', vault, '--state', state, *args], ROOT, env,
                                  **options)
                self.assertEqual(done.returncode, 0, done.stderr)
                return done.stdout.decode('utf-8')

            for ident, refs in (('plain', ['notes/source.md']), ('kept', ['notes/source.md', 'notes/diary.md']),
                                ('dropped', ['notes/source.md'])):
                saved = run('receipt', '--harness', 'codex', payload={
                    'event_id': ident, 'summary': 'Outcome ' + ident, 'refs': refs})
            dropped = json.loads(saved)['source']
            (vault / dropped).rename(moved / 'dropped.md')
            shown = run('recap', '--days', '1')
        result = json.loads(shown)
        self.assertEqual((result['total'], result['missing_source_omitted'], result['truncated']), (2, 1, False))
        # The summary of a receipt with a private ref usually describes that source: withheld too.
        withheld, plain = result['items']
        self.assertEqual((plain['summary'], plain['refs']), ('Outcome plain', ['notes/source.md']))
        self.assertEqual((withheld['summary'], withheld['refs']), (projections.WITHHELD_SUMMARY, ['notes/source.md']))
        self.assertIs(withheld['summary_withheld'], True)
        self.assertEqual(withheld['refs_withheld'], {'private': 1, 'missing': 0})
        self.assertNotIn('diary', shown)
        self.assertNotIn('Outcome kept', shown)


class RecapRangeProjectionTest(ProjectionCase):
    """The range rule itself, with the reader's zone pinned in process so it also runs on Windows."""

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
        # created_at stays the UTC stamp; only the day follows the reader's clock.
        self.assertEqual(result['items'][-1]['created_at'], '2026-09-23T21:01:00+00:00')
        # The same receipts on a UTC clock: the day is the reader's, not an offset written in the stamp.
        self.assertEqual(self.names(self.recap(zone=UTC, since=DAY, until=DAY)), ['next-0001', 'day-2359', 'day-noon'])
        # Each selected receipt is one that receipt_day files under daily/v3/2026-09-24.md.
        self.assertEqual(sorted(self.names(result)),
                         sorted(name for name, stamp in STAMPS.items()
                                if projections.receipt_day(stamp, PLUS3) == '2026-09-24'))

    def test_until_alone_has_no_lower_bound_and_from_says_so(self):
        self.add('ancient', '2019-01-01T00:00:00+00:00')
        result = self.recap(until=date(2026, 9, 23))
        self.assertEqual(self.names(result), ['prev-2359', 'ancient'])
        self.assertIsNone(result['from'])
        self.assertEqual(result['through'], '2026-09-23')

    def test_since_alone_ends_with_today(self):
        self.add('tomorrow', '2026-09-25T21:01:00+00:00')  # 26 Sep 00:01 local
        with patch.object(projections, '_local_zone', lambda: PLUS3):
            result = projections.recent_receipts(self.db, since=date(2026, 9, 25), today=date(2026, 9, 25))
        self.assertEqual(self.names(result), ['next-0001'])
        self.assertEqual((result['from'], result['through']), ('2026-09-25', '2026-09-25'))

    def test_timestamps_are_exact_inclusive_instants_and_mix_with_dates(self):
        noon, late = datetime(2026, 9, 24, 9, 0, tzinfo=UTC), datetime(2026, 9, 24, 20, 59, tzinfo=UTC)
        result = self.recap(since=noon, until=late)
        self.assertEqual(self.names(result), ['day-2359', 'day-noon'])
        self.assertEqual((result['from'], result['through']), ('2026-09-24', '2026-09-24'))
        self.assertEqual(self.names(self.recap(since=noon, until=late - timedelta(seconds=1))), ['day-noon'])
        self.assertEqual(self.names(self.recap(since=noon + timedelta(seconds=1), until=late)), ['day-2359'])
        self.assertEqual(self.names(self.recap(since=DAY, until=noon)), ['day-noon', 'own-offset', 'day-0001'])
        self.assertEqual(self.names(self.recap(since=late, until=DAY)), ['day-2359'])
        # 'through' is the local day of the instant: 21:01 UTC is already 25 Sep at UTC+3.
        self.assertEqual(self.recap(until=datetime(2026, 9, 24, 21, 1, tzinfo=UTC))['through'], '2026-09-25')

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

    def test_human_view_names_local_days_and_an_open_start(self):
        text = entry.human_result(self.recap(until=DAY), 'recap')
        self.assertEqual(text.splitlines()[0], 'Kaynaklı etkinlik: başlangıç sınırı yok - 2026-09-24 '
                                              '(yerel gün; ajan kayıtları, bağımsız doğrulanmış olgular değil)')
        self.assertIn('\n2026-09-24  day-0001\n', text)  # stamped 2026-09-23 in UTC
        self.assertNotIn('2026-09-23  day-0001', text)
        ranged = entry.human_result(self.recap(since=DAY, until=DAY), 'recap')
        self.assertTrue(ranged.startswith('Kaynaklı etkinlik: 2026-09-24 - 2026-09-24 (yerel gün; '), ranged)
        # The --days window keeps its UTC header and UTC item dates.
        window = entry.human_result(projections.recent_receipts(self.db, today=date(2026, 9, 25)), 'recap')
        self.assertTrue(window.startswith('Kaynaklı etkinlik: 2026-09-19 - 2026-09-25 (UTC; '), window)
        self.assertIn('\n2026-09-23  day-0001\n', window)


class RecapBoundArgumentTest(unittest.TestCase):
    def test_accepted_forms_are_a_bare_date_or_a_timestamp_with_zone(self):
        self.assertEqual(cli.recap_bound('2026-09-24'), DAY)
        self.assertNotIsInstance(cli.recap_bound('2026-09-24'), datetime)
        instant = datetime(2026, 9, 24, 15, 30, tzinfo=UTC)
        for text in ('2026-09-24T15:30:00Z', '2026-09-24T15:30Z', '2026-09-24T18:30:00+03:00',
                     '2026-09-24T10:30:00.000000-05:00', '2026-09-24T15:30:00+00:00',
                     '2026-09-24T18:29+02:59'):
            with self.subTest(text=text):
                parsed = cli.recap_bound(text)
                self.assertEqual(parsed, instant)
                self.assertEqual(parsed.utcoffset(), timedelta(0))

    def test_everything_else_is_an_argument_error_on_every_python(self):
        # datetime.fromisoformat alone accepts several of these, and not the same set on 3.11 and 3.14.
        for text in ('nonsense', '', '2026-9-24', '20260924', '2026-W39-4', '2026-02-30', '24-09-2026',
                     '2026-09-24T12:00:00', '2026-09-24T12', '2026-09-24 12:00:00+03:00', '2026-09-24T24:00:00Z',
                     '2026-09-24T12:00:00+0300', '2026-09-24t12:00:00z', '2026-09-24T12:60:00Z',
                     '2026-09-24T00:15:00+02:60', '2026-09-24T12:00-00:99',
                     '2026-09-24T12:00:00+25:00', '2026-09-24\n', ' 2026-09-24', '２０２６-09-24',
                     '0001-01-01T00:00:00+14:00'):
            with self.subTest(text=text):
                with self.assertRaises(argparse.ArgumentTypeError) as raised:
                    cli.recap_bound(text)
                self.assertIn('invalid date format: ' + repr(text), str(raised.exception))

    def test_order_check_compares_instants_or_local_days(self):
        at = lambda day, hour: datetime(2026, 9, day, hour, tzinfo=UTC)  # noqa: E731
        self.assertFalse(cli.recap_bounds_inverted(DAY, DAY))
        self.assertTrue(cli.recap_bounds_inverted(date(2026, 9, 25), DAY))
        self.assertFalse(cli.recap_bounds_inverted(at(24, 9), at(24, 9)))
        self.assertTrue(cli.recap_bounds_inverted(at(24, 9), at(24, 8)))
        # A date against an instant: these hold in every zone, UTC-12 through UTC+14.
        self.assertTrue(cli.recap_bounds_inverted(date(2026, 9, 26), at(24, 12)))
        self.assertTrue(cli.recap_bounds_inverted(at(26, 12), DAY))
        self.assertFalse(cli.recap_bounds_inverted(date(2026, 9, 23), at(24, 12)))
        self.assertFalse(cli.recap_bounds_inverted(at(24, 12), date(2026, 9, 26)))


class InstalledRecapRange:
    """The same cases through an installed vault's beyin.py; subclasses choose the zone it runs in."""
    TZ = None    # TZ for the installed commands; None keeps this machine's zone
    ZONE = None  # the same zone for building stamps; None reads this machine's clock

    @classmethod
    def at(cls, day, hour, minute):
        """UTC stamp of a wall-clock time on a calendar day in the zone the commands run in."""
        wall = datetime(day.year, day.month, day.day, hour, minute)
        aware = wall.replace(tzinfo=cls.ZONE) if cls.ZONE else wall.astimezone()
        return aware.astimezone(UTC).isoformat()

    @classmethod
    def setUpClass(cls):
        tmp = ScratchDirectory(prefix='v3-recap-range-')
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.vault, cls.state = cls.root / 'vault', cls.root / 'state'
        (cls.vault / 'notes').mkdir(parents=True)
        (cls.vault / 'notes/source.md').write_text('# Source\n\nSynthetic evidence.\n', encoding='utf-8')
        cls.env = isolated_env(cls.root / 'home')
        zone = cls.TZ or os.environ.get('TZ')
        if zone:
            cls.env['TZ'] = zone
        installed = install(cls.vault, cls.state, cls.env)
        if installed.returncode:
            raise AssertionError(installed.stderr.decode('utf-8', errors='replace'))
        yesterday, tomorrow = DAY - timedelta(days=1), DAY + timedelta(days=1)
        cls.stamps = {'prev-2359': cls.at(yesterday, 23, 59), 'day-0001': cls.at(DAY, 0, 1),
                      TURKISH: cls.at(DAY, 12, 0), 'day-2359': cls.at(DAY, 23, 59),
                      'next-0001': cls.at(tomorrow, 0, 1)}
        for summary, stamp in cls.stamps.items():
            write_receipt(cls.vault, 'range-' + summary, summary, ['notes/source.md'], stamp)
        # And one written by the installed receipt command, stamped now.
        cls.today = datetime.now(UTC).astimezone(cls.ZONE).date()
        saved = beyin_here(cls.vault, cls.env, 'receipt', '--harness', 'codex', '--event-id', 'range-now',
                           '--summary', 'written-now', '--ref', 'notes/source.md')
        if saved.returncode:
            raise AssertionError(saved.stderr.decode('utf-8', errors='replace'))

    def recap(self, *args, real=False):
        command = self.vault / 'beyin.py', ['recap', *args], self.vault, self.env
        if real:
            return run_python(*command)
        tzset = getattr(time, 'tzset', None)
        try:
            return run_here(*command, prepare=tzset)
        finally:
            if tzset:  # back to the zone of this process
                tzset()

    def result(self, *args, **options):
        done = self.recap(*args, '--json', **options)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout.decode('utf-8'))

    def human(self, *args):
        done = self.recap(*args, '--human')
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return done.stdout.decode('utf-8').splitlines()

    def names(self, result):
        return [item['summary'] for item in result['items']]

    def test_one_date_in_both_flags_returns_that_local_day_as_daily_v3_files_it(self):
        result = self.result('--since', DAY, '--until', DAY, real=True)
        self.assertEqual(self.names(result), ['day-2359', TURKISH, 'day-0001'])
        self.assertEqual((result['from'], result['through'], result['timezone']), ('2026-09-24', '2026-09-24', 'local'))
        self.assertEqual([item['created_at'] for item in result['items']],
                         [self.stamps[name] for name in ('day-2359', TURKISH, 'day-0001')])
        self.assertEqual({item['day'] for item in result['items']}, {'2026-09-24'})
        # recap synchronizes first, so the generated view of that day exists: it lists the same receipts.
        view = (self.vault / 'daily/v3/2026-09-24.md').read_bytes().decode('utf-8')
        self.assertEqual({name for name, stamp in self.stamps.items() if '## ' + stamp in view},
                         set(self.names(result)))
        lines = self.human('--since', DAY, '--until', DAY)
        self.assertEqual(lines[0], 'Kaynaklı etkinlik: 2026-09-24 - 2026-09-24 '
                                   '(yerel gün; ajan kayıtları, bağımsız doğrulanmış olgular değil)')
        self.assertEqual([line for line in lines if line[:4] == '2026'],
                         ['2026-09-24  day-2359', '2026-09-24  ' + TURKISH, '2026-09-24  day-0001'])

    def test_until_alone_has_no_lower_bound_and_from_says_so(self):
        result = self.result('--until', '2026-09-23')
        self.assertEqual(self.names(result), ['prev-2359'])
        self.assertIsNone(result['from'])
        self.assertEqual(result['through'], '2026-09-23')
        lines = self.human('--until', '2026-09-23')
        self.assertEqual(lines[0], 'Kaynaklı etkinlik: başlangıç sınırı yok - 2026-09-23 '
                                   '(yerel gün; ajan kayıtları, bağımsız doğrulanmış olgular değil)')
        self.assertEqual([line for line in lines if line[:4] == '2026'], ['2026-09-23  prev-2359'])

    def test_since_alone_runs_through_today_and_the_days_window_is_unchanged(self):
        result = self.result('--since', '2026-09-25')
        self.assertEqual(self.names(result), ['written-now', 'next-0001'])
        self.assertEqual(result['from'], '2026-09-25')
        self.assertIn(result['through'], (self.today.isoformat(), (self.today + timedelta(days=1)).isoformat()))
        self.assertEqual(self.names(self.result('--since', self.today)), ['written-now'])
        # Without the new flags the result has the shape it had: a UTC window and no per-item day.
        # Two days, so a run across UTC midnight still holds the receipt written a moment ago.
        window = self.result('--days', 2)
        self.assertEqual(window['timezone'], 'UTC')
        self.assertEqual((len(window['from']), len(window['through'])), (10, 10))
        self.assertEqual(self.names(window), ['written-now'])
        self.assertEqual(sorted(window['items'][0]), ['created_at', 'refs', 'source', 'summary'])

    def test_timestamps_are_exact_inclusive_bounds_with_an_offset_or_z(self):
        noon = datetime.fromisoformat(self.stamps[TURKISH])
        since = noon.astimezone(timezone(timedelta(hours=-5))).isoformat()  # the same instant, another offset
        until = self.stamps['next-0001'].replace('+00:00', 'Z')
        result = self.result('--since', since, '--until', until)
        self.assertEqual(self.names(result), ['next-0001', 'day-2359', TURKISH])
        self.assertEqual((result['from'], result['through']), ('2026-09-24', '2026-09-25'))
        just_after = (noon + timedelta(seconds=1)).isoformat().replace('+00:00', 'Z')
        self.assertEqual(self.names(self.result('--since', just_after, '--until', DAY)), ['day-2359'])
        self.assertEqual(self.names(self.result('--since', DAY, '--until', since)), [TURKISH, 'day-0001'])

    def test_usage_errors_exit_2_on_stderr_with_empty_stdout_and_touch_nothing(self):
        zoneless = 'argument --since: invalid date format: ' + repr('2026-09-24T12:00:00')
        combined = 'argument --days: not allowed with argument --since/--until'
        inverted = 'argument --since: must not be after --until'
        cases = (
            (('--since', 'nonsense', '--json'), "argument --since: invalid date format: 'nonsense'"),
            (('--since', 'nonsense', '--human'), "argument --since: invalid date format: 'nonsense'"),
            (('--until', '2026-02-30', '--human'), "argument --until: invalid date format: '2026-02-30'"),
            (('--since', '2026-09-24T12:00:00', '--json'), zoneless),
            (('--until', '2026-09-24T00:15:00+02:60', '--json'),
             "argument --until: invalid date format: '2026-09-24T00:15:00+02:60'"),
            (('--days', 3, '--since', DAY, '--human'), combined),
            (('--days', 3, '--until', DAY, '--json'), combined),
            (('--since', '2026-09-25', '--until', DAY, '--json'), inverted),
            # 26 Sep 12:00 UTC is 26 or 27 Sep on every clock, after the whole of 24 Sep.
            (('--since', '2026-09-26T12:00:00Z', '--until', DAY, '--human'), inverted),
        )
        before = snapshot(self.vault), snapshot(self.state)
        for number, (args, message) in enumerate(cases):
            with self.subTest(args=args):
                done = self.recap(*args, real=not number)
                self.assertEqual(done.returncode, 2, done.stderr.decode('utf-8', errors='replace'))
                self.assertEqual(done.stdout, b'')
                self.assertIn(message, done.stderr.decode('utf-8', errors='replace'))
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)


class InstalledRecapRangeTest(InstalledRecapRange, unittest.TestCase):
    """This machine's own zone: runs everywhere, Windows included."""


@unittest.skipUnless(hasattr(time, 'tzset'), 'TZ selects the process zone on POSIX only')
class InstalledRecapRangeEastOfUtcTest(InstalledRecapRange, unittest.TestCase):
    """Three hours east of UTC, where the local day and the UTC day differ for three hours every night."""
    TZ = 'RCP-3'  # POSIX form (name, then hours to add to reach UTC); needs no zone database
    ZONE = PLUS3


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


class DailySummaryTest(unittest.TestCase):
    """`recap --human` (#970), through an installed vault."""

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-recap-human-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        self.now = datetime.now().astimezone()

    def beyin(self, *args, env=None):
        return beyin_here(self.vault, env or self.env, *args)

    def output(self, *args, **options):
        done = self.beyin(*args, **options)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(done.stderr, b'')
        return done.stdout.decode('utf-8')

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
        self.note(COMPANION + '/Threads.md', threads)
        return self.section(self.human(), PENDING)

    def note(self, relative, text):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def task(self, title, *fields, status='active', body='Gövde.', folder='tasks'):
        name = hashlib.sha256(title.encode('utf-8')).hexdigest()[:12]
        self.note(f'{folder}/{name}.md', '\n'.join(
            ['---', 'kind: task', 'title: ' + title, 'status: ' + status, *fields, '---', body, '']))

    def receipt(self, event_id, summary, refs, stamp=None, **fields):
        return write_receipt(self.vault, event_id, summary, refs, (stamp or self.now).isoformat(), **fields)

    def test_three_plain_turkish_headings(self):
        self.note('notes/rapor.md', '# Rapor\n\nHaftalık rapor taslağı.\n')
        self.note('notes/plan.md', '# Plan\n\nQ4 hedefleri.\n')
        self.note('notes/bozuk-not.md', '---\nrevision: invalid\n---\nBozuk not metni.\n')
        # A numbered name beside its name is indexed; only a broken note asks the person to act.
        self.note('notes/Sezon.md', '# Sezon\n\nBirinci sezon.\n')
        self.note('notes/Sezon 2.md', '# Sezon 2\n\nİkinci sezon.\n')
        self.receipt('ev-sess-1', 'Rapor taslağı güncellendi', ['notes/rapor.md'],
                     self.now.replace(hour=0, minute=0, second=0), session='sess-alpha')
        self.receipt('ev-sess-2', 'Plan hedefleri netleştirildi', ['notes/plan.md'], session='sess-beta')
        request = self.vault.parent / 'task.json'
        request.write_text(json.dumps({
            'source': 'tasks/teklif-gonder.md', 'text': 'Müşteri teklifini son kez gözden geçir ve gönder.',
            'metadata': {'id': 'task-teklif-1', 'title': 'Teklif dosyasını gönder', 'kind': 'task', 'revision': 1,
                         'status': 'active', 'owner': 'kullanici', 'visibility': 'internal'}}), encoding='utf-8')
        self.output('task-create', '--file', str(request))

        done = run_python(self.vault / 'beyin.py', ['recap', '--human'], self.vault, self.env)
        self.assertEqual((done.returncode, done.stderr), (0, b''))
        text = done.stdout.decode('utf-8')
        for term in FORBIDDEN_JARGON:
            self.assertNotIn(term, text)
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
        self.note('notes/acik.md', '# Açık\n\nAçık kayıt.\n')
        self.note('notes/gizli.md', '---\nvisibility: private\n---\nGizli içerik.\n')
        noon = self.now.replace(hour=12, minute=30)
        for event, summary, ref, minutes, session in (
                ('ev-g1', 'İlk adım tamamlandı', 'notes/acik.md', 10, 'sess-same'),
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

    def test_threads_next_inbox_over_limit_and_overdue_task(self):
        self.note(COMPANION + '/Threads.md',
                  '# Threads\n\n## Active Threads\n### Bütçe Planlaması\n**Status:** Aktif\n'
                  '**Next:** Yönetici onayını al ve tabloyu paylaş\n\n'
                  '```markdown\n### Fenced Example\n**Next:** Bu örnek satır görünmemeli\n```\n\n'
                  '## Closed Threads\n### Eski Konu\n**Next:** Kapalı konu görünmemeli\n')
        # More than the 3000 characters a Last-Session.md may have.
        self.note(COMPANION + '/Last-Session.md', '# Last Session\n\n' + 'Uzun oturum kartı metni. ' * 200 + '\n')
        self.note('inbox/ham-fikir.md', '# Ham fikir\n\nSonra işlenecek.\n')
        self.note('inbox/islenmis.md', '---\ntur: yakala\ndurum: islendi\n---\nİşlenmiş kaynak.\n')
        self.note('inbox/private.md', '---\nvisibility: private\n---\nPrivate')
        self.note('inbox/Müşteriler/one.md', 'Sensitive')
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

    def test_the_map_moc_writes_into_a_task_folder_is_no_open_task(self):
        for folder in ('tasks', 'Görevler'):
            self.task(folder + ' kira', 'updated: 2026-12-20', folder=folder)
        # The reader's own task keeps its place, whatever its name.
        self.note('Görevler/Harita/MOC.md', '---\nkind: task\ntitle: Haritayı düzenle\nstatus: active\n'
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
                             ('Vize', 'due_at: <% tp.date.now("YYYY-MM-DD", 7) %>'),
                             ('Sigorta', 'due: 24.12.2020')):
            self.task(title, field)
        attention = self.section(self.human(), ATTENTION)
        self.assertIn('"Kira öde" görevinin son tarihi okunamıyor (24.13.2020)', attention)
        self.assertIn('"Dişçiyi ara" görevinin son tarihi okunamıyor (24 Aralık 2020)', attention)
        self.assertEqual(attention.count('okunamıyor'), 2, attention)
        self.assertNotIn('bir sorun görünmüyor', attention)
        for title in ('Aidat', 'Sigorta'):  # a day-first date is read
            self.assertIn(f'"{title}" görevinin son tarihi 2020-12-24 idi', attention)

    def test_tasks_of_one_day_follow_the_turkish_alphabet(self):
        words = ['Ada', 'Çilek', 'Demir', 'Işık', 'İzmir', 'Öneri', 'Zeytin']
        for due in ('2020-01-15', '2999-01-15'):
            for number, word in enumerate(reversed(words)):
                self.note(f'tasks/{due}-{number}.md',
                          f'---\nid: gorev-{due}-{number}\nkind: task\ntitle: {word} {due[:4]}\nstatus: active\n'
                          f'due_at: {due}\nrevision: 1\n---\nİş.\n')
        text = self.human()
        for year in ('2020', '2999'):
            with self.subTest(year=year):
                self.assertEqual(re.findall(r'"(\w+) ' + year + '"', text), words)

    def test_unavailable_thread_source_does_not_report_empty_pending_work(self):
        (self.state / 'companion-bootstrap.json').write_text('{broken', encoding='utf-8')
        pending = self.section(self.human(), PENDING)
        self.assertIn('Açık konular kontrol edilemedi.', pending)
        self.assertNotIn('bir açık konu, görev ya da gelen kutusu notu görünmüyor', pending)

    def test_days_n_flag_and_json_backward_compatibility(self):
        self.note('notes/kaynak.md', '# Kaynak\n\nMetin.\n')
        self.receipt('ev-old', 'Üç gün önceki çalışma', ['notes/kaynak.md'], self.now - timedelta(days=3))
        self.receipt('ev-now', 'Bugünkü çalışma', ['notes/kaynak.md'])
        today = self.human()
        self.assertIn('Bugünkü çalışma', self.section(today, DONE))
        self.assertNotIn('Üç gün önceki çalışma', today)
        five_days = self.human('--days', '5')
        for wanted in ('Son 5 günde yapılanlar', 'Bugünkü çalışma', 'Üç gün önceki çalışma'):
            self.assertIn(wanted, five_days)
        # A piped recap without --human, and --json, keep the 7-day JSON contract; --json wins over --human.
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
                result = self.beyin('recap', *flags, '--write')
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(b'--write', result.stderr)
                self.assertEqual(result.stdout, b'')
                self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    def test_display_leaves_flat_vault_intact_and_defers_journal_replay(self):
        self.output('preferences', '--daily-layout', 'flat')
        self.note('notes/visible.md', 'Visible')
        self.receipt('new', 'Public work', ['notes/visible.md'])
        # A reference to a managed view also exercises durable quarantine markers.
        self.receipt('derived', 'Derived work', ['daily/v3/2026-01-01.md'])
        before = snapshot(self.vault)
        text = self.human(env=dict(self.env, BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1'))
        self.assertIn('Public work', text)
        self.assertNotIn('Derived work', text)
        self.assertEqual(snapshot(self.vault), before)

        journal = self.state / 'markdown-journal/pending.json'
        journal.write_text(json.dumps({'source': 'notes/new.md', 'old_hash': None,
                                       'kind': 'note', 'content': 'User draft'}), encoding='utf-8')
        result = self.beyin('recap', '--human')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'sync', result.stderr)
        self.assertEqual(snapshot(self.vault), before)
        self.assertTrue(journal.is_file())
        self.output('sync')
        self.assertEqual((self.vault / 'notes/new.md').read_bytes(), b'User draft')
        self.assertTrue((self.vault / 'daily' / f'{datetime.now().date()}.md').exists())

    def test_an_ascii_terminal_and_control_characters(self):
        self.note('notes/kaynak.md', '# Kaynak\n\nMetin.\n')
        self.receipt('ev-ctrl', 'Öz\x1b[31met\x07\u202e Şirket', ['notes/kaynak.md'])
        done = run_python(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state,
                                                         'recap', '--human'],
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
            alone = _load('v3_recap_alone', ROOT / 'template/.claude/scripts/beyin_v3_recap.py')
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
        with subprocess.Popen(
            [sys.executable, str(self.vault / 'beyin.py'), 'recap', '--human'],
            cwd=self.vault, env=dict(self.env, PYTHONIOENCODING='ascii:strict'),
            stdout=writer, stderr=subprocess.PIPE,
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
        self.note('notes/private-path-marker.md',
                  '---\nvisibility: private\nrevision: invalid\n---\nPRIVATE NOTE BODY\n')
        self.note('notes/visible.md', '# Visible\n')
        self.note(COMPANION + '/Last-Session.md',
                  '---\nvisibility: private\n---\n' + 'PRIVATE COMPANION BODY\n' * 200)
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
        self.note('notes/visible.md', 'Public')
        self.receipt('a-public', 'a-public', ['notes/visible.md'])
        private = self.receipt('z-private', 'z-private', ['notes/visible.md'], visibility='private')
        text = self.human('--limit', '1')
        self.assertIn('a-public', text)
        self.assertNotIn('z-private', text)
        nested = self.receipt('nested', 'HIDDEN RECEIPT CLAIM', [f'receipts/{private.name}'])
        self.receipt('indirect', 'INDIRECT PRIVATE CLAIM', [f'receipts/{nested.name}'])
        self.receipt('gone', 'UNVERIFIABLE CLAIM', ['notes/removed.md'])
        text = self.human()
        for marker in (private.stem, nested.stem, 'HIDDEN RECEIPT CLAIM', 'INDIRECT PRIVATE CLAIM',
                       'UNVERIFIABLE CLAIM'):
            self.assertNotIn(marker, text)
        (self.state / 'index.json').write_text('{broken', encoding='utf-8')
        refused = self.beyin('recap', '--human')
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(refused.stdout, b'')

    def test_recap_keeps_harness_sessions_distinct_and_labels_receipt_claims(self):
        self.note('notes/visible.md', '# Visible\n')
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
        self.note(COMPANION + '/Threads.md', '## Active Threads\n### İŞ TAKİBİ\n**Next:** IŞIĞI AÇ\n'
                                             '### iş takibi\n**Next:** ışığı aç\n')
        self.task('BODY CLOSED MARKER', body='Status: BİTTİ')
        self.task('RETIRED MARKER', status='superseded')
        self.task('KAPALI ISARETI', status='kapalı')
        for name, indent in (('three', '    '), ('four', '\t')):
            self.task('EXAMPLE ' + name, 'due_at: 2026-01-05',
                      body=f'Şablonda şu satır olacak:\n\n{indent}status: done\n\nDaha yapılmadı.')
        text = self.human()
        self.assertIn('EXAMPLE three', text)
        self.assertIn('EXAMPLE four', text)
        self.assertEqual(text.count('sıradaki adım'), 1, text)
        for closed in ('BODY CLOSED MARKER', 'RETIRED MARKER', 'KAPALI ISARETI'):
            self.assertNotIn(closed, text)

    def test_open_work_lines_reach_the_summary(self):
        pending = self.pending(
            '## Active Threads\n'
            '### Düz satır\nAçık: faturayı gönder\nAçık: ikinci satır\n'
            '### Kalın satır\n- **Açık iş:** tabloyu paylaş\n'
            '### İngilizce\n**Open**: call the bank\n'
            '### İki nokta dışarıda\n**Next step**: raporu yaz\n'
            '### İkisi de var\nAçık: gölgede kalan\n**Next:** asıl adım\n'
            '### Boş adım\n**Next:** yok\nAçık: gerçek iş\n'
            '### Bitmiş\n**Açık:** kalmadı.\n'
            '### Benzer sözcük\n**Açıklama:** bu bir iş değil\nAçık kaynak: MIT\n'
            '## Closed Threads\n### Eski\nAçık: kapalı konu\n')
        for line in ('"Düz satır" için açık kalan iş: faturayı gönder',
                     '"Kalın satır" için açık kalan iş: tabloyu paylaş',
                     '"İngilizce" için açık kalan iş: call the bank',
                     '"İki nokta dışarıda" için sıradaki adım: raporu yaz',
                     '"İkisi de var" için sıradaki adım: asıl adım',
                     '"Boş adım" için açık kalan iş: gerçek iş'):
            self.assertIn(line, pending)
        for text in ('ikinci satır', 'gölgede kalan', 'Bitmiş', 'Benzer sözcük', 'kapalı konu'):
            self.assertNotIn(text, pending)

    def test_a_topic_under_a_decorated_active_heading_reaches_the_summary(self):
        pending = self.pending('# Threads\n## 🟢 Aktif Konular\n### Taşınma\n**Next:** kolileri say\n'
                                '## 🔒 Kapalı Konular\n### Eski\n**Next:** kapalı konu\n')
        self.assertIn('"Taşınma" için sıradaki adım: kolileri say', pending)
        self.assertNotIn('kapalı konu', pending)

    def test_steps_below_a_label_that_stands_alone_reach_the_summary(self):
        pending = self.pending(
            '## Active Threads\n'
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
        for line in ('"Kalın etiket" için sıradaki adım: Vanayı pazartesi yeniden ölç.',
                     '"Düz etiket" için sıradaki adım: Teklifi oku.',
                     '"İki nokta dışarıda" için sıradaki adım: Call the bank.',
                     '"Açık liste" için açık kalan iş: Alan adını yenile.',
                     '"Alt satır" için sıradaki adım: Faturayı gönder.',
                     '"Madde etiket" için sıradaki adım: Raporu yaz.',
                     '"Girintili liste" için sıradaki adım: Anahtarı al.',
                     '"Sekmeli liste" için sıradaki adım: Boyayı seç.',
                     '"Kalın sözcük" için sıradaki adım: Pompa için ölçüm yap.',
                     '"Boş madde etiket" için açık kalan iş: gerçek iş.',
                     '"Boş adım" için açık kalan iş: formu düzelt.'):
            self.assertIn(line, pending)
        for text in ('*', 'Biten madde', 'Komşu', 'Yalnız etiket', 'Başka etiket', 'Başka bölüm', 'kapalı adım'):
            self.assertNotIn(text, pending)

    def test_every_item_companion_compact_carried_is_listed(self):
        carried = ''.join(f'- Açık: iş {n:02d} (ek: tablo) (kart: 2026-12-0{n % 9 + 1} 10:00; arşiv: `a/b.md`)\n'
                          for n in range(17))
        pending = self.pending("## Active Threads\n### Last-Session'dan taşınan açık işler\n" + carried)
        self.assertEqual(pending.count('- Önceki oturumdan açık kalan iş: iş '), 15, pending)
        self.assertIn('açık kalan iş: iş 00 (ek: tablo).', pending)
        self.assertIn('- Önceki oturumlardan 2 açık iş daha bulunuyor.', pending)
        self.assertNotIn('arşiv:', pending)


if __name__ == '__main__':
    unittest.main()
