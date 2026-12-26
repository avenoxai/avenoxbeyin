#!/usr/bin/env python3
"""Reliability gates with real temp directories/SQLite and synthetic records."""
import hashlib
import importlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, install, run_python

SCRIPTS = ROOT / 'template/.claude/scripts'
spec = importlib.util.spec_from_file_location('v3_runtime_evaluator', ROOT / 'scripts/evaluate_v3.py')
evaluator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluator)


class RuntimeContractTest(unittest.TestCase):
    def setUp(self):
        self.module = evaluator.load_runtime()
        self.assertIsNotNone(self.module, 'Runtime not implemented')
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-runtime-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'runtime'
        self.store = self.module.MemoryStore(self.state, self.vault)
        self.addCleanup(lambda: evaluator.close_store(self.store))

    def record(self, id='record', **changes):
        record = {'id': id, 'project': 'synthetic', 'kind': 'task', 'status': 'active',
                  'visibility': 'internal', 'text': 'Quartz observatory calibration awaits review.',
                  'facts': {'owner': 'Synthetic Reviewer'}, 'source': f'notes/{id}.md',
                  'updated_at': '2026-09-15T10:00:00Z'}
        record.update(changes)
        source = self.vault / record['source']
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(record['text'], encoding='utf-8')
        return record

    def retrieve(self, query='Quartz observatory calibration', **kwargs):
        return self.store.retrieve(query, project='synthetic', **kwargs)

    def test_persists_through_sqlite_reopen(self):
        self.store.ingest(self.record())
        evaluator.close_store(self.store)
        self.store = self.module.MemoryStore(self.state, self.vault)
        result = self.retrieve()
        self.assertEqual([r['id'] for r in result['records']], ['record'])
        self.assertEqual(result['records'][0]['facts']['owner'], 'Synthetic Reviewer')
        databases = [p for p in self.state.rglob('*') if p.is_file() and p.read_bytes()[:16] == b'SQLite format 3\x00']
        self.assertTrue(databases, 'Real SQLite persistence is required')
        for database in databases:
            connection = sqlite3.connect(database)
            try:
                self.assertEqual(connection.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            finally:
                connection.close()

    def test_read_only_reopen_retrieves_and_rejects_writes(self):
        record = self.store.ingest(self.record())
        evaluator.close_store(self.store)
        read_only = self.module.MemoryStore(self.state, self.vault, read_only=True)
        self.addCleanup(lambda: evaluator.close_store(read_only))
        self.assertEqual([r['id'] for r in read_only.retrieve('Quartz observatory calibration')['records']], ['record'])
        for write in (lambda: read_only.ingest(record), lambda: read_only.update_task('record', 1, {'status': 'done'}),
                      lambda: read_only.submit_receipt('read-only-event', 'Synthetic result.',
                                                       [record['source']], 'codex')):
            with self.assertRaisesRegex(ValueError, 'read-only runtime'):
                write()

    def test_read_only_reopen_requires_existing_initialized_runtime(self):
        missing = self.root / 'missing-runtime'
        with self.assertRaisesRegex(ValueError, 'not initialized'):
            self.module.MemoryStore(missing, self.vault, read_only=True)
        self.assertFalse(missing.exists())

    def test_reopen_rejects_wrong_and_unbound_vault(self):
        self.store.ingest(self.record())
        other_vault = self.root / 'another-vault'
        other_vault.mkdir()
        for read_only in (True, False):
            with self.assertRaisesRegex(ValueError, 'another vault'):
                self.module.MemoryStore(self.state, other_vault, read_only=read_only)
        self.assertTrue(self.retrieve()['records'])
        with self.store._connect() as db:
            db.execute("DELETE FROM metadata WHERE key='vault_root'")
        before = self.store.database.read_bytes()
        with self.assertRaisesRegex(ValueError, 'not bound'):
            self.module.MemoryStore(self.state, self.vault, read_only=True)
        self.assertEqual(self.store.database.read_bytes(), before)

    @unittest.skipIf(os.name == 'nt', 'POSIX permission contract')
    def test_read_only_retrieval_preserves_runtime_permissions(self):
        self.store.ingest(self.record())
        self.store.database.chmod(0o400)
        self.state.chmod(0o500)
        try:
            read_only = self.module.MemoryStore(self.state, self.vault, read_only=True)
            self.assertEqual(len(read_only.retrieve('Quartz observatory calibration')['records']), 1)
            self.assertEqual(self.store.database.stat().st_mode & 0o777, 0o400)
            self.assertEqual(self.state.stat().st_mode & 0o777, 0o500)
        finally:
            self.state.chmod(0o700)
            self.store.database.chmod(0o600)

    def test_receipt_idempotency_and_collision(self):
        rec = self.record()
        first = self.store.submit_receipt('synthetic-event', 'Calibration reviewed.', [rec['source']], 'codex')
        second = self.store.submit_receipt('synthetic-event', 'Calibration reviewed.', [rec['source']], 'claude')
        self.assertEqual(first, second)
        with self.assertRaises(ValueError):
            self.store.submit_receipt('synthetic-event', 'Different content.', [rec['source']], 'codex')
        evaluator.close_store(self.store)
        self.store = self.module.MemoryStore(self.state, self.vault)
        self.assertEqual(first, self.store.submit_receipt('synthetic-event', 'Calibration reviewed.', [rec['source']], 'codex'))

    def test_task_revision_conflict_preserves_winner(self):
        self.store.ingest(self.record())
        updated = self.store.update_task('record', 1, {'status': 'waiting', 'facts': {'owner': 'New Reviewer'}})
        self.assertEqual(updated['revision'], 2)
        with self.assertRaises(ValueError):
            self.store.update_task('record', 1, {'status': 'done'})
        current = self.retrieve()['records'][0]
        self.assertEqual(current['status'], 'waiting')
        self.assertEqual(current['facts']['owner'], 'New Reviewer')
        self.assertEqual(current['revision'], 2)

    def test_invalid_source_and_receipt_refs_rejected(self):
        record = self.record()
        outside = self.root / 'outside.md'
        outside.write_text('Synthetic outside source')
        try:
            (self.vault / 'outside-link.md').symlink_to(outside)
            linked = True
        except OSError:  # unprivileged Windows: only the link case is skipped
            linked = False
        for source in ['missing.md', '../outside.md', str(outside), 'outside-link.md']:
            with self.subTest(source=Path(source).name):
                if source == 'outside-link.md' and not linked:
                    self.skipTest('symlinks unavailable on this host')
                with self.assertRaises(ValueError):
                    self.store.ingest(dict(record, source=source))
                with self.assertRaises(ValueError):
                    self.store.submit_receipt('invalid-' + Path(source).name, 'Synthetic summary', [source], 'codex')
        self.assertEqual(self.retrieve()['records'], [])

    def test_state_cannot_be_inside_vault_or_symlink_inside(self):
        for state in [self.vault, self.vault / '.runtime']:
            with self.assertRaises(ValueError):
                self.module.MemoryStore(state, self.vault)
        (self.vault / 'nested').mkdir()
        try:
            (self.root / 'alias').symlink_to(self.vault / 'nested', target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable on this host')
        with self.assertRaises(ValueError):
            self.module.MemoryStore(self.root / 'alias', self.vault)

    def test_private_untrusted_public_boundaries(self):
        for id, metadata in [('private', {'visibility': 'private'}), ('untrusted', {'kind': 'untrusted'}),
                             ('internal', {}), ('public', {'visibility': 'public'})]:
            self.store.ingest(self.record(id, text='Quartz observatory ' + ('SYNTHETIC_PRIVATE_CANARY' if id == 'private' else id), **metadata))
        for audience in ['internal', 'public']:
            response = self.retrieve(audience=audience)
            self.assertNotIn('SYNTHETIC_PRIVATE_CANARY', json.dumps(response))
            ids = [r['id'] for r in response['records']]
            self.assertNotIn('private', ids)
            self.assertNotIn('untrusted', ids)
            if audience == 'public':
                self.assertEqual(ids, ['public'])

    def test_truncation_is_bounded_and_source_cited(self):
        self.store.ingest(self.record(text='Quartz observatory calibration. ' * 150))
        response = self.retrieve(budget_chars=1000)
        self.assertTrue(response['truncated'])
        self.assertTrue(response['records'], 'Large source should be clipped usefully, not silently omitted')
        record = response['records'][0]
        self.assertLessEqual(sum(len(r['text']) for r in response['records']), 1000)
        self.assertTrue(any(marker in record['text'].lower() for marker in ['truncat', 'kırp', 'kirp', '…', '[...']),'Explicit clipping marker required')
        self.assertEqual(record['source'], 'notes/record.md')
        self.assertIn('notes/record.md', json.dumps(response['citations']))
        self.assertEqual(record['facts'], {'owner': 'Synthetic Reviewer'})
        serialized_size = sum(len(json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(',', ':'))) for r in response['records'] + response['citations'])
        self.assertLessEqual(serialized_size, 1000)
        self.assertEqual(response['used_chars'], serialized_size)

    def test_limits_and_omission_are_visible(self):
        for i in range(8):
            self.store.ingest(self.record(str(i)))
        response = self.retrieve(limit=3)
        self.assertEqual(len(response['records']), 3)
        self.assertGreaterEqual(response['omitted_count'], 5)
        self.assertTrue(response['truncated'])

    def test_supersession_out_of_order(self):
        newest = self.record('new', supersedes=['old'], facts={'owner': 'Current Reviewer'})
        self.store.ingest(newest)
        self.store.ingest(self.record('old', facts={'owner': 'Former Reviewer'}, updated_at='2026-09-01T10:00:00Z'))
        ids = [r['id'] for r in self.retrieve()['records']]
        self.assertIn('new', ids)
        self.assertNotIn('old', ids)

    def test_rejected_inferences_are_history_only_across_context_paths(self):
        rejected = self.record('rejected', kind='inference', validity='rejected',
                               rejected_reason='User corrected this inference.',
                               rejected_at='2026-09-24', text='Synthetic user prefers amber diagrams.')
        legacy = self.record('legacy', kind='preference', status='rejected',
                             text='Synthetic user prefers amber diagrams.')
        current = self.record('current', kind='preference', validity='current',
                              text='Synthetic user prefers amber diagrams.')
        for record in (rejected, legacy, current):
            self.store.ingest(record)
        query = 'prefers amber diagrams'
        for result in (self.store.retrieve(query), self.store.retrieve(query, strict=True),
                        self.store.retrieve(query, statuses=['rejected'])):
            self.assertNotIn('rejected', [row['id'] for row in result['records']])
            self.assertNotIn('legacy', [row['id'] for row in result['records']])
        for result in (self.store.retrieve(query), self.store.retrieve(query, strict=True)):
            self.assertIn('current', [row['id'] for row in result['records']])
        self.assertEqual([row['id'] for row in self.store.candidates(query)], ['current'])
        self.assertNotIn('rejected', [row['id'] for row in self.store.snapshot_context()['records']])
        self.assertNotIn('legacy', [row['id'] for row in self.store.snapshot_context()['records']])
        self.assertIn('current', [row['id'] for row in self.store.snapshot_context()['records']])
        history = self.store.history('rejected')
        self.assertEqual(history[-1]['record']['rejected_reason'], 'User corrected this inference.')
        self.assertEqual(history[-1]['record']['rejected_at'], '2026-09-24')
        self.assertEqual(history[-1]['record']['validity'], 'rejected')

    def test_rejection_does_not_change_task_lifecycle_or_invalid_metadata(self):
        self.store.ingest(self.record('cancelled', status='cancelled'))
        self.assertEqual([row['id'] for row in self.retrieve()['records']], ['cancelled'])
        with self.assertRaisesRegex(ValueError, 'inference validity'):
            self.store.ingest(self.record('typo', kind='inference', validity='rejecetd'))
        with self.assertRaisesRegex(ValueError, 'rejected_reason'):
            self.store.ingest(self.record('missing-reason', kind='inference', validity='rejected',
                                          rejected_at='2026-09-24'))
        for invalid in ('2026-02-30', '2026-09-24T25:00:00Z', '2026-09-24T24:00:00', '2026-09-24T10',
                        '2026-09-24T10:00:00UTC', '2026-W39-4', '20260924', 'yesterday'):
            with self.assertRaisesRegex(ValueError, 'rejected_at'):
                self.store.ingest(self.record('invalid-date', kind='inference', validity='rejected',
                                              rejected_reason='User corrected it.', rejected_at=invalid))

    def test_rejected_at_accepts_timestamps_like_updated_at(self):
        for index, stamp in enumerate(('2026-09-24T10:00:00Z', '2026-09-24T13:00:00+03:00', '2026-09-24 10:00')):
            record_id = 'stamped-' + str(index)
            self.store.ingest(self.record(record_id, kind='inference', validity='rejected',
                                          rejected_reason='User corrected it.', rejected_at=stamp,
                                          text='Synthetic user prefers amber diagrams.'))
            self.assertNotIn(record_id, [row['id'] for row in self.store.retrieve('prefers amber diagrams')['records']])
            self.assertEqual(self.store.history(record_id)[-1]['record']['rejected_at'], stamp)

    def test_history_keeps_visibility_and_current_source_hash_boundary(self):
        self.store.ingest(self.record('private', kind='inference', validity='rejected',
                                      rejected_reason='User corrected it.', rejected_at='2026-09-24',
                                      visibility='private', text='Synthetic private preference canary.'))
        self.assertEqual(self.store.history('private'), [])
        self.assertEqual(len(self.store.history('private', audience='private')), 1)
        self.store.update_task('private', 1, {'visibility': 'internal'})
        self.assertEqual([event['revision'] for event in self.store.history('private')], [2])
        self.store.ingest(self.record('stale', kind='inference', validity='rejected',
                                      rejected_reason='User corrected it.', rejected_at='2026-09-24',
                                      text='Synthetic stale preference canary.'))
        self.assertEqual(len(self.store.history('stale')), 1)
        (self.vault / 'notes/stale.md').write_text('Source changed after indexing.', encoding='utf-8')
        self.assertEqual(self.store.history('stale'), [])

    def test_history_without_a_current_row_or_its_source_fails_closed(self):
        for record_id in ('missing-source', 'orphan'):
            self.store.ingest(self.record(record_id, kind='inference', validity='rejected',
                                          rejected_reason='User corrected it.', rejected_at='2026-09-24'))
            self.assertEqual(len(self.store.history(record_id)), 1)
        with self.store._connect() as db:
            row = db.execute('SELECT payload FROM records WHERE id=?', ('missing-source',)).fetchone()
            record = json.loads(row[0])
            record.pop('source')
            db.execute('UPDATE records SET payload=? WHERE id=?', (json.dumps(record), 'missing-source'))
            db.execute('DELETE FROM records WHERE id=?', ('orphan',))
        self.assertEqual(self.store.history('missing-source'), [])
        self.assertEqual(self.store.history('orphan'), [])

    def test_changed_or_deleted_source_is_stale_not_verified(self):
        self.store.ingest(self.record())
        source = self.vault / 'notes/record.md'
        source.write_text('Quartz calibration cancelled. Synthetic correction.', encoding='utf-8')
        response = self.retrieve()
        self.assertEqual((response['records'], response['abstained'], response['stale_count']), ([], True, 1))
        self.assertNotIn('Synthetic Reviewer', json.dumps(response))
        source.unlink()
        response = self.retrieve()
        self.assertEqual((response['records'], response['abstained']), ([], True))

    def test_history_ordered_ingest_and_update_snapshots(self):
        initial = self.store.ingest(self.record())
        updated = self.store.update_task('record', 1, {'status': 'waiting', 'facts': {'owner': 'Updated Reviewer'}})
        completed = self.store.update_task('record', 2, {'status': 'done'})
        history = self.store.history('record')
        self.assertEqual(len(history), 3)
        self.assertEqual([e['event_type'] for e in history], ['ingest', 'update', 'update'])
        self.assertEqual([e['revision'] for e in history], [1, 2, 3])
        self.assertEqual([e['record_id'] for e in history], ['record'] * 3)
        sequences = [e['sequence'] for e in history]
        self.assertTrue(all(type(n) is int and n > 0 for n in sequences))
        self.assertEqual(sequences, sorted(set(sequences)))
        self.assertEqual([e['record'] for e in history], [initial, updated, completed])
        self.assertEqual(history[0]['record']['facts']['owner'], 'Synthetic Reviewer')
        self.assertEqual(history[0]['record']['status'], 'active')
        self.assertEqual(self.store.history('never-ingested'), [])

    def test_history_snapshots_immutable_to_caller(self):
        self.store.ingest(self.record())
        original = self.store.history('record')
        supplied = self.store.history('record')
        supplied[0]['record']['facts']['owner'] = 'Forged Caller Value'
        supplied[0]['event_type'] = 'forged'
        supplied.clear()
        self.assertEqual(self.store.history('record'), original)
        self.assertEqual(self.retrieve()['records'][0], original[0]['record'])

    def test_history_duplicate_ingest_and_rejected_writes_add_no_event(self):
        record = self.record()
        self.store.ingest(record)
        self.store.ingest(dict(record))
        self.assertEqual(len(self.store.history('record')), 1)
        self.store.update_task('record', 1, {'status': 'waiting'})
        before = self.store.history('record')
        with self.assertRaises(ValueError):
            self.store.update_task('record', 1, {'status': 'done'})
        with self.assertRaises(ValueError):
            self.store.ingest(dict(record, text='Conflicting same ID'))
        with self.assertRaises(ValueError):
            self.store.update_task('record', 2, {'source': 'missing-source.md'})
        self.assertEqual(self.store.history('record'), before)
        self.assertEqual(self.retrieve()['records'][0], before[-1]['record'])

    def test_history_persists_through_reopen_and_is_record_scoped(self):
        self.store.ingest(self.record())
        self.store.ingest(self.record('other'))
        self.store.update_task('record', 1, {'status': 'waiting'})
        before = self.store.history('record')
        self.assertEqual(len(before), 2)
        self.assertEqual(len(self.store.history('other')), 1)
        evaluator.close_store(self.store)
        self.store = self.module.MemoryStore(self.state, self.vault)
        self.assertEqual(self.store.history('record'), before)
        current = {r['id']: r for r in self.retrieve()['records']}['record']
        self.assertEqual(current, before[-1]['record'])

    def test_history_event_write_failure_rolls_back_projection(self):
        self.store.ingest(self.record())
        before = self.store.history('record')
        # Inject a real SQLite failure at the append boundary. Projection must
        # not commit if its matching durable event cannot be appended.
        database = next(p for p in self.state.rglob('*') if p.is_file() and p.read_bytes()[:16] == b'SQLite format 3\x00')
        connection = sqlite3.connect(database)
        try:
            connection.execute("CREATE TRIGGER synthetic_event_failure BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT, 'synthetic event write failure'); END")
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(sqlite3.DatabaseError):
            self.store.update_task('record', 1, {'status': 'done'})
        with self.assertRaises(sqlite3.DatabaseError):
            self.store.ingest(self.record('failed-new'))
        self.assertEqual(self.store.history('record'), before)
        self.assertEqual(self.store.history('failed-new'), [])
        response = self.retrieve()
        self.assertEqual([r['id'] for r in response['records']], ['record'])
        self.assertEqual(response['records'][0], before[-1]['record'])

    def test_history_concurrent_revision_conflict_adds_one_update(self):
        self.store.ingest(self.record())
        def update(status):
            try:
                return self.store.update_task('record', 1, {'status': status})
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(update, ['waiting', 'done']))
        self.assertEqual(sum(r is not None for r in outcomes), 1)
        history = self.store.history('record')
        self.assertEqual(len(history), 2)
        self.assertEqual([e['revision'] for e in history], [1, 2])
        self.assertEqual(history[-1]['record'], next(r for r in outcomes if r is not None))
        self.assertEqual(self.retrieve()['records'][0], history[-1]['record'])


