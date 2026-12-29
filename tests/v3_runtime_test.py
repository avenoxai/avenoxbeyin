#!/usr/bin/env python3
"""Reliability gates with real temp directories/SQLite and synthetic records."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
from datetime import datetime, timezone
import runpy
import shutil
import subprocess
import textwrap
import beyin_v3 as runtime
import beyin_v3_selftest as selftest
from v3_in_process import run_here
from v3_package_helpers import ScratchDirectory, inherited_env, run_installer, run_python


class RuntimeContractTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='v3-runtime-test-')))
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'runtime'
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.addCleanup(lambda: self.store.close())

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
        self.store.close()
        self.store = runtime.MemoryStore(self.state, self.vault)
        result = self.retrieve()
        self.assertEqual([r['id'] for r in result['records']], ['record'])
        self.assertEqual(result['records'][0]['facts']['owner'], 'Synthetic Reviewer')
        with closing(sqlite3.connect(self.store.database)) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))

    def test_read_only_reopen_retrieves_and_rejects_writes(self):
        record = self.store.ingest(self.record())
        self.store.close()
        read_only = runtime.MemoryStore(self.state, self.vault, read_only=True)
        self.addCleanup(read_only.close)
        self.assertEqual([r['id'] for r in read_only.retrieve('Quartz observatory calibration')['records']], ['record'])
        with self.assertRaisesRegex(ValueError, 'read-only runtime'):
            read_only.ingest(record)
        with self.assertRaisesRegex(ValueError, 'read-only runtime'):
            read_only.update_task('record', 1, {'status': 'done'})
        with self.assertRaisesRegex(ValueError, 'read-only runtime'):
            read_only.submit_receipt('read-only-event', 'Synthetic result.', [record['source']], 'codex')

    def test_read_only_reopen_requires_existing_initialized_runtime(self):
        missing = self.root / 'missing-runtime'
        with self.assertRaisesRegex(ValueError, 'not initialized'):
            runtime.MemoryStore(missing, self.vault, read_only=True)
        self.assertFalse(missing.exists())

    def test_read_only_reopen_rejects_wrong_and_unbound_vault(self):
        other = self.root / 'different-vault'
        other.mkdir()
        self.store.ingest(self.record())
        self.store.close()
        for read_only in (True, False):
            with self.subTest(read_only=read_only), self.assertRaisesRegex(ValueError, 'another vault'):
                runtime.MemoryStore(self.state, other, read_only=read_only)
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.assertTrue(self.retrieve()['records'])
        with self.store._connect() as db:
            db.execute("DELETE FROM metadata WHERE key='vault_root'")
        before = self.store.database.read_bytes()
        with self.assertRaisesRegex(ValueError, 'not bound'):
            runtime.MemoryStore(self.state, self.vault, read_only=True)
        self.assertEqual(self.store.database.read_bytes(), before)

    @unittest.skipIf(os.name == 'nt', 'POSIX permission contract')
    def test_read_only_retrieval_preserves_runtime_permissions(self):
        self.store.ingest(self.record())
        self.store.database.chmod(0o400)
        self.state.chmod(0o500)
        try:
            read_only = runtime.MemoryStore(self.state, self.vault, read_only=True)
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
        self.store.close()
        self.store = runtime.MemoryStore(self.state, self.vault)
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
                runtime.MemoryStore(state, self.vault)
        (self.vault / 'nested').mkdir()
        try:
            (self.root / 'alias').symlink_to(self.vault / 'nested', target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable on this host')
        with self.assertRaises(ValueError):
            runtime.MemoryStore(self.root / 'alias', self.vault)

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

    def test_history_with_missing_current_source_fails_closed(self):
        self.store.ingest(self.record('missing-source', kind='inference', validity='rejected',
                                      rejected_reason='User corrected it.', rejected_at='2026-09-24'))
        with self.store._connect() as db:
            row = db.execute('SELECT payload FROM records WHERE id=?', ('missing-source',)).fetchone()
            record = json.loads(row[0])
            record.pop('source')
            db.execute('UPDATE records SET payload=? WHERE id=?', (json.dumps(record), 'missing-source'))
        self.assertEqual(self.store.history('missing-source'), [])

    def test_history_without_current_row_or_delete_event_fails_closed(self):
        self.store.ingest(self.record('orphan'))
        with self.store._connect() as db:
            db.execute('DELETE FROM records WHERE id=?', ('orphan',))
        self.assertEqual(self.store.history('orphan'), [])

    def test_changed_source_hash_is_stale_not_verified(self):
        self.store.ingest(self.record())
        source = self.vault / 'notes/record.md'
        for contents in (None, 'Quartz calibration cancelled. Synthetic correction.'):
            with self.subTest(contents=contents):
                if contents is None:
                    source.unlink()
                else:
                    source.write_text(contents, encoding='utf-8')
                response = self.retrieve()
                self.assertEqual(response['records'], [])
                self.assertTrue(response['abstained'])
                self.assertEqual(response['stale_count'], 1)
                self.assertNotIn('Synthetic Reviewer', json.dumps(response))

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
        self.store.close()
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.assertEqual(self.store.history('record'), before)
        current = {r['id']: r for r in self.retrieve()['records']}['record']
        self.assertEqual(current, before[-1]['record'])

    def test_history_event_write_failure_rolls_back_projection(self):
        self.store.ingest(self.record())
        before = self.store.history('record')
        # Inject a real SQLite failure at the append boundary. Projection must
        # not commit if its matching durable event cannot be appended.
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute("CREATE TRIGGER synthetic_event_failure BEFORE INSERT ON events "
                       "BEGIN SELECT RAISE(ABORT, 'synthetic event write failure'); END")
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
        self.assertEqual([e['revision'] for e in history], [1, 2])
        self.assertEqual(history[-1]['record'], next(r for r in outcomes if r is not None))
        self.assertEqual(self.retrieve()['records'][0], history[-1]['record'])


RUNTIMES = [path for path in (shutil.which('node'), shutil.which('bun')) if path]
POSIX_FIFO = hasattr(os, 'mkfifo') and sys.platform != 'win32'
BOM = b'\xef\xbb\xbf'

NESTED = b'{"state": ' + b'[' * 30000 + b']' * 30000 + b'}'  # below 64 KiB

# Loads every Python reader of the pin and prints the state each one picks, as JSON.
PY_READERS = textwrap.dedent(r'''
    import importlib.util, json, sys
    from pathlib import Path
    root, vault = Path(sys.argv[1]), Path(sys.argv[2])
    scripts = root / 'template/.claude/scripts'
    sys.path[:0] = [str(scripts), str(root / 'extras/kullanim-paneli')]

    def load(name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    cli = load('pin_cli', root / 'scripts/beyin_v3.py')
    web = load('pin_web', scripts / 'beyin_v3_web.py')
    yakala = load('pin_yakala', scripts / 'beyin_v3_yakala.py')
    notice = load('pin_notice', scripts / 'beyin_v3_yakala_notice.py')
    panel = load('pin_panel', root / 'extras/kullanim-paneli/panel.py')
    result = {
        'web': str(web._state_for(vault, cli)),
        'panel': str(panel.resolve_state(vault, None, cli)[1]),
        'yakala': str(yakala.resolve_state(vault)),
        'notice': str(notice.resolve_state(vault)),
        'doctor_pin': cli.state_location(vault, cli.default_state(vault))['pin_status'],
        'default': str(cli.default_state(vault)),
    }
    print(json.dumps(result))
''')

# Loads each generated adapter the way its host does: import, then call the factory.
JS_DRIVER = r'''
import { pathToFileURL } from "node:url"
const result = {}
for (const [kind, file] of Object.entries(JSON.parse(process.argv[2]))) {
  const mod = await import(pathToFileURL(file).href)
  const seen = {}
  if (kind === "opencode") Object.assign(seen, await mod.BeyinV3({}))
  else mod.default({ on: name => { seen[name] = 1 }, registerFlag() {}, getFlag() {}, events: { emit() {}, on() {} } })
  result[kind] = Object.keys(seen).length > 0
}
console.log(JSON.stringify(result))
process.exit(0)
'''


class RuntimePinReaderTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory(prefix='beyin-runtime-pin-'))).resolve()
        self.vault = self.root / 'vault'
        self.home = self.root / 'home'
        self.state = self.root / 'ozel-state'
        for folder in (self.vault, self.home):
            folder.mkdir()
        self.pin = self.vault / '.beyin-runtime.json'
        self.env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                                 XDG_STATE_HOME=str(self.root / 'xdg'),
                                 LOCALAPPDATA=str(self.home / 'local'), APPDATA=str(self.home / 'roaming'),
                                 BEYIN_UPDATES_OFF='1', BEYIN_V3_NO_SPAWN='1', BEYIN_V3_SKIP='1',
                                 BEYIN_V3_INTERNAL='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                 BROWSER=os.devnull)

    def pins(self, nested=False):
        valid = json.dumps({'state': str(self.state), 'schema': 1}).encode()
        if nested:
            self.pin.write_bytes(NESTED)
            yield 'nested'
        self.pin.write_bytes(BOM + valid)
        yield 'bom'
        self.pin.write_bytes(b' ' * (1024 * 1024) + valid)
        yield 'oversized'
        if POSIX_FIFO:
            self.pin.unlink()
            os.mkfifo(self.pin)
            yield 'pipe'

    def python_readers(self):
        try:
            result = subprocess.run([sys.executable, '-c', PY_READERS, str(ROOT), str(self.vault)],
                                    cwd=self.root, env=self.env, capture_output=True, text=True,
                                    encoding='utf-8', timeout=120)
        except subprocess.TimeoutExpired:
            self.fail('a Python reader of .beyin-runtime.json blocked')
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        return json.loads(result.stdout)

    def test_installed_cli_handles_bom_and_deep_nesting(self):
        result = run_installer(self.vault, self.state, self.env, cwd=self.root, timeout=600, text=True)
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        for kind, data in [('bom', BOM + self.pin.read_bytes()), ('nested', NESTED)]:
            self.pin.write_bytes(data)
            for command in (['doctor'], ['context', 'x']):
                with self.subTest(kind=kind, command=command):
                    result = subprocess.run([sys.executable, 'beyin.py', '--json', *command], cwd=self.vault,
                                            env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=600)
                    output = result.stdout + result.stderr
                    self.assertNotIn('RecursionError', output)
                    if kind == 'nested':
                        # A decoder that can read it falls back to the default. Otherwise identify the file.
                        if result.returncode:
                            self.assertIn('Kurulum ayarı okunamadı: .beyin-runtime.json', output)
                        elif command[0] == 'doctor':
                            self.assertNotEqual(json.loads(result.stdout)['state_location']['pin_status'], 'present')
                    else:
                        self.assertEqual(result.returncode, 0, output[-3000:])
                        self.assertNotIn('Kurulum ayarı okunamadı', output)
                        if command[0] == 'doctor':
                            location = json.loads(result.stdout)['state_location']
                            self.assertEqual(location['pin_status'], 'present')
                            self.assertEqual(Path(location['effective_state']).resolve(), self.state.resolve())

    def test_python_readers_agree(self):
        for kind in self.pins(nested=True):
            with self.subTest(kind=kind):
                picked = self.python_readers()
                expected = self.state if kind == 'bom' else Path(picked['default'])
                for reader in ('web', 'panel', 'yakala', 'notice'):
                    self.assertEqual(Path(picked[reader]).resolve(), expected.resolve(), reader)
                if kind in ('nested', 'bom'):
                    self.assertEqual(picked['doctor_pin'], 'present' if kind == 'bom' else 'unreadable')

    def adapters(self):
        plugins = {}
        for kind, name in (('opencode', 'beyin_v3_opencode'), ('omp', 'beyin_v3_omp'), ('pi', 'beyin_v3_pi')):
            plan = runpy.run_path(str(SCRIPTS / (name + '.py')))['plan_plugin']
            for relative, data in plan(self.vault, None).items():
                path = self.vault / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.suffix == '.ts':  # the same bytes; Node needs a module extension
                    path = path.with_suffix('.mjs')
                path.write_bytes(data)
                plugins[kind] = str(path)
        driver = self.root / 'driver.mjs'
        driver.write_text(JS_DRIVER, encoding='utf-8')
        return driver, plugins

    @unittest.skipUnless(RUNTIMES, 'node or bun is required to load the generated adapters')
    def test_only_bom_pin_registers_handlers(self):
        driver, plugins = self.adapters()
        env = dict(self.env, BEYIN_PYTHON=str(self.root / 'no-python'))
        for pin in self.pins():
            for runtime in RUNTIMES:
                with self.subTest(pin=pin, runtime=runtime):
                    result = subprocess.run([runtime, str(driver), json.dumps(plugins)], cwd=self.root, env=env,
                                            capture_output=True, text=True, encoding='utf-8', timeout=30)
                    self.assertEqual(result.returncode, 0, result.stderr[-2000:])
                    self.assertEqual(json.loads(result.stdout.strip().splitlines()[-1]),
                                     dict.fromkeys(('opencode', 'omp', 'pi'), pin == 'bom'))


class V3SelftestTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault, self.state = root / "vault", root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.addCleanup(self.store.close)
        self.questions, self.last = self.vault / "knowledge/v3/selftest.json", self.state / "selftest-last.json"
        self.note("projects/alpha.md", "# Project Alpha\n\nSecret code is OMEGA-99 for deployment.\n",
                  "2026-11-18T00:00:00Z")

    def note(self, source, text, updated_at="2026-11-19T00:00:00Z", kind="note"):
        path = self.vault / source
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.store.ingest({"id": source, "kind": kind, "visibility": "internal", "text": text, "source": source,
                           "updated_at": updated_at})

    def ask(self, *questions, **more):
        self.questions.parent.mkdir(parents=True, exist_ok=True)
        self.questions.write_text(json.dumps({"questions": questions, **more}), encoding="utf-8")

    def add(self, query="Project Alpha", source="projects/alpha.md", **more):
        self.assertEqual(selftest.add_question(self.vault, None, query=query, source=source, **more)["status"], "ok")

    def run_ok(self, passed, total=1, questions=None, **options):
        result = selftest.run_selftest(self.vault, self.state, questions, **options)
        self.assertEqual((result["status"], result.get("passed"), result.get("total")), ("ok", passed, total), result)
        return result

    def cli(self, *args, run=run_python):
        done = run(ROOT / "scripts/beyin_v3.py", ["--vault", self.vault, "--state", self.state, *args], self.vault,
                   inherited_env(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1"))
        self.assertEqual(done.returncode, 0, (done.stdout + done.stderr).decode("utf-8"))
        return json.loads(done.stdout)

    def test_missing_questions_returns_no_questions(self):
        result = selftest.run_selftest(self.vault, self.state)
        self.assertEqual(result["status"], "no_questions")
        self.assertIn("knowledge/v3/selftest.json", result["questions_path"])
        self.assertIn("hint", result)

    def test_questions_pass_with_and_without_a_sentence_and_name_what_was_missed(self):
        note = self.vault / "projects/alpha.md"
        before = note.read_bytes()
        self.add("Project Alpha OMEGA-99", sentence="Secret code is OMEGA-99")
        self.assertEqual(self.run_ok(1)["missed"], [])
        self.add()
        self.run_ok(2, 2)
        self.add("Unrelated Query That Matches Nothing")
        result = self.run_ok(2, 3)
        self.assertEqual([row["expected_source"] for row in result["missed"]], ["projects/alpha.md"])
        self.assertEqual(note.read_bytes(), before)

    def test_regression_tracking(self):
        self.ask({"query": "Project Alpha", "source": "projects/alpha.md"})
        self.assertIsNone(self.run_ok(1)["previous"])
        self.ask({"query": "Project Alpha", "source": "projects/nonexistent.md"})
        result = self.run_ok(0)
        self.assertEqual(result["previous"]["passed"], 1)
        self.assertEqual([row["expected_source"] for row in result["regressed"]], ["projects/nonexistent.md"])

    def test_path_traversal_and_symlink_guards(self):
        for questions, source in (("../outside.json", "projects/alpha.md"), (None, "../outside.md")):
            with self.subTest(questions=questions), self.assertRaises(ValueError):
                selftest.add_question(self.vault, questions, "query", source)
        res = selftest.run_selftest(self.vault, self.state, questions_path="../outside.json")
        self.assertEqual(res["status"], "error")

    def test_add_question_preserves_invalid_file(self):
        target = self.vault / 'questions.json'
        target.write_bytes(b'damaged but recoverable')
        with self.assertRaises(ValueError):
            selftest.add_question(self.vault, target, 'query', 'projects/alpha.md')
        self.assertEqual(target.read_bytes(), b'damaged but recoverable')

    def test_utf8_bom_questions_and_last_state_files_are_supported(self):
        self.ask({"query": "Project Alpha", "source": "projects/alpha.md"}, controls=[])
        self.questions.write_bytes(b"\xef\xbb\xbf" + self.questions.read_bytes())
        self.assertIsNone(self.run_ok(1)["previous"])
        self.last.write_bytes(b"\xef\xbb\xbf" + self.last.read_bytes())
        self.add("Project Alpha OMEGA-99", sentence="Secret code is OMEGA-99")
        self.assertEqual(self.run_ok(2, 2)["previous"]["passed"], 1)

    def test_the_command_records_a_valid_utc_timestamp(self):
        self.add()
        self.assertEqual(self.cli("selftest")["status"], "ok")
        stamp = json.loads(self.last.read_text(encoding="utf-8"))["timestamp"]
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        self.assertEqual(parsed.utcoffset(), timezone.utc.utcoffset(None))

    def test_controls_are_lists_or_groups_of_non_empty_texts(self):
        question = {"query": "Project Alpha", "source": "projects/alpha.md"}
        for bad in ("not-a-list", 42, None, True, {"group": "not-a-list"},
                    [123], ["  "], {"group": [""]}, {"group": [None]}):
            with self.subTest(controls=bad):
                self.ask(question, controls=bad)
                self.assertEqual(selftest.run_selftest(self.vault, self.state)["status"], "error")
        self.ask(question, controls={"unrelated": ["quantum toaster"]})
        result = self.run_ok(1)
        self.assertEqual((result["controls_total"], result["controls_passed"]), (1, 1))

    def test_context_mode_scores_delivered_text_without_writing_a_baseline(self):
        self.note("projects/large.md", "Quasar deployment guide\n" + "plain filler " * 900 + "red umbrella")
        self.ask({"query": "Quasar deployment", "sources": ["projects/other.md", "projects/large.md"],
                  "sentence": "red umbrella"})
        clipped = self.run_ok(0, mode="context", budget=1200)
        self.assertEqual((clipped["truncated"], clipped["missed"][0]["reason"]), (1, "truncated"))
        self.run_ok(1, mode="context", budget=32000)
        self.assertFalse(self.last.exists())
        self.run_ok(1)

    def test_context_mode_uses_term_dictionary_like_context_no_sync(self):
        self.note("knowledge/Sozluk.md", "- auth = kimlik doğrulama = oturum açma\n")
        self.note("projects/security.md", "# Güvenlik\n\nSistem kimlik doğrulama akışını OIDC ile yürütür.\n")
        self.ask({"query": "auth", "source": "projects/security.md", "sentence": "OIDC ile yürütür."})
        answer = self.cli("context", "auth", "--no-sync", "--limit", "3", "--budget-chars", "8000")
        self.assertIn("projects/security.md", [record["source"] for record in answer["records"]])
        result = self.cli("selftest", "--mode", "context", "--questions", "knowledge/v3/selftest.json",
                          "--limit", "3", "--budget", "8000", run=run_here)
        self.assertEqual((result["passed"], result["missed"]), (1, []))
        self.assertFalse(self.last.exists())

    def test_context_mode_respects_saved_balanced_context_share(self):
        self.note("projects/b1.md", "# Ruzgar Turbini Bakim\n\nRuzgar turbini bakim notu. "
                  + "birinci dolgu cumlesi " * 100 + "\n", "2026-10-02T00:00:00Z", "fact")
        self.note("projects/b2.md", "# Ruzgar Turbini Yaglama\n\nRuzgar turbini bakim notu. "
                  + "ikinci aciklama metni " * 40 + " KRITIK_HEDEF_CUMLE_42. " + "ek paragraf metni " * 60 + "\n",
                  "2026-10-01T00:00:00Z", "fact")
        self.ask({"query": "ruzgar turbini bakim", "source": "projects/b2.md", "sentence": "KRITIK_HEDEF_CUMLE_42."})
        share = self.state / "context-share.json"
        share.write_text(json.dumps({"schema": 1, "context_share": "balanced"}) + "\n", encoding="utf-8")
        answer = self.cli("context", "ruzgar turbini bakim", "--no-sync", "--limit", "2", "--budget-chars", "3200",
                          run=run_here)
        records = {record["source"]: record["text"] for record in answer["records"]}
        self.assertIn("KRITIK_HEDEF_CUMLE_42.", records["projects/b2.md"])
        self.assertEqual(self.run_ok(1, limit=2, mode="context", budget=3200)["truncated"], 0)
        # A damaged setting falls back to the first note, without an error and without a new file.
        share.write_text("{broken", encoding="utf-8")
        self.assertEqual(self.run_ok(0, limit=2, mode="context", budget=3200)["truncated"], 1)
        self.assertFalse(self.last.exists())


if __name__ == "__main__":
    unittest.main()


if __name__ == '__main__':
    unittest.main()
