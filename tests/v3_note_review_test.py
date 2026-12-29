"""PR #412 regressions: competing writers, committed writes, aliases and usage."""
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
import base64
import csv
import runpy
import shutil
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_note_metadata as note_metadata
import beyin_v3_notes as notes
import beyin_v3_sync as sync
import beyin_v3_sync
import beyin_v3_notes
import beyin_v3_companion as companion
import beyin_v3_index as index_settings
import beyin_v3_projects as projects
import beyin_v3_workspaces as workspaces
from beyin_v3 import default_state
from beyin_v3_sync import SyncEngine
from beyin_v3_notes import LOCAL_DIRECTORY, NoteConflict, locked
from v3_package_helpers import clean_environ, inherited_env, isolated_env
from v3_in_process import as_text, install_here, run_here
from v3_package_helpers import ScratchDirectory

SPEC = importlib.util.spec_from_file_location('note_review_cli', ROOT / 'scripts/beyin_v3.py')
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)


class NoteReviewTest(unittest.TestCase):
    def setUp(self):
        self.temp = ScratchDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name) / 'vault'
        self.vault.mkdir()
        # /var vs /private/var and Windows 8.3 temp aliases are one location.
        self.vault = self.vault.resolve()
        self.state = (Path(self.temp.name) / 'state').resolve()
        self.engine = sync.SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.env = dict(os.environ, BEYIN_V3_NO_SPAWN='1')
        self.env.pop('CLAUDE_CODE_SESSION_ID', None)
        self.env.pop('ANTIGRAVITY_CONVERSATION_ID', None)
        self.env.pop('PI_SESSION_ID', None)

    def write(self, source='Project/Threads.md', raw=b'alpha\nbeta\n'):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path

    def request(self, source='Project/Threads.md'):
        return {'source': source, 'expected_sha256': hashlib.sha256(b'alpha\nbeta\n').hexdigest(),
                'edits': [{'old': 'alpha', 'new': 'ALPHA'}]}

    def command(self, *args):
        return [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                '--state', str(self.state), *args]

    def test_note_create_respects_another_process_note_writer_lock(self):
        # Different state directories must still share the same vault-local lock.
        # A short child timeout makes this deterministic without scheduler sleeps.
        code = '''import json, sys
import beyin_v3_sync as sync
engine = sync.SyncEngine(sys.argv[1], sys.argv[2])
original = sync.note_locked
lock_calls = 0
def bounded(engine):
    global lock_calls
    lock_calls += 1
    return original(engine, timeout=0.1)
# note_create calls the imported alias, not notes.locked dynamically.
sync.note_locked = bounded
try:
    result = engine.note_create('notes/new.md', 'competing writer')
except Exception as exc:
    result = {'error': type(exc).__name__}
result['lock_calls'] = lock_calls
print(json.dumps(result))
'''
        env = dict(self.env, PYTHONPATH=str(ROOT / 'template/.claude/scripts'))
        with notes.locked(self.engine):
            child = subprocess.run([sys.executable, '-c', code, str(self.vault),
                                    str(Path(self.temp.name) / 'other-state')],
                                   text=True, capture_output=True, env=env, timeout=20)
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertEqual(json.loads(child.stdout), {'error': 'NoteConflict', 'lock_calls': 1})
        self.assertFalse((self.vault / 'notes/new.md').exists())
        self.engine.note_edit({'source': 'notes/new.md', 'expected_sha256': None,
                               'content': 'note-edit writer'})
        with self.assertRaisesRegex(ValueError, 'source exists'):
            self.engine.note_create('notes/new.md', 'competing writer')
        self.assertEqual((self.vault / 'notes/new.md').read_bytes(), b'note-edit writer')

    def test_empty_lock_waits_without_writing_before_acquisition(self):
        # A byte-range lock may extend beyond EOF. Its owner need not write a
        # sentinel: Windows rejects another handle's write to the locked byte.
        folder = self.vault / notes.LOCAL_DIRECTORY
        folder.mkdir(exist_ok=True)
        lock = folder / 'writer.lock'
        code = '''import os, sys
with open(sys.argv[1], 'a+b') as handle:
    handle.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    print('locked-empty', flush=True)
    sys.stdin.read()
'''
        child = subprocess.Popen([sys.executable, '-c', code, str(lock)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, env=self.env)
        try:
            self.assertEqual(child.stdout.readline().strip(), 'locked-empty')
            self.assertEqual(lock.stat().st_size, 0)
            with self.assertRaisesRegex(notes.NoteConflict, 'writer busy'):
                with notes.locked(self.engine, timeout=0.1):
                    self.fail('the empty lock was held by another process')
            self.assertEqual(lock.stat().st_size, 0)
        finally:
            output, errors = child.communicate('', timeout=10)
        self.assertEqual(child.returncode, 0, output + errors)
        # Closing the owner's descriptor releases the same persistent lock.
        with notes.locked(self.engine, timeout=0.1):
            self.assertEqual(lock.stat().st_size, 0)

    def pending_creation(self):
        path = self.vault / 'notes/new.md'
        original = note_metadata.publish_new
        def fail(src, dst):
            if Path(dst) == path:
                raise OSError('synthetic failure before source creation')
            return original(src, dst)
        with patch.object(note_metadata, 'publish_new', side_effect=fail):
            with self.assertRaises(OSError):
                self.engine.note_create('notes/new.md', 'pending creation')
        self.assertEqual(len(list(self.engine.journal.glob('*.json'))), 1)
        self.assertFalse(path.exists())
        return path

    def test_pending_note_recovery_serializes_with_real_note_edit_process(self):
        path = self.pending_creation()
        code = '''import json, sys
from beyin_v3_sync import SyncEngine
import beyin_v3_notes as notes
engine = SyncEngine(sys.argv[1], sys.argv[2])
original = notes.locked
notes.locked = lambda engine: original(engine, timeout=0.1)
try:
    result = engine.note_edit({'source':'notes/new.md', 'expected_sha256':None, 'content':'racing edit'})
except Exception as exc:
    result = {'error': type(exc).__name__}
print(json.dumps(result))
'''
        original = note_metadata.publish_new
        child_results = []
        def replace(src, dst):
            if Path(dst) == path:
                child = subprocess.run([sys.executable, '-c', code, str(self.vault),
                                        str(Path(self.temp.name) / 'other-state')],
                                       text=True, capture_output=True, timeout=20,
                                       env=dict(self.env, PYTHONPATH=str(ROOT / 'template/.claude/scripts')))
                self.assertEqual(child.returncode, 0, child.stderr)
                child_results.append(json.loads(child.stdout))
            return original(src, dst)
        with patch.object(note_metadata, 'publish_new', side_effect=replace):
            self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(child_results, [{'error': 'NoteConflict'}])
        self.assertIn(b'pending creation', path.read_bytes())
        snapshot = self.engine.note_read('notes/new.md')
        self.engine.note_edit({'source': snapshot['source'], 'expected_sha256': snapshot['sha256'],
                               'edits': [{'old': 'pending creation', 'new': 'deliberate update'}]})
        self.assertIn(b'deliberate update', path.read_bytes())

    def test_busy_note_recovery_defers_without_waiting_for_the_writer(self):
        path = self.pending_creation()
        with notes.locked(self.engine):
            # The child holds its DB transaction when it tries the note lock.
            # Waiting for the normal 15-second timeout would invert lock order.
            result = subprocess.run(self.command('sync'), text=True, capture_output=True,
                                    env=self.env, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        # Deferring a live writer's journal is not a conflict: a hook sync running beside
        # note-create would otherwise drop SessionStart context and record hook-error.json.
        self.assertEqual(report['status'], 'succeeded')
        self.assertEqual(report['conflicts'], [])
        self.assertFalse(path.exists())
        self.assertEqual(len(list(self.engine.journal.glob('*.json'))), 1)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertIn(b'pending creation', path.read_bytes())

    def test_recovered_note_stays_reserved_until_committed_journal_cleanup(self):
        path = self.pending_creation()
        entry = next(self.engine.journal.glob('*.json'))
        code = '''import json, sys
from beyin_v3_sync import SyncEngine
import beyin_v3_notes as notes
engine = SyncEngine(sys.argv[1], sys.argv[2])
original = notes.locked
notes.locked = lambda engine, timeout=0.1: original(engine, timeout=timeout)
try:
    # Reading takes the same reservation, so a busy writer may stop here already.
    snapshot = engine.note_read('notes/new.md')
    result = engine.note_edit({'source': snapshot['source'], 'expected_sha256': snapshot['sha256'],
                              'edits': [{'old': 'pending creation', 'new': 'deliberate update'}]})
except Exception as exc:
    result = {'error': type(exc).__name__, 'write_occurred': getattr(exc, 'write_occurred', False)}
print(json.dumps(result))
'''
        original_unlink = os.unlink
        child_results = []
        def unlink(file, *args, **kwargs):
            if Path(file) == entry:
                # sync has committed, but has not removed the completed intent.
                # Let a real writer finish its entire attempt in this exact gap.
                self.assertTrue(entry.exists())
                with self.engine.store._connect() as db:
                    row = db.execute('SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id '
                                     'WHERE m.source=?', ('notes/new.md',)).fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(json.loads(row[0])['source_sha256'], sync._hash(path.read_bytes()))
                child = subprocess.run([sys.executable, '-c', code, str(self.vault), str(self.state)],
                                       text=True, capture_output=True, timeout=20,
                                       env=dict(self.env, PYTHONPATH=str(ROOT / 'template/.claude/scripts')))
                self.assertEqual(child.returncode, 0, child.stderr)
                child_results.append(json.loads(child.stdout))
            return original_unlink(file, *args, **kwargs)
        with patch.object(os, 'unlink', unlink):
            self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(child_results, [{'error': 'NoteConflict', 'write_occurred': False}])
        self.assertIn(b'pending creation', path.read_bytes())
        self.assertFalse(entry.exists())
        # Once cleanup releases the reservation, the same edit succeeds normally.
        snapshot = self.engine.note_read('notes/new.md')
        result = self.engine.note_edit({'source': snapshot['source'], 'expected_sha256': snapshot['sha256'],
                                        'edits': [{'old': 'pending creation', 'new': 'deliberate update'}]})
        self.assertEqual(result['status'], 'written')
        self.assertIn(b'deliberate update', path.read_bytes())

    def test_replayed_note_survives_sync_rollback_and_releases_reservation(self):
        path = self.pending_creation()
        entry = next(self.engine.journal.glob('*.json'))
        with patch.object(self.engine, '_scan_receipts', side_effect=OSError('synthetic scan failure')):
            with self.assertRaisesRegex(OSError, 'synthetic scan failure'):
                self.engine.sync()
        self.assertIn(b'pending creation', path.read_bytes())
        self.assertTrue(entry.exists())
        with self.engine.store._connect() as db:
            self.assertIsNone(db.execute("SELECT value FROM metadata WHERE key='last_sync_time'").fetchone())
        def other_writer():
            with notes.locked(self.engine, timeout=0):
                return True
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.assertTrue(pool.submit(other_writer).result(timeout=10))
        # The durable source already matches the intent; replay remains idempotent.
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertFalse(entry.exists())

    def test_nested_lock_is_reentrant_only_for_the_holding_thread(self):
        def other_thread():
            with self.assertRaises(notes.NoteConflict):
                with notes.locked(self.engine, timeout=0.1):
                    self.fail('a different thread reused the lock')
        with notes.locked(self.engine) as first:
            with notes.locked(self.engine, timeout=0) as second:
                self.assertEqual(first, second)
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(other_thread).result(timeout=10)

    def test_sync_exception_after_replace_has_explicit_partial_write_json(self):
        path = self.write()
        args = self.command('note-edit', '--file', '-')[2:]
        with patch.object(sys, 'stdin', io.StringIO(json.dumps(self.request()))), \
                patch.object(sync.SyncEngine, 'sync', side_effect=sqlite3.OperationalError('database locked')), \
                patch.object(cli, 'mark_session_edit') as mark:
            result, code = cli.main(args, return_result=True)
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')
        self.assertEqual(code, 2, result)
        self.assertEqual(result['status'], 'conflict')
        self.assertIs(result['write_occurred'], True)
        self.assertEqual(result['source'], 'Project/Threads.md')
        self.assertEqual(result['written_sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertTrue((self.vault / result['backup']).is_file())
        self.assertIn('reread', result['message'])
        mark.assert_not_called()

    def test_database_exception_after_replace_is_not_a_generic_error(self):
        path = self.write()
        indexing = []
        original_connect = self.engine.store._connect
        def refresh():
            indexing.append(True)
            return {'status': 'succeeded'}
        def connect():
            if indexing:
                raise sqlite3.OperationalError('disk full')
            return original_connect()
        with patch.object(self.engine, 'sync', side_effect=refresh), \
                patch.object(self.engine.store, '_connect', side_effect=connect):
            with self.assertRaises(notes.NoteConflict) as caught:
                self.engine.note_edit(self.request())
        self.assertIs(caught.exception.write_occurred, True)
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')

    def track_view(self, source):
        with self.engine.store._connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS receipt_views(path TEXT PRIMARY KEY, hash TEXT NOT NULL)')
            # Ownership persists even when the current bytes/header were edited.
            db.execute('INSERT OR REPLACE INTO receipt_views VALUES (?,?)', (source, '0' * 64))

    def test_tracked_view_without_header_is_rejected_using_canonical_source(self):
        source = 'daily/2026-10-19.md'
        path = self.write(source)
        self.track_view(source)
        with self.alias_lookup({'DAILY': 'daily'}), \
                patch.object(self.engine, 'sync') as refresh, \
                patch.object(os, 'replace', wraps=os.replace) as replace:
            for requested in (source, 'DAILY/2026-10-19.md'):
                with self.subTest(source=requested):
                    with self.assertRaisesRegex(ValueError, 'managed source'):
                        self.engine.note_read(requested)
                    with self.assertRaisesRegex(ValueError, 'managed source'):
                        self.engine.note_edit(self.request(requested))
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertFalse((self.vault / notes.LOCAL_DIRECTORY / 'backups').exists())
        refresh.assert_not_called()
        self.assertNotIn(path, [Path(call.args[1]) for call in replace.call_args_list])

    def test_flat_view_in_rollback_safe_table_is_protected_without_header(self):
        source = 'daily/2026-10-19.md'
        path = self.write(source)
        with self.engine.store._connect() as db:
            db.execute('CREATE TABLE receipt_flat_views(path TEXT PRIMARY KEY, hash TEXT NOT NULL)')
            db.execute('INSERT INTO receipt_flat_views VALUES (?,?)', (source, '0' * 64))
        with self.assertRaisesRegex(ValueError, 'managed source'):
            self.engine.note_read(source)
        with self.assertRaisesRegex(ValueError, 'managed source'):
            self.engine.note_edit(self.request(source))
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertFalse((self.vault / notes.LOCAL_DIRECTORY / 'backups').exists())

    def test_secret_filter_rejects_new_and_edited_secrets_before_backup(self):
        from beyin_v3_preferences import save
        save(self.vault, {'secret_filter': True})
        source = 'notes/secret-test.md'
        token = 'ghp_' + 'x' * 30  # synthetic provider-format fixture
        request = {'source': source, 'expected_sha256': None, 'content': token}
        with self.assertRaisesRegex(ValueError, 'secret_filter'):
            self.engine.note_edit(request)
        self.assertFalse((self.vault / source).exists())
        path = self.write(source)
        request = self.request(source)
        request['edits'][0]['new'] = token
        with self.assertRaisesRegex(ValueError, 'secret_filter'):
            self.engine.note_edit(request)
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertFalse((self.vault / notes.LOCAL_DIRECTORY / 'backups').exists())
        # Removing a pre-existing secret is allowed; byte preservation still applies.
        path.write_bytes((token + '\r\n').encode())
        request = {'source': source, 'expected_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                   'edits': [{'old': token, 'new': '[removed]'}]}
        self.assertEqual(self.engine.note_edit(request)['status'], 'written')
        self.assertEqual(path.read_bytes(), b'[removed]\r\n')
        save(self.vault, {'secret_filter': False})
        self.assertEqual(self.engine.note_edit({'source': 'notes/opt-out.md',
                         'expected_sha256': None, 'content': token})['status'], 'written')

    def test_human_daily_without_current_view_tracking_remains_editable(self):
        source = 'daily/2026-10-19.md'
        for tracking in ('absent', 'retired'):
            with self.subTest(tracking=tracking):
                path = self.write(source)
                if tracking == 'retired':
                    self.track_view(source)
                    with self.engine.store._connect() as db:
                        db.execute('DELETE FROM receipt_views WHERE path=?', (source,))
                self.assertEqual(self.engine.note_read(source)['content'], 'alpha\nbeta\n')
                self.assertEqual(self.engine.note_edit(self.request(source))['status'], 'written')
                self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')

    def test_view_claim_while_preparing_write_is_rechecked_before_replace(self):
        source = 'daily/2026-10-19.md'
        path = self.write(source)
        original = tempfile.mkstemp
        def prepare(*args, **kwargs):
            self.track_view(source)
            return original(*args, **kwargs)
        with patch.object(tempfile, 'mkstemp', side_effect=prepare), \
                patch.object(self.engine, 'sync') as refresh, \
                patch.object(os, 'replace', wraps=os.replace) as replace:
            with self.assertRaisesRegex(ValueError, 'managed source'):
                self.engine.note_edit(self.request(source))
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual(list(path.parent.glob('.beyin-note-*')), [])
        refresh.assert_not_called()
        self.assertNotIn(path, [Path(call.args[1]) for call in replace.call_args_list])

    def test_view_tracking_database_error_fails_before_writing(self):
        path = self.write()
        with patch.object(self.engine.store, '_connect', side_effect=sqlite3.OperationalError('disk full')), \
                patch.object(self.engine, 'sync') as refresh, \
                patch.object(os, 'replace', wraps=os.replace) as replace:
            with self.assertRaises(sqlite3.OperationalError):
                self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        refresh.assert_not_called()
        self.assertNotIn(path, [Path(call.args[1]) for call in replace.call_args_list])

    def test_path_and_cleanup_exceptions_after_replace_report_write(self):
        for stage in ('source-path', 'temporary-cleanup', 'diagnostics'):
            with self.subTest(stage=stage):
                path = self.write()
                replaced = []
                original_replace, original_path = os.replace, notes.source_path
                original_exists = notes.os.path.exists
                def replace(src, dst):
                    original_replace(src, dst)
                    if Path(dst) == path:
                        replaced.append(True)
                def source_path(*args):
                    if replaced and stage == 'source-path':
                        raise ValueError('path changed after replace')
                    return original_path(*args)
                def exists(value):
                    if replaced and stage == 'temporary-cleanup' and '.beyin-note-' in str(value):
                        raise OSError('temporary directory unreadable')
                    return original_exists(value)
                with patch.object(os, 'replace', side_effect=replace), \
                        patch.object(notes, 'source_path', side_effect=source_path), \
                        patch.object(notes.os.path, 'exists', side_effect=exists), \
                        patch.object(self.engine, '_write_diagnostics', side_effect=OSError('diagnostics failed')):
                    with self.assertRaises(notes.NoteConflict) as caught:
                        self.engine.note_edit(self.request())
                self.assertIs(caught.exception.write_occurred, True)
                self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')

    @unittest.skipIf(os.name == 'nt', 'POSIX directory fsync')
    def test_parent_fsync_happens_between_replace_and_indexing(self):
        path = self.write()
        events = []
        original_fsync, original_replace, original_sync = os.fsync, os.replace, self.engine.sync
        def fsync(fd):
            if os.path.samestat(os.fstat(fd), path.parent.stat()):  # not the folder of the backup
                events.append('directory')
            return original_fsync(fd)
        def replace(src, dst):
            original_replace(src, dst)
            if Path(dst) == path:
                events.append('replace')
        def refresh():
            events.append('sync')
            return original_sync()
        with patch.object(os, 'fsync', side_effect=fsync), \
                patch.object(os, 'replace', side_effect=replace), \
                patch.object(self.engine, 'sync', side_effect=refresh):
            self.engine.note_edit(self.request())
        self.assertIn('directory', events)
        self.assertLess(events.index('replace'), events.index('directory'))
        self.assertLess(events.index('directory'), events.index('sync'))

    @unittest.skipIf(os.name == 'nt', 'POSIX directory fsync')
    def test_parent_fsync_failure_reports_written_but_unverified(self):
        path = self.write()
        original = os.fsync
        def fsync(fd):
            if os.path.samestat(os.fstat(fd), path.parent.stat()):
                raise OSError('directory durability failure')
            return original(fd)
        with patch.object(os, 'fsync', side_effect=fsync), \
                patch.object(self.engine, 'sync') as refresh:
            with self.assertRaises(notes.NoteConflict) as caught:
                self.engine.note_edit(self.request())
        self.assertIs(caught.exception.write_occurred, True)
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')
        refresh.assert_not_called()

    @unittest.skipIf(os.name == 'nt', 'POSIX directory fsync')
    def test_a_drive_without_directory_fsync_still_takes_notes(self):
        self.write()
        original = os.fsync

        def fsync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(errno.ENOTSUP, 'Operation not supported')
            return original(fd)

        with patch.object(os, 'fsync', side_effect=fsync):
            self.assertEqual(self.engine.note_edit(self.request())['status'], 'written')
            self.assertEqual(self.engine.note_create('notes/yeni.md', '# Yeni\n')['status'], 'succeeded')

    def test_a_backup_gets_its_name_only_when_it_is_whole(self):
        path = self.write()
        backups = self.vault / notes.LOCAL_DIRECTORY / 'backups'
        original = os.fsync

        def full_disk(fd):
            if backups.is_dir():
                raise OSError('disk full')
            return original(fd)

        with patch.object(os, 'fsync', side_effect=full_disk), self.assertRaisesRegex(OSError, 'disk full'):
            self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual(list(backups.iterdir()), [])

    def test_an_empty_ignore_file_of_a_killed_writer_is_filled_and_own_rules_stay(self):
        self.write()
        folder = self.vault / notes.LOCAL_DIRECTORY
        folder.mkdir()
        ignore = folder / '.gitignore'
        ignore.write_bytes(b'')
        self.engine.note_edit(self.request())
        self.assertEqual(ignore.read_bytes(), b'*\n')
        ignore.write_bytes(b'# mine\n*\n')
        self.engine.note_read('Project/Threads.md')
        self.assertEqual(ignore.read_bytes(), b'# mine\n*\n')

    def alias_lookup(self, aliases):
        # Emulate only the filesystem's lstat alias lookup, not source_path or SQL.
        # This runs the canonicalization/security checks on Linux as well as Windows.
        original = Path.lstat
        vault = self.engine.root
        def lstat(path, *args, **kwargs):
            try:
                parts = path.relative_to(vault).parts
            except ValueError:
                return original(path, *args, **kwargs)
            actual = vault.joinpath(*(aliases.get(part, part) for part in parts))
            return original(actual, *args, **kwargs)
        return patch.object(Path, 'lstat', lstat)

    def test_filesystem_alias_uses_stored_source_for_read_write_and_index(self):
        path = self.write()
        with self.alias_lookup({'project': 'Project', 'threads.md': 'Threads.md'}):
            read = self.engine.note_read('project/threads.md')
            self.assertEqual(read['source'], 'Project/Threads.md')
            self.assertEqual(read['content'], 'alpha\nbeta\n')
            result = self.engine.note_edit(self.request('project/threads.md'))
        self.assertEqual(result['status'], 'written')
        self.assertEqual(result['source'], 'Project/Threads.md')
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')
        backup = json.loads((self.vault / result['backup']).read_text(encoding='utf-8'))
        self.assertEqual(backup['source'], 'Project/Threads.md')

    def test_new_note_canonicalizes_existing_ancestor(self):
        (self.vault / 'Project').mkdir()
        with self.alias_lookup({'project': 'Project'}):
            result = self.engine.note_edit({'source': 'project/new.md', 'expected_sha256': None,
                                            'content': 'new note'})
        self.assertEqual(result['status'], 'written')
        self.assertEqual(result['source'], 'Project/new.md')
        self.assertEqual((self.vault / 'Project/new.md').read_bytes(), b'new note')

    def test_short_name_alias_cannot_bypass_hidden_or_managed_paths(self):
        for source, aliases in (
                ('HIDDEN~1/note.md', {'HIDDEN~1': '.hidden'}),
                ('CREDEN~1/note.md', {'CREDEN~1': 'credentials'}),
                ('KNOWLE~1/v3/outcomes.md', {'KNOWLE~1': 'knowledge'}),
                ('SETUP~1.MD', {'SETUP~1.MD': 'setup-client.md'})):
            actual = '/'.join(aliases.get(part, part) for part in source.split('/'))
            path = self.write(actual)
            with self.subTest(source=source), self.alias_lookup(aliases):
                with self.assertRaises(ValueError):
                    self.engine.note_read(source)
                with self.assertRaises(ValueError):
                    self.engine.note_edit(self.request(source))
            self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')

    def test_case_sensitive_distinct_sources_are_not_conflated(self):
        first = self.write()
        alias = self.vault / 'project/threads.md'
        if alias.exists():
            self.skipTest('case-insensitive filesystem; live alias regression runs separately')
        second = self.write('project/threads.md')
        result = self.engine.note_edit(self.request('project/threads.md'))
        self.assertEqual(result['source'], 'project/threads.md')
        self.assertEqual(first.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual(second.read_bytes(), b'ALPHA\nbeta\n')

    def test_case_insensitive_filesystem_live_readback(self):
        path = self.write()
        alias = self.vault / 'project/threads.md'
        if not alias.exists():
            self.skipTest('case-sensitive filesystem; alias lookup regression runs separately')
        self.assertEqual(self.engine.note_read('project/threads.md')['source'], 'Project/Threads.md')
        result = self.engine.note_edit(self.request('project/threads.md'))
        self.assertEqual(result['status'], 'written')
        self.assertEqual(result['source'], 'Project/Threads.md')
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')

    def test_note_usage_errors_are_json_exit_64(self):
        for args in (('note-read',), ('note-read', 'Project/Threads.md', '--unknown'),
                     ('note-edit', '--file'), ('note-edit', 'unexpected')):
            with self.subTest(args=args):
                result = subprocess.run(self.command(*args), text=True, capture_output=True,
                                        env=self.env, timeout=20)
                self.assertEqual(result.returncode, 64, result.stderr + result.stdout)
                self.assertEqual(json.loads(result.stdout)['status'], 'usage_error')
                self.assertEqual(result.stderr, '')

    def test_note_usage_missing_global_argument_and_return_result(self):
        result, code = cli.main(['--state', str(self.state), 'note-read', 'Threads.md'], return_result=True)
        self.assertEqual(code, 64)
        self.assertEqual(result['status'], 'usage_error')
        self.assertIn('--vault', result['message'])

    def test_installed_note_usage_keeps_json_in_human_mode(self):
        installed = install_here(self.vault, self.state, self.env, text=True, repeated=False)
        self.assertEqual(installed.returncode, 0, installed.stderr + installed.stdout)
        result = as_text(run_here(self.vault / 'beyin.py', ['note-read', '--human'], self.vault, self.env))
        self.assertEqual(result.returncode, 64, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout)['status'], 'usage_error')
        self.assertEqual(result.stderr, '')


TEXT = 'Synthetic calibration rule.\n'


def nfd(text):
    return unicodedata.normalize('NFD', text)


class PortableNameTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='beyin-note-create-'))).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir()
        self.enterContext(clean_environ(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'))
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def invoke(self, command, payload, *args):
        argv = ['--vault', str(self.vault), '--state', str(self.state), command, *args]
        with patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))):
            return cli.main(argv, return_result=True)

    def request(self, command, source):
        if command == 'note-edit':
            return {'source': source, 'expected_sha256': None, 'content': TEXT}
        metadata = {'id': 'synthetic-' + hashlib.sha256(source.encode()).hexdigest()[:12]}
        if command == 'task-create':
            metadata.update(owner='Synthetic Reviewer', status='active')
        return {'source': source, 'text': TEXT, 'metadata': metadata}

    def written(self, command, source):
        result, code = self.invoke(command, self.request(command, source))
        self.assertEqual((code, result['source']), (0, source), result)
        self.assertIn(TEXT, (self.vault / source).read_text(encoding='utf-8'))

    def files(self):
        return sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*')
                      if '.beyin-note-write' not in path.parts)

    def refused(self, command, source, message):
        """Refused before the journal: nothing is left that a later sync would finish or report."""
        before = self.files()
        result, code = self.invoke(command, self.request(command, source))
        self.assertEqual((code, result['error']), (1, 'ValueError'), result)
        self.assertIn(message, result['message'])
        self.assertFalse(list((self.state / 'markdown-journal').glob('*')))
        self.assertEqual(self.files(), before)

    def test_names_windows_cannot_store_are_refused(self):
        long = 'ç' * 130
        for command, folder, cases in (
                ('note-create', 'knowledge/', {
                    'Windows cannot store (:)': ('a.md:akis.md',),
                    'reserved Windows device name': ('CON.md', 'nul.md', 'COM1.md', 'LPT9.md', 'AUX/note.md',
                                                     'COM0.md', 'lpt0.md', 'Con.tar.md', 'prn'),
                    'device paths are not sources': ('CONIN$.md', 'CONOUT$.md', 'COM¹.md', 'LPT².md', 'con .md'),
                    'ends with a dot or space': ('nokta.', 'nokta./note.md', 'bosluk /note.md', 'not.md '),
                    'characters Windows cannot store': ('a<b.md', 'a>b.md', 'a"b.md', 'a|b.md', 'a?b.md', 'a*b.md',
                                                        'no\x01te.md', 'sek\tme.md', 'alt/sat\nir.md'),
                    'use a vault-relative Markdown path with / separators': ('geri\\bolu.md',),
                    'at most 255': ('ş' * 128 + '.md', 'a' * 300 + '.md', long + '/not.md'),
                    'at most 512': (('ç' * 100 + '/') * 3 + 'not.md',)}),
                ('task-create', 'tasks/', {
                    'Windows cannot store (:)': ('a.md:akis.md',),
                    'device paths are not sources': ('CON.md', 'NUL.md'),
                    'ends with a dot or space': ('nokta./task.md', 'bosluk /task.md'),
                    'Windows cannot store (?)': ('a?b.md',),
                    'at most 255': ('b' * 300 + '.md',)}),
                ('note-edit', 'notes/', {'Windows cannot store (?)': ('Yeni?.md',)})):
            for message, names in cases.items():
                for name in names:
                    with self.subTest(command=command, name=name):
                        self.refused(command, folder + name, message)
        # A name refused after journaling left every later sync in conflict.
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def test_names_near_the_rules_are_still_created(self):
        limit = 'ş' * 126 + '.md'
        for name in ('CONSOLE.md', 'COM10.md', 'lpt.md', 'auxiliary.md', 'nokta..md', '\U0001F3AF Hedef notu.md',
                     'Arşiv/Müşteri Şifre notu.md', 'İŞ-ığüşöç.md', limit):
            with self.subTest(name=name):
                self.written('note-create', 'knowledge/' + name)
        self.written('task-create', 'tasks/Görev-çığ.md')
        self.written('note-edit', 'notes/Yeni-çığ.md')

    def test_note_create_refuses_managed_receipt_kinds_in_any_case(self):
        before = self.files()
        for kind in ('receipt', 'Receipt', 'RECEIPT', 'receipt-index', 'Receipt-Index', ' RECEIPT-INDEX '):
            with self.subTest(kind=kind):
                result, code = self.invoke('note-create', {
                    'source': 'notes/managed-kind.md', 'text': TEXT, 'metadata': {'kind': kind}
                })
                self.assertEqual((code, result['error']), (1, 'ValueError'), result)
                self.assertIn('managed note kinds require their dedicated command', result['message'])
        self.assertEqual(self.files(), before)
        self.assertFalse(list((self.state / 'markdown-journal').glob('*')))
        # Negative control: ordinary kinds still create notes readable by note-read.
        for index, kind in enumerate(('note', 'decision', 'receipt-summary')):
            source = f'notes/ordinary-{index}.md'
            result, code = self.invoke('note-create', {'source': source, 'text': TEXT, 'metadata': {'kind': kind}})
            self.assertEqual((code, result['source']), (0, source), result)
            read, rcode = self.invoke('note-read', None, source)
            self.assertEqual((rcode, read['exists']), (0, True), read)

    @unittest.skipIf(os.name == 'nt', 'These names cannot be created on Windows.')
    def test_existing_notes_with_portable_punctuation_still_read_and_edit(self):
        # Legal on macOS and Linux, and sync already indexes them.
        (self.vault / 'knowledge').mkdir()
        for name in ('Neden?.md', 'A|B.md', '"Alıntı".md'):
            with self.subTest(name=name):
                source, path = 'knowledge/' + name, self.vault / 'knowledge' / name
                path.write_bytes('Ad duruyor.\n'.encode())
                read, code = self.invoke('note-read', None, source)
                self.assertEqual((code, read['source'], read['content']), (0, source, 'Ad duruyor.\n'))
                edited, code = self.invoke('note-edit', {'source': source, 'expected_sha256': read['sha256'],
                                                         'edits': [{'old': 'duruyor', 'new': 'güncellendi'}]})
                self.assertEqual((code, edited['status']), (0, 'written'))
                self.assertEqual(path.read_text(encoding='utf-8'), 'Ad güncellendi.\n')

    def test_a_name_from_macos_is_found_as_it_is_typed(self):
        # Finder stores ş as two characters; an agent types one. Linux and Windows see two different names.
        typed = 'knowledge/Çalışma/Sipariş.md'
        stored = self.vault / nfd(typed)
        stored.parent.mkdir(parents=True)
        stored.write_bytes('Zeytin alınacak.\n'.encode())
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        read, code = self.invoke('note-read', None, typed)
        self.assertEqual((code, read['source'], read['content']), (0, nfd(typed), 'Zeytin alınacak.\n'))
        edited, code = self.invoke('note-edit', {'source': typed, 'expected_sha256': read['sha256'],
                                                 'edits': [{'old': 'Zeytin', 'new': 'Peynir'}]})
        self.assertEqual((code, edited['source'], stored.read_bytes()), (0, nfd(typed), 'Peynir alınacak.\n'.encode()))
        self.engine.receipt('siparis', 'Liste düzeltildi', [typed], 'claude')
        self.assertEqual([path.name for path in stored.parent.iterdir()], [nfd('Sipariş.md')])
        # A note that is really missing stays missing.
        self.assertFalse(self.invoke('note-read', None, 'knowledge/Çalışma/Şişe.md')[0]['exists'])
        for missing in ('knowledge/Çalışma/Şişe.md', typed + '/Şişe.md'):
            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, 'source missing'):
                self.engine.receipt('sise', 'Yok', [missing], 'claude')

    def test_another_unicode_form_of_an_existing_name_is_never_added(self):
        folder, tasks = 'knowledge/Çalışma', 'tasks/Çalışma'
        note = 'knowledge/Özet.md'
        for name in (folder, tasks):
            (self.vault / name).mkdir(parents=True)
        (self.vault / folder / 'var.md').write_bytes('Var olan not.\n'.encode('utf-8'))
        (self.vault / note).write_bytes('Var olan ozet.\n'.encode('utf-8'))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        for command, source, existing in (('note-create', nfd(folder) + '/yeni.md', folder),
                                          ('note-create', nfd(note), note),
                                          ('task-create', nfd(tasks + '/görev.md'), tasks)):
            with self.subTest(source=source):
                self.refused(command, source, repr(existing) + ' already exists in another Unicode form')
        self.assertEqual((self.vault / folder / 'var.md').read_text(encoding='utf-8'), 'Var olan not.\n')
        self.assertEqual((self.vault / note).read_bytes(), 'Var olan ozet.\n'.encode('utf-8'))

        source = nfd(folder) + '/yeni.md'
        result, code = self.invoke('note-edit', self.request('note-edit', source))
        if os.path.lexists(self.vault / nfd(folder)):
            # macOS opens the existing folder for either form; note-edit writes under its stored spelling.
            self.assertEqual((code, result['source']), (0, folder + '/yeni.md'), result)
        else:
            self.assertEqual((code, result['error']), (1, 'ValueError'))
            self.assertIn('already exists in another Unicode form', result['message'])
        # One folder and one note per name remain, whatever the volume does with Unicode forms.
        self.assertEqual(len(list((self.vault / 'knowledge').iterdir())), 2)
        self.assertFalse(list((self.state / 'markdown-journal').glob('*')))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')


