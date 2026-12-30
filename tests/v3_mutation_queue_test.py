"""The offline mutation queue: opt-in, machine-local, replayed into the vault once and without losing a text."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import runpy
import sqlite3
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

from beyin_v3 import MemoryStore
import beyin_v3_mutation as mutation
import beyin_v3_parallel as parallel
from beyin_v3_preferences import save
from beyin_v3_sync import SyncEngine, _hash, parse, render
from v3_in_process import as_text, run_here
from v3_package_helpers import inherited_env, install, isolated_env, run_python

CLI = ROOT / "scripts/beyin_v3.py"
TASK = {'owner': 'test', 'status': 'inbox'}
ACTIVE = {'expected_revision': 1, 'changes': {'status': 'active'}}
BOM = b'\xef\xbb\xbf'


class Crash(BaseException):
    """Stands in for a killed process: no except-Exception handler may absorb it."""


human_result = runpy.run_path(str(ROOT / 'scripts/beyin_entry.py'))['human_result']


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault = self.tmp / "vault"
        (self.vault / 'notes').mkdir(parents=True)
        self.other = self.tmp / 'other-vault'
        self.other.mkdir()
        self.state = self.tmp / "state"
        self.state.mkdir()
        self.sync = SyncEngine(self.vault, self.state)
        self.addCleanup(self.sync.store.close)
        self.sync.sync()
        mutation.set_enabled(self.state, True)
        self.queue = self.state / mutation.MUTATION_QUEUE_FILE

    def enqueue(self, action, source, payload, **options):
        return mutation.enqueue_mutation(self.state, action, source, payload, **options)

    def update(self, source, text, before, **payload):
        """Queue a new text for a note whose bytes were `before`."""
        return self.enqueue('note_update', source, {'text': text, 'expected_hash': _hash(before), **payload})

    def replay(self, applied=0, conflicts=0, failed=0):
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['conflicts'], result['failed']),
                         (applied, conflicts, failed), result)
        return result

    def crash_before_ack(self):
        """Replay in a process that dies after the write and before the queue records it."""
        with patch.object(mutation, '_save_all_mutations', side_effect=Crash), self.assertRaises(Crash):
            mutation.replay_mutations(self.vault, self.state, self.sync)

    def items(self, **options):
        return mutation.list_mutations(self.state, **options)

    def copies(self, folder='notes', stem='*'):
        return sorted(path.relative_to(self.vault).as_posix()
                      for path in (self.vault / folder).glob(stem + '.sync-conflict-*.md'))

    def cli(self, *args, vault=None, state=None, cwd=None, code=0, run=run_here, **env):
        """The answer of one mutation-queue command: its JSON, on stderr when it failed."""
        done = as_text(run(CLI, ['--vault', vault or self.vault, '--state', state or self.state,
                                 'mutation-queue', *args],
                           cwd or self.tmp, inherited_env(BEYIN_UPDATES_OFF='1', PYTHONIOENCODING='utf-8', **env)))
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return None if code == 2 else json.loads(done.stderr if code else done.stdout)

    def request_file(self, source, text):
        path = self.tmp / 'request.json'
        path.write_text(json.dumps({'action': 'note_create', 'source': source, 'payload': {'text': text}}),
                        encoding='utf-8')
        return str(path)


class QueueFileTest(Base):
    def test_state_files_with_a_utf8_bom_are_read(self):
        device_id = 'a' * 32
        for name in (mutation.DEVICE_FILE, mutation.PRESENCE_DEVICE_FILE):
            with self.subTest(name=name):
                state = self.tmp / name
                state.mkdir()
                (state / name).write_bytes(BOM + json.dumps({'schema': 1, 'device': device_id}).encode('utf-8'))
                self.assertEqual(mutation.get_machine_id(state, create=False), device_id)
                self.assertEqual(mutation.get_machine_id(state, create=True), device_id)
        self.assertEqual(parallel._state_key(state), device_id)

        row = {'schema': 1, 'mutation_id': 'm1234567', 'action': 'note_create', 'source': 'notes/bom.md',
               'payload': {'text': 'Türkçe içerik'}, 'status': 'pending'}
        self.queue.write_bytes(BOM + (json.dumps(row, ensure_ascii=False) + '\n').encode('utf-8'))
        item, = self.items()
        self.assertEqual((item['mutation_id'], item['payload']['text']), ('m1234567', 'Türkçe içerik'))
        self.assertEqual(mutation.status(self.state)['pending_count'], 1)

        entry = {'mutation_id': 't1234567', 'action': 'note_create', 'source': 'notes/eski.md',
                 'status': 'applied', 'payload_sha256': '0' * 64}
        (self.state / mutation.TOMBSTONE_FILE).write_bytes(BOM + json.dumps([entry]).encode('utf-8'))
        tombstone, = mutation._read_tombstones(self.state)
        self.assertEqual(tombstone['mutation_id'], 't1234567')
        self.assertNotEqual(mutation.status(self.state)['status'], 'invalid')

    def test_enqueue_after_an_unterminated_last_line_keeps_every_record_apart(self):
        def ids():
            return [item['mutation_id'] for item in self.items()]
        first = self.enqueue('note_create', 'notes/a.md', {'text': 'A'})['mutation_id']
        self.queue.write_bytes(self.queue.read_bytes().rstrip(b'\n'))
        second = self.enqueue('note_create', 'notes/b.md', {'text': 'B'})['mutation_id']
        self.enqueue('note_create', 'notes/b2.md', {'text': 'B2'})
        self.assertNotIn(b'\n\n', self.queue.read_bytes())  # a complete last line gets no blank line after it
        self.queue.write_bytes(b''.join(self.queue.read_bytes().splitlines(keepends=True)[:2]))
        self.assertEqual(ids(), [first, second])
        # A torn row still stops the queue, but repairing that one line loses nothing queued after it.
        with self.queue.open('ab') as handle:
            handle.write(b'{"schema": 1, "mutation_')
        third = self.enqueue('note_create', 'notes/c.md', {'text': 'C'})['mutation_id']
        with self.assertRaisesRegex(ValueError, 'invalid mutation queue line 3; preserve and repair it'):
            self.items()
        lines = self.queue.read_bytes().splitlines(keepends=True)
        self.assertEqual(lines[2], b'{"schema": 1, "mutation_\n')
        self.queue.write_bytes(b''.join(lines[:2] + lines[3:]))
        self.assertEqual(ids(), [first, second, third])

    def test_malformed_queue_is_not_silently_rewritten(self):
        original = b'{broken JSON\n'
        self.queue.write_bytes(original)
        for operation in (self.replay, lambda: mutation.clear_applied(self.state)):
            with self.assertRaises(ValueError):
                operation()
            self.assertEqual(self.queue.read_bytes(), original)

    def test_replay_isolates_a_pending_entry_with_a_missing_field(self):
        for missing, run in (('action', run_python), ('source', run_here)):
            with self.subTest(missing=missing):
                broken_source, valid_source = f'notes/broken-{missing}.md', f'notes/valid-{missing}.md'
                broken = self.enqueue('note_create', broken_source, {'text': 'Malformed queued note'})
                valid = self.enqueue('note_create', valid_source, {'text': 'Independent queued note'})
                rows = self.items()
                next(row for row in rows if row['mutation_id'] == broken['mutation_id']).pop(missing)
                self.queue.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')

                result = self.cli('--replay', run=run)
                self.assertEqual((result['replayed'], result['applied'], result['failed']), (2, 1, 1))
                saved = {row['mutation_id']: row for row in self.items()}
                failed = saved[broken['mutation_id']]
                self.assertEqual((failed['status'], failed['payload']), ('failed', broken['payload']))
                self.assertIn(missing, failed['error'])
                self.assertNotIn(missing, failed)
                self.assertEqual(saved[valid['mutation_id']]['status'], 'applied')
                self.assertFalse((self.vault / broken_source).exists())
                self.assertIn('Independent queued note', (self.vault / valid_source).read_text())
                self.assertEqual(self.replay()['replayed'], 0)

    def test_records_stay_bounded(self):
        for number in range(20):
            (self.vault / f'notes/x{number}.sync-conflict-20260101-000000-abc.md').write_text('x', encoding='utf-8')
        self.sync.task_create('tasks/bounded.md', 'Private task body', {'id': 'bounded', **TASK})
        self.enqueue('note_create', 'notes/bounded.md', {'text': 'bounded'})
        self.enqueue('task_update', 'tasks/bounded.md', {'id': 'bounded', **ACTIVE})
        self.replay(applied=2)
        for item in self.items():
            self.assertLessEqual(set(item['result']), set(mutation._RESULT_FIELDS))
        queue = self.queue.read_text(encoding='utf-8')
        self.assertNotIn('sync-conflict', queue)
        self.assertNotIn('Private task body', queue)

    @patch('socket.gethostname', lambda: 'synthetic-host')
    @patch('getpass.getuser', lambda: 'synthetic-user')
    def test_identity_is_anonymous_and_stays_out_of_vault_and_doctor(self):
        self.enqueue('note_create', 'notes/anon.md', {'text': 'anon'})
        self.replay(applied=1)
        device = json.loads((self.state / mutation.DEVICE_FILE).read_text(encoding='utf-8'))
        self.assertEqual(set(device), {'schema', 'device'})
        machine_id = device['device']
        self.assertRegex(machine_id, r'^[0-9a-f]{32}$')
        self.assertEqual(self.items()[0]['machine_id'], machine_id)
        local = (self.state / mutation.DEVICE_FILE).read_text(encoding='utf-8') + self.queue.read_text(encoding='utf-8')
        for name in ('synthetic-host', 'synthetic-user', str(Path.home()), str(self.vault)):
            self.assertNotIn(name, local)
        for path in self.vault.rglob('*'):
            if path.is_file():
                self.assertNotIn(machine_id.encode(), path.read_bytes(), path)
        self.assertNotIn(machine_id, json.dumps(mutation.doctor(self.state)))
        # A presence file that appears later does not change the identity.
        (self.state / mutation.PRESENCE_DEVICE_FILE).write_text(
            json.dumps({'schema': 1, 'device': 'f' * 32}), encoding='utf-8')
        self.assertEqual(mutation.get_machine_id(self.state), machine_id)

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits')
    def test_queue_file_is_owner_only_from_the_first_append(self):
        self.enqueue('note_create', 'notes/private-text.md', {'text': 'private text'})
        for name in (mutation.MUTATION_QUEUE_FILE, mutation.DEVICE_FILE, mutation.SETTINGS_FILE):
            self.assertEqual(stat.S_IMODE((self.state / name).stat().st_mode), 0o600, name)

    def test_queue_rewrite_replaces_the_file_and_leaves_no_temporary_one(self):
        self.enqueue('note_create', 'notes/win.md', {'text': 'win'})
        with patch.object(os, 'replace', wraps=os.replace) as safe:
            self.replay(applied=1)
        self.assertIn(self.queue, [Path(call.args[1]) for call in safe.call_args_list])
        self.assertFalse(list(self.state.glob('.mqueue-*')))


class SwitchTest(Base):  # #409. Off by default, stored only on the current machine.

    def test_queue_is_off_by_default_and_writes_nothing(self):
        state = self.tmp / 'fresh-state'
        self.assertEqual(mutation.doctor(state), {'enabled': False})
        self.assertFalse(mutation.status(state)['identity'])
        self.assertFalse(state.exists())
        state.mkdir()
        for operation in (
                lambda: mutation.enqueue_mutation(state, 'note_create', 'notes/off.md', {'text': 'off'}),
                lambda: mutation.replay_mutations(self.vault, state, self.sync)):
            with self.assertRaisesRegex(ValueError, 'mutation queue is off'):
                operation()
        self.assertEqual(mutation.doctor(state), {'enabled': False})
        self.assertEqual(mutation.clear_applied(state)['pruned'], 0)
        self.assertEqual(mutation.list_mutations(state), [])
        self.assertEqual(list(state.iterdir()), [])

        for args in (('--enqueue', '--file', self.request_file('notes/off.md', 'off')), ('--replay',)):
            self.assertIn('mutation queue is off', self.cli(*args, state=state, code=1)['message'])
        status = self.cli(state=state)
        self.assertEqual((status['enabled'], status['queue_exists'], status['identity']), (False, False, False))
        for name in (mutation.MUTATION_QUEUE_FILE, mutation.DEVICE_FILE, mutation.SETTINGS_FILE, '.beyin-note-write'):
            self.assertFalse((state / name).exists(), name)
        self.assertFalse((self.vault / 'notes/off.md').exists())
        self.cli('--enqueue', '--replay', state=state, code=2)

    def test_switch_lives_in_state_and_never_in_vault_preferences(self):
        save(self.vault, {'secret_filter': False})
        preferences = (self.vault / '.beyin-preferences.json').read_bytes()
        mutation.set_enabled(self.state, False)
        mutation.set_enabled(self.state, True)
        self.assertEqual(json.loads((self.state / mutation.SETTINGS_FILE).read_text()), {'schema': 1, 'enabled': True})
        self.assertEqual((self.vault / '.beyin-preferences.json').read_bytes(), preferences)
        mutation.set_enabled(self.state, False)
        with self.assertRaisesRegex(ValueError, 'mutation queue is off'):
            self.enqueue('note_create', 'notes/off.md', {'text': 'off'})

    def test_invalid_switch_reads_off_and_is_not_rewritten(self):
        settings = self.state / mutation.SETTINGS_FILE
        for broken in (b'{broken', b'{"schema": 1, "enabled": "yes"}', b'{"schema": 1, "enabled": true, "x": 1}'):
            settings.write_bytes(broken)
            with self.assertRaisesRegex(ValueError, 'invalid'):
                self.enqueue('note_create', 'notes/off.md', {'text': 'off'})
            with self.assertRaisesRegex(ValueError, 'invalid'):
                mutation.set_enabled(self.state, True)
            report = mutation.doctor(self.state)
            self.assertEqual((report['enabled'], report['valid'], report['status']), (False, False, 'needs_attention'))
            self.assertEqual(settings.read_bytes(), broken)


class EnqueueTest(Base):
    def test_rejects_malformed_payloads_before_queueing(self):
        for action, source, payload in [
                ('note_create', 'notes/a.md', {'text': ''}),
                ('note_create', 'notes/a.md', {'text': 'a', 'metadata': []}),
                ('note_create', 'C:/notes/a.md', {'text': 'a'}),
                ('note_create', 'notes/a:stream.md', {'text': 'a'}),
                ('task_create', 'tasks/a.md', {'text': 'a'}),
                ('task_update', 'tasks/a.md', {'id': 'a', 'expected_revision': True, 'changes': {'status': 'active'}}),
                ('task_update', 'tasks/a.md', {'id': 'a', 'expected_revision': 1, 'changes': {}}),
                ('receipt', 'receipts/a.md', {'event_id': 'a', 'summary': 'a', 'refs': []}),
                ('delete', 'notes/a.md', {})]:
            with self.assertRaises(ValueError, msg=(action, payload)):
                self.enqueue(action, source, payload)
        self.assertFalse(self.queue.exists())

    def test_rejects_leading_slash_posix_rooted_source_on_all_platforms(self):
        with self.assertRaisesRegex(ValueError, 'relative vault source required'):
            self.enqueue('note_create', '/notes/outside.md', {'text': 'hello'})
        self.assertIsNone(mutation._target_privacy(self.vault, 'note_create', '/notes/outside.md'))
        self.assertFalse(self.queue.exists())

    def test_client_mutation_id_makes_a_resend_a_no_op_also_after_clear_applied(self):
        def send(source='notes/once.md', text='once', ident='client-0001'):
            return self.enqueue('note_create', source, {'text': text}, mutation_id=ident)
        self.assertEqual(send()['mutation_id'], 'client-0001')
        self.assertTrue(send()['duplicate'])
        self.assertEqual(len(self.items()), 1)
        with self.assertRaisesRegex(ValueError, 'different mutation'):
            send(source='notes/other.md')
        with self.assertRaisesRegex(ValueError, 'mutation_id'):
            send(ident='../x')
        self.replay(applied=1)
        self.assertEqual(mutation.clear_applied(self.state)['pruned'], 1)
        (self.vault / 'notes/once.md').unlink()  # The person deletes the note after the first replay.
        self.sync.sync()
        again = send()
        self.assertEqual((again.get('duplicate'), again['status']), (True, 'applied'))
        self.assertEqual(self.items(), [])
        self.replay()
        self.assertFalse((self.vault / 'notes/once.md').exists())
        with self.assertRaisesRegex(ValueError, 'different mutation'):
            send(text='other')

    def test_a_retried_clear_keeps_every_distinct_pruned_id(self):
        older = [{'mutation_id': f'older-{n:04d}', 'action': 'note_create', 'source': f'notes/o{n}.md',
                  'status': 'applied', 'payload_sha256': mutation._payload_digest({'text': f'o{n}'})}
                 for n in range(mutation.TOMBSTONE_MAX_RECORDS - 1)]
        (self.state / mutation.TOMBSTONE_FILE).write_text(json.dumps(older), encoding='utf-8')
        self.enqueue('note_create', 'notes/new.md', {'text': 'new'}, mutation_id='client-new1')
        self.replay(applied=1)
        with patch.object(mutation, '_save_all_mutations', side_effect=OSError('queue replace failed')):
            with self.assertRaises(OSError):
                mutation.clear_applied(self.state)
        self.assertEqual(mutation.clear_applied(self.state)['pruned'], 1)
        again = self.enqueue('note_create', 'notes/o0.md', {'text': 'o0'}, mutation_id='older-0000')
        self.assertTrue(again.get('duplicate'), 'the retried clear must not evict the oldest distinct id')
        self.assertEqual(self.items(), [])

    def test_status_reports_a_damaged_tombstone_file(self):
        (self.state / mutation.TOMBSTONE_FILE).write_text('{broken', encoding='utf-8')
        self.assertEqual(mutation.doctor(self.state)['status'], 'invalid')
        with self.assertRaisesRegex(ValueError, 'preserve and repair'):
            self.enqueue('note_create', 'notes/x.md', {'text': 'x'}, mutation_id='client-x001')


class VaultBindingTest(Base):
    def refused(self):
        return self.assertRaisesRegex(ValueError, 'runtime belongs to another vault')

    def test_enqueue_and_replay_keep_the_runtime_vault_binding(self):
        with self.refused():
            self.enqueue('note_create', 'notes/other.md', {'text': 'other'}, vault=self.other)
        shown = self.cli('--enqueue', '--file', self.request_file('notes/other.md', 'other'), vault=self.other, code=1)
        self.assertIn('runtime belongs to another vault', shown['message'])
        for name in (mutation.MUTATION_QUEUE_FILE, mutation.DEVICE_FILE, '.beyin-note-write'):
            self.assertFalse((self.state / name).exists(), name)
        self.assertEqual(mutation.replay_mutations(self.vault, self.state)['applied'], 0)
        # A record keeps a digest of its binding, never the path. One bound to another vault
        # (a runtime reset after it was queued) fails without writing; an older record without
        # the field replays against this runtime's vault as before.
        bound = self.enqueue('note_create', 'notes/bound.md', {'text': 'bound'}, vault=self.vault)
        queue = self.queue.read_text(encoding='utf-8')
        for path in (self.vault, self.vault.resolve()):
            self.assertNotIn(str(path), queue)
        foreign = dict(bound, mutation_id='foreign-01', source='notes/foreign.md',
                       vault_binding=mutation._vault_binding(self.other.resolve()))
        legacy = {key: value for key, value in bound.items() if key != 'vault_binding'}
        legacy.update(mutation_id='legacy-01', source='notes/legacy.md')
        mutation._save_all_mutations(self.state, [bound, foreign, legacy])
        self.replay(applied=2, failed=1)
        items = {item['mutation_id']: item for item in self.items()}
        self.assertEqual((items['foreign-01']['status'], items['foreign-01']['error']),
                         ('failed', 'ValueError: queued mutation belongs to another vault'))
        self.assertEqual(sorted(path.name for path in (self.vault / 'notes').iterdir()), ['bound.md', 'legacy.md'])
        self.assertFalse((self.other / 'notes').exists())

    def test_first_enqueue_binds_fresh_state_and_rejects_a_different_vault(self):
        state = self.tmp / 'queue-only-state'
        mutation.set_enabled(state, True)

        def enqueue(vault):
            return mutation.enqueue_mutation(state, 'note_create', 'notes/bound.md', {'text': 'Once'},
                                             vault=vault, mutation_id='client-bound-1')
        enqueue(self.vault / '.')
        before = {name: (state / name).read_bytes()
                  for name in (mutation.MUTATION_QUEUE_FILE, mutation.DEVICE_FILE)}
        # Even a duplicate client id must not accept the wrong vault.
        with self.refused():
            enqueue(self.other)
        for name, content in before.items():
            self.assertEqual((state / name).read_bytes(), content)
        with self.refused():
            SyncEngine(self.other, state)
        with self.refused():
            mutation.replay_mutations(self.other, state)
        result = mutation.replay_mutations(self.vault, state)
        self.assertEqual((result['applied'], result['failed']), (1, 0), result)
        self.assertFalse((self.other / 'notes/bound.md').exists())

    def test_enqueue_refuses_state_inside_supplied_vault(self):
        state = self.vault / 'queue-state'
        mutation.set_enabled(state, True)
        with self.assertRaisesRegex(ValueError, 'runtime must be outside vault'):
            mutation.enqueue_mutation(state, 'note_create', 'notes/inside.md',
                                      {'text': 'Private queued content'}, vault=self.vault)
        self.assertEqual({path.name for path in state.iterdir()}, {mutation.SETTINGS_FILE})

    def test_concurrent_first_enqueues_cannot_mix_vaults(self):
        state = self.tmp / 'racing-state'
        mutation.set_enabled(state, True)
        barrier = threading.Barrier(2)
        original_connect = MemoryStore._connect

        @contextmanager
        def connect(store):
            with original_connect(store) as db:
                def execute(sql, *args):
                    cursor = db.execute(sql, *args)
                    if sql != "SELECT value FROM metadata WHERE key='vault_root'":
                        return cursor
                    row = cursor.fetchone()
                    if row is None:
                        barrier.wait(timeout=10)  # both initializers saw an unbound database
                    return Mock(fetchone=lambda: row)
                yield Mock(wraps=db, execute=execute)

        def enqueue(vault):
            try:
                mutation.enqueue_mutation(state, 'note_create', 'notes/' + vault.name + '.md',
                                          {'text': vault.name}, vault=vault)
                return vault, None
            except ValueError as exc:
                return vault, str(exc)

        with patch.object(MemoryStore, '_connect', connect), ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(enqueue, (self.vault, self.other)))
        (winner, ok), (other, error) = sorted(outcomes, key=lambda pair: pair[1] is not None)
        self.assertIsNone(ok)
        self.assertIn('runtime belongs to another vault', error)
        self.assertEqual(len(mutation.list_mutations(state)), 1)
        result = mutation.replay_mutations(winner, state)
        self.assertEqual((result['applied'], result['failed']), (1, 0), result)
        self.assertTrue((winner / 'notes' / f'{winner.name}.md').is_file())
        self.assertFalse((winner / 'notes' / f'{other.name}.md').exists())
        self.assertEqual(list((other / 'notes').glob('*')), [])


class ReplayTest(Base):
    def test_notes_receipts_and_tasks_are_applied_and_a_repeat_is_idempotent(self):
        note = {'text': 'Hello offline world', 'metadata': {'title': 'Offline Note'}}
        first = self.enqueue('note_create', 'notes/test-note.md', note)
        self.assertEqual((first['status'], first['action'], first['source']),
                         ('pending', 'note_create', 'notes/test-note.md'))
        second = self.enqueue('receipt', 'receipts/rec-test.md', {
            'event_id': 'rec-test-1', 'summary': 'Offline receipt', 'refs': ['notes/test-note.md']})
        for status in (None, 'pending'):
            self.assertEqual([item['mutation_id'] for item in self.items(status=status)],
                             [first['mutation_id'], second['mutation_id']])
        self.assertEqual(self.items(status='applied'), [])
        self.assertEqual(self.replay(applied=2)['status'], 'succeeded')
        self.assertIn('Hello offline world', (self.vault / 'notes/test-note.md').read_text(encoding='utf-8'))
        self.assertTrue((self.vault / 'receipts' / f"{_hash('rec-test-1')}.md").is_file())
        self.assertEqual(len(self.items(status='applied')), 2)

        task = {'text': 'Task description', 'metadata': {
            'id': 'offline-task-1', 'title': 'Offline Task', 'project': 'core', 'visibility': 'internal', **TASK}}
        self.enqueue('task_create', 'tasks/offline-task.md', task)
        self.replay(applied=1)
        for action, source, payload in (('note_create', 'notes/test-note.md', note),
                                        ('task_create', 'tasks/offline-task.md', task)):
            self.enqueue(action, source, payload)
            self.replay(applied=1)
            self.assertTrue(self.items()[-1].get('idempotent'), action)
        self.enqueue('task_update', 'tasks/offline-task.md', {'id': 'offline-task-1', **ACTIVE})
        self.replay(applied=1)
        content = (self.vault / 'tasks/offline-task.md').read_text(encoding='utf-8')
        self.assertIn('"status": "active"', content)
        self.assertIn('"revision": 2', content)

    def test_clear_applied_prunes_queue_and_doctor_counts_what_waits(self):
        report = mutation.doctor(self.state)
        self.assertEqual((report['status'], report['queue_exists']), ('ok', False))
        for name in ('n1', 'n2'):
            self.enqueue('note_create', f'notes/{name}.md', {'text': name})
        self.replay(applied=2)
        self.enqueue('note_create', 'notes/n3.md', {'text': 'n3'})
        report = mutation.doctor(self.state)
        self.assertEqual((report['status'], report['pending_count'], report['queue_exists']), ('pending', 1, True))
        self.assertEqual(len(self.items()), 3)
        pruned = mutation.clear_applied(self.state)
        self.assertEqual((pruned['pruned'], pruned['remaining']), (2, 1))
        self.assertEqual([item['source'] for item in self.items()], ['notes/n3.md'])

    def test_enqueue_during_replay_is_preserved(self):
        self.enqueue('note_create', 'notes/first.md', {'text': 'first'})
        original = self.sync.note_create
        appended = threading.Event()
        errors = []

        def enqueue():
            try:
                self.enqueue('note_create', 'notes/second.md', {'text': 'second'})
            except Exception as exc:
                errors.append(exc)
            finally:
                appended.set()
        thread = threading.Thread(target=enqueue)

        def interleave(*args, **kwargs):
            thread.start()
            appended.wait(0.2)
            return original(*args, **kwargs)
        with patch.object(self.sync, 'note_create', side_effect=interleave):
            mutation.replay_mutations(self.vault, self.state, self.sync)
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual({item['source'] for item in self.items()}, {'notes/first.md', 'notes/second.md'})

    def test_replay_revalidates_source_even_for_tampered_queue(self):
        outside = self.tmp / 'victim.md'
        outside.write_text('preserve')
        item = self.update('notes/valid.md', 'overwrite', b'preserve')
        item['source'] = '../victim.md'
        mutation._save_all_mutations(self.state, [item])
        self.replay(failed=1)
        self.assertEqual(outside.read_text(), 'preserve')

    def test_reviewed_conflicts_and_failures_can_be_retried_or_dismissed(self):
        off = human_result(mutation.status(self.tmp / 'absent-state'), 'mutation-queue')
        self.assertIn('mutation-queue --enable', off)
        ident = self.enqueue('task_update', 'tasks/missing.md', {'id': 'missing', **ACTIVE})['mutation_id']
        self.replay(failed=1)
        self.assertEqual(mutation.doctor(self.state)['status'], 'needs_attention')
        self.assertEqual(mutation.resolve(self.state, ident, retry=True)['status'], 'pending')
        self.replay(failed=1)
        dismissed = mutation.resolve(self.state, ident)
        self.assertEqual(dismissed['status'], 'dismissed')
        self.assertIn(ident, human_result(dismissed, 'mutation-queue'))
        with self.assertRaisesRegex(ValueError, 'only conflict or failed'):
            mutation.resolve(self.state, ident, retry=True)
        with self.assertRaisesRegex(ValueError, 'unknown mutation id'):
            mutation.resolve(self.state, 'not-a-real-id')
        report = mutation.doctor(self.state)
        self.assertEqual(report['status'], 'ok')
        lines = human_result({'status': 'observed_metadata', 'mutation_queue': report}, 'doctor').splitlines()
        self.assertIn('0 bekleyen', '\n'.join(lines))
        quiet = human_result({'status': 'observed_metadata', 'mutation_queue': {'enabled': False}}, 'doctor')
        self.assertNotIn('kuyruğ', quiet)
        self.assertEqual(mutation.clear_applied(self.state), {'status': 'succeeded', 'pruned': 1, 'remaining': 0})

    def test_cli_mutation_queue_commands(self):
        status = self.cli(run=run_python)
        self.assertEqual((status['enabled'], status['pending_count']), (True, 0))
        self.assertNotIn('machine_id', status)
        queued = self.cli('--enqueue', '--file', self.request_file('notes/cli-note.md', 'From CLI'), run=run_python)
        self.assertEqual((queued['status'], queued['source']), ('pending', 'notes/cli-note.md'))
        self.assertEqual(len(self.cli('--list')), 1)
        self.assertEqual(self.cli('--replay')['applied'], 1)
        self.assertTrue((self.vault / 'notes/cli-note.md').is_file())
        self.assertEqual(self.cli('--clear-applied')['pruned'], 1)

    def replay_cli(self, session, expected_marker, *flags):
        result = self.cli(*(flags or ('--replay',)), cwd=self.vault, CLAUDE_CODE_SESSION_ID=session)
        base = self.state / 'receipt-reminders' / _hash(session)
        for suffix in ('.edited', '.cli'):
            self.assertEqual(base.with_suffix(suffix).exists(), expected_marker, (session, suffix))
        return result

    def test_replay_window_for_a_new_conflict_copy_and_its_reconciled_retry(self):
        source = 'notes/shared.md'
        self.sync.note_create(source, 'initial')
        ident = self.enqueue('note_create', source, {'text': 'queued'})['mutation_id']
        conflict = self.replay_cli('conflict-only', True)
        self.assertEqual((conflict['applied'], conflict['conflicts']), (0, 1))
        saved = conflict['mutations'][0]['conflict_path']
        self.assertTrue((self.vault / saved).is_file())

        self.sync.note_edit({'source': source, 'expected_sha256': _hash((self.vault / source).read_bytes()),
                             'edits': [{'old': 'initial', 'new': 'queued'}]})
        self.replay_cli('retry-only', False, '--retry', ident)
        reconciled = self.replay_cli('reconciled-copy', False)
        self.assertEqual((reconciled['applied'], reconciled['conflicts']), (1, 0))
        self.assertTrue(reconciled['mutations'][0]['idempotent'])
        self.assertEqual(reconciled['mutations'][0]['conflict_path'], saved)
        self.assertFalse((self.state / 'writes.sqlite3').exists())

    def test_mixed_replay_window_follows_writes_even_when_receipts_or_notes_already_match(self):
        source = 'notes/existing.md'
        self.sync.note_create(source, 'same')
        before = (self.vault / source).read_bytes()
        receipt = {'event_id': 'queue-window', 'summary': 'done', 'refs': [source]}
        receipt_source = 'receipts/' + _hash(receipt['event_id']) + '.md'

        self.enqueue('receipt', receipt_source, receipt)
        self.assertEqual(self.replay_cli('new-receipt', True)['applied'], 1)
        original_receipt = (self.vault / receipt_source).read_bytes()
        self.enqueue('receipt', receipt_source, receipt)
        self.update(source, 'same', before)
        self.enqueue('note_update', source, {'text': 'same', 'expected_hash': '0' * 64})
        self.assertEqual(self.replay_cli('unchanged-mixed', False)['applied'], 3)
        self.assertEqual((self.vault / receipt_source).read_bytes(), original_receipt)

        self.enqueue('receipt', receipt_source, receipt)
        self.enqueue('note_create', source, {'text': 'same'})
        self.enqueue('note_create', 'notes/fresh.md', {'text': 'new source'})
        self.assertEqual(self.replay_cli('mixed-with-write', True)['applied'], 3)
        self.assertTrue((self.vault / 'notes/fresh.md').is_file())
        self.assertFalse((self.state / 'writes.sqlite3').exists())
        self.assertEqual(self.replay_cli('empty-replay', False)['replayed'], 0)


class NoteUpdateTest(Base):
    def setUp(self):
        super().setUp()
        self.path = self.vault / 'notes/plan.md'

    def test_empty_note_is_updated_with_a_backup_and_an_intervening_write_wins(self):
        self.path.write_bytes(b'')
        self.update('notes/plan.md', 'Queued update', b'')
        original = self.sync.note_edit

        def intervening_edit(request):
            self.path.write_text('Newer live note', encoding='utf-8')
            return original(request)
        with patch.object(self.sync, 'note_edit', side_effect=intervening_edit):
            self.replay(conflicts=1)
        self.assertEqual(self.path.read_text(encoding='utf-8'), 'Newer live note')

        self.path.write_bytes(b'')
        self.update('notes/plan.md', 'Recovered note', b'')
        self.replay(applied=1)
        self.assertIn('Recovered note', self.path.read_text(encoding='utf-8'))
        backup, = (self.vault / '.beyin-note-write/backups').glob('*.json')
        self.assertEqual(base64.b64decode(json.loads(backup.read_text())['bytes_base64']), b'')

    def test_empty_edit_anchor_cannot_insert_into_nonempty_source(self):
        path = self.vault / 'notes/live.md'
        path.write_bytes(b'Live note')
        with self.assertRaisesRegex(ValueError, 'nonempty old'):
            self.sync.note_edit({'source': 'notes/live.md', 'expected_sha256': _hash(b'Live note'),
                'edits': [{'old': '', 'new': 'Unanchored insert'}]})
        self.assertEqual(path.read_bytes(), b'Live note')

    def test_the_update_changes_only_its_own_text_and_fields(self):
        header = "---\r\n# hand comment\r\ntitle: 'Plan'\r\ntags:\r\n  - a\r\n---\r\n"
        commented = '\ufeff---\r\n# belgeler Drive klasöründe\r\ntitle: Plan  # geçici ad\r\ntags: [iş]\r\n---\r\n'
        crlf = '\ufeff---\r\ntitle: Plan  # başlık\r\n---\r\n'
        bare = '---\ntitle: Plan\n---'
        for before, text, metadata, after in (
                ('# Title\n\nold\n', 'new\n', {}, 'new\n'),
                (header + 'old\r\n', 'new\n', {}, header + 'new\r\n'),
                (commented + 'önce\r\n', 'bir\niki', {'title': 'Yeni plan'},
                 commented.replace('title: Plan ', 'title: "Yeni plan" ') + 'bir\r\niki\r\n'),
                # The header decides about CRLF only when the body has no line break.
                (crlf + 'önce', 'İlk\nÖlçü', {}, crlf + 'İlk\r\nÖlçü\r\n'),
                (crlf + 'önce', 'İlk\nÖlçü', {'title': 'İş'}, crlf.replace('Plan', '"İş"') + 'İlk\r\nÖlçü\r\n'),
                (crlf + 'önce\n', 'İlk\nÖlçü', {}, crlf + 'İlk\nÖlçü\n'),
                (bare, 'yeni\nmetin', {}, bare + '\nyeni\nmetin\n'),
                (bare + '\nönce\n', 'a\r\nb', {}, bare + '\na\nb\n')):
            with self.subTest(before=before, metadata=metadata):
                self.path.write_bytes(before.encode('utf-8'))
                self.sync.sync()
                payload = self.update('notes/plan.md', text, before.encode('utf-8'), metadata=metadata)['payload']
                self.replay(applied=1)
                self.assertEqual(self.path.read_bytes().decode('utf-8'), after)
                self.assertEqual(mutation._updated_note(self.sync, after, payload), after)

    def test_text_behind_a_bom_never_becomes_frontmatter(self):
        texts = {'notes/rule.md': '\ufeff---\nhr', 'notes/open.md': '\ufeff---\nvisibility: public\n---\nb',
                 'notes/nbsp.md': '\xa0---\nvisibility: public\n---\nb'}
        for source in texts:
            (self.vault / source).write_bytes(b'old\n')
        self.sync.sync()
        for source, text in texts.items():
            self.update(source, text, b'old\n')
        self.replay(applied=3)
        for source, text in texts.items():
            raw = (self.vault / source).read_bytes().decode('utf-8')
            self.assertEqual(parse(raw), ({}, text + '\n'), source)
            self.assertEqual(mutation._updated_note(self.sync, raw, {'text': text}), raw)

    def test_update_requires_full_hash_and_preserves_private_metadata(self):
        self.sync.note_create('notes/plan.md', 'original', {'visibility': 'private', 'project': 'restricted'})
        original = self.path.read_bytes()
        for expected in ('', _hash(original)[:1]):
            with self.assertRaisesRegex(ValueError, 'full SHA-256'):
                self.enqueue('note_update', 'notes/plan.md', {'text': 'stale', 'expected_hash': expected})
            # Replay rechecks a record that reached the queue file some other way.
            item = self.enqueue('note_update', 'notes/plan.md', {'text': 'stale', 'expected_hash': 'c' * 64})
            item['payload']['expected_hash'] = expected
            mutation._save_all_mutations(self.state, [item])
            self.replay(failed=1)
            self.assertEqual(self.path.read_bytes(), original)
        self.update('notes/plan.md', 'updated', original)
        self.replay(applied=1)
        metadata, body = parse(self.path.read_text())
        self.assertEqual((metadata['visibility'], metadata['project'], body), ('private', 'restricted', 'updated\n'))

    def test_update_masks_its_own_fields_and_never_rewrites_a_field_the_person_wrote(self):
        save(self.vault, {'secret_filter': True})
        token = 'ghp_' + 'B' * 36
        for field, outcome in ((f'aciklama: Depo {token}\n', 'failed'), ('aciklama: Depo\n', 'applied')):
            self.path.write_text(f'---\n{field}---\nEski.\n', encoding='utf-8')
            before = self.path.read_bytes()
            self.update('notes/plan.md', 'Yeni.', before, metadata={'summary': f'Yeni {token}'})
            self.replay(**{outcome: 1})
            if outcome == 'failed':
                self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn(token, self.path.read_text(encoding='utf-8'))
        self.assertIn('Yeni [REDACTED]', self.path.read_text(encoding='utf-8'))

    def test_update_refuses_a_nested_secret_of_the_person_that_the_text_does_not_show(self):
        save(self.vault, {'secret_filter': True})
        secret = 'Xy7kL9am2pQ4zR8w'
        words = 'legal winner thank year wave sausage worth useful legal winner thank yellow'.split()
        phrase = {f'kelime{number}': word for number, word in enumerate(words, 1)}
        half = dict(list(phrase.items())[:6])
        for own, brought, outcome in (
                ({'facts': {'parola': [secret]}}, {}, 'failed'),
                ({'facts': phrase}, {'summary': 'Yeni'}, 'failed'),
                (phrase, {}, 'failed'),
                (half, {name: word for name, word in phrase.items() if name not in half}, 'failed'),
                ({'facts': {'parola': [secret]}}, {'facts': {'renk': 'mavi'}}, 'applied'),  # it takes the secret out
                ({'facts': {'parola': ['[REDACTED]']}}, {}, 'applied'),
                ({'aciklama': 'Depo'}, {'facts': {'parola': [secret]}, 'mnemonic': words}, 'applied')):  # its own, masked
            with self.subTest(own=own, brought=brought):
                self.path.write_text(render(own, 'Eski.\n'), encoding='utf-8')
                before = self.path.read_bytes()
                self.update('notes/plan.md', 'Yeni.', before, metadata=brought)
                result = self.replay(**{outcome: 1})
                if outcome == 'failed':
                    self.assertEqual(self.path.read_bytes(), before)
                    self.assertIn('secret_filter rejected', result['mutations'][0]['error'])
                else:
                    self.assertNotIn(secret, self.path.read_text(encoding='utf-8'))
                    self.assertNotIn('sausage', self.path.read_text(encoding='utf-8'))

    def test_update_refuses_a_text_that_repeats_a_secret_the_note_already_holds(self):
        save(self.vault, {'secret_filter': True})
        own, brought = ('ghp_' + letter * 36 for letter in 'BC')
        for text, outcome in ((f'# Ev\n\nanahtar {own}\n\nSalı.\n', 'failed'),  # the whole body, one word changed
                              ('# Ev\n\nSalı.\n', 'applied'), (f'# Ev\n\nyeni {brought}\n', 'applied')):
            with self.subTest(text=text):
                self.path.write_bytes(f'# Ev\n\nanahtar {own}\n\nCuma.\n'.encode('utf-8'))
                before = self.path.read_bytes()
                self.update('notes/plan.md', text, before)
                result = self.replay(**{outcome: 1})
                if outcome == 'failed':
                    self.assertEqual(self.path.read_bytes(), before)
                    self.assertIn('secret_filter rejected', result['mutations'][0]['error'])
                else:
                    self.assertEqual(self.path.read_text(encoding='utf-8'), text.replace(brought, '[REDACTED]'))

    def test_a_secret_whose_words_also_stand_elsewhere_in_the_note_is_seen_too(self):
        save(self.vault, {'secret_filter': True})
        note = '# Ev\n\nparola: ornek-deger-123\nparola: yok\nEskisi ornek-deger-123 idi.\n\nCuma.\n'
        self.path.write_bytes(note.encode('utf-8'))
        self.update('notes/plan.md', note.replace('Cuma', 'Salı'), note.encode('utf-8'))
        self.replay(failed=1)
        self.assertEqual(self.path.read_text(encoding='utf-8'), note)

    def test_update_and_conflict_redact_secrets_and_keep_distinct_copies(self):
        save(self.vault, {'secret_filter': True})
        token = 'sk-' + 'SyntheticOnly' * 3
        self.sync.note_create('notes/plan.md', 'original')
        # Distinct texts: an update the note already reflects is acknowledged, not copied.
        for number, expected in enumerate((_hash(self.path.read_bytes()), 'a' * 64, 'b' * 64)):
            self.enqueue('note_update', 'notes/plan.md', {'text': f'{token} {number}', 'expected_hash': expected})
        self.replay(applied=1, conflicts=2)
        copies = self.copies()
        self.assertEqual(len(copies), 2)
        for source in ['notes/plan.md'] + copies:
            text = (self.vault / source).read_text()
            self.assertNotIn(token, text)
            self.assertIn('[REDACTED]', text)


class ConflictCopyTest(Base):
    def test_replacing_a_private_note_cannot_publish_an_offline_edit(self):
        path = self.vault / 'notes/plan.md'
        path.write_bytes(b'---\nvisibility: private\nremote_allowed: false\n---\nold\n')
        self.enqueue('note_update', 'notes/plan.md', {'text': 'offline', 'expected_hash': _hash(path.read_bytes())},
                     vault=self.vault)
        path.write_bytes(b'public replacement\n')
        result = self.replay(conflicts=1)['mutations'][0]
        meta, body = parse((self.vault / result['conflict_path']).read_text(encoding='utf-8'))
        self.assertEqual((meta['visibility'], meta['remote_allowed'], body), ('private', False, 'offline\n'))
        self.assertEqual(path.read_bytes(), b'public replacement\n')

    def test_conflict_isolation_preserves_original_and_creates_stamped_copy(self):
        path = self.vault / 'notes/conflict.md'
        original = '---\n{\n  "title": "Original"\n}\n---\nOriginal content that must not be lost\n'
        path.write_text(original, encoding='utf-8')
        self.sync.sync()
        self.enqueue('note_create', 'notes/conflict.md',
                     {'text': 'Conflicting incoming content', 'metadata': {'title': 'Incoming'}})
        self.assertEqual(self.replay(conflicts=1)['status'], 'succeeded')
        self.assertEqual(path.read_text(encoding='utf-8'), original)
        copy = self.vault / self.items(status='conflict')[0]['conflict_path']
        self.assertIn('Conflicting incoming content', copy.read_text(encoding='utf-8'))
        self.assertRegex(copy.name, r'^conflict\.sync-conflict-\d{8}-\d{6}-[0-9a-f]{8}\.md$')
        # Sync recognizes the conflict copy and warns without overwriting.
        synced = self.sync.sync()
        self.assertEqual(synced['status'], 'degraded')
        self.assertTrue(any('file sync conflict copy' in w.get('reason', '') for w in synced['warnings']))

    def test_unreadable_or_conflicted_target_isolates_fail_closed_conflict_copy(self):
        note = self.vault / 'notes/plan.md'
        task = self.vault / 'tasks/t1.md'
        raw_bin = self.vault / 'notes/raw.md'
        open_note = self.vault / 'notes/open.md'
        open_note.write_text('---\ntitle: Open\n---\nExisting open body\n', encoding='utf-8')
        # Enqueue while targets are absent (or open), then replace on disk with conflicted/broken files.
        self.enqueue('note_create', 'notes/plan.md', {'text': 'Offline draft\n'}, vault=self.vault)
        self.enqueue('task_create', 'tasks/t1.md', {'text': 'Offline task\n', 'metadata': {'id': 't1', **TASK}},
                     vault=self.vault)
        self.enqueue('note_create', 'notes/raw.md', {'text': 'Offline binary clash\n'}, vault=self.vault)
        self.enqueue('note_create', 'notes/open.md', {'text': 'Offline open clash\n'}, vault=self.vault)
        git_conflict = b'<<<<<<< HEAD\n---\nvisibility: private\n---\nSecret\n=======\nOther\n>>>>>>> branch\n'
        broken_yaml = b'---\nbad: [unclosed\n---\nBroken\n'
        bad_utf8 = b'\xff\xfe\x00broken'
        note.write_bytes(git_conflict)
        task.parent.mkdir(parents=True, exist_ok=True)
        task.write_bytes(broken_yaml)
        raw_bin.write_bytes(bad_utf8)
        result = self.replay(conflicts=4)
        self.assertEqual(result['failed'], 0)
        self.assertEqual((note.read_bytes(), task.read_bytes(), raw_bin.read_bytes()),
                         (git_conflict, broken_yaml, bad_utf8))
        by_source = {m['source']: m for m in result['mutations']}
        for src in ('notes/plan.md', 'tasks/t1.md', 'notes/raw.md'):
            meta, _ = parse((self.vault / by_source[src]['conflict_path']).read_text(encoding='utf-8'))
            self.assertEqual((meta.get('visibility'), meta.get('remote_allowed')), ('private', False), src)
        # Negative control: a readable open target stays open (not forced private).
        open_meta, open_body = parse((self.vault / by_source['notes/open.md']['conflict_path']).read_text(encoding='utf-8'))
        self.assertEqual(open_meta.get('title'), 'Open')
        self.assertNotIn('visibility', open_meta)
        self.assertEqual(open_body, 'Offline open clash\n')

    def test_an_update_of_a_note_with_merge_marks_is_set_aside_once_even_if_the_replay_is_killed(self):
        note = self.vault / 'notes/plan.md'
        note.write_bytes(b'Evde\n')
        self.enqueue('note_update', 'notes/plan.md', {
            'text': 'Offline plan\n', 'expected_hash': _hash('Evde\n')}, vault=self.vault)
        note.write_bytes(b'<<<<<<< HEAD\nEv\n=======\nIs\n>>>>>>> branch\n')
        self.crash_before_ack()
        copies = list(note.parent.glob('plan.sync-conflict-*.md'))
        self.assertEqual(len(copies), 1)
        self.assertEqual(parse(copies[0].read_text(encoding='utf-8')),
                         ({'visibility': 'private', 'remote_allowed': False}, 'Offline plan\n'))
        self.replay(conflicts=1)
        self.assertEqual(list(note.parent.glob('plan.sync-conflict-*.md')), copies)

    def conflicted_update(self):
        """Another device changed the note before this update replays: (note, mutation id, first copy)."""
        self.sync.note_edit({'source': 'notes/b.md', 'expected_sha256': None, 'content': 'one\n'})
        path = self.vault / 'notes/b.md'
        old = path.read_bytes()
        path.write_bytes(b'---\nproject: alpha\n---\ntwo\n')
        ident = self.update('notes/b.md', 'offline text', old)['mutation_id']
        return path, ident, self.replay(conflicts=1)['mutations'][0]['conflict_path']

    def retry(self, ident, **expected):
        mutation.resolve(self.state, ident, retry=True)
        return self.replay(**expected)['mutations'][0]

    def test_a_retry_reuses_any_recorded_copy_with_the_same_bytes_and_lists_every_copy(self):
        path, ident, first = self.conflicted_update()
        for _ in range(2):
            self.retry(ident, conflicts=1)
        self.assertEqual(self.copies(), [first], 'a retry with the same offline text adds no copy')
        path.write_bytes(b'---\nproject: beta\n---\nthree\n')  # Now the copy carries other metadata.
        self.retry(ident, conflicts=1)
        record, = self.items()
        self.assertEqual(len(self.copies()), 2)
        self.assertEqual(record['conflict_paths'][0], first)
        self.assertEqual(sorted(record['conflict_paths']), self.copies())
        self.assertEqual(record['conflict_path'], record['conflict_paths'][-1])
        path.write_bytes(b'---\nproject: alpha\n---\nfour\n')  # Back to the first metadata.
        self.assertEqual(self.retry(ident, conflicts=1)['conflict_path'], first)
        self.assertEqual(len(self.copies()), 2)
        (self.vault / first).unlink()  # A copy the person deleted is not a read error.
        self.retry(ident, conflicts=1)
        self.assertEqual(len(self.copies()), 2)

    def test_a_copy_that_cannot_be_read_does_not_add_another(self):
        _, ident, first = self.conflicted_update()
        open_file = Path.open

        def locked_copy(target, *args, **kwargs):
            if target.name == Path(first).name:
                raise PermissionError(13, 'held by another program')
            return open_file(target, *args, **kwargs)
        with patch.object(Path, 'open', locked_copy):
            self.retry(ident, failed=1)
        self.assertEqual(self.copies(), [first])

    def test_damaged_copy_history_is_refused_before_any_write(self):
        _, ident, first = self.conflicted_update()
        (self.vault / 'notes/other.md').write_bytes((self.vault / first).read_bytes())
        for history in ({'conflict_path': 'notes/other.md', 'conflict_paths': ['notes/other.md']},
                        {'conflict_paths': first}):
            with self.subTest(history=history):
                record = json.loads(self.queue.read_text(encoding='utf-8'))
                record.update(history)
                self.queue.write_text(json.dumps(record) + '\n', encoding='utf-8')
                self.assertIn('conflict copy history', self.retry(ident, failed=1)['error'])
                self.assertEqual(self.copies(), [first])


class CrashTest(Base):
    def task(self):
        self.sync.task_create('tasks/crash.md', 'Crash body', {'id': 'crash-task', **TASK})
        self.enqueue('task_update', 'tasks/crash.md', {'id': 'crash-task', **ACTIVE})
        return self.vault / 'tasks/crash.md'

    # #951. Replaying a CRLF note after a crash must recognize its own bytes.
    def test_a_write_before_the_acknowledgement_is_reconciled(self):
        for name in ('e', 'f'):
            (self.vault / f'notes/{name}.md').write_text('evidence\n', encoding='utf-8')
        # A queued update replaces the whole note; on a CRLF note the written bytes must stay the predicted ones.
        notes = {'notes/lf.md': b'before\n', 'notes/crlf.md': b'# Title\r\n\r\nbefore line\r\n'}
        for source, before in notes.items():
            (self.vault / source).write_bytes(before)
        self.sync.task_create('tasks/crash.md', 'Crash body', {'id': 'crash-task', **TASK})
        self.sync.sync()
        # evidence_refs are stored canonically (notes/./e.md -> notes/e.md); the comparison uses that form.
        # #443. Raw retry keys and unnormalized evidence references must reconcile too.
        for action, source, payload, mark, stored in (
                ('note_create', 'notes/key.md', {'text': 'body', 'metadata': {'idempotency_key': 'retry-1'}},
                 'idempotent', {}),
                ('note_create', 'notes/refs.md', {'text': 'body', 'metadata': {'evidence_refs': ['notes/./e.md']}},
                 'idempotent', {'evidence_refs': ['notes/e.md']}),
                ('note_create', 'notes/both.md', {'text': 'body', 'metadata': {
                    'idempotency_key': 'retry-2', 'evidence_refs': ['notes/e.md'], 'title': 'T'}}, 'idempotent', {}),
                ('note_update', 'notes/lf.md', {'text': 'after', 'expected_hash': _hash(notes['notes/lf.md'])},
                 'reconciled', {}),
                ('note_update', 'notes/crlf.md',
                 {'text': 'after\nsecond', 'expected_hash': _hash(notes['notes/crlf.md'])}, 'reconciled', {}),
                ('task_update', 'tasks/crash.md', {'id': 'crash-task', **ACTIVE}, 'reconciled',
                 {'revision': 2, 'status': 'active'}),
                ('task_create', 'tasks/evidence.md', {'text': 'Evidence task', 'metadata': {
                    'id': 'evidence-task', 'evidence_refs': ['notes/./e.md'], **TASK}}, 'idempotent',
                 {'evidence_refs': ['notes/e.md']}),
                ('task_update', 'tasks/evidence.md', {'id': 'evidence-task', 'expected_revision': 1, 'changes': {
                    'evidence_refs': ['notes/./e.md', 'notes//f.md']}}, 'reconciled',
                 {'evidence_refs': ['notes/e.md', 'notes/f.md']})):
            with self.subTest(action=action, source=source):
                self.enqueue(action, source, payload, vault=self.vault)
                self.crash_before_ack()
                written = (self.vault / source).read_bytes()
                self.assertNotEqual(written, notes.get(source))
                pending = self.items()[-1]
                self.assertEqual((pending['status'], pending['payload']), ('pending', payload))
                self.replay(applied=1)
                item = self.items()[-1]
                self.assertEqual((item['status'], item.get(mark), item['payload']), ('applied', True, payload))
                self.assertEqual((self.vault / source).read_bytes(), written)
                metadata = parse(written.decode('utf-8'))[0]
                self.assertEqual({name: metadata[name] for name in stored}, stored)
        self.assertEqual(self.copies() + self.copies('tasks'), [])
        self.assertEqual(self.replay()['replayed'], 0)

    def test_crash_inside_task_write_before_sync_is_recovered_and_reconciled(self):
        path = self.task()
        # The source and the engine's write journal are on disk; the projection is not.
        with patch.object(self.sync, 'sync', side_effect=Crash), self.assertRaises(Crash):
            mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual(parse(path.read_text(encoding='utf-8'))[0]['revision'], 2)
        self.replay(applied=1)
        self.assertTrue(self.items()[0]['reconciled'])
        with self.sync.store._connect() as db:
            record = json.loads(db.execute("SELECT payload FROM records WHERE id='crash-task'").fetchone()[0])
        self.assertEqual((record['revision'], record['status']), (2, 'active'))

    def test_another_writers_task_or_note_stays_a_conflict(self):
        path = self.task()
        self.sync.update_task('crash-task', 1, {'status': 'waiting'})
        self.replay(conflicts=1)
        self.assertIn('"status": "waiting"', path.read_text(encoding='utf-8'))
        self.assertEqual(self.copies('tasks'), [])

        for name in ('first', 'second'):
            (self.vault / f'notes/{name}.md').write_text('Synthetic evidence\n', encoding='utf-8')
        source, metadata = 'tasks/evidence.md', {'id': 'different-evidence', **TASK}
        self.enqueue('task_create', source, vault=self.vault, payload={
            'text': 'Task body', 'metadata': {**metadata, 'evidence_refs': ['notes/./first.md']}})
        self.sync.task_create(source, 'Task body', {**metadata, 'evidence_refs': ['notes/second.md']})
        written = (self.vault / source).read_bytes()
        self.replay(conflicts=1)
        self.assertEqual((self.vault / source).read_bytes(), written)
        self.assertEqual(len(self.copies('tasks', 'evidence')), 1)

        # #443. A different note at the same source is still isolated as a conflict.
        self.enqueue('note_create', 'notes/other.md', {'text': 'body', 'metadata': {'idempotency_key': 'retry-3'}})
        (self.vault / 'notes/other.md').write_text('someone else\n', encoding='utf-8')
        self.replay(conflicts=1)

    def test_each_mutation_is_acknowledged_before_the_next_one(self):
        for name in ('first', 'second'):
            self.enqueue('note_create', f'notes/{name}.md', {'text': name})
        create = self.sync.note_create

        def die_on_second(source, *args, **kwargs):
            if source.endswith('second.md'):
                raise Crash
            return create(source, *args, **kwargs)
        with patch.object(self.sync, 'note_create', die_on_second), self.assertRaises(Crash):
            mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual([item['status'] for item in self.items()], ['applied', 'pending'])
        self.assertEqual(self.replay(applied=1)['replayed'], 1)

    def test_note_and_task_create_replay_reconcile_crlf_files(self):
        # The same text with Windows line ends is the queued result; another text stays a conflict.
        text, metadata = 'Line 1\nLine 2', {'id': 't-crlf', 'title': 'CRLF Task', **TASK}
        for action, source, create, fields in (
                ('note_create', 'notes/crlf.md', self.sync.note_create, {'kind': 'note', 'idempotency_key': 'retry-crlf'}),
                ('task_create', 'tasks/crlf.md', self.sync.task_create, metadata),
                ('note_create', 'notes/differs.md', self.sync.note_create, {'kind': 'note'}),
                ('task_create', 'tasks/differs.md', self.sync.task_create, {**metadata, 'id': 't-differs'})):
            with self.subTest(source=source):
                differs = 'differs' in source
                create(source, 'Different body\nLine 2' if differs else text, dict(fields))
                path = self.vault / source
                crlf = path.read_bytes().replace(b'\n', b'\r\n')
                path.write_bytes(crlf)
                self.enqueue(action, source, {'text': text, 'metadata': fields})
                item = self.replay(applied=not differs, conflicts=differs)['mutations'][0]
                self.assertEqual(bool(item.get('idempotent')), not differs)
                self.assertEqual(path.read_bytes(), crlf)
                self.assertEqual(len(self.copies(path.parent.name)), differs)

    def test_task_create_replay_rejects_non_tasks_source_and_junctions(self):
        import stat
        import subprocess
        from types import SimpleNamespace

        existing = self.vault / 'notes/existing.md'
        existing.parent.mkdir(parents=True, exist_ok=True)
        existing.write_text('Existing note\n', encoding='utf-8')
        meta = {'id': 't-non-tasks', 'title': 'Invalid', **TASK}
        self.enqueue('task_create', 'notes/existing.md', {'text': 'Task text', 'metadata': meta})
        outcome = self.replay(failed=1)['mutations'][0]
        self.assertEqual(outcome['status'], 'failed')
        self.assertIn('tasks/', outcome['error'])
        self.assertEqual(self.copies('notes'), [])

        real_notes = self.vault / 'real_notes'
        real_notes.mkdir(exist_ok=True)
        (self.vault / 'tasks/sub').mkdir(parents=True, exist_ok=True)
        matching_meta = {'id': 't-junc', 'title': 'Junc Task', **TASK}
        self.sync.task_create('tasks/sub/t1.md', 'Junc body', dict(matching_meta))
        junc_path = (self.vault / 'tasks/sub').resolve()
        real_lstat = os.lstat

        def fake_lstat(path, *args, **kwargs):
            if Path(path) == junc_path:
                return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=0xA0000003)
            return real_lstat(path, *args, **kwargs)

        self.enqueue('task_create', 'tasks/sub/t1.md', {'text': 'Junc body', 'metadata': matching_meta})
        with patch('beyin_v3_mutation.os.lstat', side_effect=fake_lstat):
            outcome = self.replay(failed=1)['mutations'][0]
        self.assertEqual(outcome['status'], 'failed')

        if os.name == 'nt':
            target_file = real_notes / 't2.md'
            (self.vault / 'tasks/sub/t1.md').rename(target_file)
            (self.vault / 'tasks/sub').rmdir()
            link = self.vault / 'tasks/sub'
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(real_notes)], check=True, capture_output=True)
            self.addCleanup(lambda: link.rmdir() if link.exists() else None)
            self.enqueue('task_create', 'tasks/sub/t2.md', {'text': 'Junc body', 'metadata': matching_meta})
            outcome = self.replay(failed=1)['mutations'][0]
            self.assertEqual(outcome['status'], 'failed')

    def test_note_create_replay_reports_source_disappearing_before_read(self):
        path = (self.vault / 'notes/disappearing.md').resolve()
        path.write_bytes(b'Existing note\n')
        self.enqueue('note_create', 'notes/disappearing.md',
                     {'text': 'Queued note', 'metadata': {'evidence_refs': 'invalid'}})
        is_file = Path.is_file

        def remove_after_check(candidate):
            exists = is_file(candidate)
            if exists and candidate.resolve() == path:
                candidate.unlink()
            return exists

        with patch.object(Path, 'is_file', remove_after_check):
            result = self.replay(failed=1)
        self.assertTrue(result['mutations'][0]['error'].startswith('FileNotFoundError:'))
        self.assertEqual(self.copies(), [])

    def test_note_create_replay_checks_source_after_rendering_expected_bytes(self):
        source, text = 'notes/intervening-edit.md', 'First line\nSecond line'
        self.sync.note_create(source, text)
        path = self.vault / source
        path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        self.enqueue('note_create', source, {'text': text})
        created_note = mutation._created_note

        def render_during_external_edit(*args):
            expected = created_note(*args)
            path.write_bytes(b'Edited externally\r\n')
            return expected

        with patch.object(mutation, '_created_note', render_during_external_edit):
            self.replay(conflicts=1)
        self.assertEqual(path.read_bytes(), b'Edited externally\r\n')


class FinalSyncTest(Base):
    def written_note(self, source='notes/recovered.md'):
        # A create interrupted after writing Markdown, before indexing and queue ack.
        payload = {'text': 'Synthetic recovered note'}
        self.enqueue('note_create', source, payload)
        path = self.vault / source
        path.write_bytes(mutation._created_note(self.sync, payload))
        return path

    def indexed(self):
        with self.sync.store._connect() as db:
            return {row[0] for row in db.execute('SELECT source FROM markdown_sources')}

    def test_replay_reports_final_sync_lock_without_replaying_applied_writes(self):
        path = self.written_note()
        written, modified = path.read_bytes(), path.stat().st_mtime_ns
        self.sync.store.busy_timeout = .01
        with closing(sqlite3.connect(self.sync.store.database)) as blocker:
            blocker.execute('BEGIN IMMEDIATE')
            result = self.replay(applied=1)
        self.assertEqual((result['status'], result['source_sync']['status'], result['source_sync']['error']),
                         ('succeeded', 'error', 'OperationalError'))
        self.assertIn('beyin.py sync', result['source_sync']['hint'])
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), (written, modified))
        self.assertEqual(self.items()[0]['status'], 'applied')
        self.assertNotIn('source_sync', self.items()[0])
        self.assertNotIn('notes/recovered.md', self.indexed())
        # An empty replay is not a resync command. The reported recovery step indexes the note.
        again = self.replay()
        self.assertEqual(again['replayed'], 0)
        self.assertNotIn('source_sync', again)
        self.assertNotIn('notes/recovered.md', self.indexed())
        self.assertEqual(self.sync.sync()['status'], 'succeeded')
        self.assertIn('notes/recovered.md', self.indexed())
        self.assertEqual(path.read_bytes(), written)

    def test_replay_preserves_bounded_final_sync_warnings_and_conflicts(self):
        self.written_note()
        for index in range(25):
            (self.vault / f'notes/unreadable-{index}.md').write_bytes(b'\xff')
        details = self.replay(applied=1)['source_sync']
        self.assertEqual((details['status'], details['warning_count'], len(details['warnings']), details['truncated']),
                         ('degraded', 25, 5, True))
        self.assertNotIn('source_sync', self.queue.read_text())

        for index in range(25):
            (self.vault / f'notes/unreadable-{index}.md').unlink()
            for copy in ('a', 'b'):
                (self.vault / f'notes/duplicate-{index}-{copy}.md').write_text(
                    render({'id': f'duplicate-{index}'}, 'Synthetic duplicate\n'), encoding='utf-8')
            # An id another writer owns is a conflict; a copied id is not.
            (self.vault / f'notes/taken-{index}.md').write_text(
                render({'id': f'taken-{index}'}, 'Synthetic taken id\n'), encoding='utf-8')
            self.sync.store.ingest({'id': f'taken-{index}', 'text': 'Another writer.', 'source': 'notes/duplicate-0-a.md'})
        self.written_note('notes/second.md')
        details = self.replay(applied=1)['source_sync']
        self.assertEqual((details['status'], details['warning_count'], details['conflict_count']), ('conflict', 50, 25))
        self.assertEqual((len(details['conflicts']), details['truncated']), (5, True))

    def test_replay_names_a_few_hidden_warnings_too(self):
        self.written_note()
        for index in range(25):  # their warnings carry no source, and neither does the answer of a replay
            (self.vault / f'notes/a-{index}.md').write_text('---\ngizli: evet\nmeta: {a: 1}\n---\nx\n', encoding='utf-8')
        details = self.replay(applied=1)['source_sync']
        self.assertEqual((details['warning_count'], len(details['warnings']), details['truncated']), (25, 5, True))

    def test_replay_clean_sync_and_human_counts_stay_unchanged(self):
        self.written_note()
        result = self.replay(applied=1)
        self.assertNotIn('source_sync', result)
        self.assertIn('1 uygulandı', human_result(result, 'mutation-queue'))
        for status in ('error', 'degraded', 'conflict'):
            with self.subTest(status=status):
                human = human_result(dict(result, source_sync={'status': status}), 'mutation-queue')
                self.assertIn('Kaynak eşitlemesi', human)
                self.assertIn('beyin.py sync', human)

    def test_installed_replay_reconciles_and_reports_a_sync_error_without_exception_contents(self):
        env = isolated_env(self.tmp / 'home')
        installed = install(self.vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

        def beyin(*args, run=run_python):
            done = as_text(run(self.vault / 'beyin.py', args, self.vault, env))
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertNotIn('synthetic private source text', done.stdout + done.stderr)
            return done.stdout

        # A task text that ends with a bare CR reaches the file as CRLF.
        metadata, text = {'id': 't-trailing-cr', 'title': 'Trailing CR Task', **TASK}, 'Task line 1\nTask line 2\r'
        self.enqueue('task_create', 'tasks/t-trailing-cr.md', {'text': text, 'metadata': metadata})
        self.sync.task_create('tasks/t-trailing-cr.md', text, dict(metadata))
        written = {self.vault / 'tasks/t-trailing-cr.md': (self.vault / 'tasks/t-trailing-cr.md').read_bytes()}
        self.assertTrue(written[self.vault / 'tasks/t-trailing-cr.md'].endswith(b'\r\n'))
        result = json.loads(beyin('mutation-queue', '--replay', '--json'))
        self.assertEqual((result['applied'], result['conflicts'], result['failed']), (1, 0, 0), result)
        self.assertTrue(result['mutations'][0]['idempotent'])
        self.assertEqual(self.copies('tasks'), [])

        with self.sync.store._connect() as db:
            db.execute("""CREATE TRIGGER synthetic_sync_failure BEFORE INSERT ON metadata
                WHEN NEW.key='last_sync_time' BEGIN
                SELECT RAISE(FAIL, 'synthetic private source text'); END""")
        path = self.written_note('notes/json.md')
        written[path] = path.read_bytes()
        result = json.loads(beyin('mutation-queue', '--replay', '--json', run=run_here))
        self.assertEqual((result['source_sync']['error'], result['applied'], result['failed']),
                         ('IntegrityError', 1, 0))
        self.assertIn('beyin.py sync', json.dumps(result))
        path = self.written_note('notes/human.md')
        written[path] = path.read_bytes()
        shown = beyin('mutation-queue', '--replay', '--human')
        self.assertIn('beyin.py sync', shown)
        self.assertIn('Kaynak eşitlemesi', shown)
        self.assertFalse({'notes/json.md', 'notes/human.md'} & self.indexed())
        with self.sync.store._connect() as db:
            db.execute('DROP TRIGGER synthetic_sync_failure')
        self.assertEqual(json.loads(beyin('sync', '--json', run=run_here))['status'], 'succeeded')
        for path, content in written.items():
            self.assertIn(path.relative_to(self.vault).as_posix(), self.indexed())
            self.assertEqual(path.read_bytes(), content)


if __name__ == "__main__":
    unittest.main()
