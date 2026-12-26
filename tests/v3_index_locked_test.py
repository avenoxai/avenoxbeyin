#!/usr/bin/env python3
"""Read commands while another process holds the index write lock (#1739).

A listing opens the index read-only and does not wait. recap, history and journey need a source
sync first: an older index does not know what became private since, so they fail and say why.
"""
import contextlib
import importlib.util
import io
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
from beyin_v3_sync import SyncEngine
from beyin_entry import human_result
from v3_package_helpers import clean_environ

SPEC = importlib.util.spec_from_file_location('index_locked_cli', ROOT / 'scripts/beyin_v3.py')
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)
LISTINGS = (['observation', 'list'], ['learn', '--list'], ['audit'])


class IndexLockedTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix='v3-index-locked-')
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.note = self.vault / 'notes/pompa.md'
        self.write('internal')
        # The default 10 s wait is not what these tests measure. The listings load their own copy of
        # the runtime; give them this one, so the patches here reach them.
        for patcher in (clean_environ(), patch.object(cli, 'load_engine', lambda: runtime), patch.object(runtime.MemoryStore.__init__, '__defaults__', (False, 0.05))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, visibility):
        self.note.write_bytes(f'---\nid: pompa\nvisibility: {visibility}\n---\n# Pompa\n\nPompa testi tamam.\n'.encode())

    def index(self):
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        engine.receipt(event_id='pompa-1', harness='codex', session='session', summary='Pompa testi bitti.', refs=['notes/pompa.md'])
        engine.sync()

    def run_cli(self, *args):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            result, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), *args], return_result=True)
        return result, code, errors.getvalue()

    @contextlib.contextmanager
    def locked(self, mode='IMMEDIATE'):
        # Never open the database file itself meanwhile: closing it would drop this process's POSIX lock.
        holder = sqlite3.connect(self.state / 'memory.sqlite3', isolation_level=None)
        try:
            holder.execute('BEGIN ' + mode)
            yield
        finally:
            holder.close()

    def test_listings_neither_wait_nor_open_the_index_for_writing(self):
        self.index()
        for args in LISTINGS:
            with self.subTest(args):
                free = self.run_cli(*args)
                self.assertEqual(free[1:], (0, ''))
                with self.locked(), self.opened_once():
                    self.assertEqual(self.run_cli(*args), free)

    def test_a_listing_still_creates_a_missing_index(self):
        for args in LISTINGS:
            with self.subTest(args):
                self.assertEqual(self.run_cli(*args)[1], 0)
                self.assertTrue((self.state / 'memory.sqlite3').is_file())
                (self.state / 'memory.sqlite3').unlink()

    def test_a_listing_still_refuses_the_index_of_another_vault(self):
        self.index()
        self.vault = self.root / 'other'
        self.vault.mkdir()
        for args in LISTINGS:
            with self.subTest(args):
                result, code, _errors = self.run_cli(*args)
                self.assertEqual((code, result['message']), (1, 'runtime belongs to another vault'))

    def assertLocked(self, result, code):
        self.assertEqual((code, result), (1, {'error': 'OperationalError', 'message': 'database is locked',
                                              'hint': cli.INDEX_LOCKED_HINT}))

    @contextlib.contextmanager
    def opened_once(self):
        """Each open can wait out the lock, so a second one would double the wait."""
        original, opened = runtime.MemoryStore.__init__, []

        def init(store, *args, **kwargs):
            opened.append(1)
            return original(store, *args, **dict({'busy_timeout': 0.05}, **kwargs))
        with patch.object(runtime.MemoryStore, '__init__', init):
            yield
        self.assertEqual(len(opened), 1)

    def test_recap_history_and_journey_say_that_another_process_is_syncing(self):
        self.index()
        with self.locked():
            for args in (['recap'], ['recap', '--human'], ['history', 'pompa'], ['journey'], ['journey', '--details']):
                with self.subTest(args), self.opened_once():
                    result, code, errors = self.run_cli(*args)
                    self.assertLocked(result, code)
                    self.assertEqual(errors, '')
                    self.assertIn('baska bir islem', human_result(result, args[0]))

    def test_no_wait_never_reports_stale_data_and_can_retry(self):
        self.index()
        self.write('private')
        for args in (['recap'], ['history', 'pompa'], ['journey', '--details']):
            with self.subTest(args), self.locked(), self.opened_once():
                result, code, errors = self.run_cli(*args, '--no-wait')
                self.assertLocked(result, code)
                self.assertEqual(errors, '')
        self.write('internal')
        for args in (['recap'], ['history', 'pompa'], ['journey', '--details']):
            with self.subTest(args):
                result, code, _ = self.run_cli(*args, '--no-wait')
                self.assertEqual(code, 0, result)
                self.assertEqual(result, self.run_cli(*args)[0])

    def test_no_wait_does_not_apply_to_publication(self):
        result, code, errors = self.run_cli('--json', 'journey', '--write', '--no-wait')
        self.assertEqual((code, errors), (2, ''))
        self.assertIn('--no-wait', result['message'])
        self.assertFalse((self.state / 'memory.sqlite3').exists())

    def test_no_wait_reaches_the_connection_used_during_sync(self):
        self.index()
        original = SyncEngine.sync
        timeouts = []

        def sync(engine, *args, **kwargs):
            with engine.store._connect() as db:
                timeouts.append(db.execute('PRAGMA busy_timeout').fetchone()[0])
            return original(engine, *args, **kwargs)

        with patch.object(SyncEngine, 'sync', sync):
            for args in (['recap'], ['history', 'pompa'], ['journey']):
                self.assertEqual(self.run_cli(*args, '--no-wait')[1], 0)
                self.assertEqual(self.run_cli(*args)[1], 0)
        self.assertEqual(timeouts, [0, 50] * 3)

    def test_the_wait_for_the_index_ends_by_the_clock(self):
        self.index()
        for read_only in (True, False):
            store = runtime.MemoryStore(self.state, self.vault, read_only=read_only, busy_timeout=0.5)
            waits = []
            with self.subTest(read_only=read_only), self.locked('EXCLUSIVE'):
                for _ in range(3):
                    started = time.monotonic()
                    with self.assertRaisesRegex(sqlite3.OperationalError, 'locked'), store._connect() as db:
                        db.execute('SELECT 1 FROM records').fetchone()
                    waits.append(time.monotonic() - started)
                # The quickest of three: a busy machine is not the subject.
                self.assertGreaterEqual(min(waits), 0.45)
                # SQLite's own busy timeout needs about 1.1 seconds here on Windows.
                self.assertLess(min(waits), 0.9)

    def test_a_lock_taken_after_the_index_was_opened(self):
        self.index()
        original = SyncEngine.sync

        def sync(engine, *args, **kwargs):
            with self.locked():
                return original(engine, *args, **kwargs)
        for args in (['recap'], ['journey'], ['history', 'pompa']):
            with self.subTest(args), patch.object(SyncEngine, 'sync', sync):
                self.assertLocked(*self.run_cli(*args)[:2])

    def test_a_restored_note_that_is_now_private_is_not_shown(self):
        self.index()
        self.note.unlink()
        SyncEngine(self.vault, self.state).sync()
        self.write('private')
        with self.locked():
            result, code, _errors = self.run_cli('history', 'pompa')
        self.assertLocked(result, code)

    def test_a_listing_that_cannot_read_a_locked_index_waits_once(self):
        self.index()
        with self.locked('EXCLUSIVE'):
            for args in LISTINGS:
                with self.subTest(args), self.opened_once():
                    self.assertLocked(*self.run_cli(*args)[:2])

    def test_a_listing_opens_an_index_without_a_completed_sync_as_before(self):
        runtime.MemoryStore(self.state, self.vault)
        for args in LISTINGS:
            with self.subTest(args):
                self.assertEqual(self.run_cli(*args)[1], 0)
                with self.locked():
                    self.assertLocked(*self.run_cli(*args)[:2])

    def test_a_listing_opens_an_index_with_an_unknown_core_schema_as_before(self):
        for table in ('records', 'receipts', 'metadata', 'events'):
            self.index()
            with contextlib.closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
                db.execute(f'ALTER TABLE {table} ADD COLUMN generation')
                db.commit()
            for args in LISTINGS:
                with self.subTest(table=table, args=args):
                    result, code, _errors = self.run_cli(*args)
                    if table == 'metadata':  # 3.30.0 refuses this one when it opens the index
                        self.assertEqual((code, result['message']),
                                         (1, 'table metadata has 3 columns but 2 values were supplied'))
                        continue
                    self.assertEqual(code, 0)
                    with self.locked():
                        self.assertLocked(*self.run_cli(*args)[:2])
            (self.state / 'memory.sqlite3').unlink()

    def test_state_compact_on_a_locked_index_is_busy_and_changes_nothing(self):
        self.index()
        for mode in ('IMMEDIATE', 'EXCLUSIVE'):
            for args in (['state-compact'], ['state-compact', '--dry-run']):
                with self.subTest(mode=mode, args=args), self.locked(mode), self.opened_once():
                    result, code, errors = self.run_cli(*args)
                    self.assertEqual((result, code, errors), ({'status': 'busy', 'vacuum': 'skipped'}, 0, ''))
                    self.assertIn('hicbir sey degismedi', human_result(result, 'state-compact'))
        self.assertEqual(self.run_cli('state-compact')[0]['status'], 'compacted')
        # A lock that arrives while it works: the counts stay, and the reason is not "VACUUM: skipped".
        text = human_result({'status': 'busy', 'vacuum': 'skipped', 'events_removed': 3}, 'state-compact')
        self.assertIn('Silinen eski olay kaydi: 3', text)
        self.assertIn('Indeks su an kullaniliyor', text)

    def test_every_command_that_opens_the_index_says_who_holds_it(self):
        self.index()
        request = self.root / 'request.json'
        request.write_text('{"id": "x", "expected_revision": 1, "changes": {}}', encoding='utf-8')
        for args in (['sync'], ['context', 'pompa'], ['task-update', '--file', str(request)]):
            with self.subTest(args), self.locked():
                self.assertLocked(*self.run_cli(*args)[:2])
        with self.locked('EXCLUSIVE'):  # a read-only open: it said "read-only runtime is not initialized"
            self.assertLocked(*self.run_cli('context', '--no-sync', 'pompa')[:2])

    def test_another_database_error_gets_no_lock_hint(self):
        self.index()
        with patch.object(SyncEngine, 'sync', side_effect=sqlite3.OperationalError('disk I/O error')):
            result, code, _errors = self.run_cli('recap')
        self.assertEqual((code, result), (1, {'error': 'OperationalError', 'message': 'disk I/O error'}))


if __name__ == '__main__':
    unittest.main()
