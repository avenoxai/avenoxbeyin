#!/usr/bin/env python3
"""#585: bounded event retention, stale temp files and a safe VACUUM policy for local state."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env
from v3_in_process import run_here

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
HOOK = SCRIPTS / 'beyin_v3_hook.py'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_hook as hook  # noqa: E402
import beyin_v3_retention as retention  # noqa: E402

sys.path.append(str(ROOT / 'scripts'))
import beyin_entry as entry

DAY = 86400
T0 = 1_900_000_000.0
HEX32 = 'a' * 32
HEX64 = 'b' * 64
TEMP = '.json.' + HEX32 + '.tmp'


class StateRetentionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='v3-retention-'))).resolve()
        self.vault = self.root / 'Synthetic Arşiv Kasası'
        self.vault.mkdir()
        self.state = self.root / 'state outside vault'
        self.store = runtime.MemoryStore(self.state, self.vault)

    def db(self):
        return closing(sqlite3.connect(self.store.database))

    def note(self, name, revisions=1):
        (self.vault / (name + '.md')).write_text('Müşteri notu ' + name + '\n', encoding='utf-8')
        self.store.ingest({'id': name, 'text': 'Şifre değil, örnek ' + name, 'source': name + '.md'})
        for revision in range(1, revisions):
            self.store.update_task(name, revision, {'status': 'adım-' + str(revision)})

    def delete(self, name):
        with self.db() as db, db:
            payload = db.execute('SELECT payload FROM records WHERE id=?', (name,)).fetchone()[0]
            db.execute("INSERT INTO events(event_type,record_id,revision,record) VALUES ('delete',?,?,?)",
                       (name, json.loads(payload)['revision'], payload))
            db.execute('DELETE FROM records WHERE id=?', (name,))
        (self.vault / (name + '.md')).unlink()

    def sequences(self, record_id=None):
        with self.db() as db:
            query, values = 'SELECT sequence FROM events', ()
            if record_id is not None:
                query, values = query + ' WHERE record_id=?', (record_id,)
            return [row[0] for row in db.execute(query + ' ORDER BY sequence', values)]

    def metadata(self, key):
        with self.db() as db:
            row = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
        return row[0] if row else None

    def test_per_record_cap_keeps_newest_snapshots_and_history(self):
        self.note('hot', revisions=15)
        self.note('calm', revisions=3)
        before = self.sequences('hot')
        result = retention.maintain(self.store, now=T0)
        self.assertEqual(result['events_removed'], 5)
        self.assertEqual(self.sequences('hot'), before[-retention.EVENTS_PER_RECORD:])
        self.assertEqual(len(self.sequences('calm')), 3)
        history = self.store.history('hot')
        self.assertEqual([entry['revision'] for entry in history], list(range(6, 16)))
        self.assertEqual(history[-1]['record']['status'], 'adım-14')

    def test_age_window_from_sequence_marks_keeps_current_records_and_recent_trails(self):
        self.note('kept', revisions=4)
        self.note('gone')
        self.delete('gone')
        latest_kept = self.sequences('kept')[-1]
        self.assertEqual(retention.maintain(self.store, now=T0)['events_removed'], 0)
        self.assertEqual(json.loads(self.metadata(retention.MARKS_KEY)), [[int(T0), self.sequences()[-1]]])
        self.note('fresh', revisions=2)
        self.assertEqual(retention.maintain(self.store, now=T0 + 29 * DAY)['events_removed'], 0)
        self.assertEqual(self.store.history('gone')[-1]['event_type'], 'delete')
        # Day 31: everything at or below the first mark is old, except each current record's newest.
        result = retention.maintain(self.store, now=T0 + 31 * DAY)
        self.assertEqual(result['events_removed'], 5)
        self.assertEqual(self.sequences('kept'), [latest_kept])
        self.assertEqual(self.sequences('gone'), [])
        self.assertEqual(len(self.sequences('fresh')), 2)
        self.assertEqual([entry['revision'] for entry in self.store.history('kept')], [4])
        self.assertEqual(self.store.history('gone'), [])
        self.assertEqual(len(self.store.history('fresh')), 2)
        marks = json.loads(self.metadata(retention.MARKS_KEY))
        self.assertEqual([mark[0] for mark in marks], [int(T0), int(T0 + 29 * DAY), int(T0 + 31 * DAY)])

    def test_newest_row_and_sequence_numbers_survive_pruning_and_vacuum(self):
        self.note('a')
        self.note('b')
        self.delete('b')
        top = self.sequences()[-1]
        retention.maintain(self.store, now=T0)
        retention.compact(self.store, now=T0 + 40 * DAY)
        # The deleted record's final event is the table's newest row: MAX(sequence) stays.
        self.assertEqual(self.sequences()[-1], top)
        self.store.update_task('a', 1, {'status': 'açık'})
        self.assertGreater(self.sequences('a')[-1], top)

    def test_batches_continue_backlog_then_throttle_daily(self):
        self.note('hot', revisions=15)
        counts = [retention.maintain(self.store, now=T0, batch=2)['events_removed'] for _ in range(3)]
        self.assertEqual(counts, [2, 2, 1])
        self.assertEqual(retention.maintain(self.store, now=T0 + 60)['status'], 'throttled')
        self.assertEqual(retention.maintain(self.store, now=T0 + DAY + 1)['status'], 'done')
        with self.db() as db, db:
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (retention.CHECK_KEY, repr(T0 + 400 * DAY)))
        self.assertEqual(retention.maintain(self.store, now=T0 + 2 * DAY)['status'], 'done')

    def test_future_and_malformed_marks_never_age_events(self):
        self.note('hot', revisions=3)
        with self.db() as db, db:
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)',
                       (retention.MARKS_KEY, json.dumps([[int(T0 + 500 * DAY), 99], 'bad', [-1, 3]])))
        self.assertEqual(retention.maintain(self.store, now=T0)['events_removed'], 0)
        self.assertEqual(json.loads(self.metadata(retention.MARKS_KEY)), [[int(T0), self.sequences()[-1]]])
        with self.db() as db, db:
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (retention.MARKS_KEY, '{not json'))
        self.assertEqual(retention.maintain(self.store, now=T0 + 2 * DAY)['events_removed'], 0)

    def maintain(self, days):
        return retention.maintain(self.store, now=T0 + days * DAY)

    def test_a_day_with_a_past_date_does_not_age_recent_events(self):
        self.note('hot', revisions=6)
        self.maintain(0)
        self.store.update_task('hot', 6, {'status': 'yanlış yıl'})
        kept = self.sequences('hot')
        for day in (-7 * 365, -7 * 365 + 1, 2):
            self.assertEqual(self.maintain(day)['events_removed'], 0)
        self.assertEqual(retention.compact(self.store, now=T0 + 2 * DAY)['events_removed'], 0)
        self.assertEqual(self.sequences('hot'), kept)
        self.assertEqual(self.maintain(33)['events_removed'], 0)
        self.assertEqual(self.maintain(34)['events_removed'], 6)

    def test_a_month_ahead_for_a_day_deletes_nothing(self):
        self.note('hot', revisions=6)
        self.maintain(0)
        self.maintain(1)
        kept = self.sequences('hot')
        self.assertEqual(retention.compact(self.store, dry_run=True, now=T0 + 32 * DAY)['events_prunable'], 0)
        self.assertEqual(self.maintain(32)['status'], 'waiting')
        self.assertEqual(self.maintain(32 + 1/24)['status'], 'throttled')
        for day in (2, 3, 29):
            self.assertEqual(self.maintain(day)['events_removed'], 0)
        self.assertEqual(self.sequences('hot'), kept)
        self.assertEqual(self.maintain(30)['events_removed'], 5)

    def test_state_compact_right_after_a_jump_waits_with_the_maintenance(self):
        self.note('hot', revisions=6)
        now = T0
        retention.maintain(self.store, now=now)
        kept = self.sequences('hot')
        for days in (35, 365):
            with self.subTest(days=days):
                ahead = now + days * DAY
                self.assertEqual(retention.maintain(self.store, now=ahead)['status'], 'waiting')
                for later in (10, 20, 3600, DAY - 60):
                    self.assertEqual(retention.compact(self.store, dry_run=True, now=ahead + later)['events_prunable'], 0)
                    self.assertEqual(retention.compact(self.store, now=ahead + later)['events_removed'], 0)
                now += DAY
                for run in (retention.maintain, retention.compact, retention.compact):
                    self.assertEqual(run(self.store, now=now)['events_removed'], 0)
                    now += 10
                self.assertEqual(self.sequences('hot'), kept)
        # A real break: the command alone also waits, and prunes once the date has held for a day.
        back = now + 60 * DAY
        self.assertEqual([retention.compact(self.store, now=back + later)['events_removed'] for later in (0, 10, DAY)], [0, 0, 5])

    def test_a_vault_opened_once_a_month_still_ages_out(self):
        for month in range(6):
            if month:
                self.store.update_task('hot', month, {'status': 'ay-' + str(month)})
            else:
                self.note('hot')
            retention.maintain(self.store, now=T0 + month * 31 * DAY)
        self.assertLessEqual(len(self.sequences('hot')), 3)

    def test_a_clock_corrected_to_just_before_the_last_mark_deletes_nothing(self):
        self.note('hot')
        for revision, now in enumerate((T0, T0 - 60 * DAY, T0 - 1, T0 + DAY, T0 + 2 * DAY), 1):
            self.assertEqual(retention.maintain(self.store, now=now)['events_removed'], 0)
            self.store.update_task('hot', revision, {'status': 'adım-' + str(revision)})
        self.assertEqual(len(self.sequences('hot')), 6)

    def test_a_clock_that_jumps_about_leaves_a_bounded_number_of_marks(self):
        self.note('hot')
        for step in range(125):
            for day in (-step * 2, 1000 + step, step):
                self.maintain(day)
        self.assertLessEqual(len(json.loads(self.metadata(retention.MARKS_KEY))), 100)

    def test_busy_index_skips_without_error(self):
        self.note('hot', revisions=15)
        busy = runtime.MemoryStore(self.state, self.vault, busy_timeout=0.05)
        holder = sqlite3.connect(self.store.database, isolation_level=None)
        self.addCleanup(holder.close)
        holder.execute('BEGIN IMMEDIATE')
        self.assertEqual(retention.maintain(busy, now=T0)['status'], 'busy')
        holder.execute('ROLLBACK')
        self.assertEqual(len(self.sequences('hot')), 15)

    def stale(self, path, age=2 * DAY):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{}', encoding='utf-8')
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    def test_temp_sweep_removes_only_our_old_temp_names(self):
        removed = [self.stale(self.state / name) for name in (
            'hook-health' + TEMP, 'hook-error' + TEMP, '.index-ab_9xy12', '.passages-abcdefgh.tmp',
            'passages.json',  # 3.34.0's search cache in a vault whose prompts are off
            'hook-queue/' + HEX64 + TEMP, 'receipt-reminders/' + HEX64 + '.edited.' + HEX32 + '.tmp',
            '.hermes-local-context-ab_9xy12', '.mqueue-ab_9xy12', '.context-share-ab_9xy12',
            '.beyin-0123abcd', 'index-generations/.beyin-0123abcd', 'yeni-klasor/.beyin-0123abcd')]
        kept = [self.stale(self.state / name, age=60) for name in (
            'hook-health.json.' + 'c' * 32 + '.tmp', '.context-share-cd_9xy12', 'yeni-klasor/.beyin-4567abcd')]
        kept += [self.stale(self.state / name) for name in (
            'notlar.tmp', '.index-short', '.mqueue-short', 'hook-health.json.' + 'F' * 32 + '.tmp', 'other' + TEMP,
            'hook-queue/' + HEX64 + '.json', 'hook-done/' + HEX64 + TEMP, 'yeni-klasor/.beyin-0123abcd-notlar')]
        kept += [self.stale(self.vault / name) for name in ('hook-health' + TEMP, 'Notlar/.beyin-0123abcd')]
        (self.state / ('hook-error.json.' + 'd' * 32 + '.tmp')).mkdir()
        if os.name != 'nt':
            os.symlink(self.vault / 'outside', self.state / ('hook-error.json.' + 'e' * 32 + '.tmp'))
        self.assertEqual(retention.stale_temp_files(self.state), sorted(removed))
        self.assertEqual(retention.sweep_temp_files(self.state), len(removed))
        self.assertFalse(any(path.exists() for path in removed))
        self.assertTrue(all(path.exists() for path in kept))

    def test_antigravity_markers_and_notices_go_after_a_day_and_the_key_stays(self):
        # #903: one marker per Antigravity conversation; without pruning the folder only grew.
        for name in ('antigravity-sessions', 'antigravity-notices'):
            with self.subTest(folder=name):
                folder = self.state / name
                old = [self.stale(folder / (HEX64 + '.json')),
                       self.stale(folder / ('0123456789abcdef' * 4 + '.json'),
                                  age=retention.SESSION_MARKER_MAX_AGE_SECONDS + 60)]
                temp = [self.stale(folder / (HEX64 + TEMP))]
                kept = [self.stale(folder / ('c' * 64 + '.json'), age=60),
                        self.stale(folder / ('d' * 64 + '.json'), age=retention.SESSION_MARKER_MAX_AGE_SECONDS - 60),
                        self.stale(folder / ('E' * 64 + '.json')),
                        self.stale(folder / ('e' * 63 + '.json')),
                        self.stale(self.state / (HEX64 + '.json')),
                        self.stale(self.vault / name / (HEX64 + '.json'))]
                if name == 'antigravity-sessions':
                    temp.append(self.stale(folder / ('key' + TEMP)))
                    kept.append(self.stale(folder / 'key.json', age=30 * DAY))
                (folder / ('9' * 64 + '.json')).mkdir()
                self.assertEqual(retention.stale_session_markers(self.state), sorted(old))
                self.assertEqual(retention.stale_temp_files(self.state), sorted(temp))
                plan = retention.compact(self.store, dry_run=True)
                self.assertEqual((plan['status'], plan['stale_session_markers']), ('planned', 2))
                self.assertTrue(all(path.exists() for path in old))
                with self.db() as db, db:  # maintenance runs once a day
                    db.execute('DELETE FROM metadata WHERE key=?', (retention.CHECK_KEY,))
                result = retention.maintain(self.store)
                self.assertEqual((result['session_markers_removed'], result['temp_files_removed']), (2, len(temp)))
                self.assertFalse(any(path.exists() for path in old + temp))
                self.assertTrue(all(path.exists() for path in kept))
                again = self.stale(folder / ('f' * 64 + '.json'))
                self.assertEqual(retention.compact(self.store)['session_markers_removed'], 1)
                self.assertFalse(again.exists())
                self.assertEqual(retention.sweep_session_markers(self.state), 0)

    def test_receipt_reminder_files_go_after_the_window_and_an_opt_out_stays(self):
        folder = self.state / 'receipt-reminders'
        age = retention.EVENT_RETENTION_DAYS * DAY + 60
        old = [self.stale(folder / (HEX64 + suffix), age=age)
               for suffix in ('.done', '.kdone', '.edited', '.cli', '.prompt', '.pending-receipt', '.pending-knowledge',
                              '.pending-context-fill')]
        for path in old[:3]:
            path.write_text('{"at": 1}', encoding='utf-8')
            os.utime(path, (time.time() - age,) * 2)
        kept = [self.stale(folder / ('c' * 64 + '.edited'), age=age - 120),
                self.stale(folder / ('d' * 64 + '.optout'), age=age),
                self.stale(folder / 'receipt-reminder.lock', age=age)]
        legacy = [folder / ('e' * 64 + suffix) for suffix in ('.done', '.kdone')]
        for path in legacy:
            self.stale(path, age=age).write_bytes(b'')
            os.utime(path, (time.time() - age,) * 2)
        self.assertEqual(retention.stale_session_markers(self.state), sorted(old))
        self.assertEqual(retention.maintain(self.store)['session_markers_removed'], len(old))
        self.assertTrue(all(path.exists() for path in kept + legacy))
        self.assertTrue(hook.reminder_opt_out(folder, 'd' * 64))
        self.assertTrue(hook.reminder_opt_out(folder, 'e' * 64))

    def test_bridged_session_keys_go_with_the_write_log_rows_they_name(self):
        folder = self.state / 'bridged-sessions'
        old = self.stale(folder / (HEX64 + '.json'), age=retention.EVENT_RETENTION_DAYS * DAY + 60)
        temp = self.stale(folder / (HEX64 + '.json.' + HEX32 + '.tmp'))
        kept = [self.stale(folder / ('c' * 64 + '.json'), age=retention.EVENT_RETENTION_DAYS * DAY - 60),
                self.stale(folder / 'not.json', age=60 * DAY)]
        self.assertEqual(retention.stale_session_markers(self.state), [old])
        self.assertEqual(retention.stale_temp_files(self.state), [temp])
        self.assertTrue(all(path.exists() for path in kept))

    def test_compact_keeps_bridged_session_keys_during_the_write_log_wait(self):
        import beyin_v3_writelog as writelog
        marker = self.stale(self.state / 'bridged-sessions' / (HEX64 + '.json'))
        os.utime(marker, (T0, T0))
        with writelog.connect_log(self.store, write=True) as log:
            log.execute('CREATE TABLE IF NOT EXISTS write_log '
                        '(session TEXT, harness TEXT, at REAL, kind TEXT, source TEXT, '
                        'before_sha256 TEXT, after_sha256 TEXT)')
            log.execute("INSERT INTO write_log VALUES ('s1','claude',?,'cli','a','','b')", (T0,))
        self.maintain(0)
        for day, expected in ((35, 0), (36, 1)):
            with self.subTest(day=day):
                now = T0 + day * DAY
                plan = retention.compact(self.store, dry_run=True, now=now)
                self.assertTrue(marker.exists())
                result = retention.compact(self.store, now=now)
                self.assertEqual(result['write_log_removed'], expected)
                self.assertEqual(result['session_markers_removed'], expected)
                self.assertEqual(marker.exists(), expected == 0)
                self.assertEqual(plan['write_log_prunable'], expected)
                self.assertEqual(plan['stale_session_markers'], expected)

    def test_busy_compact_keeps_session_markers_until_it_can_check_the_date(self):
        marker = self.stale(self.state / 'bridged-sessions' / (HEX64 + '.json'))
        os.utime(marker, (T0, T0))
        self.maintain(0)
        store = runtime.MemoryStore(self.state, self.vault, busy_timeout=0.05)
        with self.db() as holder:
            holder.execute('BEGIN IMMEDIATE')
            result = retention.compact(store, now=T0 + 35 * DAY)
        self.assertEqual(result['status'], 'busy')
        self.assertEqual(result['session_markers_removed'], 0)
        self.assertTrue(marker.exists())

    def test_session_marker_sweep_ignores_missing_and_linked_folders(self):
        self.assertEqual(retention.sweep_session_markers(self.state), 0)
        if os.name == 'nt':
            self.skipTest('directory symlinks need extra privileges on Windows')
        outside = self.root / 'outside markers'
        old = self.stale(outside / (HEX64 + '.json'))
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'antigravity-sessions').symlink_to(outside, target_is_directory=True)
        self.assertEqual(retention.sweep_session_markers(self.state), 0)
        self.assertTrue(old.exists())

    @unittest.skipUnless(os.name == 'posix', 'cleanup fails closed without POSIX directory descriptors')
    def test_jev_cache_sweep_removes_only_expired_entries(self):
        """#772: expired Jev score entries never leave `.cache/jev` unless the same request returns."""
        folder = self.state / '.cache' / 'jev'
        expired = [self.stale(folder / ('a' * 64 + '.json')),
                   self.stale(folder / ('0123456789abcdef' * 4 + '.json'), age=retention.JEV_CACHE_MAX_AGE_SECONDS + 60)]
        kept = [self.stale(folder / ('b' * 64 + '.json'), age=60),
                self.stale(folder / ('c' * 64 + '.json'), age=retention.JEV_CACHE_MAX_AGE_SECONDS - 60),
                self.stale(folder / 'notlar.json'),
                self.stale(folder / ('d' * 63 + '.json')),
                self.stale(folder / ('E' * 64 + '.json')),
                self.stale(folder / ('f' * 64 + '.json.bak')),
                self.stale(self.state / '.cache' / 'other' / ('a' * 64 + '.json')),
                self.stale(self.state / ('a' * 64 + '.json')),
                self.stale(self.vault / '.cache' / 'jev' / ('a' * 64 + '.json'))]
        (folder / ('9' * 64 + '.json')).mkdir()
        if os.name != 'nt':
            os.symlink(self.vault / 'outside', folder / ('8' * 64 + '.json'))
        self.assertEqual(retention.expired_jev_cache(self.state), sorted(expired))
        self.assertEqual(retention.sweep_jev_cache(self.state), len(expired))
        self.assertFalse(any(path.exists() for path in expired))
        self.assertTrue(all(path.exists() for path in kept))
        self.assertEqual(retention.sweep_jev_cache(self.state), 0)

    def test_jev_cache_sweep_ignores_missing_and_linked_folders(self):
        self.assertEqual(retention.sweep_jev_cache(self.state), 0)
        self.assertFalse((self.state / '.cache').exists())
        if os.name == 'nt':
            self.skipTest('directory symlinks need extra privileges on Windows')
        outside = self.root / 'outside cache'
        old = self.stale(outside / 'jev' / ('a' * 64 + '.json'))
        (self.state / '.cache').symlink_to(outside, target_is_directory=True)
        self.assertEqual(retention.sweep_jev_cache(self.state), 0)
        self.assertTrue(old.exists())
        (self.state / '.cache').unlink()
        (self.state / '.cache').mkdir()
        (self.state / '.cache' / 'jev').symlink_to(outside / 'jev', target_is_directory=True)
        self.assertEqual(retention.sweep_jev_cache(self.state), 0)
        self.assertTrue(old.exists())

    @unittest.skipUnless(os.name == 'posix', 'cleanup fails closed without POSIX directory descriptors')
    def test_maintenance_compact_and_doctor_report_the_jev_cache(self):
        folder = self.state / '.cache' / 'jev'
        old, fresh = self.stale(folder / ('a' * 64 + '.json')), self.stale(folder / ('b' * 64 + '.json'), age=60)
        self.assertEqual(retention.storage_report(self.state)['expired_jev_cache'], 1)
        plan = retention.compact(self.store, dry_run=True)
        self.assertEqual((plan['status'], plan['expired_jev_cache']), ('planned', 1))
        self.assertTrue(old.exists())
        self.assertEqual(retention.maintain(self.store)['jev_cache_removed'], 1)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        again = self.stale(folder / ('c' * 64 + '.json'))
        self.assertEqual(retention.compact(self.store)['jev_cache_removed'], 1)
        self.assertFalse(again.exists())
        self.assertTrue(fresh.exists())
        self.assertEqual(retention.storage_report(self.state)['expired_jev_cache'], 0)

    @unittest.skipUnless(os.name == 'posix', 'descriptor-anchored cleanup is POSIX only')
    def test_jev_cache_sweep_keeps_fresh_created_at_with_old_mtime(self):
        path = self.stale(self.state / '.cache' / 'jev' / ('a' * 64 + '.json'))
        path.write_text(json.dumps({'created_at': time.time()}))
        os.utime(path, (time.time() - 2 * DAY,) * 2)
        self.assertEqual(retention.sweep_jev_cache(self.state), 0)
        self.assertTrue(path.exists())

    @unittest.skipUnless(os.name == 'posix', 'descriptor-anchored cleanup is POSIX only')
    def test_jev_cache_sweep_anchors_parent_during_symlink_swap(self):
        folder = self.state / '.cache' / 'jev'
        old = self.stale(folder / ('a' * 64 + '.json'))
        outside = self.root / 'outside'
        outside.mkdir()
        victim = self.stale(outside / old.name)
        scan = retention._expired_jev_names
        def swap(fd, now):
            names = scan(fd, now)
            folder.rename(folder.with_name('original'))
            folder.symlink_to(outside, target_is_directory=True)
            return names
        with patch.object(retention, '_expired_jev_names', side_effect=swap):
            self.assertEqual(retention.sweep_jev_cache(self.state), 1)
        self.assertTrue(victim.exists())
        self.assertFalse((folder.with_name('original') / old.name).exists())

    @unittest.skipUnless(os.name == 'posix', 'directory locks are POSIX only')
    def test_jev_cache_publisher_and_sweep_lock_exclude_each_other(self):
        old = self.stale(self.state / '.cache' / 'jev' / ('a' * 64 + '.json'))
        with retention.jev_cache_directory(self.state) as first:
            self.assertIsNotNone(first)
            with retention.jev_cache_directory(self.state) as second:
                self.assertIsNone(second)
            self.assertEqual(retention.sweep_jev_cache(self.state), 0)
            self.assertTrue(old.exists())
        self.assertEqual(retention.sweep_jev_cache(self.state), 1)

    @unittest.skipUnless(os.name == 'posix', 'descriptor-anchored cleanup is POSIX only')
    def test_jev_cache_malformed_numeric_and_nested_json_do_not_crash(self):
        folder = self.state / '.cache' / 'jev'
        future = self.stale(folder / ('a' * 64 + '.json'))
        ancient = self.stale(folder / ('b' * 64 + '.json'))
        nested = self.stale(folder / ('c' * 64 + '.json'))
        future.write_text(json.dumps({'created_at': 10 ** 400}))
        ancient.write_text(json.dumps({'created_at': -(10 ** 400)}))
        nested.write_text('[' * 2000 + '0' + ']' * 2000)
        for path in (future, ancient, nested):
            os.utime(path, (0, 0))
        self.assertEqual(retention.sweep_jev_cache(self.state), 2)
        self.assertTrue(future.exists())
        self.assertFalse(ancient.exists())
        self.assertFalse(nested.exists())

    def test_jev_cleanup_unsupported_platform_fails_closed(self):
        old = self.stale(self.state / '.cache' / 'jev' / ('a' * 64 + '.json'))
        with patch.object(retention.os, 'name', 'nt'):
            self.assertEqual(retention.sweep_jev_cache(str(self.state)), 0)
            self.assertEqual(retention.expired_jev_cache(str(self.state)), [])
        self.assertTrue(old.exists())

    def test_jev_cache_age_matches_the_longest_accepted_cache_ttl(self):
        import beyin_v3_jev_client as client
        config = dict(client.DEFAULTS, cache_ttl=retention.JEV_CACHE_MAX_AGE_SECONDS)
        client._validated(config)
        with self.assertRaises(ValueError):
            client._validated(dict(config, cache_ttl=retention.JEV_CACHE_MAX_AGE_SECONDS + 1))

    def test_hook_atomic_removes_its_temp_when_the_write_fails(self):
        target = self.state / 'hook-health.json'
        with patch.object(os, 'replace', side_effect=PermissionError(13, 'denied')), self.assertRaises(PermissionError):
            hook.atomic(target, {'at': 1})
        with self.assertRaises(TypeError):
            hook.atomic(target, {'at': object()})
        self.assertEqual(sorted(path.name for path in self.state.glob('*.tmp')), [])
        self.assertFalse(target.exists())
        hook.atomic(target, {'at': 2})
        self.assertEqual(json.loads(target.read_text(encoding='utf-8')), {'at': 2})

    def auto_vacuum(self):
        with self.db() as db:
            return db.execute('PRAGMA auto_vacuum').fetchone()[0]

    def test_new_index_uses_incremental_auto_vacuum_and_worker_frees_pages(self):
        self.assertEqual(self.auto_vacuum(), 2)
        (self.vault / 'big.md').write_text('büyük\n', encoding='utf-8')
        self.store.ingest({'id': 'big', 'text': 'x' * 200_000, 'source': 'big.md'})
        for revision in range(1, 13):
            self.store.update_task('big', revision, {'status': 'açık-' + str(revision)})
        size = self.store.database.stat().st_size
        with patch.object(retention, 'INCREMENTAL_VACUUM_PAGES', 40), self.db() as db:
            page_size = db.execute('PRAGMA page_size').fetchone()[0]
            result = retention.maintain(self.store, now=T0)
            free = db.execute('PRAGMA freelist_count').fetchone()[0]
        self.assertEqual((result['events_removed'], result['pages_freed']), (3, 40))
        # Every counted page really left the file (3.11 freed one page per PRAGMA statement).
        self.assertEqual(self.store.database.stat().st_size, size - 40 * page_size)
        self.assertGreater(free, 0)
        self.assertEqual(retention.maintain(self.store, now=T0 + DAY + 1)['pages_freed'], min(free, 1024))
        with self.db() as db:
            self.assertEqual(db.execute('PRAGMA freelist_count').fetchone()[0], max(0, free - 1024))

    def legacy_store(self):
        """An index created before #585: auto_vacuum none, as 3.12.0 leaves it."""
        state = self.root / 'legacy state'
        state.mkdir()
        with closing(sqlite3.connect(state / 'memory.sqlite3')) as db:
            db.execute('CREATE TABLE records(id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        store = runtime.MemoryStore(state, self.vault)
        with closing(sqlite3.connect(store.database)) as db:
            self.assertEqual(db.execute('PRAGMA auto_vacuum').fetchone()[0], 0)
        return store

    def test_compact_dry_run_writes_nothing_then_vacuum_switches_legacy_index(self):
        self.store = self.legacy_store()
        (self.vault / 'big.md').write_text('büyük\n', encoding='utf-8')
        self.store.ingest({'id': 'big', 'text': 'x' * 100_000, 'source': 'big.md'})
        for revision in range(1, 15):
            self.store.update_task('big', revision, {'status': 'açık-' + str(revision)})
        temp = self.stale(self.store.state_dir / ('hook-health.json.' + HEX32 + '.tmp'))
        raw = self.store.database.read_bytes()
        plan = retention.compact(self.store, dry_run=True, now=T0)
        self.assertEqual((plan['status'], plan['events_prunable'], plan['stale_temp_files']), ('planned', 5, 1))
        self.assertGreater(plan['event_bytes_prunable'], 5 * 100_000)
        self.assertEqual(self.store.database.read_bytes(), raw)
        self.assertTrue(temp.exists())
        result = retention.compact(self.store, now=T0)
        self.assertEqual((result['status'], result['vacuum'], result['events_removed'], result['temp_files_removed']),
                         ('compacted', 'done', 5, 1))
        self.assertLess(result['database_bytes_after'], result['database_bytes_before'])
        self.assertEqual((result['auto_vacuum'], result['free_bytes']), ('incremental', 0))
        self.assertFalse(temp.exists())
        # The release before this one validates exactly these columns and the integrity check.
        with closing(sqlite3.connect(self.store.database)) as db:
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0], 'ok')
            columns = {row[1] for row in db.execute('PRAGMA table_info(events)')}
        self.assertEqual(columns, {'sequence', 'event_type', 'record_id', 'revision', 'record'})
        self.assertEqual(len(self.store.history('big')), retention.EVENTS_PER_RECORD)

    def test_compact_reports_a_busy_index_and_keeps_it(self):
        self.note('hot', revisions=12)
        store = runtime.MemoryStore(self.state, self.vault, busy_timeout=0.05)
        reader = sqlite3.connect(self.store.database, isolation_level=None)
        self.addCleanup(reader.close)

        def read_during_vacuum(*args):
            reader.execute('BEGIN')
            reader.execute('SELECT COUNT(*) FROM events').fetchone()
            return 0
        with patch.object(retention, 'sweep_temp_files', side_effect=read_during_vacuum):
            result = retention.compact(store, now=T0)
        self.assertEqual((result['status'], result['vacuum'], result['events_removed']), ('busy', 'busy', 2))
        reader.execute('COMMIT')
        self.assertEqual(len(self.sequences('hot')), 10)
        with self.db() as db:
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0], 'ok')
        holder = sqlite3.connect(self.store.database, isolation_level=None)
        self.addCleanup(holder.close)
        holder.execute('BEGIN IMMEDIATE')
        result = retention.compact(store, now=T0)
        holder.execute('ROLLBACK')
        self.assertEqual((result['status'], result['vacuum'], result['events_removed']), ('busy', 'skipped', 0))
        self.assertEqual(len(self.sequences('hot')), 10)

    def test_compact_handles_exclusive_lock_during_final_sizes_and_dry_run(self):
        self.note('hot', revisions=12)
        store = runtime.MemoryStore(self.state, self.vault, busy_timeout=0.05)
        holder = sqlite3.connect(self.store.database, isolation_level=None)
        self.addCleanup(holder.close)

        def lock_exclusively(*args):
            holder.execute('BEGIN EXCLUSIVE')
            return 0

        with patch.object(retention, 'sweep_temp_files', side_effect=lock_exclusively):
            result = retention.compact(store, now=T0)
        holder.execute('ROLLBACK')
        self.assertEqual((result['status'], result['vacuum']), ('busy', 'busy'))

        real_sizes = retention._sizes

        def sizes_then_lock(path):
            sizes = real_sizes(path)
            holder.execute('BEGIN EXCLUSIVE')
            return sizes

        with patch.object(retention, '_sizes', side_effect=sizes_then_lock):
            result = retention.compact(store, dry_run=True, now=T0)
        holder.execute('ROLLBACK')
        self.assertEqual(result, {'status': 'busy', 'vacuum': 'skipped'})

    def test_storage_report_reads_only(self):
        self.note('hot', revisions=12)
        retention.maintain(self.store, now=T0)
        self.stale(self.state / ('hook-error.json.' + HEX32 + '.tmp'))
        before = (self.store.database.read_bytes(), self.store.database.stat().st_mtime_ns)
        with patch.object(retention, 'COMPACT_HINT_BYTES', 1):
            report = retention.storage_report(self.state)
        self.assertEqual((before[0], before[1]), (self.store.database.read_bytes(), self.store.database.stat().st_mtime_ns))
        self.assertEqual((report['status'], report['events'], report['stale_temp_files'], report['auto_vacuum']),
                         ('ok', 10, 1, 'incremental'))
        self.assertIn('compact_suggested', report)
        self.assertEqual(retention.storage_report(self.root / 'missing')['status'], 'absent')
        self.assertFalse((self.root / 'missing').exists())

    def test_entry_lines_for_state_compact_and_doctor_hint(self):
        text = entry.human_result({'status': 'compacted', 'vacuum': 'done', 'events_removed': 3, 'temp_files_removed': 1,
                                   'database_bytes_before': 219 * 1048576, 'database_bytes_after': 34 * 1048576},
                                  'state-compact')
        self.assertIn('219.0 MB -> 34.0 MB', text)
        self.assertIn('Vault dosyalarına dokunulmadı.', text)
        plan = entry.human_result({'status': 'planned', 'events_prunable': 7, 'event_bytes_prunable': 1048576,
                                   'stale_temp_files': 2}, 'state-compact')
        self.assertIn('Hiçbir şey değişmedi', plan)
        doctor = entry.human_result({'status': 'observed_metadata', 'state_storage': {
            'compact_suggested': True, 'database_bytes': 219 * 1048576, 'free_bytes': 185 * 1048576}}, 'doctor', '3.12.0')
        self.assertIn('beyin.py state-compact', doctor)

    def test_compact_dry_run_matches_write_log_jump_guard(self):
        import beyin_v3_writelog as writelog
        with writelog.connect_log(self.store, write=True) as log:
            log.execute('CREATE TABLE IF NOT EXISTS write_log '
                        '(session TEXT, harness TEXT, at REAL, kind TEXT, source TEXT, '
                        'before_sha256 TEXT, after_sha256 TEXT)')
            # Older than LOG_JUMP_SECONDS before a fresh row: prune_write_log keeps it.
            log.execute("INSERT INTO write_log VALUES ('s1','claude',?,'cli','a','','b')",
                        (T0 - (retention.LOG_JUMP_SECONDS + 40 * 86400),))
            log.execute("INSERT INTO write_log VALUES ('s2','claude',?,'cli','c','','d')", (T0 - 10,))
        plan = retention.compact(self.store, dry_run=True, now=T0)
        real = retention.compact(self.store, dry_run=False, now=T0)
        self.assertEqual(plan['write_log_prunable'], real['write_log_removed'])
        self.assertEqual(plan['write_log_prunable'], 0)

    def test_compact_write_log_jump_guard_protects_receipt_write_context(self):
        import beyin_v3_writelog as writelog
        old_at = T0 - (retention.LOG_JUMP_SECONDS + 40 * 86400)
        new_at = T0 - 10
        with writelog.connect_log(self.store, write=True) as log:
            log.execute('CREATE TABLE IF NOT EXISTS write_log '
                        '(session TEXT, harness TEXT, at REAL, kind TEXT, source TEXT, '
                        'before_sha256 TEXT, after_sha256 TEXT)')
            log.execute('CREATE TABLE IF NOT EXISTS receipt_write_context '
                        '(fingerprint TEXT PRIMARY KEY, session TEXT NOT NULL, cutoff REAL NOT NULL)')
            log.execute("INSERT INTO write_log VALUES ('s1','claude',?,'cli','a','','b')", (old_at,))
            log.execute("INSERT INTO write_log VALUES ('s2','claude',?,'cli','c','','d')", (new_at,))
            log.execute("INSERT INTO receipt_write_context VALUES ('fp1','s1',?)", (old_at,))
            log.execute("INSERT INTO receipt_write_context VALUES ('fp2','s2',?)", (new_at,))
        plan = retention.compact(self.store, dry_run=True, now=T0)
        real = retention.compact(self.store, dry_run=False, now=T0)
        self.assertEqual(plan['write_log_prunable'], 0)
        self.assertEqual(real['write_log_removed'], 0)
        with writelog.connect_log(self.store) as log:
            self.assertEqual([r[0] for r in log.execute('SELECT fingerprint FROM receipt_write_context ORDER BY fingerprint')],
                             ['fp1', 'fp2'])
            self.assertEqual([r[0] for r in log.execute('SELECT session FROM write_log ORDER BY session')],
                             ['s1', 's2'])
        # Once the new date has held for a day, both old rows age out together.
        later = T0 + 86401
        self.assertEqual(retention.compact(self.store, dry_run=True, now=later)['write_log_prunable'], 2)
        self.assertEqual(retention.compact(self.store, dry_run=False, now=later)['write_log_removed'], 2)
        with writelog.connect_log(self.store) as log:
            self.assertEqual([r[0] for r in log.execute('SELECT fingerprint FROM receipt_write_context')], ['fp2'])
            self.assertEqual([r[0] for r in log.execute('SELECT session FROM write_log')], ['s2'])


class WorkerMaintenanceTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='v3-retention-worker-'))).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        home = self.root / 'home'
        home.mkdir()
        self.env = inherited_env(HOME=str(home), USERPROFILE=str(home), BEYIN_UPDATES_OFF='1',
                                 PYTHONDONTWRITEBYTECODE='1')

    def check_stamp(self):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            row = db.execute('SELECT value FROM metadata WHERE key=?', (retention.CHECK_KEY,)).fetchone()
        return row

    def test_drain_runs_maintenance_only_when_asked(self):
        with patch.dict(os.environ, {'BEYIN_V3_INTERNAL': '1'}):
            for event, flags in [('SessionStart', {}), ('Stop', {'maintenance': True})]:
                payload = dict(hook_event_name=event, session_id='s', event_id='retention-' + event)
                hook.enqueue_event(self.vault, self.state, payload, 'claude')
                self.assertEqual(hook.drain_queue(self.vault, self.state, **flags)['processed'], 1)
                self.assertEqual(bool(self.check_stamp()), bool(flags))

    def test_waited_hooks_never_ask_their_worker_for_maintenance(self):
        with patch.object(subprocess, 'Popen') as spawn:
            spawn.return_value.pid = None
            spawn.return_value.wait.return_value = spawn.return_value.returncode = 0
            for event in ('SessionStart', 'UserPromptSubmit', 'Stop', 'SessionEnd'):
                payload = dict(hook_event_name=event, session_id='retention-session', event_id='worker-' + event,
                               cwd=str(self.vault), prompt='Arşiv notu nerede?')
                args = ['--vault', self.vault, '--state', self.state, '--harness', 'claude']
                result = run_here(HOOK, args, self.root, self.env, payload)
                self.assertEqual(result.returncode, 0, result.stderr)
        workers = [call.args[0] for call in spawn.call_args_list if '--harness' in call.args[0]]
        self.assertEqual(['--maintenance' in command for command in workers], [False, False, True, True])


if __name__ == "__main__":
    unittest.main()