class InstalledTest(unittest.TestCase):
    def test_installed_commands_create_edit_index_and_refuse(self):
        root = Path(self.enterContext(ScratchDirectory(prefix='beyin-note-create-'))).resolve()
        vault, state, env = root / 'vault', root / 'state', isolated_env(root / 'home')
        vault.mkdir()
        installed = install_here(vault, state, env, repeated=False)
        self.assertEqual(installed.returncode, 0, installed.stderr)

        def beyin(*args, payload=None, run=run_here, code=0):
            done = as_text(run(vault / 'beyin.py', [*args, '--json'], vault, env, payload))
            self.assertEqual(done.returncode, code, done.stdout + done.stderr)
            return json.loads(done.stderr if code else done.stdout)

        (vault / 'ilk.md').write_bytes('Önceki not.\n'.encode('utf-8'))
        self.assertEqual(beyin('note-read', 'ilk.md')['content'], 'Önceki not.\n')
        source = 'knowledge/İş-çığ.md'
        self.assertEqual(beyin('note-create', payload={'source': source, 'text': TEXT})['source'], source)
        raw = (vault / source).read_bytes()
        edited = beyin('note-edit', '--file', '-', payload={
            'source': source, 'expected_sha256': hashlib.sha256(raw).hexdigest(),
            'edits': [{'old': 'calibration rule', 'new': 'calibration updated'}]})
        self.assertEqual(edited['status'], 'written')
        self.assertIn(b'calibration updated', (vault / source).read_bytes())
        task = {'source': 'tasks/a.md:akis.md', 'text': TEXT, 'metadata': {'id': 'a', 'owner': 'a', 'status': 'active'}}
        self.assertIn('Windows cannot store (:)', beyin('task-create', payload=task, code=1)['message'])
        self.assertEqual(list((state / 'markdown-journal').glob('*')), [])
        self.assertEqual(beyin('sync')['status'], 'succeeded')
        self.assertIn(source, json.dumps(beyin('context', 'Synthetic calibration'), ensure_ascii=False))


class NoteCreateProjectPathsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='beyin-note-create-proj-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def assert_no_journal(self):
        self.assertEqual(list((self.state / 'markdown-journal').glob('*')), [])

    def indexed_record(self, source):
        with self.engine.store._connect() as db:
            row = db.execute(
                'SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id WHERE m.source=?',
                (source,),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def test_note_create_projects_folder_kurallar_succeeds_and_indexes(self):
        (self.vault / 'projects').mkdir()
        source = 'projects/kitchen/Kurallar.md'
        result = self.engine.note_create(source, '# Kitchen Rules\n- Keep counters clear.\n', {})
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(result['source'], source)
        self.assertTrue((self.vault / source).is_file())
        record = self.indexed_record(source)
        self.assertIsNotNone(record)
        self.assertEqual(record['source'], source)
        self.assertIn('Keep counters clear.', record['text'])
        self.assert_no_journal()

        # Existing file still cannot be overwritten by note-create.
        with self.assertRaisesRegex(ValueError, 'source exists'):
            self.engine.note_create(source, 'Overwrite attempt.\n', {})

    def test_note_create_project_kurallar_is_delivered_by_companion_context(self):
        comp_dir = self.vault / companion.DEFAULT_DIRECTORY
        comp_dir.mkdir(parents=True)
        (comp_dir / 'Core.md').write_text('# Core\nIdentity.\n', encoding='utf-8')
        (comp_dir / 'Kurallar.md').write_text('# Kurallar\n- Global rule.\n', encoding='utf-8')
        (comp_dir / 'Last-Session.md').write_text('## 2026-11-28 09:00 · init · abcd1234\nInit.\n', encoding='utf-8')
        (comp_dir / 'Threads.md').write_text('## Active Threads\n', encoding='utf-8')
        (comp_dir / 'Journal.md').write_text('# Journal\n', encoding='utf-8')
        (self.vault / 'projects').mkdir()

        created = self.engine.note_create(
            'projects/kitchen/Kurallar.md',
            '# Kitchen Rules\n- Kitchen specific rule marker.\n',
            {},
        )
        self.assertEqual(created['status'], 'succeeded')
        ctx = companion.context(self.engine.store, 8000, 'session-1', 'claude', project='kitchen')
        self.assertIn('[projects/kitchen/Kurallar.md]', ctx)
        self.assertIn('Kitchen specific rule marker.', ctx)

    def test_note_create_official_template_and_standard_project_folders_succeed(self):
        cases = (
            '🏰 300-Projects/kitchen/Kurallar.md',
            '🏰 300-Projects/kitchen/specs/checklist.md',
            '300-Projects/kitchen/Kurallar.md',
            'Projeler/kitchen/Kurallar.md',
        )
        for name in ('🏰 300-Projects', '300-Projects', 'Projeler'):
            (self.vault / name).mkdir()
        for index, source in enumerate(cases):
            with self.subTest(source=source):
                res = self.engine.note_create(
                    source,
                    f'Project rule body {index}.\n',
                    {'project': 'kitchen', 'kind': 'rule'},
                )
                self.assertEqual(res['status'], 'succeeded')
                self.assertEqual(res['source'], source)
                self.assertTrue((self.vault / source).is_file())
                record = self.indexed_record(source)
                self.assertIsNotNone(record)
                self.assertEqual(record['project'], 'kitchen')

    def test_note_create_discovered_project_parent_folder_succeeds_only_when_present(self):
        custom_parent = '🚀 200-Projeler'
        (self.vault / custom_parent).mkdir()
        source = f'{custom_parent}/kitchen/Kurallar.md'
        res = self.engine.note_create(source, 'Discovered project parent rule.\n', {})
        self.assertEqual(res['status'], 'succeeded')
        self.assertIsNotNone(self.indexed_record(source))

        # A non-standard project-like folder name that does not exist in the vault is rejected.
        missing_parent = 'ghost-projects/kitchen/Kurallar.md'
        with self.assertRaisesRegex(ValueError, 'note-edit'):
            self.engine.note_create(missing_parent, 'Should not be created.\n', {})
        self.assertFalse((self.vault / 'ghost-projects').exists())
        self.assert_no_journal()

    def test_note_create_inside_registered_workspace_source_folder_succeeds(self):
        (self.vault / 'areas/kitchen').mkdir(parents=True)
        workspaces.create_workspace(self.vault, 'kitchen', sources=['areas/kitchen'])

        for source in ('areas/kitchen/Kurallar.md', 'areas/kitchen/sub/design.md'):
            with self.subTest(source=source):
                res = self.engine.note_create(source, 'Workspace note body.\n', {'project': 'kitchen'})
                self.assertEqual(res['status'], 'succeeded')
                self.assertIsNotNone(self.indexed_record(source))

        # Path boundary must hold: sibling prefix and sibling file are rejected.
        for outside in ('areas/kitchen-extra/Kurallar.md', 'areas/kitchen.md'):
            with self.subTest(outside=outside):
                with self.assertRaisesRegex(ValueError, 'note-edit'):
                    self.engine.note_create(outside, 'Outside workspace.\n', {})
                self.assertFalse((self.vault / outside).exists())

    def test_note_create_inside_single_segment_registered_workspace_folder_succeeds(self):
        (self.vault / 'team').mkdir()
        workspaces.create_workspace(self.vault, 'team-ws', sources=['team'])

        res = self.engine.note_create('team/Kurallar.md', 'Team rules.\n', {})
        self.assertEqual(res['status'], 'succeeded')
        self.assertIsNotNone(self.indexed_record('team/Kurallar.md'))

    def test_note_create_inside_registered_workspace_note_roots_and_rules_file(self):
        workspaces.create_workspace(
            self.vault,
            'gamma',
            note_roots=['custom-notes/gamma'],
            rules_file='custom-rules/gamma/Kurallar.md',
        )

        res_note = self.engine.note_create('custom-notes/gamma/finding.md', 'Gamma finding.\n', {})
        self.assertEqual(res_note['status'], 'succeeded')
        self.assertIsNotNone(self.indexed_record('custom-notes/gamma/finding.md'))

        res_rules = self.engine.note_create('custom-rules/gamma/Kurallar.md', 'Gamma rules.\n', {})
        self.assertEqual(res_rules['status'], 'succeeded')
        self.assertIsNotNone(self.indexed_record('custom-rules/gamma/Kurallar.md'))

        # Arbitrary sibling beside rules_file is still not opened.
        with self.assertRaisesRegex(ValueError, 'note-edit'):
            self.engine.note_create('custom-rules/gamma/other.md', 'Not rules file.\n', {})
        self.assertFalse((self.vault / 'custom-rules/gamma/other.md').exists())

    def test_note_create_rejects_managed_and_reserved_paths(self):
        managed = (
            'tasks/t.md',
            'TASKS/t.md',
            'receipts/r.md',
            'RECEIPTS/r.md',
            'daily/v3/2026-11-28.md',
            'knowledge/v3/outcomes.md',
        )
        for source in managed:
            with self.subTest(source=source):
                with self.assertRaises(ValueError) as ctx:
                    self.engine.note_create(source, 'Reserved path.\n', {})
                msg = str(ctx.exception)
                self.assertIn('new semantic notes belong under', msg)
                self.assertNotIn('note-edit', msg)
                self.assertFalse((self.vault / source).exists())
        self.assert_no_journal()

    def test_note_create_rejects_non_semantic_human_paths_with_note_edit_hint(self):
        human_paths = (
            'daily/2026-11-28.md',
            'raw/clip.md',
            'readme.md',
            'projects/bare.md',
            '🏰 300-Projects/bare.md',
            '300-Projects/bare.md',
            'other/note.md',
            '🔮 850-Companion/Last-Session.md',
        )
        for source in human_paths:
            with self.subTest(source=source):
                with self.assertRaises(ValueError) as ctx:
                    self.engine.note_create(source, 'Human path note.\n', {})
                msg = str(ctx.exception)
                self.assertIn('new semantic notes belong under', msg)
                self.assertIn('note-edit', msg)
                self.assertIn('expected_sha256: null', msg)
                self.assertFalse((self.vault / source).exists())
        self.assert_no_journal()

    def test_note_create_rejects_non_markdown_extensions(self):
        for source in ('notes/plain.txt', 'projects/kitchen/Kurallar.txt'):
            with self.subTest(source=source):
                with self.assertRaises(ValueError):
                    self.engine.note_create(source, 'Plain text.\n', {})
                self.assertFalse((self.vault / source).exists())
        self.assert_no_journal()

    def test_note_create_rejects_dot_folders_and_path_traversal(self):
        bad = (
            '.agents/skills/foo.md',
            '.claude/note.md',
            'projects/.hidden/Kurallar.md',
            'projects/kitchen/.secret.md',
            '../escape.md',
            'projects/../escape.md',
            'projects/kitchen/../../escape.md',
        )
        for source in bad:
            with self.subTest(source=source):
                with self.assertRaises(ValueError):
                    self.engine.note_create(source, 'Unsafe path.\n', {})
        self.assertEqual(list(self.vault.iterdir()), [])
        self.assert_no_journal()

    def test_note_create_rejects_sensitive_folders_even_under_projects_or_workspaces(self):
        (self.vault / '🔐 Kasa').mkdir()
        (self.vault / projects.PROJECT_SCOPES_FILE).write_text(
            json.dumps({'folders': {'🔐 Kasa': 'kasa'}, 'shared_unscoped': False}),
            encoding='utf-8',
        )
        sensitive = (
            '🔐 Kasa/secret.md',
            'projects/🔐 Kasa/Kurallar.md',
            'projects/kitchen/🔐 Kasa/secret.md',
            'projects/kitchen/Private/secret.md',
            'projects/kitchen/MÜŞTERİLER/client.md',
        )
        for source in sensitive:
            with self.subTest(source=source):
                with self.assertRaisesRegex(ValueError, 'sensitive directory'):
                    self.engine.note_create(source, 'Sensitive body.\n', {})
                self.assertFalse((self.vault / source).exists())
        self.assert_no_journal()

    def test_note_create_rejects_excluded_dirs_and_config_files_under_projects(self):
        index_settings.save(self.state, self.vault, add=['Arşiv'])
        with self.assertRaisesRegex(ValueError, 'excluded from the index'):
            self.engine.note_create('projects/kitchen/arşiv/old.md', 'Excluded note.\n', {})
        self.assertFalse((self.vault / 'projects').exists())

        index_settings.save(self.state, self.vault, add=['projects'])
        with self.assertRaisesRegex(ValueError, 'excluded from the index'):
            self.engine.note_create('projects/kitchen/Kurallar.md', 'Excluded parent.\n', {})
        self.assertFalse((self.vault / 'projects').exists())
        index_settings.save(self.state, self.vault, remove=['projects'])

        config_and_builtin_excluded = (
            'projects/kitchen/AGENTS.md',
            'projects/kitchen/CLAUDE.md',
            'projects/kitchen/setup-custom.md',
            'projects/kitchen/node_modules/pkg.md',
            'projects/kitchen/__pycache__/cache.md',
            'projects/kitchen/receipts/item.md',
        )
        for source in config_and_builtin_excluded:
            with self.subTest(source=source):
                with self.assertRaisesRegex(ValueError, 'excluded'):
                    self.engine.note_create(source, 'Excluded source.\n', {})
                self.assertFalse((self.vault / source).exists())
        self.assert_no_journal()

    def test_note_create_workspace_config_cannot_override_safety_or_break_standard_roots(self):
        # Malicious workspace registry entries must never bypass reserved/root/traversal gates.
        (self.vault / workspaces.WORKSPACES_FILE).write_text(
            json.dumps({
                'schema_version': 1,
                'workspaces': {
                    'evil': {
                        'id': 'evil',
                        'name': 'Evil',
                        'kind': 'general',
                        'lifecycle': 'active',
                        'rules_file': 'Kurallar.md',
                        'note_roots': ['tasks', 'receipts', 'daily', 'raw', '../outside', '.hidden'],
                    }
                },
            }),
            encoding='utf-8',
        )
        for source in ('Kurallar.md', 'tasks/x.md', 'receipts/x.md', 'daily/x.md', 'raw/x.md', '.hidden/x.md'):
            with self.subTest(source=source):
                with self.assertRaises(ValueError):
                    self.engine.note_create(source, 'Bypass attempt.\n', {})
                self.assertFalse((self.vault / source).exists())

        # Duplicate/conflicting or missing scope folders fail closed for note-create.
        (self.vault / 'areas/dup').mkdir(parents=True)
        (self.vault / workspaces.WORKSPACES_FILE).unlink()
        (self.vault / projects.PROJECT_SCOPES_FILE).write_text(
            json.dumps({
                'folders': {
                    'areas/dup': 'one',
                    'AREAS/DUP': 'two',
                    'areas/missing': 'ghost',
                },
                'shared_unscoped': False,
            }),
            encoding='utf-8',
        )
        for source in ('areas/dup/Kurallar.md', 'areas/missing/Kurallar.md'):
            with self.subTest(source=source):
                with self.assertRaisesRegex(ValueError, 'note-edit'):
                    self.engine.note_create(source, 'Blocked scope.\n', {})
                self.assertFalse((self.vault / source).exists())

        # Corrupted workspace/scope files fail closed for custom folders without breaking notes/ or projects/.
        (self.vault / 'projects').mkdir()
        (self.vault / workspaces.WORKSPACES_FILE).write_text('{broken json', encoding='utf-8')
        (self.vault / projects.PROJECT_SCOPES_FILE).write_text('{broken json', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'note-edit'):
            self.engine.note_create('areas/kitchen/Kurallar.md', 'Should fail closed.\n', {})
        self.assertEqual(
            self.engine.note_create('notes/healthy.md', 'Still works.\n', {})['status'],
            'succeeded',
        )
        self.assertEqual(
            self.engine.note_create('projects/kitchen/Kurallar.md', 'Still works.\n', {})['status'],
            'succeeded',
        )

    def test_note_create_rejects_symlink_under_projects(self):
        outside = self.root / 'outside'
        outside.mkdir()
        inside = self.vault / 'real-inside'
        inside.mkdir()
        (self.vault / 'projects').mkdir()
        try:
            (self.vault / 'projects/linked').symlink_to(outside, target_is_directory=True)
            (self.vault / 'projects/linked-inside').symlink_to(inside, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
                raise
            self.skipTest('symlink not permitted here: ' + str(exc))

        with self.assertRaisesRegex(ValueError, 'symlink'):
            self.engine.note_create('projects/linked/Kurallar.md', 'Escape attempt.\n', {})
        with self.assertRaisesRegex(ValueError, 'symlink'):
            self.engine.note_create('projects/linked-inside/Kurallar.md', 'In-vault symlink.\n', {})
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(list(inside.iterdir()), [])
        self.assert_no_journal()

    @unittest.skipUnless(os.name == 'nt', 'Windows junction test')
    def test_note_create_rejects_windows_junction_under_projects(self):
        real = self.vault / 'real'
        real.mkdir()
        (self.vault / 'projects').mkdir()
        junction = self.vault / 'projects/junction'
        done = subprocess.run(
            ['cmd', '/c', 'mklink', '/J', str(junction), str(real)],
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.addCleanup(lambda: os.rmdir(junction))

        with self.assertRaisesRegex(ValueError, 'symlink|junction'):
            self.engine.note_create('projects/junction/Kurallar.md', 'Junction escape.\n', {})
        self.assertEqual(list(real.iterdir()), [])
        self.assert_no_journal()

        # Even a Windows junction named like a discovered '-Projects' root folder must be rejected.
        root_junction = self.vault / 'Evil-Projects'
        done_root = subprocess.run(
            ['cmd', '/c', 'mklink', '/J', str(root_junction), str(real)],
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(done_root.returncode, 0, done_root.stderr)
        self.addCleanup(lambda: os.rmdir(root_junction))
        with self.assertRaisesRegex(ValueError, 'symlink|junction'):
            self.engine.note_create('Evil-Projects/kitchen/Kurallar.md', 'Root junction escape.\n', {})
        self.assertEqual(list(real.iterdir()), [])
        self.assert_no_journal()

    def test_note_create_cli_project_kurallar_and_helpful_rejection(self):
        (self.vault / 'projects').mkdir()
        env = inherited_env(BEYIN_UPDATES_OFF='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        cmd = [
            sys.executable,
            str(ROOT / 'scripts/beyin_v3.py'),
            '--vault', str(self.vault),
            '--state', str(self.state),
            '--json',
            'note-create',
            '--file', '-',
        ]
        ok = subprocess.run(
            cmd,
            input=json.dumps({
                'source': 'projects/kitchen/Kurallar.md',
                'text': '# Kitchen Rules\n- Label dates.\n',
                'metadata': {},
            }),
            text=True,
            encoding='utf-8',
            capture_output=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)
        out = json.loads(ok.stdout)
        self.assertEqual(out['status'], 'succeeded')
        self.assertEqual(out['source'], 'projects/kitchen/Kurallar.md')

        rejected = subprocess.run(
            cmd,
            input=json.dumps({
                'source': 'daily/2026-11-28.md',
                'text': 'Daily entry.\n',
                'metadata': {},
            }),
            text=True,
            encoding='utf-8',
            capture_output=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(rejected.returncode, 1, rejected.stdout)
        err = json.loads(rejected.stderr)
        self.assertEqual(err['error'], 'ValueError')
        self.assertIn('note-edit', err['message'])
        self.assertIn('expected_sha256: null', err['message'])

    def test_note_create_needs_an_existing_project_parent(self):
        # One project, one folder: note-create opens no second project root (managed AGENTS block).
        with self.assertRaises(ValueError) as caught:
            self.engine.note_create('projects/kitchen/Kurallar.md', 'Fresh vault.\n', {})
        self.assertIn("project parent folder 'projects' does not exist", str(caught.exception))
        self.assertIn('note-edit (expected_sha256: null and content)', str(caught.exception))
        self.assertEqual(list(self.vault.iterdir()), [])

        (self.vault / '🏰 300-Projects').mkdir()
        with self.assertRaises(ValueError) as caught:
            self.engine.note_create('projects/kitchen/Kurallar.md', 'Second root.\n', {})
        self.assertIn("use the existing project parent (🏰 300-Projects)", str(caught.exception))
        self.assertFalse((self.vault / 'projects').exists())
        self.assertEqual(
            self.engine.note_create('🏰 300-Projects/kitchen/Kurallar.md', 'Rules.\n', {})['status'],
            'succeeded')
        self.assert_no_journal()

    def test_note_create_refuses_another_spelling_of_an_existing_folder(self):
        # Project and workspace rules match case-insensitively; the write must not. On macOS and
        # Windows the alias used to land in the existing folder and then fail its readback.
        (self.vault / 'Projects' / 'Kitchen').mkdir(parents=True)
        (self.vault / 'Work').mkdir()
        workspaces.create_workspace(self.vault, 'work', note_roots=['Work/Notes'],
                                    rules_file='Work/Kurallar.md')
        (self.vault / 'Work' / 'Kurallar.md').write_text('# Work rules\n', encoding='utf-8', newline='\n')
        cases = (
            ('projects/kitchen/Kurallar.md', "'Projects' already exists"),
            ('Projects/kitchen/Kurallar.md', "'Projects/Kitchen' already exists"),
            ('work/Notes/a.md', "'Work' already exists"),
            ('Work/kurallar.md', "'Work/Kurallar.md' already exists"),
        )
        before = sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*'))
        for source, message in cases:
            with self.subTest(source=source):
                with self.assertRaisesRegex(ValueError, message + ' with another spelling'):
                    self.engine.note_create(source, 'Alias body.\n', {})
        self.assertEqual(sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*')),
                         before)
        self.assert_no_journal()
        self.assertEqual(
            self.engine.note_create('Projects/Kitchen/Kurallar.md', 'Rules.\n', {})['status'], 'succeeded')
        self.assertEqual(self.engine.note_create('Work/Notes/a.md', 'Note.\n', {})['status'], 'succeeded')

    def test_note_create_uses_the_stored_spelling_of_a_notes_or_knowledge_folder(self):
        # On macOS and Windows the note used to land in the existing folder and then be reported missing.
        for stored in ('knowledge/kavramlar', 'Notes/Saglik'):
            (self.vault / stored).mkdir(parents=True)
            (self.vault / stored / 'first.md').write_text('First note.\n', encoding='utf-8', newline='\n')
        if not (self.vault / 'knowledge/KAVRAMLAR').exists():
            self.skipTest('case-sensitive volume')
        self.engine.sync()
        before = sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*.md'))
        cases = (('knowledge/Kavramlar/faiz.md', 'knowledge/kavramlar/faiz.md'),
                 ('notes/saglik/ilac.md', 'Notes/Saglik/ilac.md'))
        for index, (source, stored) in enumerate(cases):
            with self.subTest(source=source):
                key = 'case-%d' % index
                created = self.engine.note_create(source, 'Compound interest.\n', {}, idempotency_key=key)
                self.assertEqual((created['status'], created['source']), ('succeeded', stored))
                self.assertEqual(self.indexed_record(stored)['source'], stored)
                for retry in (source, stored):
                    replay = self.engine.note_create(retry, 'Compound interest.\n', {}, idempotency_key=key)
                    self.assertEqual((replay['source'], replay['sha256']), (stored, created['sha256']))
                with self.assertRaisesRegex(ValueError, 'source exists'):
                    self.engine.note_create(source, 'Second body.\n', {})
        after = sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*.md'))
        self.assertEqual(after, sorted(before + [stored for _, stored in cases]))
        self.assert_no_journal()

    def test_note_create_never_opens_a_second_folder_for_a_registered_one(self):
        # On a disk that keeps letter case apart (the Linux default) another case is another folder.
        for index, stored in enumerate(('Notes/Proje', 'knowledge/Kavram')):
            (self.vault / stored).mkdir(parents=True)
            workspaces.create_workspace(self.vault, 'work-%d' % index, note_roots=[stored])
        if (self.vault / 'Notes/PROJE').exists():
            self.skipTest('case-insensitive volume')
        for stored, typed in (('Notes/Proje', 'Notes/proje'), ('knowledge/Kavram', 'knowledge/kavram')):
            with self.subTest(typed=typed):
                with self.assertRaisesRegex(ValueError, stored + "' already exists with another spelling"):
                    self.engine.note_create(typed + '/k2.md', 'Second folder.\n', {})
                self.assertFalse((self.vault / typed).exists())
                self.assertEqual(self.engine.note_create(stored + '/k2.md', 'Note.\n', {})['source'], stored + '/k2.md')
        # A folder nobody registered keeps its own rules: two spellings are two folders here.
        (self.vault / 'knowledge/Serbest').mkdir()
        self.assertEqual(self.engine.note_create('knowledge/serbest/a.md', 'Note.\n', {})['status'], 'succeeded')
        self.assert_no_journal()

    def test_note_create_refuses_symlinked_target_file(self):
        (self.vault / 'projects' / 'kitchen').mkdir(parents=True)
        outside = self.root / 'outside.md'
        try:
            (self.vault / 'projects/kitchen/Kurallar.md').symlink_to(outside)
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
                raise
            self.skipTest('symlink not permitted here: ' + str(exc))
        with self.assertRaisesRegex(ValueError, 'symlink'):
            self.engine.note_create('projects/kitchen/Kurallar.md', 'Through a dangling link.\n', {})
        self.assertFalse(outside.exists())
        self.assert_no_journal()

    def test_spelling_check_never_lists_a_linked_folder(self):
        # The spelling check lists folders along the path; a link is refused before any listing,
        # so an entry name from outside the vault never reaches the error message.
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'Private-Plan.md').write_text('outside\n', encoding='utf-8', newline='\n')
        (self.vault / 'projects').mkdir()
        try:
            (self.vault / 'projects/linked').symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
                raise
            self.skipTest('symlink not permitted here: ' + str(exc))
        for source in ('projects/linked/private-plan.md', 'projects/linked/sub/Kurallar.md'):
            with self.subTest(source=source):
                with self.assertRaisesRegex(ValueError, 'symlink') as caught:
                    self.engine.note_create(source, 'Body.\n', {})
                self.assertNotIn('Private-Plan', str(caught.exception))
        self.assertEqual([path.name for path in outside.iterdir()], ['Private-Plan.md'])
        self.assert_no_journal()

    def test_existing_notes_and_knowledge_roots_remain_allowed(self):
        for source in ('notes/plain.md', 'notes/sub/item.md', 'knowledge/concept.md', 'knowledge/sub/item.md'):
            with self.subTest(source=source):
                res = self.engine.note_create(source, 'Semantic body.\n', {})
                self.assertEqual(res['status'], 'succeeded')
                self.assertIsNotNone(self.indexed_record(source))


def record_path(vault, key):
    return (vault / LOCAL_DIRECTORY / 'idempotency' /
            (hashlib.sha256(key.encode('ascii')).hexdigest() + '.json'))


class NoteFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name) / 'vault'
        self.vault.mkdir()
        self.state = Path(self.temp.name) / 'state'
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.environment = patch.dict(os.environ)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        os.environ.pop('CLAUDE_CODE_SESSION_ID', None)
        os.environ.pop('ANTIGRAVITY_CONVERSATION_ID', None)
        os.environ.pop('PI_SESSION_ID', None)
        os.environ.pop('BEYIN_V3_NO_RECEIPT_REMINDER', None)

    def write(self, source='Threads.md', raw=b'alpha\nbeta\n'):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path


class NotePolicyTest(NoteFixture):
    def test_replay_rechecks_source_after_sync(self):
        request = dict(source='notes/replay.md', expected_sha256=None,
                       content='original', idempotency_key='replay')
        self.engine.note_edit(request)
        original_sync = self.engine.sync
        def external_edit():
            result = original_sync()
            (self.vault / 'notes/replay.md').write_text('external change')
            return result
        with patch.object(self.engine, 'sync', side_effect=external_edit):
            with self.assertRaises(NoteConflict):
                self.engine.note_edit(request)
        self.assertEqual((self.vault / 'notes/replay.md').read_text(), 'external change')

    def test_cached_key_rejects_changed_payload_for_edit_and_create(self):
        request = dict(source='notes/key.md', expected_sha256=None, content='original', idempotency_key='key')
        self.engine.note_edit(request)
        with self.assertRaisesRegex(ValueError, 'different request'):
            self.engine.note_edit(dict(request, content='changed'))
        self.engine.note_create('notes/create.md', 'original', idempotency_key='create')
        with self.assertRaisesRegex(ValueError, 'different request'):
            self.engine.note_create('notes/create.md', 'changed', idempotency_key='create')

    def test_fixed_temporary_symlink_does_not_escape_vault(self):
        outside = self.vault.parent / 'outside.txt'
        outside.write_text('preserve', encoding='utf-8')
        cache = self.vault / LOCAL_DIRECTORY / 'idempotency'
        cache.mkdir(parents=True)
        try:
            (cache / 'key.tmp').symlink_to(outside)
        except OSError:
            self.skipTest('symlink unavailable')
        self.engine.note_edit(dict(source='notes/key.md', expected_sha256=None,
                                   content='hello', idempotency_key='key'))
        self.assertEqual(outside.read_text(), 'preserve')

    def test_note_create_rejects_linked_idempotency_directory(self):
        outside = self.vault.parent / 'outside-cache'
        outside.mkdir()
        folder = self.vault / LOCAL_DIRECTORY
        folder.mkdir()
        try:
            (folder / 'idempotency').symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('symlink unavailable')
        with self.assertRaises(ValueError):
            self.engine.note_create('notes/key.md', 'hello', idempotency_key='key')
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((self.vault / 'notes/key.md').exists())

    def test_create_retry_recovers_interruption_after_source_write(self):
        original = self.engine.sync
        def interrupted():
            original()
            raise OSError('synthetic interruption after source/index write')
        with patch.object(self.engine, 'sync', side_effect=interrupted):
            with self.assertRaises(OSError):
                self.engine.note_create('notes/recover.md', 'durable', idempotency_key='recover')
        self.assertTrue((self.vault / 'notes/recover.md').is_file())
        result = self.engine.note_create('notes/recover.md', 'durable', idempotency_key='recover')
        self.assertTrue(result['idempotent'])

    def test_edit_retry_recovers_interruption_after_source_write(self):
        request = dict(source='notes/recover.md', expected_sha256=None,
                       content='durable', idempotency_key='recover')
        with patch.object(self.engine, 'sync', side_effect=OSError('synthetic interruption')):
            with self.assertRaises(NoteConflict):
                self.engine.note_edit(request)
        self.assertTrue((self.vault / 'notes/recover.md').is_file())
        result = self.engine.note_edit(request)
        self.assertTrue(result['idempotent'])

    def test_expected_source_hash_alias(self):
        self.write(source='notes/policy.md', raw=b'# Policy Note\ncontent here\n')
        current_hash = self.engine.note_read('notes/policy.md')['sha256']
        # Use expected_source_hash instead of expected_sha256
        req = {
            'source': 'notes/policy.md',
            'expected_source_hash': current_hash,
            'edits': [{'old': 'content here', 'new': 'updated content'}]
        }
        res = self.engine.note_edit(req)
        self.assertEqual(res['status'], 'written')
        self.assertIn('updated content', (self.vault / 'notes/policy.md').read_text(encoding='utf-8'))

    def test_conflicting_hash_fields_rejected(self):
        self.write(source='notes/policy.md', raw=b'# Policy Note\ncontent here\n')
        current_hash = self.engine.note_read('notes/policy.md')['sha256']
        bogus_hash = 'a' * 64
        req = {
            'source': 'notes/policy.md',
            'expected_sha256': current_hash,
            'expected_source_hash': bogus_hash,
            'edits': [{'old': 'content here', 'new': 'updated content'}]
        }
        with self.assertRaises(ValueError) as ctx:
            self.engine.note_edit(req)
        self.assertIn('must match if both provided', str(ctx.exception))

    def test_idempotency_key_replay_returns_cached_success(self):
        self.write(source='notes/idemp.md', raw=b'first line\nsecond line\n')
        initial_hash = self.engine.note_read('notes/idemp.md')['sha256']
        key = 'unique-turn-req-42'
        req = {
            'source': 'notes/idemp.md',
            'expected_sha256': initial_hash,
            'edits': [{'old': 'first line', 'new': 'FIRST LINE'}],
            'idempotency_key': key
        }
        # First call: executes edit
        res1 = self.engine.note_edit(req)
        self.assertEqual(res1['status'], 'written')
        self.assertNotIn('idempotent', res1)

        # Second call with the same request & key: returns cached success instead of NoteConflict
        res2 = self.engine.note_edit(req)
        self.assertEqual(res2['status'], 'written')
        self.assertEqual(res2['source'], 'notes/idemp.md')
        self.assertEqual(res2['sha256'], res1['sha256'])
        self.assertTrue(res2.get('idempotent'))

        # Check that idempotency record exists on disk, without the request body
        idemp_file = record_path(self.vault, key)
        self.assertTrue(idemp_file.is_file())
        saved = json.loads(idemp_file.read_text(encoding='utf-8'))
        self.assertEqual(saved['state'], 'committed')
        self.assertNotIn('FIRST LINE', idemp_file.read_text(encoding='utf-8'))

    def test_idempotency_key_rejects_different_source(self):
        self.write(source='notes/first.md', raw=b'first content\n')
        self.write(source='notes/second.md', raw=b'second content\n')
        key = 'shared-key-1'
        req1 = {
            'source': 'notes/first.md',
            'expected_sha256': self.engine.note_read('notes/first.md')['sha256'],
            'edits': [{'old': 'first content', 'new': 'FIRST CONTENT'}],
            'idempotency_key': key
        }
        res1 = self.engine.note_edit(req1)
        self.assertEqual(res1['status'], 'written')

        # Attempt to reuse the same key for a different source
        req2 = {
            'source': 'notes/second.md',
            'expected_sha256': self.engine.note_read('notes/second.md')['sha256'],
            'edits': [{'old': 'second content', 'new': 'SECOND CONTENT'}],
            'idempotency_key': key
        }
        with self.assertRaises(ValueError) as ctx:
            self.engine.note_edit(req2)
        self.assertIn('already used for a different source', str(ctx.exception))

    def test_evidence_refs_preserved_in_result_and_backup(self):
        self.write(source='notes/evidence.md', raw=b'# Evidence Note\nstatement\n')
        h = self.engine.note_read('notes/evidence.md')['sha256']
        refs = ['receipts/session.md', 'notes/candidate.md', 'tasks/t.md']
        for ref in refs:
            self.write(source=ref, raw=b'source\n')
        req = {
            'source': 'notes/evidence.md',
            'expected_sha256': h,
            'edits': [{'old': 'statement', 'new': 'proven fact'}],
            'evidence_refs': refs
        }
        res = self.engine.note_edit(req)
        self.assertEqual(res['status'], 'written')
        self.assertEqual(res.get('evidence_refs'), refs)
        self.assertIsNotNone(res.get('backup'))
        backup_path = self.vault / res['backup']
        self.assertTrue(backup_path.is_file())
        backup_data = json.loads(backup_path.read_text(encoding='utf-8'))
        self.assertEqual(backup_data.get('evidence_refs'), refs)

    def test_note_create_with_idempotency_and_evidence(self):
        source = 'knowledge/concepts/quantum-test.md'
        body = '# Quantum Test\nEvidence-backed concept.\n'
        key = 'create-quantum-idemp-1'
        refs = ['receipts/session-abc-1.md']
        self.write(source=refs[0], raw=b'receipt\n')
        metadata = {'project': 'alpha', 'kind': 'concept'}
        res1 = self.engine.note_create(
            source, body, metadata=metadata, idempotency_key=key, evidence_refs=refs
        )
        self.assertEqual(res1['status'], 'succeeded')
        self.assertEqual(res1['source'], source)
        self.assertEqual(res1.get('evidence_refs'), refs)

        # Verify frontmatter has evidence_refs
        content = (self.vault / source).read_text(encoding='utf-8')
        self.assertIn('evidence_refs', content)
        self.assertIn('receipts/session-abc-1.md', content)

        # Retry with same idempotency key returns cached success without failing on 'source exists'
        res2 = self.engine.note_create(
            source, body, metadata=metadata, idempotency_key=key, evidence_refs=refs
        )
        self.assertEqual(res2['status'], 'succeeded')
        self.assertTrue(res2.get('idempotent'))

    def test_cli_note_edit_and_create_with_idempotency_flags(self):
        # Test CLI execution
        source = 'notes/cli-note.md'
        self.write(source=source, raw=b'hello cli\n')
        self.write(source='notes/cli-ref-1.md', raw=b'evidence\n')
        h = self.engine.note_read(source)['sha256']
        edit_payload = {
            'source': source,
            'expected_sha256': h,
            'edits': [{'old': 'hello cli', 'new': 'HELLO CLI'}]
        }
        cmd = [
            sys.executable, str(ROOT / 'scripts/beyin_v3.py'),
            '--vault', str(self.vault),
            '--state', str(self.state),
            'note-edit',
            '--idempotency-key', 'cli-key-1',
            '--evidence-ref', 'notes/cli-ref-1.md',
            '--file', '-'
        ]
        env = inherited_env(BEYIN_UPDATES_OFF='1')
        proc = subprocess.run(
            cmd, input=json.dumps(edit_payload), text=True, capture_output=True, env=env
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data['status'], 'written')
        self.assertEqual(data.get('evidence_refs'), ['notes/cli-ref-1.md'])

        # Re-run identical CLI command with same idempotency key
        proc2 = subprocess.run(
            cmd, input=json.dumps(edit_payload), text=True, capture_output=True, env=env
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        data2 = json.loads(proc2.stdout)
        self.assertTrue(data2.get('idempotent'))

        # The same field on both sides must agree; a different key is refused before any write.
        proc3 = subprocess.run(
            cmd, input=json.dumps(dict(edit_payload, idempotency_key='other-key')), text=True,
            capture_output=True, env=env
        )
        self.assertEqual(proc3.returncode, 1, proc3.stdout)
        self.assertIn('different values', json.loads(proc3.stdout)['message'])
        create = cmd[:6] + ['note-create', '--evidence-ref', 'notes/missing.md', '--file', '-']
        proc4 = subprocess.run(
            create, input=json.dumps(dict(source='notes/cli-created.md', text='body')), text=True,
            capture_output=True, env=env
        )
        self.assertEqual(proc4.returncode, 1, proc4.stdout)
        self.assertIn('existing vault source', proc4.stderr)
        self.assertFalse((self.vault / 'notes/cli-created.md').exists())
        # Every call names --state, so none of them writes into the user's own state folder.
        self.assertFalse(default_state(self.vault).exists())


class NoteEvidenceContractTest(NoteFixture):
    """Note evidence_refs follow the task source-path contract (#443 review)."""

    def test_free_form_ids_are_rejected_like_task_evidence(self):
        with self.assertRaisesRegex(ValueError, 'existing vault source'):
            self.engine.task_create('tasks/t.md', 'body', {
                'id': 't1', 'status': 'done', 'owner': 'me', 'completion_contract': 'strict',
                'completion_criterion': 'x', 'evidence_refs': ['session-7f3a']})
        with self.assertRaisesRegex(ValueError, 'existing vault source'):
            self.engine.note_create('notes/a.md', 'body', evidence_refs=['session-7f3a'])
        with self.assertRaisesRegex(ValueError, 'existing vault source'):
            self.engine.note_create('notes/a.md', 'body', {'evidence_refs': ['session-7f3a']})
        with self.assertRaisesRegex(ValueError, 'existing vault source'):
            self.engine.note_edit(dict(source='notes/b.md', expected_sha256=None, content='x',
                                       evidence_refs=['session-7f3a']))
        self.assertFalse((self.vault / 'notes/a.md').exists())
        self.assertFalse((self.vault / 'notes/b.md').exists())

    def test_invalid_shapes_and_sources_are_rejected_before_any_write(self):
        self.write('notes/target.md', b'alpha\n')
        self.write('Gizli Notlar/plan.md', b'secret plan\n')
        self.write('notes/evidence.md', b'evidence\n')
        outside = self.vault.parent / 'outside.md'
        outside.write_text('outside', encoding='utf-8')
        h = self.engine.note_read('notes/target.md')['sha256']
        cases = [
            ('notes/evidence.md', 'list of source paths'),
            ([''], 'list of source paths'),
            ([7], 'list of source paths'),
            (['../outside.md'], 'existing vault source'),
            ([str(outside)], 'existing vault source'),
            (['notes/missing.md'], 'existing vault source'),
            (['Gizli Notlar/plan.md'], 'sensitive directory'),
            (['notes/target.md'], 'note source itself'),
            (['notes/evidence.md', 'notes/./evidence.md'], 'repeat'),
        ]
        for refs, message in cases:
            with self.subTest(refs=refs):
                with self.assertRaisesRegex(ValueError, message):
                    self.engine.note_edit(dict(source='notes/target.md', expected_sha256=h,
                                               edits=[dict(old='alpha', new='ALPHA')], evidence_refs=refs))
        self.assertEqual((self.vault / 'notes/target.md').read_bytes(), b'alpha\n')
        self.assertFalse((self.vault / LOCAL_DIRECTORY / 'backups').exists())
        with self.assertRaisesRegex(ValueError, 'sensitive directory'):
            self.engine.note_create('notes/new.md', 'body', evidence_refs=['Gizli Notlar/plan.md'])
        self.assertFalse((self.vault / 'notes/new.md').exists())

    def test_accepted_refs_are_canonical_vault_paths_in_frontmatter_and_index(self):
        self.write('receipts/2026/session.md', b'receipt\n')
        result = self.engine.note_create('notes/fact.md', 'Doğrulanmış olgu.',
                                         evidence_refs=['receipts/./2026/session.md'])
        self.assertEqual(result['evidence_refs'], ['receipts/2026/session.md'])
        text = (self.vault / 'notes/fact.md').read_text(encoding='utf-8')
        self.assertIn('"receipts/2026/session.md"', text)
        self.assertNotIn('./', text)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        with self.engine.store._connect() as db:
            row = db.execute('SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id '
                             'WHERE m.source=?', ('notes/fact.md',)).fetchone()
        self.assertEqual(json.loads(row[0])['evidence_refs'], ['receipts/2026/session.md'])

    def test_key_and_refs_given_twice_must_agree(self):
        self.write('notes/evidence.md', b'evidence\n')
        with self.assertRaisesRegex(ValueError, 'given twice'):
            self.engine.note_create('notes/a.md', 'body', {'idempotency_key': 'one'}, idempotency_key='two')
        with self.assertRaisesRegex(ValueError, 'given twice'):
            self.engine.note_create('notes/a.md', 'body', {'evidence_refs': []},
                                    evidence_refs=['notes/evidence.md'])
        result = self.engine.note_create('notes/a.md', 'body', {'idempotency_key': 'one'}, idempotency_key='one')
        self.assertEqual(result['status'], 'succeeded')
        self.assertNotIn('idempotency_key', (self.vault / 'notes/a.md').read_text(encoding='utf-8'))


class NoteRetryJournalTest(NoteFixture):
    """Idempotency journal semantics and bounds (#443 review)."""

    def edit(self, source, old, new, key, **extra):
        return self.engine.note_edit(dict(source=source, expected_sha256=self.engine.note_read(source)['sha256'],
                                          edits=[dict(old=old, new=new)], idempotency_key=key, **extra))

    def test_alias_spelling_does_not_split_a_retry(self):
        self.write('notes/alias.md', b'alpha\n')
        h = self.engine.note_read('notes/alias.md')['sha256']
        edits = [dict(old='alpha', new='ALPHA')]
        first = self.engine.note_edit(dict(source='notes/alias.md', expected_source_hash=h, edits=edits,
                                           idempotency_key='alias'))
        retry = self.engine.note_edit(dict(source='notes/alias.md', expected_sha256=h, edits=edits,
                                           idempotency_key='alias'))
        self.assertEqual(first['status'], 'written')
        self.assertTrue(retry['idempotent'])
        both = self.engine.note_edit(dict(source='notes/alias.md', expected_sha256=h, expected_source_hash=h,
                                          edits=edits, idempotency_key='alias'))
        self.assertTrue(both['idempotent'])

    def test_completed_request_is_never_applied_again_after_a_revert(self):
        self.write('notes/aba.md', b'alpha\n')
        h = self.engine.note_read('notes/aba.md')['sha256']
        request = dict(source='notes/aba.md', expected_sha256=h, edits=[dict(old='alpha', new='ALPHA')],
                       idempotency_key='aba')
        self.assertEqual(self.engine.note_edit(request)['status'], 'written')
        (self.vault / 'notes/aba.md').write_bytes(b'alpha\n')  # The user reverts by hand.
        with self.assertRaisesRegex(NoteConflict, 'already completed'):
            self.engine.note_edit(request)
        self.assertEqual((self.vault / 'notes/aba.md').read_bytes(), b'alpha\n')
        self.engine.note_create('notes/created.md', 'body', idempotency_key='created')
        os.unlink(self.vault / 'notes/created.md')  # The user deletes the new note.
        with self.assertRaisesRegex(NoteConflict, 'already completed'):
            self.engine.note_create('notes/created.md', 'body', idempotency_key='created')
        self.assertFalse((self.vault / 'notes/created.md').exists())

    def test_retry_after_interruption_before_replace_applies_once(self):
        self.write('notes/pending.md', b'alpha\n')
        h = self.engine.note_read('notes/pending.md')['sha256']
        request = dict(source='notes/pending.md', expected_sha256=h, edits=[dict(old='alpha', new='ALPHA')],
                       idempotency_key='pending')
        original = os.replace
        def interrupted(src, dst):
            if Path(dst).name == 'pending.md':
                raise OSError('synthetic interruption before source replace')
            return original(src, dst)
        with patch.object(os, 'replace', interrupted):
            with self.assertRaises(OSError):
                self.engine.note_edit(request)
        self.assertEqual((self.vault / 'notes/pending.md').read_bytes(), b'alpha\n')
        self.assertEqual(json.loads(record_path(self.vault, 'pending').read_text())['state'], 'pending')
        result = self.engine.note_edit(request)
        self.assertEqual(result['status'], 'written')
        self.assertNotIn('idempotent', result)
        self.assertEqual((self.vault / 'notes/pending.md').read_bytes(), b'ALPHA\n')
        self.assertTrue(self.engine.note_edit(request)['idempotent'])

    def test_seal_failure_keeps_a_verified_write_successful(self):
        self.write('notes/seal.md', b'alpha\n')
        original = beyin_v3_notes._save_idempotency
        def full_disk(path, details, fingerprint):
            if details.get('state') == 'committed':
                raise OSError(28, 'No space left on device')
            return original(path, details, fingerprint)
        with patch.object(beyin_v3_notes, '_save_idempotency', full_disk):
            result = self.edit('notes/seal.md', 'alpha', 'ALPHA', 'seal')
        self.assertEqual(result['status'], 'written')
        self.assertEqual(result['idempotency_journal'], 'pending')
        h = json.loads(record_path(self.vault, 'seal').read_text())
        self.assertEqual(h['state'], 'pending')
        retry = self.engine.note_edit(dict(source='notes/seal.md', expected_sha256=hashlib.sha256(b'alpha\n').hexdigest(),
                                           edits=[dict(old='alpha', new='ALPHA')], idempotency_key='seal'))
        self.assertTrue(retry['idempotent'])
        self.assertEqual(json.loads(record_path(self.vault, 'seal').read_text())['state'], 'committed')

    def test_unchanged_answer_replays_without_a_projection_check(self):
        self.write('notes/same.md', b'alpha\n')
        h = self.engine.note_read('notes/same.md')['sha256']
        request = dict(source='notes/same.md', expected_sha256=h, edits=[dict(old='alpha', new='alpha')],
                       idempotency_key='same')
        self.assertEqual(self.engine.note_edit(request)['status'], 'unchanged')
        with patch.object(self.engine, 'sync', side_effect=AssertionError('unchanged replay must not sync')):
            retry = self.engine.note_edit(request)
        self.assertEqual((retry['status'], retry['idempotent'], retry['sha256']), ('unchanged', True, h))

    def test_keys_differing_only_in_case_stay_distinct(self):
        first = self.engine.note_edit(dict(source='notes/x.md', expected_sha256=None, content='x',
                                           idempotency_key='Req'))
        second = self.engine.note_edit(dict(source='notes/y.md', expected_sha256=None, content='y',
                                            idempotency_key='req'))
        self.assertEqual((first['status'], second['status']), ('written', 'written'))

    def test_invalid_keys_are_rejected(self):
        for key in ('', 'a b', 'x' * 129, '../escape', 'ş', 7):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, 'idempotency_key'):
                    self.engine.note_edit(dict(source='notes/k.md', expected_sha256=None, content='k',
                                               idempotency_key=key))
        self.assertFalse((self.vault / 'notes/k.md').exists())

    def test_unreadable_record_is_an_error_not_a_crash(self):
        self.engine.note_edit(dict(source='notes/z.md', expected_sha256=None, content='z', idempotency_key='bad'))
        for body in ('[1, 2]', '{"state": "pending"}', 'not json', '\udcff'):
            with self.subTest(body=body):
                record_path(self.vault, 'bad').write_text(body, encoding='utf-8', errors='surrogateescape')
                with self.assertRaisesRegex(ValueError, 'unreadable'):
                    self.engine.note_edit(dict(source='notes/z.md', expected_sha256=None, content='z',
                                               idempotency_key='bad'))

    def test_retry_survives_a_later_evidence_removal(self):
        self.write('notes/ev.md', b'evidence\n')
        request = dict(source='notes/r.md', expected_sha256=None, content='r', idempotency_key='ev',
                       evidence_refs=['notes/ev.md'])
        self.engine.note_edit(request)
        os.unlink(self.vault / 'notes/ev.md')
        retry = self.engine.note_edit(request)
        self.assertTrue(retry['idempotent'])
        self.assertEqual(retry['evidence_refs'], ['notes/ev.md'])

    def test_index_excluded_source_replays(self):
        (self.state / 'index.json').write_text(json.dumps({'excluded_dirs': ['Arşiv']}), encoding='utf-8')
        self.write('Arşiv/old.md', b'alpha\n')
        h = self.engine.note_read('Arşiv/old.md')['sha256']
        request = dict(source='Arşiv/old.md', expected_sha256=h, edits=[dict(old='alpha', new='ALPHA')],
                       idempotency_key='archive')
        self.assertEqual(self.engine.note_edit(request)['status'], 'written')
        with self.engine.store._connect() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM markdown_sources WHERE source=?',
                                         ('Arşiv/old.md',)).fetchone())
        self.assertTrue(self.engine.note_edit(request)['idempotent'])

    def test_journal_is_bounded_by_count_and_age(self):
        directory = self.vault / LOCAL_DIRECTORY / 'idempotency'
        with patch.object(beyin_v3_notes, 'IDEMPOTENCY_MAX_RECORDS', 3):
            for index in range(6):
                self.engine.note_edit(dict(source=f'notes/n{index}.md', expected_sha256=None,
                                           content=str(index), idempotency_key=f'k{index}'))
        records = sorted(path.name for path in directory.iterdir() if path.suffix == '.json')
        self.assertEqual(len(records), 3)
        self.assertTrue(record_path(self.vault, 'k5').is_file())
        # A pruned key only loses its replay answer; the late retry cannot write twice.
        with self.assertRaisesRegex(NoteConflict, 'source changed'):
            self.engine.note_edit(dict(source='notes/n0.md', expected_sha256=None, content='0',
                                       idempotency_key='k0'))
        old = time.time() - beyin_v3_notes.IDEMPOTENCY_MAX_AGE - 60
        for name in records:
            os.utime(directory / name, (old, old))
        leftover = directory / '.idempotency-crash.tmp'
        leftover.write_text('{}', encoding='utf-8')
        foreign = directory / 'notes.txt'
        foreign.write_text('keep', encoding='utf-8')
        self.engine.note_edit(dict(source='notes/fresh.md', expected_sha256=None, content='f',
                                   idempotency_key='fresh'))
        remaining = sorted(path.name for path in directory.iterdir())
        self.assertEqual(remaining, sorted([record_path(self.vault, 'fresh').name, 'notes.txt']))

    def test_pruning_never_follows_links(self):
        outside = self.vault.parent / 'outside-records'
        outside.mkdir()
        victim = outside / ('a' * 64 + '.json')
        victim.write_text('keep', encoding='utf-8')
        directory = self.vault / LOCAL_DIRECTORY / 'idempotency'
        directory.mkdir(parents=True)
        try:
            (directory / ('b' * 64 + '.json')).symlink_to(victim)
        except OSError:
            self.skipTest('symlink unavailable')
        old = time.time() - beyin_v3_notes.IDEMPOTENCY_MAX_AGE - 60
        os.utime(victim, (old, old))
        self.engine.note_edit(dict(source='notes/link.md', expected_sha256=None, content='l',
                                   idempotency_key='link'))
        self.assertEqual(victim.read_text(encoding='utf-8'), 'keep')
        self.assertTrue((directory / ('b' * 64 + '.json')).is_symlink())


FOREIGN_GROUP = 'BUILTIN\\Users'
FOREIGN_GROUP_SID = 'S-1-5-32-545'
SYSTEM_OWNER = 'NT AUTHORITY\\SYSTEM'
SYSTEM_OWNER_SID = 'S-1-5-18'


@unittest.skipUnless(os.name == 'nt', 'Windows access metadata')
class WindowsNoteAccessMetadataTest(unittest.TestCase):
    """A note that another session wrote keeps that session's primary group (#1518).

    Remote Control (S4U) and Remote-SSH hand out different groups on the same machine, so a
    note written by one path cannot be edited from the other: the staged file carries this
    session's group and the descriptors differ. The primary group does not take part in
    Windows access control, but the note must keep the group it has.
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name) / 'vault'
        self.vault.mkdir()
        self.state = Path(self.temp.name) / 'state'
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.note = self.vault / 'note.md'
        self.note.write_bytes(b'alpha\nbeta\n')

    def primary_group(self, path):
        """The primary group SID of a file."""
        import ctypes
        from ctypes import wintypes

        advapi = ctypes.WinDLL('advapi32', use_last_error=True)
        size = wintypes.DWORD()
        advapi.GetFileSecurityW(ctypes.c_wchar_p(str(path)), 0x02, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        advapi.GetFileSecurityW(ctypes.c_wchar_p(str(path)), 0x02, buffer, len(buffer), ctypes.byref(size))
        sid = ctypes.c_void_p()
        default = wintypes.BOOL()
        advapi.GetSecurityDescriptorGroup.restype = ctypes.c_void_p
        advapi.GetSecurityDescriptorGroup(ctypes.byref(buffer), ctypes.byref(sid), ctypes.byref(default))
        text = ctypes.c_wchar_p()
        advapi.ConvertSidToStringSidW(sid, ctypes.byref(text))
        return text.value

    def owner_sid(self, path):
        """The owner SID of a file."""
        import ctypes
        from ctypes import wintypes

        advapi = ctypes.WinDLL('advapi32', use_last_error=True)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        get_security = advapi.GetFileSecurityW
        get_security.argtypes = [
            ctypes.c_wchar_p, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ]
        get_security.restype = wintypes.BOOL
        get_owner = advapi.GetSecurityDescriptorOwner
        get_owner.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL)]
        get_owner.restype = wintypes.BOOL
        convert_sid = advapi.ConvertSidToStringSidW
        convert_sid.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        convert_sid.restype = wintypes.BOOL
        local_free = kernel.LocalFree
        local_free.argtypes = [ctypes.c_void_p]
        local_free.restype = ctypes.c_void_p

        size = wintypes.DWORD()
        get_security(str(path), 0x01, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        if not get_security(str(path), 0x01, buffer, len(buffer), ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = ctypes.c_void_p()
        default = wintypes.BOOL()
        if not get_owner(ctypes.byref(buffer), ctypes.byref(sid), ctypes.byref(default)):
            raise ctypes.WinError(ctypes.get_last_error())
        ptr = ctypes.c_void_p()
        if not convert_sid(sid, ctypes.byref(ptr)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.wstring_at(ptr.value)
        finally:
            local_free(ptr)

    def set_owner(self, path, account):
        return subprocess.run(['icacls', str(path), '/setowner', account],
                              capture_output=True, text=True, timeout=60)

    def restore_privilege(self, enabled, undo=True):
        """Turn SeRestorePrivilege on or off in this process and put it back after the test.

        With it on, Windows lets the staged file take any owner. An elevated console holds it
        switched off; a session opened over OpenSSH starts with it switched on.
        Returns whether this session holds the privilege at all.
        """
        import ctypes
        from ctypes import wintypes

        class Privileges(ctypes.Structure):
            _pack_ = 4
            _fields_ = [('count', wintypes.DWORD), ('luid', ctypes.c_int64), ('attributes', wintypes.DWORD)]

        advapi = ctypes.WinDLL('advapi32', use_last_error=True)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        advapi.LookupPrivilegeValueW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p]
        advapi.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.c_void_p, wintypes.DWORD,
                                                 ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        token = wintypes.HANDLE()
        if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x28, ctypes.byref(token)):  # ADJUST | QUERY
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            wanted, before = Privileges(1, 0, 0x2 if enabled else 0), Privileges()
            if not advapi.LookupPrivilegeValueW(None, 'SeRestorePrivilege',
                                                ctypes.byref(wanted, Privileges.luid.offset)):
                raise ctypes.WinError(ctypes.get_last_error())
            size = wintypes.DWORD()
            done = advapi.AdjustTokenPrivileges(token, False, ctypes.byref(wanted), ctypes.sizeof(before),
                                                ctypes.byref(before), ctypes.byref(size))
            error = ctypes.get_last_error()
            if not done:
                raise ctypes.WinError(error)
            if before.count and undo:  # Windows lists only a privilege whose state changed
                self.addCleanup(self.restore_privilege, not enabled, undo=False)
            return error != 1300  # ERROR_NOT_ALL_ASSIGNED: the token does not hold it
        finally:
            kernel.CloseHandle(token)

    def current_user(self):
        result = subprocess.run(['whoami', '/user', '/fo', 'csv', '/nh'],
                                capture_output=True, text=True, timeout=60)
        if result.returncode:
            self.skipTest(f'could not query current user: {(result.stderr or result.stdout).strip()}')
        rows = list(csv.reader(result.stdout.strip().splitlines()))
        if not rows or len(rows[0]) < 2:
            self.skipTest(f'unexpected whoami output: {result.stdout.strip()!r}')
        return rows[0][0], rows[0][1]

    def foreign_primary_group(self, path):
        """Set the primary group another session's writer would hand out."""
        literal = str(path).replace("'", "''")
        script = ("$acl = Get-Acl -LiteralPath '{path}'; "
                  "$acl.SetGroup([System.Security.Principal.NTAccount]'{group}'); "
                  "Set-Acl -LiteralPath '{path}' -AclObject $acl").format(path=literal, group=FOREIGN_GROUP)
        shell = shutil.which('pwsh') or shutil.which('powershell')
        result = subprocess.run([shell, '-NoProfile', '-Command', script],
                                capture_output=True, text=True, timeout=120)
        if result.returncode:
            self.skipTest(f'could not set a foreign primary group: {result.stderr.strip()}')
        if self.primary_group(path) != FOREIGN_GROUP_SID:
            self.skipTest('this host does not keep the primary group that was set')

    def request(self):
        return {'source': 'note.md', 'expected_sha256': self.engine.note_read('note.md')['sha256'],
                'edits': [{'old': 'alpha', 'new': 'ALPHA'}]}

    def test_a_note_with_another_sessions_primary_group_is_edited(self):
        self.foreign_primary_group(self.note)
        self.engine.note_edit(self.request())
        self.assertEqual(self.note.read_bytes(), b'ALPHA\nbeta\n')
        self.assertEqual(self.primary_group(self.note), FOREIGN_GROUP_SID)

    def test_the_staged_file_adopts_the_notes_primary_group(self):
        from beyin_v3_bridge import _copy_windows_security_metadata

        self.foreign_primary_group(self.note)
        staged = self.vault / '.beyin-note-test.tmp'
        staged.write_bytes(b'alpha\n')
        _copy_windows_security_metadata(self.note, staged)
        self.assertEqual(self.primary_group(staged), self.primary_group(self.note))

    def test_the_staged_file_keeps_the_notes_access_rules(self):
        from beyin_v3_bridge import _copy_windows_security_metadata, _windows_security_descriptor

        self.foreign_primary_group(self.note)
        staged = self.vault / '.beyin-note-test.tmp'
        staged.write_bytes(b'alpha\n')
        _copy_windows_security_metadata(self.note, staged)
        # Same owner, group and DACL: the replacement keeps the note's own access metadata.
        self.assertEqual(_windows_security_descriptor(self.note, 0x07),
                         _windows_security_descriptor(staged, 0x07))

    def test_a_note_owned_by_system_is_refused(self):
        original_owner = self.owner_sid(self.note)
        result = self.set_owner(self.note, SYSTEM_OWNER)
        if result.returncode:
            self.skipTest(f'could not set note owner to {SYSTEM_OWNER}: {(result.stderr or result.stdout).strip()}')
        self.addCleanup(self.set_owner, self.note, '*' + original_owner)
        if self.owner_sid(self.note) != SYSTEM_OWNER_SID:
            self.skipTest('this host does not keep the SYSTEM owner that was set')
        self.restore_privilege(False)

        with self.assertRaisesRegex(OSError, 'different owner') as caught:
            self.engine.note_edit(self.request())
        self.assertIn(str(self.note.resolve()), str(caught.exception))
        self.assertEqual(self.note.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual(self.owner_sid(self.note), SYSTEM_OWNER_SID)

    def test_a_note_owned_by_system_keeps_its_owner_when_the_session_may_set_it(self):
        original_owner = self.owner_sid(self.note)
        result = self.set_owner(self.note, SYSTEM_OWNER)
        if result.returncode:
            self.skipTest(f'could not set note owner to {SYSTEM_OWNER}: {(result.stderr or result.stdout).strip()}')
        self.addCleanup(self.set_owner, self.note, '*' + original_owner)
        if self.owner_sid(self.note) != SYSTEM_OWNER_SID:
            self.skipTest('this host does not keep the SYSTEM owner that was set')
        if not self.restore_privilege(True):
            self.skipTest('this session does not hold SeRestorePrivilege')

        self.engine.note_edit(self.request())
        self.assertEqual(self.note.read_bytes(), b'ALPHA\nbeta\n')
        self.assertEqual(self.owner_sid(self.note), SYSTEM_OWNER_SID)

    def test_a_note_owned_by_the_user_is_edited_from_an_elevated_session(self):
        user_account, user_sid = self.current_user()
        default_owner = self.owner_sid(self.note)
        if default_owner == user_sid:
            self.skipTest('session default owner already matches the current user')
        result = self.set_owner(self.note, user_account)
        if result.returncode:
            self.skipTest(f'could not set note owner to {user_account}: {(result.stderr or result.stdout).strip()}')
        self.addCleanup(self.set_owner, self.note, '*' + default_owner)
        self.assertEqual(self.owner_sid(self.note), user_sid)

        self.engine.note_edit(self.request())
        self.assertEqual(self.note.read_bytes(), b'ALPHA\nbeta\n')
        self.assertEqual(self.owner_sid(self.note), user_sid)


class CopyWindowsSecurityMetadataTest(unittest.TestCase):
    """Runs on every platform against a fake advapi32."""

    def copy(self, source, staged):
        import ctypes
        from unittest.mock import patch
        import beyin_v3_bridge as bridge

        calls = []
        descriptors = {'note.md': source, 'staged.tmp': staged}

        def descriptor(path, parts):
            # Both files have the same owner: these tests are about the group and DACL.
            return b'owner' if parts == 0x01 else descriptors[path]

        fake = type('Advapi', (), {'SetFileSecurityW': staticmethod(lambda *args: calls.append(args) or 1)})
        with patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor), \
             patch.object(ctypes, 'WinDLL', create=True, return_value=fake):
            bridge._copy_windows_security_metadata('note.md', 'staged.tmp')
        return calls

    def test_matching_descriptors_are_not_written(self):
        # A volume without Windows ACLs can refuse SetFileSecurityW; a match needs no write.
        self.assertEqual(self.copy(b'same', b'same'), [])

    def test_a_different_group_or_dacl_is_copied(self):
        self.assertEqual(self.copy(b'note', b'staged'), [('staged.tmp', 0x06, b'note')])


if __name__ == '__main__':
    unittest.main()
