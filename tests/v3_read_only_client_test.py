"""Read-only client checks, one-scope reader grants, write field errors, and transaction root checks."""
import contextlib
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from v3_in_process import install_here, run_here
from v3_package_helpers import INSTALLER, ROOT, ScratchDirectory, clean_environ, inherited_env, isolated_env, run_python
from v3_product_test import VaultCase, load_script
from v3_write_log_test import source_cli

SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3
import beyin_v3_notes as notes
from beyin_v3_notes import LOCAL_DIRECTORY, Utf8InputError, locked
import beyin_v3_projects as projects
from beyin_v3_sync import SyncEngine, parse



cli = load_script(ROOT / 'scripts/beyin_v3.py')
entry = load_script(ROOT / 'scripts/beyin_entry.py')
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
    original = Path.open

    def refuse(path, *args, **kwargs):
        raise OSError(code, os.strerror(code), str(path))

    def opened(path, mode='r', *args, **kwargs):
        if set(mode) & set('wax+'):
            refuse(path)
        return original(path, mode, *args, **kwargs)
    with patch.object(Path, 'mkdir', refuse), patch.object(Path, 'chmod', refuse), patch.object(Path, 'open', opened):
        yield

class _Case(VaultCase):
    def setUp(self):
        super().setUp()
        self.note = self.seed('notes/ornek.md', 'Yerel örnek.\n')
        self.lock = self.vault / notes.LOCAL_DIRECTORY / 'writer.lock'

    def index(self):
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def cli(self, *command, vault=None, state=None):
        return cli.main(['--vault', str(vault or self.vault), '--state', str(state or self.state), *command],
                        return_result=True)

    def read(self, source='notes/ornek.md', **options):
        return self.cli('note-read', source, **options)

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
                self.assertRaisesRegex(ValueError, 'managed source', read, 'Daily/2026-12-20.md')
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
        result, status = self.read(vault=other)
        self.assertEqual((status, result['message']), (1, 'runtime belongs to another vault'))

    def test_the_first_read_still_initializes_the_index(self):
        self.assertEqual(self.read()[1], 0)
        self.assertTrue((self.state / 'memory.sqlite3').is_file())

    def test_a_refused_client_without_an_index_is_told_why(self):
        with writes_refused():
            result, status = self.read()
        self.assertEqual((status, result['error'], result['status']), (1, 'PermissionError', 'error'))
        self.assertIn('state klasörüne yazabilen bir istemciden', result.get('hint', ''))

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
            self.assertRaisesRegex(notes.NoteConflict, 'writer busy', self.engine.note_read, 'notes/ornek.md')
        with writes_refused():
            self.assertEqual(self.engine.note_read('notes/ornek.md')['content'], 'Yerel örnek.\n')

    def test_a_shared_hold_keeps_writers_out_and_is_never_reused_as_theirs(self):
        with notes.vault_locked(self.vault, shared=True), self.assertRaisesRegex(notes.NoteConflict, 'writer busy'):
            with notes.vault_locked(self.vault, timeout=0.1):
                self.fail('a writer entered beside a reader')

    @unittest.skipIf(os.name == 'nt', 'Windows byte locks are exclusive for every handle')
    def test_readers_do_not_exclude_each_other(self):
        with notes.vault_locked(self.vault, shared=True), notes.vault_locked(self.vault, timeout=0.1, shared=True):
            pass

