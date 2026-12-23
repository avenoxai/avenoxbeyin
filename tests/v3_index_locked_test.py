#!/usr/bin/env python3
"""Read commands while another process holds the index write lock (#1739).

A listing opens the index read-only and does not wait. recap, history and journey try their source
sync first, then answer from the last index and say so.
"""
import contextlib
import importlib.util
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
        # The default 10 s wait is not what these tests measure.
        for patcher in (clean_environ(), patch.object(runtime.MemoryStore.__init__, '__defaults__', (False, 0.05))):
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
                with self.locked(), patch.object(runtime.MemoryStore, '_require_writable', side_effect=AssertionError):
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

    def test_recap_and_journey_answer_from_the_last_index(self):
        self.index()
        for args in (['recap'], ['journey']):
            with self.subTest(args):
                free, code, _errors = self.run_cli(*args)
                self.assertEqual(code, 0)
                self.assertNotIn('source_sync', free)
                with self.locked():
                    result, code, _errors = self.run_cli(*args)
                self.assertEqual(code, 0, result)
                self.assertEqual([w['kind'] for w in result.pop('source_sync')['warnings']], ['index_locked'])
                self.assertTrue(result.pop('partial'))
                self.assertEqual(result, free)

    def test_history_answers_from_the_last_index_and_warns_on_stderr(self):
        self.index()
        free, _code, errors = self.run_cli('history', 'pompa')
        self.assertTrue(free)
        self.assertEqual(errors, '')
        with self.locked():
            result, code, errors = self.run_cli('history', 'pompa')
        self.assertEqual((result, code), (free, 0))
        self.assertEqual(json.loads(errors)['source_sync']['warnings'], [cli.INDEX_LOCKED])

    def test_a_lock_taken_after_the_index_was_opened(self):
        self.index()
        original = SyncEngine.sync

        def sync(engine, *args, **kwargs):
            with self.locked():
                return original(engine, *args, **kwargs)
        for args in (['recap'], ['journey'], ['history', 'pompa']):
            with self.subTest(args), patch.object(SyncEngine, 'sync', sync):
                result, code, errors = self.run_cli(*args)
                self.assertEqual(code, 0, result)
                self.assertIn('index_locked', json.dumps(result) + errors)
        self.write('private')
        with patch.object(SyncEngine, 'sync', sync):
            result, code, _errors = self.run_cli('recap')
        self.assertEqual(code, 0, result)
        self.assertNotIn('Pompa testi bitti.', json.dumps(result))

    def test_a_note_made_private_since_the_last_sync_stays_withheld(self):
        self.index()
        self.assertIn('Pompa testi bitti.', json.dumps(self.run_cli('recap')[0]))
        self.write('private')
        with self.locked():
            for args in (['recap'], ['recap', '--human'], ['recap', '--human', '--days', '3']):
                with self.subTest(args):
                    result, code, _errors = self.run_cli(*args)
                    self.assertEqual(code, 0, result)
                    self.assertNotIn('Pompa testi bitti.', json.dumps(result))
                    self.assertNotIn('notes/pompa.md', json.dumps(result))
            self.assertEqual(self.run_cli('history', 'pompa')[:2], ([], 0))

    def test_people_are_told_too(self):
        self.index()
        with self.locked():
            for args in (['recap', '--human'], ['recap', '--human', '--since', '2026-01-01'], ['journey', '--human']):
                with self.subTest(args):
                    result, code, _errors = self.run_cli(*args)
                    self.assertEqual(code, 0, result)
                    if 'daily_summary' in result:
                        from beyin_v3_recap import format_human
                        text = format_human(result)
                    else:
                        text = human_result(result, args[0])
                    self.assertIn('kilitli', text)
                    self.assertNotIn('okunamadı', text)

    def test_the_journey_page_is_not_published_from_an_unsynced_index(self):
        self.index()
        with self.locked():
            result, code, _errors = self.run_cli('journey', '--write')
        self.assertEqual((code, result['error']), (1, 'ValueError'))
        self.assertFalse((self.vault / 'knowledge/v3/journey.md').exists())

    def test_without_a_readable_index_the_lock_is_still_named(self):
        self.index()
        with self.locked('EXCLUSIVE'), patch.object(cli, 'last_index', side_effect=cli.last_index) as last:
            result, code, _errors = self.run_cli('recap')
        last.assert_called_once()
        self.assertEqual((code, result), (1, {'error': 'OperationalError', 'message': 'database is locked'}))

    def test_other_database_errors_are_not_answered_from_the_last_index(self):
        self.index()
        for step in ('__init__', 'sync'):
            with self.subTest(step), patch.object(SyncEngine, step, side_effect=sqlite3.OperationalError('disk I/O error')):
                result, code, _errors = self.run_cli('recap')
                self.assertEqual((code, result['message']), (1, 'disk I/O error'))


if __name__ == '__main__':
    unittest.main()
