"""A client that may read the vault and the state but not write them (#1679, #1680).

Codex's read-only sandbox refuses every create, chmod and open for writing, and a sandboxed
client can also be refused the contents of Beyin's private folders. note-read must still answer
with all its path and privacy checks, and doctor must name the refusal instead of reporting a
healthy state as missing.
"""
import contextlib
import errno
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ScratchDirectory, install, isolated_env, run_python

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_notes as notes
from beyin_v3_sync import SyncEngine

SPEC = importlib.util.spec_from_file_location('read_only_client_cli', ROOT / 'scripts/beyin_v3.py')
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)
ROOTED = os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0)
HOLDER = '''import sys
from types import SimpleNamespace
from pathlib import Path
from beyin_v3_notes import locked
with locked(SimpleNamespace(root=Path(sys.argv[1]))):
    print('locked', flush=True)
    sys.stdin.read()
'''


@contextlib.contextmanager
def writes_refused(code=errno.EACCES):
    """What the operating system answers a read-only client, on every platform."""
    original = Path.open

    def refuse(path, *args, **kwargs):
        raise OSError(code, os.strerror(code), str(path))

    def opened(path, mode='r', *args, **kwargs):
        if set(mode) & set('wax+'):
            refuse(path)
        return original(path, mode, *args, **kwargs)

    with patch.object(Path, 'mkdir', refuse), patch.object(Path, 'chmod', refuse), \
            patch.object(Path, 'open', opened):
        yield