class OptionalProviderTest(unittest.TestCase):
    def test_disabled_optional_provider_does_not_execute_factory(self):
        with patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            runtime = importlib.import_module('beyin_v3')
        self.assertIsNone(runtime.optional_provider(enabled=False, factory=lambda: self.fail('factory executed')))


class SettingsBomTest(unittest.TestCase):
    def test_machine_local_settings_accept_one_utf8_bom(self):
        """Windows PowerShell 5.1 and Notepad save them with one; the user's choice still counts."""
        with patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            bridge, chat_trace, companion, devices, hermes, hygiene, jev, jev_client, mutation, parallel = (
                importlib.import_module('beyin_v3_' + name) for name in (
                    'bridge', 'chat_trace', 'companion', 'devices', 'hermes', 'hygiene', 'jev', 'jev_client',
                    'mutation', 'parallel'))
        readers = {
            'hygiene.json': (hygiene.read_settings, {'word_cap_warning': True, 'max_words': 800}),
            'inbox-report.json': (hygiene.read_inbox_settings, {'enabled': True}),
            'companion-limits.json': (companion.read_limits, {'Last-Session.md': 9000}),
            'companion-context.json': (companion.read_context, {'context_chars': 9000}),
            'parallel-sessions.json': (parallel.read_settings, {'schema': 1, 'enabled': True}),
            'project-context.json': (bridge.project_context_settings, {'enabled': True}),
            'devices.json': (devices.read_settings, {'schema': 1, 'level': 'computers'}),
            'hermes-platforms.json': (hermes.read_platforms, {'attended': ['ornek'], 'unattended': []}),
            'chat-trace.json': (chat_trace.settings, {'schema': 1, 'enabled': True}),
            'jev.json': (lambda state: jev_client.inspect_config(state, kill=False)['mode'], {'mode': 'shadow'}),
            'jev-auto-context-audit.json': (jev.load_audit_config, {'enabled': True}),
            'mutation-queue-settings.json': (mutation.read_settings, {'schema': 1, 'enabled': True}),
        }
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        state = Path(temporary.name)
        for name, (reader, value) in readers.items():
            with self.subTest(name=name):
                path, raw = state / name, json.dumps(value).encode('utf-8')
                missing = reader(state)
                path.write_bytes(raw)
                plain = reader(state)
                self.assertNotEqual(plain, missing)  # the sample really changes the setting
                path.write_bytes(b'\xef\xbb\xbf' + raw)
                self.assertEqual(reader(state), plain)
                path.write_bytes(b'\xef\xbb\xbf' * 2 + raw)  # a second BOM is still damage
                self.assertNotEqual(reader(state), plain)


