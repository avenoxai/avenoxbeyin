#!/usr/bin/env python3
"""Listings can read a locked index. History needs a fresh privacy check (#1739)."""
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
from beyin_v3_sync import SyncEngine
from beyin_entry import human_result
from v3_line_endings_test import module
from v3_in_process import beyin_here, install_here
from v3_package_helpers import ScratchDirectory, clean_environ, isolated_env

cli = module(ROOT / 'scripts/beyin_v3.py', 'index_locked_cli')
LISTINGS = (['observation', 'list'], ['learn', '--list'], ['audit'])

class IndexLockedTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.note = self.vault / 'notes/pompa.md'
        self.write('internal')
        # Keep a regression from waiting for the full lock timeout.
        self.enterContext(clean_environ())
        self.enterContext(patch.object(cli, 'load_engine', lambda: runtime))
        self.enterContext(patch.object(runtime.MemoryStore.__init__, '__defaults__', (False, 0.05)))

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
        with contextlib.closing(sqlite3.connect(self.state / 'memory.sqlite3', isolation_level=None)) as db:
            db.execute('BEGIN ' + mode)
            yield

    def test_listings_neither_wait_nor_open_the_index_for_writing(self):
        for args in LISTINGS:
            self.assertEqual(self.run_cli(*args)[1], 0)
            (self.state / 'memory.sqlite3').unlink()  # each command creates a missing index
        self.index()
        for args in LISTINGS:
            with self.subTest(args=args):
                free = self.run_cli(*args)
                self.assertEqual(free[1:], (0, ''))
                with self.locked(), self.opened_once():
                    self.assertEqual(self.run_cli(*args), free)
                with self.locked('EXCLUSIVE'), self.opened_once():
                    self.assertLocked(*self.run_cli(*args)[:2])
        self.vault = self.root / 'other'
        self.vault.mkdir()
        for args in LISTINGS:
            result, code, _ = self.run_cli(*args)
            self.assertEqual((code, result['message']), (1, 'runtime belongs to another vault'))

    def assertLocked(self, result, code):
        self.assertEqual((code, result), (1, {'error': 'OperationalError', 'message': 'database is locked',
                                              'hint': cli.INDEX_LOCKED_HINT}))

    @contextlib.contextmanager
    def opened_once(self):
        """Each open can wait out the lock, so a second one would double the wait."""
        with patch.object(runtime.MemoryStore, '__init__', autospec=True,
                          side_effect=runtime.MemoryStore.__init__) as opened:
            yield
        self.assertEqual(opened.call_count, 1)

    def test_history_requires_a_fresh_privacy_check_with_or_without_no_wait(self):
        self.index()
        self.write('private')
        commands = (['recap'], ['history', 'pompa'], ['journey', '--details'])
        with self.locked():
            for args in (*commands, ['journey'], ['recap', '--human']):
                for flags in ((), ('--no-wait',)):
                    with self.subTest(args=args, flags=flags), self.opened_once():
                        result, code, errors = self.run_cli(*args, *flags)
                        self.assertLocked(result, code)
                        self.assertEqual(errors, '')
                        self.assertIn('başka bir işlem', human_result(result, args[0]))
        self.write('internal')
        for args in commands:
            result, code, _ = self.run_cli(*args, '--no-wait')
            self.assertEqual((code, result), (0, self.run_cli(*args)[0]))

    def test_no_wait_does_not_apply_to_publication(self):
        result, code, errors = self.run_cli('--json', 'journey', '--write', '--no-wait')
        self.assertEqual((code, errors), (2, ''))
        self.assertIn('--no-wait', result['message'])
        self.assertFalse((self.state / 'memory.sqlite3').exists())

    def test_no_wait_reaches_sqlite(self):
        self.index()
        original, timeouts = SyncEngine.sync, []

        def sync(engine, *args, **kwargs):
            with engine.store._connect() as db:
                timeouts.append(db.execute('PRAGMA busy_timeout').fetchone()[0])
            return original(engine, *args, **kwargs)

        with patch.object(SyncEngine, 'sync', sync):
            for args in (['recap'], ['history', 'pompa'], ['journey']):
                self.assertEqual(self.run_cli(*args, '--no-wait')[1], 0)
                self.assertEqual(self.run_cli(*args)[1], 0)
        self.assertEqual(timeouts, [0, 50] * 3)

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

    def test_listing_needs_a_writer_for_unfinished_sync_or_unknown_schema(self):
        for table in (None, 'records', 'receipts', 'metadata', 'events'):
            if table:
                self.index()
                with contextlib.closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
                    db.execute(f'ALTER TABLE {table} ADD COLUMN generation')
            else:
                runtime.MemoryStore(self.state, self.vault)
            for args in LISTINGS:
                with self.subTest(table=table, args=args):
                    result, code, _ = self.run_cli(*args)
                    if table == 'metadata':
                        self.assertEqual(code, 1)
                        self.assertIn('metadata', result['message'])
                    else:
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
                    self.assertIn('hiçbir şey değişmedi', human_result(result, 'state-compact'))
        self.assertEqual(self.run_cli('state-compact')[0]['status'], 'compacted')
        # A lock that arrives while it works: the counts stay, and the reason is not "VACUUM: skipped".
        text = human_result({'status': 'busy', 'vacuum': 'skipped', 'events_removed': 3}, 'state-compact')
        self.assertIn('Silinen eski olay kaydı: 3', text)
        self.assertIn('İndeks şu an kullanılıyor', text)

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