class DoctorRefusalTest(_Case):
    def setUp(self):
        super().setUp()
        self.index()
        self.engine.note_read('notes/ornek.md')

    def refuse_listing(self, folder):
        original = os.scandir

        def scandir(path='.'):
            if Path(path) == folder:
                raise PermissionError(errno.EACCES, 'Access is denied', str(folder))
            return original(path)
        return patch.object(os, 'scandir', scandir)

    def test_a_state_that_cannot_be_listed_is_not_reported_as_missing(self):
        with self.refuse_listing(self.state):
            result, status = self.cli('doctor')
        self.assertEqual((status, result['error']), (1, 'PermissionError'))
        # An OSError quotes its path as a literal: Windows separators are doubled in the text.
        self.assertIn(str(self.state), result['message'].replace('\\\\', '\\'))
        self.assertIn('listeleyemiyor', result['hint'])
        self.assertIn('Yeniden kurmayın', result['hint'])

    @unittest.skipIf(ROOTED, 'POSIX permissions and a non-root user')
    def test_the_same_refusal_from_the_file_system(self):
        self.forbid(self.state)
        result, status = self.cli('doctor')
        self.assertEqual((status, result['error']), (1, 'PermissionError'))
        self.assertIn('listeleyemiyor', result.get('hint', ''))

    def test_a_missing_state_is_not_called_a_refusal(self):
        result, status = self.cli('doctor', state=self.root / 'yok')
        self.assertEqual(status, 0, result)
        self.assertFalse((self.root / 'yok').exists())

    def test_an_unlistable_note_or_journal_folder_is_named(self):
        healthy, status = self.cli('doctor')
        self.assertEqual((status, healthy['state_location']['warnings']), (0, []), healthy)
        self.assertEqual(entry._human_texts().state_location_lines(healthy['state_location']), [])
        before = self.tree()
        for folder, warning in ((self.lock.parent, 'note_folder_refused'),
                                (self.state / 'markdown-journal', 'journal_folder_refused')):
            with self.subTest(warning=warning):
                with self.refuse_listing(folder):
                    result, status = self.cli('doctor')
                self.assertEqual((status, result['status']), (0, healthy['status']), result)
                found, = result['state_location']['warnings']
                self.assertTrue(found.startswith(warning + ': '), found)
                self.assertIn(str(folder), found)
                line, = entry._human_texts().state_location_lines(result['state_location'])
                self.assertTrue(line.startswith('State konumu (bilgi): '), line)
                self.assertIn(folder.name, line)
                self.assertTrue(entry.turkish_to_ascii(line).isascii(), line)
                self.assertIn(line, entry.human_result(result, 'doctor'))
                self.assertEqual(entry._human_texts().doctor_report(result)[0], entry._human_texts().doctor_report(healthy)[0] + 1)
        self.assertEqual(self.tree(), before)

    @unittest.skipIf(ROOTED, 'POSIX permissions and a non-root user')
    def test_a_closed_journal_stops_a_new_note_but_not_sync(self):
        journal = self.state / 'markdown-journal'
        (journal / ('0' * 64 + '.json')).write_text('{}', encoding='utf-8')  # a conflict, if sync could see it
        self.forbid(journal)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertRaises(PermissionError, self.engine.note_create, 'notes/yeni.md', 'Yeni.')
        self.assertFalse((self.vault / 'notes/yeni.md').exists())

    def test_a_missing_journal_folder_is_neither_a_refusal_nor_created(self):
        (self.state / 'markdown-journal').rmdir()  # before the first sync
        result, status = self.cli('doctor')
        self.assertEqual((status, result['state_location']['warnings']), (0, []), result)
        self.assertFalse((self.state / 'markdown-journal').exists())

@unittest.skipUnless(sys.platform == 'darwin' and os.path.exists('/usr/bin/sandbox-exec'), 'macOS Seatbelt')
class SeatbeltReadOnlyTest(unittest.TestCase):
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