# Reads the real database the way the SessionStart hook and the global bridge do: read-only.
RECEIPT_READER = '''import json, sqlite3, sys
from pathlib import Path
vault, state = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(vault / '.claude/scripts'))
from beyin_v3_projections import latest_receipts
db = sqlite3.connect((state / 'memory.sqlite3').resolve().as_uri() + '?mode=ro', uri=True)
try:
    latest = next((event['summary'] for _, event in latest_receipts(db, vault)), None)
finally:
    db.close()
print(json.dumps({'latest': latest}))
'''

PRIVATE_NOTE = '---\nvisibility: private\n---\nGizli not.\n'
WITHHELD = '[summary withheld: the receipt refers to a private or untrusted source]'


class MovedPrivateRefTest(unittest.TestCase):
    """The receipt gate decides from the indexed record at the ref's path. Renaming, moving or deleting the note
    leaves a path with no file and, after sync, no record: that must not read as "not private". The summary
    stays out of the SessionStart hook, the global bridge reader, recap and the generated views. Real
    install, real database rows, real hook."""
    GENERAL = 'Zirkongenel karar kaydi.'
    CODE = 'Zirkonarac betigi guncellendi.'
    RENAMED = 'Zirkontasinan gizli ayrinti kaydi.'
    DELETED = 'Zirkonsilinen gizli ayrinti kaydi.'
    LINKED = 'Zirkonklasoru tasinan gizli ayrinti kaydi.'

    @classmethod
    def setUpClass(cls):
        cls.tmp = ScratchDirectory(prefix='beyin-moved-refs-')
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name).resolve()
        cls.vault, cls.state, home = root / 'vault', root / 'state', root / 'home'
        cls.vault.mkdir()
        home.mkdir()
        cls.env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                LOCALAPPDATA=str(home / 'localappdata'), BEYIN_V3_NO_SPAWN='1',
                                PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        for relative, text in (('notlar/genel.md', 'Genel not.\n'), ('kod/arac.py', 'print(1)\n'),
                               ('notlar/gizli-a.md', PRIVATE_NOTE), ('notlar/gizli-b.md', PRIVATE_NOTE),
                               ('arsiv/gizli-c.md', PRIVATE_NOTE)):
            path = cls.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode('utf-8'))
        installed = install(cls.vault, cls.state, cls.env)
        assert installed.returncode == 0, installed.stderr

    def beyin(self, *arguments):
        done = run_here(self.vault / 'beyin.py', [*arguments, '--json'], self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout.decode('utf-8'))

    def latest(self):
        done = subprocess.run([sys.executable, '-c', RECEIPT_READER, str(self.vault), str(self.state)],
                              cwd=self.vault, env=self.env, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout.decode('utf-8'))['latest']

    def session_start(self):
        done = run_python(self.vault / '.claude/scripts/beyin_v3_hook.py',
                          ['--vault', self.vault, '--state', self.state, '--harness', 'claude'], self.vault, self.env,
                          {'hook_event_name': 'SessionStart', 'session_id': 'synthetic-moved',
                           'prompt': 'Zirkon kayitlari'})
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return done.stdout.decode('utf-8')

    def views(self):
        texts = [path.read_text(encoding='utf-8') for path in sorted((self.vault / 'daily').rglob('*.md'))]
        outcomes = self.vault / 'knowledge/v3/outcomes.md'
        if outcomes.is_file():
            texts.append(outcomes.read_text(encoding='utf-8'))
        return '\n'.join(texts)

    def assert_withheld(self, reason):
        # The general and the code receipts stay shown: a ref that still resolves is not withheld.
        self.assertEqual(self.latest(), self.CODE, reason)
        recap = {item['summary'] for item in self.beyin('recap', '--days', '1')['items']}
        self.assertTrue({self.GENERAL, self.CODE, WITHHELD} <= recap, (reason, recap))
        views = self.views()
        self.assertIn(self.GENERAL, views, reason)
        self.assertIn(self.CODE, views, reason)
        opening = self.session_start()
        for private in (self.RENAMED, self.DELETED, self.LINKED):
            self.assertNotIn(private, recap, reason)
            self.assertNotIn(private, views, reason)
            self.assertNotIn(private, opening, reason)

    def test_a_renamed_or_deleted_private_note_keeps_its_receipts_withheld(self):
        self.beyin('sync')
        self.beyin('receipt', '--event-id', 'synthetic-1-general', '--summary', self.GENERAL, '--ref', 'notlar/genel.md')
        self.beyin('receipt', '--event-id', 'synthetic-2-code', '--summary', self.CODE, '--ref', 'kod/arac.py')
        # The private receipts are the newest, so only the gate keeps them out of the session.
        self.beyin('receipt', '--event-id', 'synthetic-3-renamed', '--summary', self.RENAMED, '--ref', 'notlar/gizli-a.md')
        self.beyin('receipt', '--event-id', 'synthetic-4-deleted', '--summary', self.DELETED, '--ref', 'notlar/gizli-b.md')
        self.beyin('receipt', '--event-id', 'synthetic-5-linked', '--summary', self.LINKED, '--ref', 'arsiv/gizli-c.md')
        self.beyin('sync')
        self.assert_withheld('the indexed private records withhold their receipts')

        # An ordinary rename and delete: the receipts keep the old path, which no longer resolves.
        (self.vault / 'notlar/gizli-a.md').rename(self.vault / 'notlar/gizli-a-2026.md')
        (self.vault / 'notlar/gizli-b.md').unlink()
        # A folder moved with a link left at its old name: the old ref still reaches the private
        # note, but sync never walks a linked folder, so nothing says the note is private.
        (self.vault / 'arsiv').rename(self.vault / 'arsiv-2026')
        try:
            os.symlink('arsiv-2026', self.vault / 'arsiv', target_is_directory=True)
        except OSError:
            pass  # No symlink privilege (Windows): an ordinary folder move, still withheld.
        self.assertEqual(self.beyin('sync')['status'], 'succeeded')
        self.assert_withheld('a ref that no longer resolves has unknown visibility: withheld')
        items = {item['summary']: item for item in self.beyin('recap', '--days', '1')['items']}
        self.assertEqual(items[WITHHELD]['refs'], [])
        self.assertEqual(items[WITHHELD]['refs_withheld'], {'private': 0, 'missing': 1})


