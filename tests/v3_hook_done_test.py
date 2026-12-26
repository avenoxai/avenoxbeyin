#!/usr/bin/env python3
"""#304: bounded hook acknowledgements, durable dedupe and doctor migration."""
from contextlib import closing
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from v3_hook_test import CLI, HOOK, SCRIPTS, HookCase, digest
from v3_package_helpers import HANG_GUARD, inherited_env

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_hook as hook  # noqa: E402
import beyin_v3_hook_done as ledger  # noqa: E402


class HookDoneLedgerTest(HookCase):
    def setUp(self):
        super().setUp()
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.addCleanup(self.store.close)
        self.done = self.state / 'hook-done'
        self.done.mkdir()

    def marker(self, name, harness='claude', event='SessionEnd', old=True, text=None):
        key = digest(name)
        path = self.done / (key + '.json')
        path.write_text(text or json.dumps({'harness': harness, 'event': event, 'session': 'private-session',
                                            'at': 123}), encoding='utf-8')
        if old:
            stamp = time.time() - ledger.RETENTION_SECONDS - 60
            os.utime(path, (stamp, stamp))
        return key, path

    def query(self, statement, *values, database=None):
        with closing(sqlite3.connect(database or self.store.database)) as db, db:
            return db.execute(statement, values).fetchall()

    def set_last_scan(self, value):
        self.query("INSERT OR REPLACE INTO metadata(key,value) VALUES('hook_done_last_scan', ?)", str(value))

    def last_scan(self):
        (value,), = self.query("SELECT value FROM metadata WHERE key='hook_done_last_scan'")
        return float(value)

    def acknowledged(self, key):
        return ledger.acknowledged(self.state, key)

    def summary(self):
        """How many events doctor counts, and which it names for each client that was seen."""
        report = ledger.summary(self.state, ('claude', 'codex'))
        return report['acknowledged_events'], {name: row['events'] for name, row in report['lifecycle'].items()
                                               if row['status'] != 'never_seen'}

    def assertNoScan(self, **options):
        with patch.object(Path, 'glob', side_effect=AssertionError('unexpected directory scan')):
            self.assertEqual(ledger.prune(self.store, **options), 0)

    def refuse(self, refused, error):
        """Removing this one file fails."""
        original = Path.unlink

        def remove(path, *args, **kwargs):
            if path == refused:
                raise error
            return original(path, *args, **kwargs)
        return patch.object(Path, 'unlink', remove)

    def test_lazy_migration_and_deduplication(self):
        key, old = self.marker('legacy', event='SessionStart')
        self.assertEqual(self.query("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hook_done_ledger'"), [])
        self.assertFalse(self.acknowledged(key))
        self.assertEqual(self.summary()[0], 1)
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertFalse(old.exists())
        self.assertNoScan()
        self.assertTrue(self.acknowledged(key))
        report = ledger.summary(self.state, ('claude', 'codex'))
        self.assertEqual(report['lifecycle']['claude'], {'status': 'observed_metadata', 'events': ['SessionStart']})
        self.assertEqual(report['lifecycle']['codex']['status'], 'never_seen')
        # Nothing else of the event is kept, such as its session.
        self.assertEqual(self.query('SELECT * FROM hook_done_ledger'), [(key, 'claude', 'SessionStart')])

    def test_a_new_ledger_stores_the_key_once_and_an_old_one_keeps_working(self):
        key, _ = self.marker('first')
        self.assertEqual(ledger.prune(self.store), 1)
        # The automatic index would hold every 64 character key a second time.
        self.assertEqual(self.query('PRAGMA index_list(hook_done_ledger)')[0][3], 'pk')
        with self.assertRaises(sqlite3.OperationalError):
            self.query('SELECT rowid FROM hook_done_ledger')
        self.assertTrue(self.acknowledged(key))

        state = self.root / 'old-state'
        old = runtime.MemoryStore(state, self.vault)
        self.addCleanup(old.close)
        self.query('CREATE TABLE hook_done_ledger (key TEXT PRIMARY KEY, harness TEXT NOT NULL, event TEXT NOT NULL)',
                   database=old.database)
        self.query("INSERT INTO hook_done_ledger VALUES(?,'claude','Stop')", 'a' * 64, database=old.database)
        self.done = state / 'hook-done'
        self.done.mkdir()
        second, _ = self.marker('second')
        self.assertEqual(ledger.prune(old), 1)
        self.assertTrue(ledger.acknowledged(state, 'a' * 64))
        self.assertTrue(ledger.acknowledged(state, second))

    def test_a_new_event_never_waits_for_the_index_and_a_named_one_is_queued_once(self):
        with closing(sqlite3.connect(self.store.database, timeout=0, isolation_level=None)) as db:
            db.execute('BEGIN EXCLUSIVE')  # a long sync holds the index like this
            key = hook.enqueue_event(self.vault, self.state, {'hook_event_name': 'Stop', 'session_id': 's'}, 'claude')
            self.assertEqual([path.stem for path in self.queued()], [key])
            db.execute('ROLLBACK')
        named = {'hook_event_name': 'Stop', 'session_id': 's', 'event_id': 'ayni'}
        key, path = self.marker('ayni')
        self.assertEqual(hook.enqueue_event(self.vault, self.state, named, 'claude'), key)
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertFalse(path.exists())
        self.assertEqual(hook.enqueue_event(self.vault, self.state, named, 'claude'), key)
        self.assertEqual(len(self.queued()), 1)

    def test_actual_queue_drain_and_late_replay(self):
        self.seed()
        payload = {'event_id': 'e2e-replay', 'session_id': 'synthetic', 'hook_event_name': 'SessionEnd'}
        key = hook.enqueue_event(self.vault, self.state, payload, 'claude')
        self.assertEqual(len(self.queued()), 1)
        result = hook.drain_queue(self.vault, self.state)
        self.assertEqual((result['processed'], result['failed']), (1, 0))
        self.assertTrue((self.done / (key + '.json')).exists())
        # The drain made a fresh retention scan, so this is the next week and not a forced scan.
        self.assertEqual(ledger.prune(self.store, now=time.time() + ledger.RETENTION_SECONDS + 60), 1)
        self.assertFalse((self.done / (key + '.json')).exists())
        self.assertEqual(hook.enqueue_event(self.vault, self.state, payload, 'claude'), key)
        self.assertEqual(self.queued(), [])

    def test_recent_files_remain_and_empty_scan_is_throttled(self):
        key, recent = self.marker('recent', old=False)
        self.assertEqual(ledger.prune(self.store), 0)
        self.assertTrue(recent.exists())
        self.assertNoScan()
        self.assertFalse(self.acknowledged(key))

    def test_batch_limit_drains_backlog_without_forgetting(self):
        items = [self.marker(f'older-{i}') for i in range(ledger.BATCH_SIZE + 1)]
        self.assertEqual(ledger.prune(self.store), ledger.BATCH_SIZE)
        self.assertEqual(len(list(self.done.glob('*.json'))), 1)
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertEqual(list(self.done.glob('*.json')), [])
        self.assertEqual(self.summary()[0], len(items))
        self.assertTrue(all(self.acknowledged(key) for key, _path in items))

    def test_sql_error_cannot_delete_unarchived_marker(self):
        key, old = self.marker('error')
        with patch.object(ledger, '_CREATE', 'INVALID SQL'), self.assertRaises(sqlite3.OperationalError):
            ledger.prune(self.store)
        self.assertTrue(old.exists())
        self.assertFalse(self.acknowledged(key))
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertTrue(self.acknowledged(key))

    def test_failure_after_commit_is_retryable_and_not_double_counted(self):
        key, old = self.marker('interrupted')
        with self.refuse(old, OSError('simulated interruption after DB commit')), self.assertRaises(OSError):
            ledger.prune(self.store)
        self.assertTrue(old.exists())
        self.assertTrue(self.acknowledged(key))
        self.assertEqual(self.summary(), (1, {'claude': ['SessionEnd']}))
        # Doctor may also find the file in the folder and see it gone when it reads it.
        real_read_text = Path.read_text

        def disappearing(path, *args, **kwargs):
            if path == old:
                raise FileNotFoundError('marker removed after glob')
            return real_read_text(path, *args, **kwargs)
        with patch.object(Path, 'read_text', disappearing):
            self.assertEqual(self.summary(), (1, {'claude': ['SessionEnd']}))
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertFalse(old.exists())

    def test_prune_database_lock_fails_open_without_crashing(self):
        _, old = self.marker('locked')
        self.query(ledger._CREATE)
        self.store.busy_timeout = 0.05  # this test holds the competing lock until prune returns
        with closing(sqlite3.connect(self.store.database)) as locker:
            locker.execute('BEGIN EXCLUSIVE')
            self.assertEqual(ledger.prune(self.store), 0)
        self.assertTrue(old.exists())

    def test_invalid_or_symlinked_file_is_never_deleted(self):
        key, invalid = self.marker('invalid', text='{bad-json')
        external = self.root / 'outside.json'
        external.write_text('{"harness":"claude","event":"Stop"}', encoding='utf-8')
        link = self.done / (digest('link') + '.json')
        try:
            link.symlink_to(external)
        except (OSError, NotImplementedError):
            link = None
        self.assertEqual(ledger.prune(self.store), 0)
        self.assertTrue(invalid.exists())
        self.assertFalse(self.acknowledged(key))
        self.assertTrue(external.exists())
        if link is not None:
            self.assertTrue(link.is_symlink())

    def test_symlinked_archive_directory_is_not_pruned(self):
        external = self.root / 'external-done'
        self.done.rename(external)
        try:
            self.done.symlink_to(external, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlink unavailable')
        _key, old = self.marker('external-history')
        before = old.read_bytes()
        self.assertEqual(ledger.prune(self.store), 0)
        self.assertEqual(old.read_bytes(), before)

    def test_doctor_cli_reports_recent_and_archived_history(self):
        self.marker('old-claude', event='SessionStart')
        _, live = self.marker('recent-codex', harness='codex', event='Stop', old=False)
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertTrue(live.exists())
        self.assertEqual(self.summary(), (2, {'claude': ['SessionStart'], 'codex': ['Stop']}))
        report = self.cli('doctor')
        self.assertEqual(report['acknowledged_events'], 2)
        self.assertEqual(report['lifecycle']['claude']['events'], ['SessionStart'])
        self.assertEqual(report['lifecycle']['codex']['events'], ['Stop'])

    def test_a_write_cut_halfway_does_not_stop_the_hook_and_doctor(self):
        # The child ends inside a transaction whose first pages are already in the database file.
        cut = ('import os, sqlite3, sys\n'
               'db = sqlite3.connect(sys.argv[1], isolation_level=None)\n'
               "db.execute('PRAGMA cache_size=5')\n"
               "db.execute('BEGIN IMMEDIATE')\n"
               "db.execute('CREATE TABLE cut(x)')\n"
               "db.executemany('INSERT INTO cut VALUES (?)', [('y' * 3000,)] * 400)\n"
               'os._exit(9)\n')
        journal = self.state / 'memory.sqlite3-journal'
        prompt = json.dumps({'hook_event_name': 'UserPromptSubmit', 'session_id': 's', 'cwd': str(self.vault),
                             'prompt': 'Kira bedeli hakkında ne biliyoruz'})
        for script, args, text in ((CLI, ['doctor'], None), (HOOK, ['--harness', 'claude'], prompt)):
            with self.subTest(script=script.name):
                self.assertEqual(subprocess.run([sys.executable, '-c', cut, str(self.store.database)]).returncode, 9)
                self.assertGreater(journal.stat().st_size, 0)
                done = subprocess.run([sys.executable, '-B', str(script), *self.place(), *args], input=text, text=True,
                                      encoding='utf-8', capture_output=True, timeout=HANG_GUARD, cwd=self.vault,
                                      env=inherited_env(BEYIN_V3_NO_SPAWN='1'))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn('failed or conflicted', done.stdout)
                self.assertFalse(journal.exists())
                self.assertEqual(self.query("SELECT 1 FROM sqlite_master WHERE name='cut'"), [])

    def test_prune_survives_permission_error_on_unlink(self):
        """On Windows a file held open cannot be removed; the others still are."""
        _, held = self.marker('file1', event='SessionStart')
        _, other = self.marker('file2')
        with self.refuse(held, PermissionError(13, 'Permission denied')):
            self.assertEqual(ledger.prune(self.store), 1)
        self.assertTrue(held.exists())
        self.assertFalse(other.exists())

    def test_prune_recovers_from_a_last_scan_that_cannot_be_right(self):
        week = 7 * 86400
        start = time.time()
        for index, bad in enumerate(('corrupt', 'inf', '-inf', 'nan', start + week)):  # the last: clock set back
            with self.subTest(bad=bad):
                now = start + index * (ledger.CHECK_INTERVAL_SECONDS + 120)
                key, old = self.marker(f'bad-meta-{index}')
                self.set_last_scan(bad if index < 4 else now + week)
                self.assertEqual(ledger.prune(self.store, now=now), 1)
                self.assertFalse(old.exists())
                self.assertTrue(self.acknowledged(key))
                self.assertTrue(math.isfinite(self.last_scan()))
                self.assertEqual(self.last_scan(), now)
                self.assertNoScan(now=now + 1)
        # An empty folder with a stamp of the future starts again from now as well.
        self.set_last_scan(now + week)
        self.assertEqual(ledger.prune(self.store, now=now + 5), 0)
        self.assertEqual(self.last_scan(), now + 5)
        self.assertNoScan(now=now + 6)

    def test_prune_keeps_a_newer_stamp_written_meanwhile(self):
        now = time.time()
        for label, prior in (('old', now - ledger.CHECK_INTERVAL_SECONDS - 60), ('future', now + 7 * 86400)):
            with self.subTest(concurrent=label):
                _, path = self.marker(f'concurrent-{label}')
                self.set_last_scan(prior)
                real_unlink = Path.unlink

                def unlink_and_bump(removed, *args, **kwargs):
                    real_unlink(removed, *args, **kwargs)
                    if removed == path:
                        self.set_last_scan(now + 100)
                with patch.object(Path, 'unlink', unlink_and_bump):
                    self.assertEqual(ledger.prune(self.store, now=now), 1)
                self.assertEqual(self.last_scan(), now + 100)


if __name__ == '__main__':
    unittest.main()