class OneScopeReader(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()

    def test_the_engine_reads_the_file_with_the_projects_module(self):
        (self.base / 'İşler').mkdir()
        (self.base / '.beyin-projects.json').write_text(
            json.dumps({'folders': {'İşler': 'iş', '../dış': 'x'}}), encoding='utf-8')
        with patch.object(projects, '_scope_warning') as warning:
            scopes = beyin_v3.read_project_scopes(self.base)
        self.assertEqual(warning.call_count, 1)  # the entry outside the vault, once
        self.assertEqual(beyin_v3.record_scope({'source': 'işler/not.md'.replace('i', 'İ', 1)}, scopes), 'iş')
        self.assertEqual(beyin_v3.record_scope({'source': 'işler/not.md'}, scopes), 'iş')
        self.assertIsNone(beyin_v3.record_scope({'source': 'başka/not.md'}, scopes))
        # Lowercase 'işler' in config also matches the existing 'İşler' folder, while dotless 'ı' stays distinct.
        (self.base / 'kız').mkdir()
        (self.base / '.beyin-projects.json').write_text(
            json.dumps({'folders': {'işler': 'iş', 'kiz': 'kiz'}}), encoding='utf-8')
        with patch.object(projects, '_scope_warning'):
            folded = beyin_v3.read_project_scopes(self.base)
        self.assertEqual(beyin_v3.record_scope({'source': 'İşler/not.md'}, folded), 'iş')
        self.assertIsNone(beyin_v3.record_scope({'source': 'kız/not.md'}, folded))

    def test_the_path_rules_live_once_where_every_release_has_them(self):
        # An update writes beyin_v3.py first: the old Jev and projects modules beside it, and the new ones
        # beside an old engine after a stopped rollback, take these names from the engine.
        for name in ('_scope_folder_exists', '_scope_key', '_scope_path'):
            self.assertEqual(getattr(beyin_v3, name).__module__, 'beyin_v3')
            self.assertIs(getattr(projects, name), getattr(beyin_v3, name))

    def test_an_update_stopped_before_the_projects_module_keeps_search_working(self):
        scripts, vault = self.base / 'scripts', self.base / 'kasa'
        shutil.copytree(SCRIPTS, scripts, ignore=shutil.ignore_patterns('beyin_v3_projects.py', '__pycache__'))
        vault.mkdir()
        ran = subprocess.run([sys.executable, '-B', '-c', (
            'import sys; sys.path.insert(0, sys.argv[1]); import beyin_v3\n'
            's = beyin_v3.MemoryStore(sys.argv[2], sys.argv[3])\n'
            'print(len(s.retrieve("zirkon")["records"]))'), str(scripts), str(self.base / 'durum'), str(vault)],
            capture_output=True, text=True, encoding='utf-8', env=inherited_env())
        self.assertEqual((ran.returncode, ran.stdout.strip()), (0, '0'), ran.stderr)




cli = source_cli()


class WriteFieldErrorsTest(unittest.TestCase):
    task_meta = dict(id='synthetic-task-1', title='Synthetic Task', status='active',
                     owner='Synthetic Owner', project='alpha', visibility='internal')

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.enterContext(clean_environ(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'))
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.args = ['--vault', str(self.vault), '--state', str(self.state)]

    def invoke(self, command, payload, *extra_args):
        with patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))):
            return cli.main([*self.args, command, *extra_args], return_result=True)

    def refused(self, command, payload, field, error='ValueError'):
        with self.subTest(command=command, payload=payload):
            result, code = self.invoke(command, payload)
            self.assertEqual((code, result['error']), (1, error), result)
            self.assertIn(field, result['message'])

    def write(self, source='Threads.md', raw=b'alpha\nbeta\n'):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path

    def test_create_body_aliases(self):
        for kind in ('note', 'task'):
            for index, fields in enumerate((dict(content='Body'), dict(text='Body', content='Body'),
                                            dict(text='Body', content=None))):
                source = f'{kind}s/{index}.md'
                metadata = dict(self.task_meta if kind == 'task' else {}, id=f'{kind}-{index}')
                result, code = self.invoke(kind + '-create', dict(fields, source=source, metadata=metadata))
                self.assertEqual(code, 0, result)
                meta, body = parse((self.vault / source).read_text(encoding='utf-8'))
                self.assertEqual((meta['id'], body), (metadata['id'], 'Body\n'))
                if kind == 'note':
                    self.assertEqual(result['status'], 'succeeded')
                else:
                    self.assertEqual((result['kind'], result['id']), ('task', metadata['id']))

    def test_creation_retries_across_aliases_must_match_the_original(self):
        request = dict(source='notes/a.md', idempotency_key='create')
        for fields in (dict(content='Body'), dict(text='Body')):
            result, code = self.invoke('note-create', dict(request, **fields))
            self.assertEqual(code, 0, result)
        self.assertTrue(result['idempotent'])
        self.refused('note-create', dict(request, text='changed'), 'different request')

        body = '# Created via text\r\n'
        request = dict(source='notes/edit.md', expected_sha256=None, idempotency_key='edit')
        first = self.engine.note_edit(dict(request, text=body))
        self.assertEqual(first['status'], 'written')
        for fields in (dict(content=body), dict(content=body, text=body)):
            retry = self.engine.note_edit(dict(request, **fields))
            self.assertTrue(retry['idempotent'])
            self.assertEqual(retry['sha256'], first['sha256'])
        with self.assertRaisesRegex(ValueError, 'different request'):
            self.engine.note_edit(dict(request, text='changed'))
        self.assertEqual((self.vault / 'notes/edit.md').read_bytes(), body.encode())

    def test_invalid_create_and_update_requests(self):
        for command in ('note-create', 'task-create', 'task-update'):
            for value in ([], 'bad', None):
                self.refused(command, value, 'JSON object')
            self.refused(command, {}, 'id' if command == 'task-update' else 'source')
        for kind in ('note', 'task'):
            command, source = kind + '-create', f'{kind}s/a.md'
            request = dict(source=source)
            if kind == 'task':
                request.update(metadata=self.task_meta)
            for fields in ({}, dict(source=''), dict(source=123)):
                self.refused(command, dict(fields, text='body', metadata=self.task_meta), 'source')
            for fields in ({}, dict(text=''), dict(content='   '), dict(content=42), dict(text=None, content=None)):
                self.refused(command, dict(request, **fields), "'text' (or 'content')")
            for text, content in (('one', 'two'), (1, True)):
                self.refused(command, dict(request, text=text, content=content), 'different values')
            self.refused(command, dict(request, text='body', metadata=['bad']), 'metadata')
            self.assertFalse((self.vault / source).exists())
        for fields in (dict(text='body'), dict(content='body'), dict(text='body', metadata=None)):
            self.refused('task-create', dict(fields, source='tasks/a.md'), 'metadata')
        self.refused('note-create', dict(source='notes/a.md', content='bad \ud800'), 'UTF-8', 'Utf8InputError')
        self.assertFalse((self.vault / 'notes/a.md').exists())
        self.assertFalse((self.vault / 'tasks/a.md').exists())

    def test_new_source_errors_leave_no_note_or_lock(self):
        base = dict(source='new.md', expected_sha256=None)
        for content, text in (('a', 'b'), (None, 'b'), (1, True)):
            with self.assertRaisesRegex(ValueError, 'different values'):
                self.engine.note_edit(dict(base, content=content, text=text))
        with self.assertRaisesRegex(Utf8InputError, r'text .*UTF-8.*unpaired surrogate U\+D800'):
            self.engine.note_edit(dict(base, text='bad \ud800'))
        self.assertEqual(list(self.vault.iterdir()), [])
        for fields in ({}, dict(text=None), dict(text=123), dict(text='hi', edits=[])):
            with self.assertRaisesRegex(ValueError, r'content \(or text\) and expected_sha256:null'):
                self.engine.note_edit(dict(base, **fields))
        self.assertFalse((self.vault / 'new.md').exists())
        for path, fields, body in (('new.md', dict(text=''), b''),
                                   ('null.md', dict(content='hello\n', text=None), b'hello\n')):
            result = self.engine.note_edit(dict(base, source=path, **fields))
            self.assertEqual(result['status'], 'written')
            self.assertEqual((self.vault / path).read_bytes(), body)

    def test_existing_source_requires_targeted_edits(self):
        path = self.write()
        base = dict(source='Threads.md', expected_sha256=self.engine.note_read('Threads.md')['sha256'])
        edits = [{'old': 'alpha', 'new': 'ALPHA'}]
        for bad in (edits[0], 'alpha->ALPHA', 123, None, []):
            expected = 'nonempty targeted edits' if bad == [] else 'edits must be a list'
            with self.assertRaisesRegex(ValueError, expected) as caught:
                self.engine.note_edit(dict(base, edits=bad))
            self.assertNotIn('not content', str(caught.exception))
        with self.assertRaisesRegex(ValueError, 'nonempty targeted edits') as caught:
            self.engine.note_edit(base)
        self.assertNotIn('not content', str(caught.exception))
        with self.assertRaisesRegex(ValueError, 'nonempty old and string new'):
            self.engine.note_edit(dict(base, edits=[dict(old_text='alpha', new_text='ALPHA')]))
        for field in ('text', 'content'):
            for extra in ({}, dict(edits=edits)):
                with self.assertRaisesRegex(ValueError, 'targeted edits, not ' + field):
                    self.engine.note_edit({**base, **extra, field: 'replacement'})
        self.assertFalse((self.vault / LOCAL_DIRECTORY / 'backups').exists())
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        request = dict(base, edits=edits, idempotency_key='null-edit')
        self.assertEqual(self.engine.note_edit(dict(request, text=None))['status'], 'written')
        self.assertTrue(self.engine.note_edit(request)['idempotent'])
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')

    def test_task_update(self):
        changes = dict(status='waiting')
        for fields in ({}, dict(id=''), dict(id=123)):
            self.refused('task-update', dict(fields, expected_revision=1, changes=changes), 'id')
        for fields in ({}, dict(expected_revision='1'), dict(expected_revision=True)):
            self.refused('task-update', dict(fields, id='t1', changes=changes), 'expected_revision')
        for fields in ({}, dict(changes=['bad'])):
            self.refused('task-update', dict(fields, id='t1', expected_revision=1), 'changes')
        self.engine.task_create('tasks/t1.md', 'Body.', self.task_meta)
        request = dict(id=self.task_meta['id'], expected_revision=1, changes=changes)
        result, code = self.invoke('task-update', request)
        self.assertEqual((code, result['status'], result['revision']), (0, 'waiting', 2))
        self.refused('task-update', dict(request, id='no-such-task'), 'no-such-task')

    # --- refusals name the next step (#1741) ---

    def test_unsupported_task_metadata_names_the_fields_and_never_a_value(self):
        secret = 'sk-ant-api03-' + 'Ab1Cd2Ef3Gh4Ij5Kl6Mn7'
        created = {'source': 'tasks/filtre.md', 'text': 'Filtreyi değiştir.', 'metadata': self.task_meta}
        self.assertEqual(self.invoke('task-create', created)[1], 0)
        cases = (({'remote_allowed': 'DEGER'}, 'remote_allowed'),
                 ({'remote_allowed': 'DEGER', 'öncelik': 'DEGER'}, 'remote_allowed, öncelik'),
                 ({'Müşteri Ayşe 5000 TL': 'DEGER', secret: 'DEGER', 'x' * 41: 'DEGER', 'etiket': 'DEGER'}, 'etiket, 3 more'),
                 ({secret: 'DEGER'}, '1 more'),
                 ({f'alan{i:02}': 'DEGER' for i in range(12)}, ', '.join(f'alan{i:02}' for i in range(10)) + ', 2 more'))
        for extra, named in cases:
            with self.subTest(named):
                with self.assertRaises(ValueError) as refused:
                    self.engine.task_create('tasks/yeni.md', 'Metin.', dict(self.task_meta, id='yeni', **extra))
                self.assertEqual(str(refused.exception), 'unsupported task metadata: ' + named)
                with self.assertRaises(ValueError) as refused:
                    self.engine.update_task(self.task_meta['id'], 1, dict(extra, status='done'))
                self.assertEqual(str(refused.exception), 'unsupported task metadata changes: ' + named)
        result, code = self.invoke('task-create', dict(created, source='tasks/yeni.md',
                                                       metadata=dict(self.task_meta, id='yeni', remote_allowed=False)))
        self.assertEqual((code, result['message']), (1, 'unsupported task metadata: remote_allowed'))
        self.assertFalse((self.vault / 'tasks/yeni.md').exists())
        with self.assertRaisesRegex(ValueError, '^unsupported task metadata changes$'):
            self.engine.update_task(self.task_meta['id'], 1, ['status'])

    def test_managed_source_refusal_says_what_to_run_for_each_kind(self):
        self.write('notes/a.md')
        self.write('notes/gorev.md', b'---\nkind: task\n---\nx\n')
        self.write('notes/makbuz.md', b'---\nkind: receipt\n---\nx\n')
        self.write('notes/gorunum.md', b'---\nkind: receipt-index\ngenerated: true\n---\nx\n')
        self.write('notes/uretilmis.md', b'---\ngenerated: true\n---\nx\n')
        cases = {'task-create or task-update': ('tasks/a.md', 'Tasks/a.md', 'notes/gorev.md'),
                 'receipt writes a new one': ('receipts/a.md', 'notes/makbuz.md'),
                 'sync writes this view': ('daily/v3/2026-12-23.md', 'knowledge/v3/outcomes.md', 'notes/gorunum.md'),
                 'the command that generated this file': ('notes/uretilmis.md',)}
        for step, sources in cases.items():
            for source in sources:
                with self.subTest(source):
                    result, code = self.invoke('note-read', {}, source)
                    self.assertEqual(code, 1, result)
                    self.assertTrue(result['message'].startswith('managed source; use the dedicated V3 command: ' + step),
                                    result['message'])
                    self.assertIn('open the file itself', result['message'])

    def test_a_tracked_flat_daily_view_is_named_as_a_view(self):
        self.write('daily/2026-12-23.md', b'x\n')
        with self.engine.store._connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS receipt_flat_views(path TEXT PRIMARY KEY, hash TEXT)')
            db.execute("INSERT INTO receipt_flat_views VALUES ('daily/2026-12-23.md', '')")
        result, code = self.invoke('note-read', {}, 'daily/2026-12-23.md')
        self.assertEqual(code, 1, result)
        self.assertIn('sync writes this view', result['message'])

    def test_json_channels(self):
        def invoke(command, code, **payload):
            env = inherited_env(PYTHONIOENCODING='utf-8')
            done = run_python(ROOT / 'scripts/beyin_v3.py', [*self.args, command], ROOT, env, payload)
            self.assertEqual(done.returncode, code, done.stderr)
            self.assertNotIn(b'Traceback', done.stderr)
            result = json.loads(done.stdout if not code or command == 'note-edit' else done.stderr)
            if code:
                self.assertEqual(result['error'], 'ValueError')
            return result

        self.assertEqual(invoke('note-create', 0, source='notes/a.md', content='Body')['status'], 'succeeded')
        invoke('note-create', 1, source='notes/b.md')
        task = invoke('task-create', 0, source='tasks/a.md', metadata=self.task_meta, content='Body')
        self.assertEqual(task['kind'], 'task')
        invoke('task-create', 1, source='tasks/b.md', content='Body')
        invoke('task-update', 1, id=task['id'], expected_revision=1)
        note = invoke('note-edit', 0, source='edit.md', expected_sha256=None, text='Created\n')
        error = invoke('note-edit', 1, source='edit.md', expected_sha256=note['sha256'], edits=dict(old='a', new='b'))
        self.assertEqual(error['status'], 'error')
        self.assertIn('edits must be a list', error['message'])
        self.assertNotIn('not content', error['message'])