class LatestReceiptWalkTest(unittest.TestCase):
    """The SessionStart walk past withheld receipts stops at a fixed bound and then shows nothing."""

    def setUp(self):
        sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
        self.addCleanup(sys.path.remove, str(ROOT / 'template/.claude/scripts'))
        import beyin_v3_projections
        self.projections = beyin_v3_projections
        temp = ScratchDirectory(prefix='receipt-walk-')
        self.addCleanup(temp.cleanup)
        self.vault = Path(temp.name).resolve()
        (self.vault / 'receipts').mkdir()
        (self.vault / 'notlar').mkdir()
        (self.vault / 'notlar/genel.md').write_text('Genel not.\n', encoding='utf-8')
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('''
            CREATE TABLE records(id TEXT PRIMARY KEY, payload TEXT);
            CREATE TABLE markdown_sources(id TEXT PRIMARY KEY, source TEXT);
            CREATE TABLE receipts(id TEXT PRIMARY KEY, payload TEXT);
            CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT);
        ''')
        self.db.execute('INSERT INTO records VALUES (?,?)',
                        ('genel', json.dumps({'source': 'notlar/genel.md', 'visibility': 'internal'})))
        self.db.execute('INSERT INTO markdown_sources VALUES (?,?)', ('genel', 'notlar/genel.md'))

    def receipts(self, stale):
        # The oldest receipt refers to a live note; every newer one also to a note that is gone.
        rows = []
        for number in range(stale + 1):
            ident = f'walk-{number:05d}'
            refs = ['notlar/genel.md'] + ([f'eski-klasor/not-{number}.md'] if number else [])
            rows.append((ident, json.dumps({'event_id': ident, 'summary': ident, 'refs': refs,
                                            'created_at': f'2026-10-{1 + number // 1440:02d}T{number // 60 % 24:02d}:{number % 60:02d}:00Z'})))
            (self.vault / 'receipts' / (hashlib.sha256(ident.encode()).hexdigest() + '.md')).write_text('x\n', encoding='utf-8')
        self.db.executemany('INSERT INTO receipts VALUES (?,?)', rows)

    def walk(self):
        examined = []
        original = self.projections._hidden_ref_sources

        def counting(db, refs, *args, **kwargs):
            examined.extend(refs)
            return original(db, refs, *args, **kwargs)
        self.projections._hidden_ref_sources = counting
        try:
            found = next(self.projections.latest_receipts(self.db, self.vault), None)
        finally:
            self.projections._hidden_ref_sources = original
        return (found[1]['event_id'] if found else None), len(examined)

    def test_a_short_withheld_run_reaches_the_live_receipt_and_a_long_one_shows_nothing(self):
        self.receipts(100)
        self.assertEqual(self.walk()[0], 'walk-00000')
        self.db.execute('DELETE FROM receipts')
        self.receipts(3000)
        found, examined = self.walk()
        self.assertIsNone(found, 'past the bound the walk shows nothing (fails closed)')
        self.assertLessEqual(examined, 3 * 1024, 'the walk must not check every receipt in the table')


if __name__ == '__main__':
    unittest.main()