class _Case(unittest.TestCase):
    def setUp(self):
        temp = ScratchDirectory(prefix='v3-read-only-client-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.note = self.vault / 'notes/ornek.md'
        self.note.write_bytes('Yerel örnek.\n'.encode())
        self.lock = self.vault / notes.LOCAL_DIRECTORY / 'writer.lock'

    def index(self):
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def read(self, source='notes/ornek.md', state=None):
        return cli.main(['--vault', str(self.vault), '--state', str(state or self.state), 'note-read', source],
                        return_result=True)

    def tree(self):
        found = {}
        for base in (self.vault, self.state):
            for path in [base, *sorted(base.rglob('*'))]:
                info = path.lstat()
                found[path.relative_to(self.root).as_posix()] = (info.st_mode, info.st_mtime_ns, info.st_size)
        return found

    def forbid(self, folder):
        """Take the folder's contents away, as a sandbox without its access rule sees it."""
        folder.chmod(0)
        self.addCleanup(folder.chmod, 0o700)


class NoteReadWithoutWritingTest(_Case):
    def test_a_refused_client_reads_the_note_and_changes_nothing(self):
        self.index()
        for prepared in (False, True):  # before any writer made the lock folder, and after
            if prepared:
                self.engine.note_read('notes/ornek.md')
            self.assertEqual(self.lock.exists(), prepared)
            before = self.tree()
            for code in (errno.EACCES, errno.EPERM, errno.EROFS):
                with self.subTest(prepared=prepared, errno=errno.errorcode[code]), writes_refused(code):
                    result, status = self.read()
                    self.assertEqual((status, result.get('content')), (0, 'Yerel örnek.\n'), result)
            self.assertEqual(self.tree(), before)

    @unittest.skipIf(os.name == 'nt', 'Windows chmod has no folder modes')
    def test_an_allowed_client_leaves_the_state_as_it_is_too(self):
        self.index()
        self.state.chmod(0o750)
        before = {name: value for name, value in self.tree().items() if name.startswith('state')}
        self.assertEqual(self.read()[1], 0)
        self.assertEqual({name: value for name, value in self.tree().items() if name.startswith('state')}, before)

    def test_the_checks_of_a_read_stay(self):
        self.index()
        view = self.vault / 'daily/2026-12-20.md'
        view.parent.mkdir()
        view.write_text('Üretilmiş görünüm, başlığı silinmiş.\n', encoding='utf-8')
        with self.engine.store._connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS receipt_views(path TEXT PRIMARY KEY, hash TEXT NOT NULL)')
            db.execute('INSERT INTO receipt_views VALUES (?,?)', ('daily/2026-12-20.md', '0' * 64))
        for folder in ('Passwords', 'tasks'):
            (self.vault / folder).mkdir()
            (self.vault / folder / 'x.md').write_text('gizli\n', encoding='utf-8')
        (self.vault / 'notes/uretilmis.md').write_text('---\ngenerated: true\n---\nx\n', encoding='utf-8')
        with writes_refused():
            for source, reason in (('daily/2026-12-20.md', 'managed source'), ('tasks/x.md', 'managed source'),
                                   ('notes/uretilmis.md', 'managed source'), ('Passwords/x.md', 'sensitive directory'),
                                   ('.beyin-preferences.json', 'visible vault-relative'),
                                   ('../state/v3-install.json', 'visible vault-relative')):
                with self.subTest(source=source):
                    result, status = self.read(source)
                    self.assertEqual(status, 1, result)
                    self.assertIn(reason, result['message'])

    def test_a_generated_view_is_recognized_in_another_letter_case(self):
        self.index()

        def alone(source):
            with writes_refused():
                return self.engine.note_read(source)

        view = self.vault / 'Daily/2026-12-20.md'
        view.parent.mkdir()
        view.write_text('Başlığı silinmiş görünüm.\n', encoding='utf-8', newline='\n')  # compared as text below
        with self.engine.store._connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS receipt_flat_views(path TEXT PRIMARY KEY, hash TEXT NOT NULL)')
            db.execute('INSERT INTO receipt_flat_views VALUES (?,?)', ('daily/2026-12-20.md', '0' * 64))
        same = (self.vault / 'daily').exists()  # a case-insensitive volume
        for read in (alone, self.engine.note_read):
            if same:
                with self.assertRaisesRegex(ValueError, 'managed source'):
                    read('Daily/2026-12-20.md')
            # Two folders that differ only in case are two notes where the volume keeps both.
            with patch.object(os.path, 'samefile', return_value=False):
                self.assertEqual(read('Daily/2026-12-20.md')['content'], 'Başlığı silinmiş görünüm.\n')
            with patch.object(os.path, 'samefile', return_value=True), self.assertRaisesRegex(ValueError, 'managed source'):
                read('Daily/2026-12-20.md')
        view.unlink()  # a name nothing uses is not the view either
        self.assertFalse(self.engine.note_read('Daily/2026-12-20.md')['exists'])

    def test_another_vaults_index_is_refused(self):
        self.index()
        other = self.root / 'baska'
        (other / 'notes').mkdir(parents=True)
        (other / 'notes/ornek.md').write_text('Başka kasa.\n', encoding='utf-8')
        result, status = cli.main(['--vault', str(other), '--state', str(self.state), 'note-read', 'notes/ornek.md'],
                                  return_result=True)
        self.assertEqual((status, result['message']), (1, 'runtime belongs to another vault'))

    def test_the_first_read_still_initializes_the_index(self):
        self.assertEqual(self.read()[1], 0)
        self.assertTrue((self.state / 'memory.sqlite3').is_file())

    def test_a_refused_client_without_an_index_is_told_why(self):
        with writes_refused():
            result, status = self.read()
        self.assertEqual((status, result['error'], result['status']), (1, 'PermissionError', 'error'))
        self.assertIn('state klasorune yazabilen bir istemciden', result.get('hint', ''))

    @unittest.skipIf(ROOTED, 'POSIX permissions and a non-root user')
    def test_an_unlistable_lock_folder_does_not_hide_the_note(self):
        self.index()
        self.engine.note_read('notes/ornek.md')
        self.forbid(self.lock.parent)
        result, status = self.read()
        self.assertEqual((status, result.get('content')), (0, 'Yerel örnek.\n'), result)

    def test_other_lock_failures_are_not_read_around(self):
        self.index()
        with writes_refused(errno.ENOSPC), self.assertRaises(OSError) as raised:
            self.engine.note_read('notes/ornek.md')
        self.assertEqual(raised.exception.errno, errno.ENOSPC)

    def test_a_linked_lock_is_refused(self):
        self.index()
        self.engine.note_read('notes/ornek.md')
        outside = self.root / 'disarida.lock'
        outside.write_bytes(b'')
        self.lock.unlink()
        try:
            self.lock.symlink_to(outside)
        except OSError as exc:
            self.skipTest('symlink creation unavailable: ' + str(exc))
        with writes_refused(), self.assertRaisesRegex(ValueError, 'symlink or junction'):
            self.engine.note_read('notes/ornek.md')


class SharedLockTest(_Case):
    def setUp(self):
        super().setUp()
        self.index()
        self.engine.note_read('notes/ornek.md')  # an allowed client has created the lock

    @contextlib.contextmanager
    def writer(self):
        env = dict(isolated_env(self.root / 'home'), PYTHONPATH=str(ROOT / 'template/.claude/scripts'))
        child = subprocess.Popen([sys.executable, '-c', HOLDER, str(self.vault)], env=env, text=True,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertEqual(child.stdout.readline().strip(), 'locked')
            yield
        finally:
            child.communicate('', timeout=30)

    def test_a_refused_reader_still_waits_for_a_running_writer(self):
        original = notes.vault_locked

        def bounded(vault, timeout=15, **options):
            return original(vault, timeout=0.1, **options)

        with self.writer(), writes_refused(), patch.object(notes, 'vault_locked', bounded):
            with self.assertRaisesRegex(notes.NoteConflict, 'writer busy'):
                self.engine.note_read('notes/ornek.md')
        with writes_refused():
            self.assertEqual(self.engine.note_read('notes/ornek.md')['content'], 'Yerel örnek.\n')

    def test_a_shared_hold_keeps_writers_out_and_is_never_reused_as_theirs(self):
        with notes.vault_locked(self.vault, shared=True):
            with self.assertRaisesRegex(notes.NoteConflict, 'writer busy'):
                with notes.vault_locked(self.vault, timeout=0.1):
                    self.fail('a writer entered beside a reader')
        with notes.vault_locked(self.vault, timeout=0.1):
            pass

    @unittest.skipIf(os.name == 'nt', 'Windows byte locks are exclusive for every handle')
    def test_readers_do_not_exclude_each_other(self):
        with notes.vault_locked(self.vault, shared=True), notes.vault_locked(self.vault, timeout=0.1, shared=True):
            pass


class DoctorRefusalTest(_Case):
    def setUp(self):
        super().setUp()
        self.index()
        self.engine.note_read('notes/ornek.md')

    def doctor(self):
        return cli.main(['--vault', str(self.vault), '--state', str(self.state), 'doctor'], return_result=True)

    def refuse_listing(self, folder):
        original = os.scandir

        def scandir(path='.'):
            if Path(path) == folder:
                raise PermissionError(errno.EACCES, 'Access is denied', str(folder))
            return original(path)

        return patch.object(os, 'scandir', scandir)

    def test_a_state_that_cannot_be_listed_is_not_reported_as_missing(self):
        with self.refuse_listing(self.state):
            result, status = self.doctor()
        self.assertEqual((status, result['error']), (1, 'PermissionError'))
        # An OSError quotes its path as a literal: Windows separators are doubled in the text.
        self.assertIn(str(self.state), result['message'].replace('\\\\', '\\'))
        self.assertIn('listeleyemiyor', result['hint'])
        self.assertIn('Yeniden kurmayin', result['hint'])

    @unittest.skipIf(ROOTED, 'POSIX permissions and a non-root user')
    def test_the_same_refusal_from_the_file_system(self):
        self.forbid(self.state)
        result, status = self.doctor()
        self.assertEqual((status, result['error']), (1, 'PermissionError'))
        self.assertIn('listeleyemiyor', result.get('hint', ''))

    def test_a_missing_state_is_not_called_a_refusal(self):
        shutil.rmtree(self.root / 'yok', ignore_errors=True)
        result, status = cli.main(['--vault', str(self.vault), '--state', str(self.root / 'yok'), 'doctor'],
                                  return_result=True)
        self.assertEqual(status, 0, result)
        self.assertFalse((self.root / 'yok').exists())

    def test_an_unlistable_note_folder_is_named(self):
        entry_spec = importlib.util.spec_from_file_location('read_only_client_entry', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(entry_spec)
        entry_spec.loader.exec_module(entry)
        self.assertEqual(entry.state_location_lines(cli.state_location(self.vault, self.state)), [])
        before = self.tree()
        with self.refuse_listing(self.lock.parent):
            result, status = self.doctor()
        self.assertEqual(status, 0, result)
        warnings = result['state_location']['warnings']
        self.assertEqual([warning.split(':', 1)[0] for warning in warnings], ['note_folder_refused'])
        self.assertIn(str(self.lock.parent), warnings[0])
        line, = entry.state_location_lines(result['state_location'])
        self.assertTrue(line.startswith('State konumu (bilgi): '))
        self.assertIn('.beyin-note-write', line)
        self.assertTrue(entry.turkish_to_ascii(line).isascii(), line)
        self.assertEqual(self.tree(), before)

    def test_a_refused_note_write_subfolder_is_named(self):
        spec = importlib.util.spec_from_file_location('note_subfolder_entry', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        source = 'notes/ornek.md'
        original = self.engine.note_read(source)
        for name in ('backups', 'idempotency'):
            with self.subTest(folder=name):
                folder = self.lock.parent / name
                folder.mkdir(exist_ok=True)
                request = {'source': source, 'expected_sha256': original['sha256'],
                           'edits': [{'old': 'Yerel', 'new': 'Yeni'}]}
                if name == 'idempotency':
                    request['idempotency_key'] = 'retry'

                method = 'open' if name == 'backups' else 'lstat'
                original_method = getattr(Path, method)

                def refuse_child(path, *args, **kwargs):
                    if path.parent == folder:
                        raise PermissionError(errno.EACCES, 'Access is denied', str(path))
                    return original_method(path, *args, **kwargs)

                with patch.object(Path, method, refuse_child), self.assertRaises(PermissionError):
                    self.engine.note_edit(request)
                self.assertEqual(self.engine.note_read(source)['sha256'], original['sha256'])
                before = self.tree()
                with self.refuse_listing(folder):
                    result, status = self.doctor()
                self.assertEqual(self.tree(), before)
                self.assertEqual(status, 0, result)
                warnings = result['state_location']['warnings']
                self.assertEqual(len(warnings), 1, warnings)
                warning, = warnings
                self.assertIn(str(folder), warning)
                line, = entry.state_location_lines(result['state_location'])
                self.assertIn('.beyin-note-write/' + name, line)
                self.assertIn('note-edit', line)
                self.assertIn(line, entry.human_result(result, 'doctor'))

    def test_an_unlistable_journal_folder_is_named(self):
        # Simulated: folder modes stop neither Windows nor root, and Codex's own sandbox cannot be started here.
        entry_spec = importlib.util.spec_from_file_location('journal_folder_entry', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(entry_spec)
        entry_spec.loader.exec_module(entry)
        journal = self.state / 'markdown-journal'
        healthy, status = self.doctor()
        self.assertEqual((status, healthy['state_location']['warnings']), (0, []), healthy)
        before = self.tree()
        with self.refuse_listing(journal):
            result, status = self.doctor()
        self.assertEqual((status, result['status']), (0, healthy['status']))
        warning, = result['state_location']['warnings']
        self.assertTrue(warning.startswith('journal_folder_refused: '), warning)
        self.assertIn(str(journal), warning)
        line, = entry.state_location_lines(result['state_location'])
        self.assertTrue(line.startswith('State konumu (bilgi): '), line)
        self.assertIn('markdown-journal', line)
        self.assertTrue(entry.turkish_to_ascii(line).isascii(), line)
        self.assertIn(line, entry.human_result(result, 'doctor'))
        self.assertEqual(entry.doctor_attention_count(result), entry.doctor_attention_count(healthy) + 1)
        self.assertEqual(self.tree(), before)

    @unittest.skipIf(ROOTED, 'POSIX permissions and a non-root user')
    def test_a_closed_journal_stops_a_new_note_but_not_sync(self):
        journal = self.state / 'markdown-journal'
        (journal / ('0' * 64 + '.json')).write_text('{}', encoding='utf-8')  # a conflict, if sync could see it
        self.forbid(journal)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        with self.assertRaises(PermissionError):
            self.engine.note_create('notes/yeni.md', 'Yeni.')
        self.assertFalse((self.vault / 'notes/yeni.md').exists())

    def test_a_missing_journal_folder_is_neither_a_refusal_nor_created(self):
        (self.state / 'markdown-journal').rmdir()  # before the first sync
        result, status = self.doctor()
        self.assertEqual((status, result['state_location']['warnings']), (0, []), result)
        self.assertFalse((self.state / 'markdown-journal').exists())


@unittest.skipUnless(sys.platform == 'darwin' and os.path.exists('/usr/bin/sandbox-exec'), 'macOS Seatbelt')
class SeatbeltReadOnlyTest(unittest.TestCase):
    """The real refusal: an installed vault under the sandbox Codex uses on macOS."""

    def test_an_installed_vault_answers_note_read(self):
        with ScratchDirectory(prefix='v3-seatbelt-') as temp:
            root = Path(temp).resolve()
            vault, state = root / 'vault', root / 'state'
            (vault / 'notes').mkdir(parents=True)
            (vault / 'notes/ornek.md').write_bytes('Yerel örnek.\n'.encode())
            env = isolated_env(root / 'home')
            self.assertEqual(install(vault, state, env).returncode, 0)
            self.assertEqual(run_python(vault / 'beyin.py', ['sync'], vault, env).returncode, 0)
            profile = '(version 1)(allow default)(deny file-write* (subpath "%s"))' % root
            sandboxed = ['/usr/bin/sandbox-exec', '-p', profile]
            probe = subprocess.run([*sandboxed, '/usr/bin/touch', str(state / 'probe')], capture_output=True, timeout=60)
            if probe.returncode == 0 or b'sandbox_apply' in probe.stderr:
                self.skipTest('this host cannot apply a nested sandbox')
            done = subprocess.run([*sandboxed, sys.executable, str(vault / 'beyin.py'), 'note-read', 'notes/ornek.md'],
                                  cwd=vault, env=env, capture_output=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual(json.loads(done.stdout)['content'], 'Yerel örnek.\n')


if __name__ == '__main__':
    unittest.main()
