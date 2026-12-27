"""Note writes that are retried, compete with another writer, are interrupted, or touch protected paths."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import io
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_v3_note_metadata as note_metadata
import beyin_v3_notes as notes
from beyin_v3_notes import LOCAL_DIRECTORY, NoteConflict, locked
from beyin_v3_preferences import save
import beyin_v3_sync as sync
from v3_in_process import as_text, run_here
from v3_package_helpers import ScratchDirectory, run_installer, run_python

SPEC = importlib.util.spec_from_file_location('note_policy_cli', ROOT / 'scripts/beyin_v3.py')
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)

THREADS = 'Project/Threads.md'
OLD, NEW = b'alpha\nbeta\n', b'ALPHA\nbeta\n'
# How a second process of these tests starts: argv holds the vault and a state folder.
CHILD = '''import json, sys
import beyin_v3_notes as notes
import beyin_v3_sync as sync
engine = sync.SyncEngine(sys.argv[1], sys.argv[2])
'''


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def new_note(source, content, key=None, **fields):
    request = dict(source=source, expected_sha256=None, content=content, **fields)
    return request if key is None else dict(request, idempotency_key=key)


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = ScratchDirectory()
        self.addCleanup(self.temp.cleanup)
        # /var vs /private/var and Windows 8.3 temp aliases are one location.
        self.root = Path(self.temp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.engine = sync.SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        environment = patch.dict(os.environ, BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1')
        environment.start()
        self.addCleanup(environment.stop)
        for name in ('CLAUDE_CODE_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'PI_SESSION_ID',
                     'BEYIN_V3_NO_RECEIPT_REMINDER'):
            os.environ.pop(name, None)
        self.backups = self.vault / LOCAL_DIRECTORY / 'backups'
        self.records = self.vault / LOCAL_DIRECTORY / 'idempotency'

    def write(self, source=THREADS, raw=OLD):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path

    def request(self, source=THREADS, key=None, **fields):
        """The edit alpha -> ALPHA of a note that write() made."""
        request = dict(source=source, expected_sha256=sha256(OLD), edits=[{'old': 'alpha', 'new': 'ALPHA'}], **fields)
        return request if key is None else dict(request, idempotency_key=key)

    def record(self, key):
        return self.records / (sha256(key.encode('ascii')) + '.json')

    def record_state(self, key):
        return json.loads(self.record(key).read_text(encoding='utf-8'))['state']

    def payload(self, source):
        with self.engine.store._connect() as db:
            row = db.execute('SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id WHERE m.source=?',
                             (source,)).fetchone()
        return json.loads(row[0]) if row else None

    def symlink(self, path, target, directory=False):
        try:
            path.symlink_to(target, target_is_directory=directory)
        except OSError:
            self.skipTest('symlink unavailable')

    def command(self, *args, payload=None, run=run_here, code=0):
        done = as_text(run(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, *args],
                           ROOT, dict(os.environ), payload))
        self.assertEqual(done.returncode, code, done.stderr + done.stdout)
        return done


class RetryTest(Base):
    """An idempotency key lets a client send the same request again without writing twice."""

    def test_a_retried_edit_answers_from_a_record_that_holds_no_note_text(self):
        self.write()
        request = self.request(key='unique-turn-req-42')
        first = self.engine.note_edit(request)
        self.assertEqual(first['status'], 'written')
        self.assertNotIn('idempotent', first)
        # The other name of the hash field is the same request.
        other_name = dict(request, expected_source_hash=request['expected_sha256'])
        both_names = dict(other_name)
        del other_name['expected_sha256']
        for retry in (request, other_name, both_names):
            with self.subTest(fields=sorted(retry)):
                again = self.engine.note_edit(retry)
                self.assertEqual((again['status'], again['source'], again['sha256'], again['idempotent']),
                                 ('written', THREADS, first['sha256'], True))
        self.assertEqual(self.record_state('unique-turn-req-42'), 'committed')
        self.assertNotIn('ALPHA', self.record('unique-turn-req-42').read_text(encoding='utf-8'))

    def test_either_hash_field_works_but_two_different_hashes_do_not(self):
        path = self.write()
        request = self.request(expected_source_hash='a' * 64)
        with self.assertRaisesRegex(ValueError, 'must match if both provided'):
            self.engine.note_edit(request)
        self.assertEqual(path.read_bytes(), OLD)
        del request['expected_sha256']
        request['expected_source_hash'] = sha256(OLD)
        self.assertEqual(self.engine.note_edit(request)['status'], 'written')
        self.assertEqual(path.read_bytes(), NEW)

    def test_a_used_key_rejects_another_request(self):
        self.engine.note_edit(new_note('notes/key.md', 'original', 'key'))
        self.engine.note_create('notes/create.md', 'original', idempotency_key='create')
        with self.assertRaisesRegex(ValueError, 'different request'):
            self.engine.note_edit(new_note('notes/key.md', 'changed', 'key'))
        with self.assertRaisesRegex(ValueError, 'different request'):
            self.engine.note_create('notes/create.md', 'changed', idempotency_key='create')
        path = self.write()
        with self.assertRaisesRegex(ValueError, 'already used for a different source'):
            self.engine.note_edit(self.request(key='key'))
        self.assertEqual(path.read_bytes(), OLD)
        # Keys that differ only in case are two keys.
        for source, key in (('notes/x.md', 'Req'), ('notes/y.md', 'req')):
            self.assertEqual(self.engine.note_edit(new_note(source, 'x', key))['status'], 'written')

    def test_replay_rechecks_source_after_sync(self):
        request = new_note('notes/replay.md', 'original', 'replay')
        self.engine.note_edit(request)
        original_sync = self.engine.sync

        def external_edit():
            result = original_sync()
            (self.vault / 'notes/replay.md').write_text('external change')
            return result
        with patch.object(self.engine, 'sync', side_effect=external_edit), self.assertRaises(NoteConflict):
            self.engine.note_edit(request)
        self.assertEqual((self.vault / 'notes/replay.md').read_text(), 'external change')

    def test_retry_recovers_an_interruption_after_the_source_write(self):
        original = self.engine.sync

        def interrupted():
            original()
            raise OSError('synthetic interruption after source/index write')

        def create():
            return self.engine.note_create('notes/create.md', 'durable', idempotency_key='create')

        def edit():
            return self.engine.note_edit(new_note('notes/edit.md', 'durable', 'edit'))
        for call, stop, error in ((create, interrupted, OSError), (edit, OSError('interruption'), NoteConflict)):
            with self.subTest(call=call.__name__):
                with patch.object(self.engine, 'sync', side_effect=stop), self.assertRaises(error):
                    call()
                self.assertTrue((self.vault / f'notes/{call.__name__}.md').is_file())
                self.assertTrue(call()['idempotent'])

    def test_retry_after_interruption_before_replace_applies_once(self):
        path = self.write()
        request = self.request(key='pending')
        original = os.replace

        def interrupted(src, dst):
            if Path(dst).name == path.name:
                raise OSError('synthetic interruption before source replace')
            return original(src, dst)
        with patch.object(os, 'replace', interrupted), self.assertRaises(OSError):
            self.engine.note_edit(request)
        self.assertEqual(path.read_bytes(), OLD)
        self.assertEqual(self.record_state('pending'), 'pending')
        result = self.engine.note_edit(request)
        self.assertEqual(result['status'], 'written')
        self.assertNotIn('idempotent', result)
        self.assertEqual(path.read_bytes(), NEW)
        self.assertTrue(self.engine.note_edit(request)['idempotent'])

    def test_completed_request_is_never_applied_again_after_a_revert(self):
        path = self.write()
        request = self.request(key='aba')
        self.assertEqual(self.engine.note_edit(request)['status'], 'written')
        path.write_bytes(OLD)  # The user reverts by hand.
        with self.assertRaisesRegex(NoteConflict, 'already completed'):
            self.engine.note_edit(request)
        self.assertEqual(path.read_bytes(), OLD)
        self.engine.note_create('notes/created.md', 'body', idempotency_key='created')
        os.unlink(self.vault / 'notes/created.md')  # The user deletes the new note.
        with self.assertRaisesRegex(NoteConflict, 'already completed'):
            self.engine.note_create('notes/created.md', 'body', idempotency_key='created')
        self.assertFalse((self.vault / 'notes/created.md').exists())

    def test_seal_failure_keeps_a_verified_write_successful(self):
        self.write()
        original = notes._save_idempotency

        def full_disk(path, details, fingerprint):
            if details.get('state') == 'committed':
                raise OSError(28, 'No space left on device')
            return original(path, details, fingerprint)
        with patch.object(notes, '_save_idempotency', full_disk):
            result = self.engine.note_edit(self.request(key='seal'))
        self.assertEqual((result['status'], result['idempotency_journal']), ('written', 'pending'))
        self.assertEqual(self.record_state('seal'), 'pending')
        self.assertTrue(self.engine.note_edit(self.request(key='seal'))['idempotent'])
        self.assertEqual(self.record_state('seal'), 'committed')

    def test_unchanged_answer_replays_without_a_projection_check(self):
        self.write()
        request = dict(self.request(key='same'), edits=[dict(old='alpha', new='alpha')])
        self.assertEqual(self.engine.note_edit(request)['status'], 'unchanged')
        with patch.object(self.engine, 'sync', side_effect=AssertionError('unchanged replay must not sync')):
            retry = self.engine.note_edit(request)
        self.assertEqual((retry['status'], retry['idempotent'], retry['sha256']), ('unchanged', True, sha256(OLD)))

    def test_invalid_keys_and_unreadable_records_are_errors_not_crashes(self):
        for key in ('', 'a b', 'x' * 129, '../escape', 'ş', 7):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'idempotency_key'):
                self.engine.note_edit(new_note('notes/k.md', 'k', key))
        self.assertFalse((self.vault / 'notes/k.md').exists())
        self.engine.note_edit(new_note('notes/z.md', 'z', 'bad'))
        for body in ('[1, 2]', '{"state": "pending"}', 'not json', '\udcff'):
            with self.subTest(body=body):
                self.record('bad').write_text(body, encoding='utf-8', errors='surrogateescape')
                with self.assertRaisesRegex(ValueError, 'unreadable'):
                    self.engine.note_edit(new_note('notes/z.md', 'z', 'bad'))

    def test_index_excluded_source_replays(self):
        (self.state / 'index.json').write_text(json.dumps({'excluded_dirs': ['Arşiv']}), encoding='utf-8')
        self.write('Arşiv/old.md')
        request = self.request('Arşiv/old.md', key='archive')
        self.assertEqual(self.engine.note_edit(request)['status'], 'written')
        self.assertIsNone(self.payload('Arşiv/old.md'))
        self.assertTrue(self.engine.note_edit(request)['idempotent'])

    def test_journal_is_bounded_by_count_and_age(self):
        with patch.object(notes, 'IDEMPOTENCY_MAX_RECORDS', 3):
            for index in range(6):
                self.engine.note_edit(new_note(f'notes/n{index}.md', str(index), f'k{index}'))
        records = [path for path in self.records.iterdir() if path.suffix == '.json']
        self.assertEqual(len(records), 3)
        self.assertIn(self.record('k5'), records)
        # A pruned key only loses its replay answer; the late retry cannot write twice.
        with self.assertRaisesRegex(NoteConflict, 'source changed'):
            self.engine.note_edit(new_note('notes/n0.md', '0', 'k0'))
        old = time.time() - notes.IDEMPOTENCY_MAX_AGE - 60
        for path in records:
            os.utime(path, (old, old))
        for name in ('.idempotency-crash.tmp', 'notes.txt'):
            (self.records / name).write_text('{}', encoding='utf-8')
        self.engine.note_edit(new_note('notes/fresh.md', 'f', 'fresh'))
        self.assertEqual({path.name for path in self.records.iterdir()}, {self.record('fresh').name, 'notes.txt'})

    def test_links_in_the_record_folder_never_touch_a_file_outside(self):
        victim = self.root / ('a' * 64 + '.json')
        victim.write_text('keep', encoding='utf-8')
        old = time.time() - notes.IDEMPOTENCY_MAX_AGE - 60
        os.utime(victim, (old, old))
        self.records.mkdir(parents=True)
        for name in ('key.tmp', 'b' * 64 + '.json'):  # a fixed temporary name, and a record old enough to prune
            self.symlink(self.records / name, victim)
        self.engine.note_edit(new_note('notes/key.md', 'hello', 'key'))
        self.assertEqual(victim.read_text(encoding='utf-8'), 'keep')
        self.assertTrue((self.records / ('b' * 64 + '.json')).is_symlink())

    def test_a_linked_record_folder_is_refused(self):
        outside = self.root / 'outside-cache'
        outside.mkdir()
        self.records.parent.mkdir()
        self.symlink(self.records, outside, directory=True)
        with self.assertRaises(ValueError):
            self.engine.note_create('notes/key.md', 'hello', idempotency_key='key')
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((self.vault / 'notes/key.md').exists())

    def test_command_flags_carry_the_key_and_the_evidence(self):
        self.write()
        self.write('notes/ref.md', b'evidence\n')
        flags = ('note-edit', '--idempotency-key', 'cli-key-1', '--evidence-ref', 'notes/ref.md', '--file', '-')
        first = json.loads(self.command(*flags, payload=self.request(), run=run_python).stdout)
        self.assertEqual((first['status'], first['evidence_refs']), ('written', ['notes/ref.md']))
        self.assertTrue(json.loads(self.command(*flags, payload=self.request()).stdout)['idempotent'])
        # The same field on both sides must agree; a different key is refused before any write.
        other = self.command(*flags, payload=self.request(key='other-key'), code=1)
        self.assertIn('different values', json.loads(other.stdout)['message'])
        created = self.command('note-create', '--evidence-ref', 'notes/missing.md', '--file', '-',
                               payload=dict(source='notes/cli-created.md', text='body'), code=1, run=run_python)
        self.assertIn('existing vault source', created.stderr)
        self.assertFalse((self.vault / 'notes/cli-created.md').exists())


class EvidenceTest(Base):
    """evidence_refs of a note follow the source-path contract of a strict task."""

    def test_edit_keeps_the_refs_in_answer_and_backup_and_its_retry_outlives_them(self):
        self.write()
        refs = ['receipts/session.md', 'notes/candidate.md', 'tasks/t.md']
        for ref in refs:
            self.write(ref, b'source\n')
        request = self.request(key='ev', evidence_refs=refs)
        result = self.engine.note_edit(request)
        self.assertEqual((result['status'], result['evidence_refs']), ('written', refs))
        self.assertEqual(json.loads((self.vault / result['backup']).read_text(encoding='utf-8'))['evidence_refs'], refs)
        os.unlink(self.vault / refs[1])
        retry = self.engine.note_edit(request)
        self.assertEqual((retry['idempotent'], retry['evidence_refs']), (True, refs))

    def test_create_writes_canonical_refs_to_frontmatter_and_index(self):
        self.write('receipts/2026/session.md', b'receipt\n')
        request = dict(source='knowledge/concepts/fact.md', text='Doğrulanmış olgu.',
                       metadata={'project': 'alpha', 'kind': 'concept'}, idempotency_key='create-1',
                       evidence_refs=['receipts/./2026/session.md'])
        created = self.engine.note_create(**request)
        self.assertEqual((created['status'], created['source'], created['evidence_refs']),
                         ('succeeded', request['source'], ['receipts/2026/session.md']))
        text = (self.vault / request['source']).read_text(encoding='utf-8')
        self.assertIn('evidence_refs', text)
        self.assertIn('"receipts/2026/session.md"', text)
        self.assertNotIn('./', text)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.payload(request['source'])['evidence_refs'], ['receipts/2026/session.md'])
        retry = self.engine.note_create(**request)
        self.assertEqual((retry['status'], retry['idempotent']), ('succeeded', True))

    def test_invalid_shapes_and_sources_are_rejected_before_any_write(self):
        path = self.write()
        self.write('Gizli Notlar/plan.md', b'secret plan\n')
        self.write('notes/evidence.md', b'evidence\n')
        outside = self.root / 'outside.md'
        outside.write_text('outside', encoding='utf-8')
        for refs, message in (('notes/evidence.md', 'list of source paths'), ([''], 'list of source paths'),
                              ([7], 'list of source paths'), (['../outside.md'], 'existing vault source'),
                              ([str(outside)], 'existing vault source'),
                              (['notes/missing.md'], 'existing vault source'),
                              (['session-7f3a'], 'existing vault source'),
                              (['Gizli Notlar/plan.md'], 'sensitive directory'), ([THREADS], 'note source itself'),
                              (['notes/evidence.md', 'notes/./evidence.md'], 'repeat')):
            with self.subTest(refs=refs), self.assertRaisesRegex(ValueError, message):
                self.engine.note_edit(self.request(evidence_refs=refs))
        self.assertEqual(path.read_bytes(), OLD)
        self.assertFalse(self.backups.exists())

        with self.assertRaisesRegex(ValueError, 'sensitive directory'):
            self.engine.note_create('notes/new.md', 'body', evidence_refs=['Gizli Notlar/plan.md'])
        free = ['session-7f3a']  # a free-form id, as an argument, in the metadata, for a new file, and in a task
        for call in (lambda: self.engine.note_create('notes/new.md', 'body', evidence_refs=free),
                     lambda: self.engine.note_create('notes/new.md', 'body', {'evidence_refs': free}),
                     lambda: self.engine.note_edit(new_note('notes/new.md', 'x', evidence_refs=free)),
                     lambda: self.engine.task_create('tasks/new.md', 'body', {
                         'id': 't1', 'status': 'done', 'owner': 'me', 'completion_contract': 'strict',
                         'completion_criterion': 'x', 'evidence_refs': free})):
            with self.assertRaisesRegex(ValueError, 'existing vault source'):
                call()
        for source in ('notes/new.md', 'tasks/new.md'):
            self.assertFalse((self.vault / source).exists())

    def test_key_and_refs_given_twice_must_agree(self):
        self.write('notes/evidence.md', b'evidence\n')
        for metadata, options in (({'idempotency_key': 'one'}, {'idempotency_key': 'two'}),
                                  ({'evidence_refs': []}, {'evidence_refs': ['notes/evidence.md']})):
            with self.subTest(metadata=metadata), self.assertRaisesRegex(ValueError, 'given twice'):
                self.engine.note_create('notes/a.md', 'body', metadata, **options)
        result = self.engine.note_create('notes/a.md', 'body', {'idempotency_key': 'one'}, idempotency_key='one')
        self.assertEqual(result['status'], 'succeeded')
        self.assertNotIn('idempotency_key', (self.vault / 'notes/a.md').read_text(encoding='utf-8'))


class CompetingWriterTest(Base):
    """A second process, also one with another state folder, shares the lock inside the vault."""

    def child(self, code, state='other-state'):
        env = dict(os.environ, PYTHONPATH=str(ROOT / 'template/.claude/scripts'))
        done = subprocess.run([sys.executable, '-c', CHILD + code, str(self.vault), str(self.root / state)],
                              text=True, capture_output=True, env=env, timeout=20)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def pending_creation(self):
        """A note-create that stopped after its journal entry and before the file: (path, entry)."""
        path = self.vault / 'notes/new.md'
        original = note_metadata.publish_new

        def fail(src, dst):
            if Path(dst) == path:
                raise OSError('synthetic failure before source creation')
            return original(src, dst)
        with patch.object(note_metadata, 'publish_new', side_effect=fail), self.assertRaises(OSError):
            self.engine.note_create('notes/new.md', 'pending creation')
        entry, = self.engine.journal.glob('*.json')
        self.assertFalse(path.exists())
        return path, entry

    def assert_editable(self, path):
        snapshot = self.engine.note_read('notes/new.md')
        result = self.engine.note_edit({'source': snapshot['source'], 'expected_sha256': snapshot['sha256'],
                                        'edits': [{'old': 'pending creation', 'new': 'deliberate update'}]})
        self.assertEqual(result['status'], 'written')
        self.assertIn(b'deliberate update', path.read_bytes())

    def test_note_create_respects_another_process_note_writer_lock(self):
        # A short timeout in the child makes this deterministic without sleeps.
        with locked(self.engine):
            result = self.child('''original = sync.note_locked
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
''')
        self.assertEqual(result, {'error': 'NoteConflict', 'lock_calls': 1})
        self.assertFalse((self.vault / 'notes/new.md').exists())
        self.engine.note_edit(new_note('notes/new.md', 'note-edit writer'))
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
                                 stderr=subprocess.PIPE, text=True)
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

    def test_pending_note_recovery_serializes_with_real_note_edit_process(self):
        path, _ = self.pending_creation()
        original = note_metadata.publish_new
        results = []

        def replace(src, dst):
            if Path(dst) == path:
                results.append(self.child('''original = notes.locked
notes.locked = lambda engine: original(engine, timeout=0.1)
try:
    result = engine.note_edit({'source':'notes/new.md', 'expected_sha256':None, 'content':'racing edit'})
except Exception as exc:
    result = {'error': type(exc).__name__}
print(json.dumps(result))
'''))
            return original(src, dst)
        with patch.object(note_metadata, 'publish_new', side_effect=replace):
            self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(results, [{'error': 'NoteConflict'}])
        self.assertIn(b'pending creation', path.read_bytes())
        self.assert_editable(path)

    def test_busy_note_recovery_defers_without_waiting_for_the_writer(self):
        path, entry = self.pending_creation()
        with locked(self.engine):
            # The child holds its database transaction when it tries the note lock.
            # Waiting for the normal 15-second timeout would invert lock order.
            done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                                   '--state', str(self.state), 'sync'], text=True, capture_output=True, timeout=5)
        self.assertEqual(done.returncode, 0, done.stderr)
        report = json.loads(done.stdout)
        # A live writer's journal is no conflict: a hook sync beside note-create would drop the opening context.
        self.assertEqual((report['status'], report['conflicts']), ('succeeded', []))
        self.assertFalse(path.exists())
        self.assertTrue(entry.exists())
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertIn(b'pending creation', path.read_bytes())

    def test_recovered_note_stays_reserved_until_committed_journal_cleanup(self):
        path, entry = self.pending_creation()
        original = os.unlink
        results = []

        def unlink(file, *args, **kwargs):
            if Path(file) == entry:
                # sync has committed, but has not removed the completed intent.
                # Let a real writer finish its entire attempt in this exact gap.
                self.assertTrue(entry.exists())
                self.assertEqual(self.payload('notes/new.md')['source_sha256'], sha256(path.read_bytes()))
                results.append(self.child('''original = notes.locked
notes.locked = lambda engine, timeout=0.1: original(engine, timeout=timeout)
try:
    # Reading takes the same reservation, so a busy writer may stop here already.
    snapshot = engine.note_read('notes/new.md')
    result = engine.note_edit({'source': snapshot['source'], 'expected_sha256': snapshot['sha256'],
                              'edits': [{'old': 'pending creation', 'new': 'deliberate update'}]})
except Exception as exc:
    result = {'error': type(exc).__name__, 'write_occurred': getattr(exc, 'write_occurred', False)}
print(json.dumps(result))
''', state='state'))
            return original(file, *args, **kwargs)
        with patch.object(os, 'unlink', unlink):
            self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(results, [{'error': 'NoteConflict', 'write_occurred': False}])
        self.assertIn(b'pending creation', path.read_bytes())
        self.assertFalse(entry.exists())
        self.assert_editable(path)

    def test_replayed_note_survives_sync_rollback_and_releases_reservation(self):
        path, entry = self.pending_creation()
        with patch.object(self.engine, '_scan_receipts', side_effect=OSError('synthetic scan failure')), \
                self.assertRaisesRegex(OSError, 'synthetic scan failure'):
            self.engine.sync()
        self.assertIn(b'pending creation', path.read_bytes())
        self.assertTrue(entry.exists())
        with self.engine.store._connect() as db:
            self.assertIsNone(db.execute("SELECT value FROM metadata WHERE key='last_sync_time'").fetchone())

        def other_writer():
            with locked(self.engine, timeout=0):
                return True
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.assertTrue(pool.submit(other_writer).result(timeout=10))
        # The durable source already matches the intent; replay remains idempotent.
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertFalse(entry.exists())

    def test_nested_lock_is_reentrant_only_for_the_holding_thread(self):
        def other_thread():
            with self.assertRaises(NoteConflict), locked(self.engine, timeout=0.1):
                self.fail('a different thread reused the lock')
        with locked(self.engine) as first:
            with locked(self.engine, timeout=0) as second:
                self.assertEqual(first, second)
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(other_thread).result(timeout=10)


class InterruptedWriteTest(Base):
    """An error after the file was replaced says that the note was written."""

    def test_sync_exception_after_replace_has_explicit_partial_write_json(self):
        path = self.write()
        args = ['--vault', str(self.vault), '--state', str(self.state), 'note-edit', '--file', '-']
        with patch.object(sys, 'stdin', io.StringIO(json.dumps(self.request()))), \
                patch.object(sync.SyncEngine, 'sync', side_effect=sqlite3.OperationalError('database locked')), \
                patch.object(cli, 'mark_session_edit') as mark:
            result, code = cli.main(args, return_result=True)
        self.assertEqual(path.read_bytes(), NEW)
        self.assertEqual((code, result['status'], result['write_occurred'], result['source'], result['written_sha256']),
                         (2, 'conflict', True, THREADS, sha256(NEW)), result)
        self.assertTrue((self.vault / result['backup']).is_file())
        self.assertIn('reread', result['message'])
        mark.assert_not_called()

    def test_any_exception_after_replace_reports_the_write(self):
        for stage in ('database', 'source-path', 'temporary-cleanup', 'diagnostics'):
            with self.subTest(stage=stage):
                path = self.write()
                replaced, indexing = [], []
                original_replace, original_path = os.replace, notes.source_path
                original_exists, original_connect = os.path.exists, self.engine.store._connect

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

                def refresh():
                    indexing.append(True)
                    return {'status': 'succeeded'}

                def connect():
                    if indexing:
                        raise sqlite3.OperationalError('disk full')
                    return original_connect()
                broken = (patch.object(self.engine, 'sync', side_effect=refresh) if stage == 'database' else
                          patch.object(self.engine, '_write_diagnostics', side_effect=OSError('diagnostics failed')))
                with broken, patch.object(self.engine.store, '_connect', side_effect=connect), \
                        patch.object(os, 'replace', side_effect=replace), \
                        patch.object(notes, 'source_path', side_effect=source_path), \
                        patch.object(notes.os.path, 'exists', side_effect=exists), \
                        self.assertRaises(NoteConflict) as caught:
                    self.engine.note_edit(self.request())
                self.assertIs(caught.exception.write_occurred, True)
                self.assertEqual(path.read_bytes(), NEW)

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
        self.engine.note_read(THREADS)
        self.assertEqual(ignore.read_bytes(), b'# mine\n*\n')


class ProtectedSourceTest(Base):
    DAILY = 'daily/2026-10-19.md'

    def track_view(self, source, table='receipt_views'):
        with self.engine.store._connect() as db:
            db.execute(f'CREATE TABLE IF NOT EXISTS {table}(path TEXT PRIMARY KEY, hash TEXT NOT NULL)')
            # Ownership persists even when the current bytes/header were edited.
            db.execute(f'INSERT OR REPLACE INTO {table} VALUES (?,?)', (source, '0' * 64))

    def assert_refused(self, error, message, sources):
        """No write, no backup, no sync: the file of write() keeps its bytes."""
        with patch.object(self.engine, 'sync') as refresh, patch.object(os, 'replace', wraps=os.replace) as replace:
            for source in sources:
                with self.subTest(source=source), self.assertRaisesRegex(error, message):
                    self.engine.note_edit(self.request(source))
        path = self.vault / sources[0]
        self.assertEqual(path.read_bytes(), OLD)
        self.assertEqual(list(path.parent.glob('.beyin-note-*')), [])
        refresh.assert_not_called()
        self.assertNotIn(path, [Path(call.args[1]) for call in replace.call_args_list])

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

    def test_a_tracked_view_is_protected_without_its_header(self):
        self.write(self.DAILY)
        sources = (self.DAILY, 'DAILY/2026-10-19.md')
        for table in ('receipt_views', 'receipt_flat_views'):
            self.track_view(self.DAILY, table)
            with self.alias_lookup({'DAILY': 'daily'}):
                self.assert_refused(ValueError, 'managed source', sources)
                for source in sources:
                    with self.subTest(table=table, read=source), self.assertRaisesRegex(ValueError, 'managed source'):
                        self.engine.note_read(source)
            self.assertFalse(self.backups.exists())
            with self.engine.store._connect() as db:
                db.execute(f'DELETE FROM {table}')

    def test_human_daily_without_current_view_tracking_remains_editable(self):
        for tracking in ('absent', 'retired'):
            with self.subTest(tracking=tracking):
                path = self.write(self.DAILY)
                if tracking == 'retired':
                    self.track_view(self.DAILY)
                    with self.engine.store._connect() as db:
                        db.execute('DELETE FROM receipt_views WHERE path=?', (self.DAILY,))
                self.assertEqual(self.engine.note_read(self.DAILY)['content'], 'alpha\nbeta\n')
                self.assertEqual(self.engine.note_edit(self.request(self.DAILY))['status'], 'written')
                self.assertEqual(path.read_bytes(), NEW)

    def test_view_claim_while_preparing_write_is_rechecked_before_replace(self):
        self.write(self.DAILY)
        original = tempfile.mkstemp

        def prepare(*args, **kwargs):
            self.track_view(self.DAILY)
            return original(*args, **kwargs)
        with patch.object(tempfile, 'mkstemp', side_effect=prepare):
            self.assert_refused(ValueError, 'managed source', [self.DAILY])

    def test_view_tracking_database_error_fails_before_writing(self):
        self.write()
        with patch.object(self.engine.store, '_connect', side_effect=sqlite3.OperationalError('disk full')):
            self.assert_refused(sqlite3.OperationalError, 'disk full', [THREADS])

    def test_secret_filter_rejects_new_and_edited_secrets_before_backup(self):
        save(self.vault, {'secret_filter': True})
        source = 'notes/secret-test.md'
        token = 'ghp_' + 'x' * 30  # synthetic provider-format fixture
        with self.assertRaisesRegex(ValueError, 'secret_filter'):
            self.engine.note_edit(new_note(source, token))
        self.assertFalse((self.vault / source).exists())
        path = self.write(source)
        with self.assertRaisesRegex(ValueError, 'secret_filter'):
            self.engine.note_edit(dict(self.request(source), edits=[{'old': 'alpha', 'new': token}]))
        self.assertEqual(path.read_bytes(), OLD)
        self.assertFalse(self.backups.exists())
        # Removing a pre-existing secret is allowed; byte preservation still applies.
        raw = (token + '\r\n').encode()
        path.write_bytes(raw)
        request = {'source': source, 'expected_sha256': sha256(raw), 'edits': [{'old': token, 'new': '[removed]'}]}
        self.assertEqual(self.engine.note_edit(request)['status'], 'written')
        self.assertEqual(path.read_bytes(), b'[removed]\r\n')
        save(self.vault, {'secret_filter': False})
        self.assertEqual(self.engine.note_edit(new_note('notes/opt-out.md', token))['status'], 'written')

    def test_filesystem_alias_uses_stored_source_for_read_write_and_index(self):
        path = self.write()
        with self.alias_lookup({'project': 'Project', 'threads.md': 'Threads.md'}):
            read = self.engine.note_read('project/threads.md')
            self.assertEqual((read['source'], read['content']), (THREADS, 'alpha\nbeta\n'))
            result = self.engine.note_edit(self.request('project/threads.md'))
            created = self.engine.note_edit(new_note('project/new.md', 'new note'))
        self.assertEqual((result['status'], result['source']), ('written', THREADS))
        self.assertEqual(path.read_bytes(), NEW)
        self.assertEqual(json.loads((self.vault / result['backup']).read_text(encoding='utf-8'))['source'], THREADS)
        self.assertEqual((created['status'], created['source']), ('written', 'Project/new.md'))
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

    def test_two_spellings_are_two_notes_or_one_as_the_volume_says(self):
        first = self.write()
        alias = self.vault / 'project/threads.md'
        same_file = alias.exists()
        if same_file:
            self.assertEqual(self.engine.note_read('project/threads.md')['source'], THREADS)
        else:
            self.write('project/threads.md')
        result = self.engine.note_edit(self.request('project/threads.md'))
        self.assertEqual((result['status'], result['source']),
                         ('written', THREADS if same_file else 'project/threads.md'))
        self.assertEqual(alias.read_bytes(), NEW)
        self.assertEqual(first.read_bytes(), NEW if same_file else OLD)


class UsageTest(Base):
    def test_note_usage_errors_are_json_exit_64(self):
        for args, run in ((('note-read',), run_python), (('note-read', THREADS, '--unknown'), run_here),
                          (('note-edit', '--file'), run_python), (('note-edit', 'unexpected'), run_here)):
            with self.subTest(args=args):
                done = self.command(*args, run=run, code=64)
                self.assertEqual(json.loads(done.stdout)['status'], 'usage_error')
                self.assertEqual(done.stderr, '')
        result, code = cli.main(['--state', str(self.state), 'note-read', 'Threads.md'], return_result=True)
        self.assertEqual((code, result['status']), (64, 'usage_error'))
        self.assertIn('--vault', result['message'])

    def test_installed_note_usage_keeps_json_in_human_mode(self):
        installed = run_installer(self.vault, self.state, dict(os.environ), timeout=40, text=True, errors='replace')
        self.assertEqual(installed.returncode, 0, installed.stderr + installed.stdout)
        done = run_python(self.vault / 'beyin.py', ['note-read', '--human'], ROOT, dict(os.environ))
        self.assertEqual(done.returncode, 64, done.stderr + done.stdout)
        self.assertEqual(json.loads(done.stdout)['status'], 'usage_error')
        self.assertEqual(done.stderr, b'')


if __name__ == '__main__':
    unittest.main()