MODULE = ROOT / 'template/.claude/scripts/beyin_v3_update.py'


def link_directory(target, link, kind='any'):
    """Create a directory symlink or, on Windows, a junction; return the kind that worked."""
    if kind in ('any', 'symlink'):
        try:
            os.symlink(target, link, target_is_directory=True)
            return 'symlink'
        except (OSError, NotImplementedError):
            if kind == 'symlink':
                return None
    if os.name == 'nt':
        try:
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            return 'junction'
        except (ImportError, AttributeError, OSError):
            pass
    return None


# Runs the real installer CLI; creating the state directory yields a redirect, as MSIX does.
DRIVER = """
import os, pathlib, runpy, sys
tests, state, target, installer, kind = sys.argv[1:6]
sys.path.insert(0, tests)
from v3_read_only_client_test import link_directory
original = pathlib.Path.mkdir
def mkdir(self, mode=0o777, parents=False, exist_ok=False):
    if os.path.abspath(self) == os.path.abspath(state) and not os.path.lexists(self):
        original(pathlib.Path(target), mode=mode, parents=True, exist_ok=True)
        if link_directory(target, state, kind) != kind:
            raise SystemExit(77)
        return
    return original(self, mode=mode, parents=parents, exist_ok=exist_ok)
pathlib.Path.mkdir = mkdir
sys.argv = [installer] + sys.argv[6:]
runpy.run_path(installer, run_name='__main__')
"""


class TransactionRootTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('beyin_v3_update_root_test_subject', MODULE)
        self.updater = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.updater)
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='v3-transaction-root-'))).resolve()
        self.vault = self.base / 'Synthetic Vault Ölçüm'
        self.vault.mkdir()
        self.outside = self.base / 'outside'
        self.outside.mkdir()
        (self.outside / 'beyin.py').write_text('outside the vault\n', encoding='utf-8')

    def link(self, target, link, kind='any'):
        made = link_directory(target, link, kind)
        if made is None:
            self.skipTest('directory links unavailable on this runner')
        return made

    def redirected_state(self):
        local = self.base / 'Local'
        local.mkdir()
        return local / 'beyin-state', self.base / 'LocalCache' / 'Local' / 'beyin-state'

    def test_stale_state_root_accepts_targets_inside_its_redirected_location(self):
        state, target = self.redirected_state()
        target.mkdir(parents=True)
        self.link(target, state)
        (target / 'v3-install.json').write_text('{}\n', encoding='utf-8')
        for name in ('v3-install.json', 'update-journal.json'):
            with self.subTest(name=name):
                operation = {'scope': 'state', 'name': name}
                self.assertEqual(self.updater._destination(self.vault, state, operation), state / name)

    def test_links_inside_either_root_that_leave_it_are_still_rejected(self):
        state, target = self.redirected_state()
        target.mkdir(parents=True)
        self.link(target, state)
        kinds = ['symlink'] + (['junction'] if os.name == 'nt' else [])
        for kind in kinds:
            vault_link, state_link = self.vault / ('.claude-' + kind), target / ('escape-' + kind)
            if link_directory(self.outside, vault_link, kind) is None or link_directory(self.outside, state_link, kind) is None:
                continue
            cases = [(self.vault, 'vault', vault_link.name + '/beyin.py'),
                     (state, 'state', state_link.name + '/v3-install.json'),
                     (state.resolve(), 'state', state_link.name + '/v3-install.json')]
            for root, scope, name in cases:
                with self.subTest(kind=kind, root=str(root), name=name):
                    with self.assertRaisesRegex(ValueError, 'transaction target escapes root'):
                        self.updater._destination(self.vault, root, {'scope': scope, 'name': name})
        leaf = self.vault / 'beyin.py'
        try:
            os.symlink(self.outside / 'beyin.py', leaf)
        except (OSError, NotImplementedError):
            return
        with self.assertRaisesRegex(ValueError, 'transaction target escapes root'):
            self.updater._destination(self.vault, self.vault, {'scope': 'vault', 'name': 'beyin.py'})

    def test_parent_and_absolute_names_are_rejected_before_any_resolution(self):
        names = ['../outside/beyin.py', '.claude/../../outside/beyin.py', str(self.outside / 'beyin.py')]
        for name in names:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, 'unsafe transaction path'):
                    self.updater._destination(self.vault, self.vault, {'scope': 'vault', 'name': name})
        if os.name == 'nt':
            # Rooted and drive-relative names are not absolute on Windows; containment catches them.
            drive = next(letter for letter in 'ZYX' if not str(self.vault).upper().startswith(letter))
            for name in ('\\outside\\beyin.py', drive + ':beyin.py'):
                with self.subTest(name=name):
                    with self.assertRaises(ValueError):
                        self.updater._destination(self.vault, self.vault, {'scope': 'vault', 'name': name})

    def test_install_through_a_redirect_completes_and_pins_where_it_leads(self):
        # The redirect exists only after the directory does (#113): a pin with the spelling from before creation
        # would lead processes outside the redirect (outside the MSIX package) to another directory.
        state, target = self.redirected_state()
        kind = self.link(self.outside, self.base / 'probe')
        driver = self.base / 'redirect_driver.py'
        driver.write_text(DRIVER, encoding='utf-8')
        result = run_python(driver, [Path(__file__).resolve().parent, state, target, INSTALLER, kind,
                                     '--vault', self.vault, '--state', state], ROOT, isolated_env(self.base / 'home'))
        if result.returncode == 77:
            self.skipTest('directory link could not be created by the installer driver')
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(json.loads(result.stdout)['status'], 'installed')
        self.assertEqual(os.path.realpath(state), os.path.realpath(target), 'the fixture must have redirected')
        self.assertTrue((self.vault / '.beyin-version').read_text(encoding='utf-8').strip())
        self.assertFalse((target / 'update-journal.json').exists(), 'no half-applied transaction left behind')
        self.assertEqual(sorted(path.name for path in self.outside.iterdir()), ['beyin.py'])

        redirected = str(target.resolve())
        pin = json.loads((self.vault / '.beyin-runtime.json').read_text(encoding='utf-8'))
        self.assertEqual(pin['state'], redirected, 'pin must name the directory the redirect leads to')
        manifest = json.loads((target / 'v3-install.json').read_text(encoding='utf-8'))
        self.assertTrue(manifest['commands'])
        for command in manifest['commands']:
            # The Windows form of a hook command is base64-encoded, so only the plain one is checked;
            # Claude hook commands spell Windows paths with forward slashes.
            if '--state' in command:
                self.assertTrue(redirected in command or Path(redirected).as_posix() in command, command)
                self.assertNotIn(str(state) + ' ', command)
                self.assertNotIn(state.as_posix() + ' ', command)



if __name__ == '__main__':
    unittest.main()
