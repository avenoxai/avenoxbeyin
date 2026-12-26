#!/usr/bin/env python3
"""Who opens the index: commands beside a process that holds it (#1739), two vaults with one new state
folder, and commands that never sync and so never load the sync engine (#233).

A listing opens the index read-only and does not wait. recap, history and journey need a source
sync first: an older index does not know what became private since, so they fail and say why.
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
from v3_in_process import install_here, run_here
from v3_package_helpers import clean_environ, isolated_env, run_python

CLI = ROOT / 'scripts/beyin_v3.py'
HOOK = ROOT / 'template/.claude/scripts/beyin_v3_hook.py'
SPEC = importlib.util.spec_from_file_location('index_locked_cli', CLI)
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
        for patcher in (clean_environ(), patch.object(cli, 'load_engine', lambda: runtime),
                        patch.object(runtime.MemoryStore.__init__, '__defaults__', (False, 0.05))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, visibility):
        header = f'---\nid: pompa\nvisibility: {visibility}\n---\n'
        self.note.write_bytes((header + '# Pompa\n\nPompa testi tamam.\n').encode())

    def index(self):
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        engine.receipt('pompa-1', 'Pompa testi bitti.', ['notes/pompa.md'], 'codex', session='session')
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
                    self.assertIn('başka bir işlem', human_result(result, args[0]))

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
        self.index()
        database = self.state / 'memory.sqlite3'
        indexed = database.read_bytes()
        for table in ('records', 'receipts', 'metadata', 'events'):
            database.write_bytes(indexed)
            with contextlib.closing(sqlite3.connect(database)) as db:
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

    def test_a_vault_that_comes_second_is_refused_and_leaves_no_note_behind(self):
        # Two vaults open the same new state folder at the same moment.
        first, second, state = self.root / 'ilk', self.root / 'ikinci', self.root / 'durum'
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
        self.assertEqual([record['text'] for record in winner.store._records()], ['ilk kasanın gizi\n'])


CLI_WRAPPER = '''import contextlib, importlib.util, io, json, sys
cli, vault, state = sys.argv[1:4]
spec = importlib.util.spec_from_file_location('cli_under_test', cli)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    code = module.main(['--vault', vault, '--state', state, *sys.argv[4:]])
sys.stdout.write('REPORT:' + json.dumps({'code': code, 'result': json.loads(buffer.getvalue()),
                                         'sync_imported': 'beyin_v3_sync' in sys.modules}))
'''

HOOK_WRAPPER = '''import contextlib, importlib.util, io, json, sys
hook, vault, state = sys.argv[1:4]
payload = (json.loads(sys.argv[4]) if len(sys.argv) > 4 else
           {'hook_event_name': 'UserPromptSubmit', 'session_id': 'lazy-sync', 'prompt': 'quartzlazyanchor karari neydi'})
sys.path.insert(0, str(__import__('pathlib').Path(hook).parent))
spec = importlib.util.spec_from_file_location('hook_under_test', hook)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
module.HOOK_BUDGET = 60  # what the turn says, not how fast
sys.argv = ['hook', '--vault', vault, '--state', state, '--harness', 'claude']
sys.stdin = io.StringIO(json.dumps(payload))
buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    module.main()
sys.stdout.write('REPORT:' + json.dumps({'output': buffer.getvalue(),
                                         'sync_imported': 'beyin_v3_sync' in sys.modules}))
'''


class LazySyncImportTest(unittest.TestCase):
    """The wrappers show what one command imported. By name order, doctor runs before a prompt adds its table."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='v3-lazy-sync-')
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        cls.vault, cls.state = cls.root / 'vault', cls.root / 'state'
        cls.vault.mkdir()
        (cls.root / 'home').mkdir()
        cls.env = dict(isolated_env(cls.root / 'home'), BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1')
        installed = install_here(cls.vault, cls.state, cls.env, repeated=False)
        assert installed.returncode == 0, installed.stderr
        (cls.vault / 'notes').mkdir()
        (cls.vault / 'notes/lazy.md').write_text(
            '---\nid: lazy-note\nkind: fact\n---\nQuartzlazyanchor karari kesinlesti.\n', encoding='utf-8')
        SyncEngine(cls.vault, cls.state).sync()

    def report(self, name, body, arguments, process=False):
        path = self.root / name
        path.write_text(body, encoding='utf-8')
        result = (run_python if process else run_here)(path, arguments, ROOT, self.env)
        text = result.stdout.decode('utf-8', errors='replace')
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        self.assertIn('REPORT:', text)
        return json.loads(text.split('REPORT:', 1)[1])

    def command(self, *arguments, process=False):
        report = self.report('cli_wrapper.py', CLI_WRAPPER, [CLI, self.vault, self.state, *arguments], process)
        self.assertEqual(report['code'], 0, report)
        return report['result'], report['sync_imported']

    def hook(self, *payload, process=False):
        report = self.report('hook_wrapper.py', HOOK_WRAPPER, [HOOK, self.vault, self.state, *payload], process)
        self.assertFalse(report['sync_imported'])
        return report['output']

    def test_commands_without_sync_skip_the_sync_engine(self):
        for arguments, key in ((('preferences',), 'preferences'), (('skill-sync',), 'synced'),
                               (('companion-compact', '--dry-run'), None), (('jev', 'status'), None)):
            with self.subTest(command=arguments):
                result, imported = self.command(*arguments, process=arguments == ('preferences',))
                self.assertFalse(imported)
                if key:
                    self.assertIn(key, result)
        # A write still finds its lazily imported helpers through the scripts path.
        written, _ = self.command('preferences', '--threads-chars', '7000')
        self.assertEqual(written['companion_limits']['Threads.md'], 7000)

    def test_commands_that_sync_still_load_the_engine(self):
        self.assertTrue(self.command('sync')[1])
        self.assertNotIn('error', self.command('doctor')[0]['task_completion'])

    def test_prompt_context_reads_the_store_without_the_sync_engine(self):
        self.assertIn('lazy-note', self.hook(process=True))
        self.command('receipt', '--event-id', 'lazy-receipt', '--harness', 'claude', '--session', 'lazy-author',
                     '--summary', 'Calibration was checked.', '--ref', 'notes/lazy.md')
        output = self.hook()
        self.assertIn('Calibration was checked.', output)
        self.assertIn('Referenced writes at submission:', output)

    def test_session_start_due_review_notice_skips_the_sync_engine(self):
        (self.vault / 'notes/lazy-review.md').write_text(
            '---\nid: lazy-review\nkind: idea\nreview_at: 2020-01-02\n---\nRevisit the lazy idea.\n', encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()
        payload = {'hook_event_name': 'SessionStart', 'session_id': 'lazy-review', 'source': 'startup'}
        self.assertIn('Due reviews: 1; oldest 2020-01-02.', self.hook(json.dumps(payload)))

    def test_sync_engine_loads_the_secret_scanner_only_to_scan(self):
        report = self.report('secret_probe.py', '''import json, sys
sys.path.insert(0, sys.argv[1])
import beyin_v3_sync
before = 'beyin_v3_secrets' in sys.modules
text, count = beyin_v3_sync.redact_secrets('token: ' + 'ghp_' + 'A' * 36, sys.argv[2])
sys.stdout.write('REPORT:' + json.dumps({'before': before, 'after': 'beyin_v3_secrets' in sys.modules,
                                         'count': count, 'leaked': 'A' * 36 in text}))
''', [HOOK.parent, self.root / 'probe-state'])
        self.assertEqual(report, {'before': False, 'after': True, 'count': 1, 'leaked': False})


if __name__ == '__main__':
    unittest.main()