class IndexClaim(unittest.TestCase):
    def test_a_vault_that_comes_second_is_refused_and_leaves_no_note_behind(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        first, second, state = base / 'ilk', base / 'ikinci', base / 'durum'
        for vault in (first, second):
            vault.mkdir()
            (vault / 'not.md').write_text(vault.name + ' kasanın gizi\n', encoding='utf-8')
        winners = []

        class Slow(sqlite3.Connection):
            def execute(self, sql, *args):
                row = super().execute(sql, *args)
                if not winners and "FROM metadata WHERE key='vault_root'" in sql:
                    winners.append(None)
                    winners[0] = SyncEngine(first, state)  # opens it between the look and the claim
                return row

        connect = sqlite3.connect
        with patch.object(sqlite3, 'connect', lambda *args, **options: connect(*args, **{**options, 'factory': Slow})):
            with self.assertRaisesRegex(ValueError, 'belongs to another vault'):
                SyncEngine(second, state)
        winner, = winners
        self.addCleanup(winner.store.close)
        winner.sync()
        self.assertEqual([record['text'].strip() for record in winner.store._records()], ['ilk kasanın gizi'])  # CRLF on Windows

# #587: distinguish an unreadable index from an empty one.
class IndexDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1')
        self.source = 'project/3rdparty/README.md'
        self.note = self.vault / self.source
        self.note.parent.mkdir(parents=True)
        self.note.write_bytes(b'Synthetic upstream note.\n')
        installed = install_here(self.vault, self.state, self.env, '--version', '3.0.0')
        self.assertEqual(installed.returncode, 0, installed.stderr)

    def cli(self, *args):
        done = beyin_here(self.vault, self.env, *args)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stderr, b'')
        return done.stdout.decode('utf-8')

    def sql(self, query, parameters=()):
        with contextlib.closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            return db.execute(query, parameters).fetchall()

    def test_corrupt_record_is_unavailable_without_leaking_content_or_rewriting_data(self):
        self.cli('sync')
        healthy = json.loads(self.cli('doctor'))['index_exclusions']
        self.assertEqual(healthy['vendored_hint']['notes'], 1)
        settings = self.state / 'index.json'
        settings.write_bytes(b'{"excluded_dirs": ["target"]}\n')
        canary = '{SYNTHETIC_PRIVATE_RECORD_CANARY'
        self.sql('UPDATE records SET payload=? WHERE id=(SELECT id FROM markdown_sources WHERE source=?)',
                 (canary, self.source))
        notes_before, settings_before = self.note.read_bytes(), settings.read_bytes()
        text = self.cli('doctor', '--json')
        result = json.loads(text)
        self.assertEqual(result['index_exclusions'], {'status': 'unavailable', 'error': 'JSONDecodeError'})
        self.assertIn('state_storage', result)
        self.assertNotIn(canary, text)
        human = self.cli('doctor', '--human')
        self.assertIn('İndeks kapsamı denetlenemedi (JSONDecodeError)', human)
        self.assertNotIn('index.json geçersiz', human)
        self.assertNotIn('her şey indeksleniyor', human)
        self.assertNotIn(canary, human)
        self.assertEqual(self.note.read_bytes(), notes_before)
        self.assertEqual(settings.read_bytes(), settings_before)
        self.assertEqual(self.sql('SELECT payload FROM records WHERE id='
                                 '(SELECT id FROM markdown_sources WHERE source=?)', (self.source,)), [(canary,)])

    def test_broken_index_schema_is_not_treated_as_missing_table(self):
        self.cli('sync')
        self.sql('ALTER TABLE markdown_sources RENAME COLUMN source TO broken_source')
        result = json.loads(self.cli('doctor'))
        self.assertEqual(result['index_exclusions'], {'status': 'unavailable', 'error': 'OperationalError'})
        self.assertIn('state_storage', result)
        self.assertIn('İndeks kapsamı denetlenemedi (OperationalError)', self.cli('doctor', '--human'))
        columns = [row[1] for row in self.sql('PRAGMA table_info(markdown_sources)')]
        self.assertIn('broken_source', columns, 'doctor must not attempt to repair the index')
        self.assertNotIn('source', columns)

    def test_missing_markdown_table_keeps_the_empty_index_report(self):
        self.sql('DROP TABLE IF EXISTS markdown_sources')
        result = json.loads(self.cli('doctor'))['index_exclusions']
        self.assertEqual((result['status'], result['excluded_dirs']), ('none', []))
        self.assertNotIn('İndeks kapsamı denetlenemedi', self.cli('doctor', '--human'))
        self.assertEqual(self.sql("SELECT name FROM sqlite_master WHERE name='markdown_sources'"), [])

    def test_invalid_settings_keep_their_existing_diagnostic(self):
        self.cli('sync')
        settings = self.state / 'index.json'
        settings.write_bytes(b'{not valid JSON')
        result = json.loads(self.cli('doctor'))['index_exclusions']
        self.assertEqual((result['status'], result['error']), ('invalid', 'not valid JSON'))
        self.assertEqual(result['vendored_hint']['notes'], 1)
        human = self.cli('doctor', '--human')
        self.assertIn('index.json geçersiz (not valid JSON)', human)
        self.assertNotIn('İndeks kapsamı denetlenemedi', human)
        self.assertEqual(settings.read_bytes(), b'{not valid JSON')

if __name__ == '__main__':
    unittest.main()
