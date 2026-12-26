#!/usr/bin/env python3
"""Sync's per-source boundary: one hostile or oversized note costs only itself; synthetic local fixtures only.

A note the user did not write (a synced device, a shared vault, a captured page, an agent that
followed injected text) must not stop the index for every other note, and must not open what the
privacy gates keep closed:
- deeply nested frontmatter, a lone surrogate escape and an oversized file each become a warning
  that names the source, while every other note is still indexed;
- frontmatter nested past a fixed bound is refused the same way on every Python and at every
  caller's stack depth, so what sync stores every reader can decode;
- a file name that is not UTF-8 is a warning with a printable name, not a crash;
- a note that copies a private note's record id quarantines both, and the receipts that describe
  the private note stay withheld;
- a note the user tried to hide with a visibility value the engine does not know keeps its path
  (in Obsidian, its title) out of the outputs agents read; `sync`, where the user fixes it, names it.
"""
from contextlib import closing
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_v3  # noqa: E402
import beyin_v3_projections  # noqa: E402
import beyin_v3_sync  # noqa: E402
from v3_package_helpers import inherited_env  # noqa: E402

# Past the JSON decoder's nesting limit on every supported Python: from 3.14 it follows the C stack
# size, and Python 3.15 on macOS decodes about 130,000 levels.
DEEP = 400000


def load_entry():
    spec = importlib.util.spec_from_file_location('beyin_entry_source_boundary', ROOT / 'scripts/beyin_entry.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SyncSourceBoundaryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-sync-source-boundary-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.engine = beyin_v3_sync.SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def write(self, relative, content):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode('utf-8'))
        return path

    def indexed_sources(self):
        with closing(sqlite3.connect(str(self.state / 'memory.sqlite3'))) as db:
            return {row[0] for row in db.execute('SELECT source FROM markdown_sources')}

    def assert_only_these_refused(self, result, refused, reason):
        self.assertEqual(result['status'], 'degraded', result)
        named = {w['source']: w['reason'] for w in result['warnings'] if w.get('source') in refused}
        self.assertEqual(set(named), set(refused), result['warnings'])
        entry = load_entry()
        for source in refused:
            self.assertIn(reason, named[source])
            self.assertIn(source, self.engine.unreadable_sources)
            # doctor --human, where the user learns which note to fix, says it in plain Turkish.
            self.assertNotEqual(entry.unreadable_note_reason(named[source]), named[source])
        self.assertIn('notes/ok.md', self.indexed_sources())
        self.assertTrue(self.indexed_sources().isdisjoint(refused))

    def test_deeply_nested_frontmatter_is_one_source_warning(self):
        self.write('notes/ok.md', '# Zirkon\n\nZirkon toplantisi persembe.\n')
        self.write('notes/deep-yaml.md', '---\ntitle: ' + '[' * DEEP + '\n---\nicerik\n')
        self.write('notes/deep-json.md', '---\n{"x": ' + '[' * DEEP + ']' * DEEP + '}\n---\nicerik\n')
        # A receipt source from another device goes through the receipt scan, not the note scan.
        receipt = 'receipts/' + hashlib.sha256(b'synthetic-deep').hexdigest() + '.md'
        self.write(receipt, '---\n{"kind": "receipt", "refs": ' + '[' * DEEP + ']' * DEEP + '}\n---\nozet\n')
        result = self.engine.sync()
        self.assert_only_these_refused(result, {'notes/deep-yaml.md', 'notes/deep-json.md'}, 'nested too deeply')
        self.assertIn(receipt, {w.get('source') for w in result['warnings']})

    def test_lone_surrogate_escape_is_one_source_warning(self):
        self.write('notes/ok.md', '# Zirkon\n\nZirkon toplantisi persembe.\n')
        self.write('notes/json-surrogate.md', '---\n{"title": "\\ud800"}\n---\nicerik\n')
        self.write('notes/yaml-surrogate.md', '---\ntitle: "\\udc80"\n---\nicerik\n')
        result = self.engine.sync()
        self.assert_only_these_refused(result, {'notes/json-surrogate.md', 'notes/yaml-surrogate.md'}, 'surrogate')
        # The report itself stays encodable for the CLI and the hook.
        json.dumps(result, ensure_ascii=False).encode('utf-8')

    def test_note_create_checks_rendered_bytes_before_journaling(self):
        source, key = 'notes/size.md', 'note-size-check'
        meta = {'title': 'Başlık'}
        rendered = beyin_v3_sync.render(meta, 'çığ\n').encode('utf-8')
        with mock.patch.object(beyin_v3_sync, 'SOURCE_MAX_BYTES', len(rendered)):
            with self.assertRaisesRegex(ValueError, 'source too large'):
                self.engine.note_create(source, 'çığx', meta, idempotency_key=key)
            self.assertFalse((self.vault / source).exists())
            self.assertFalse(list(self.vault.rglob('*.json')))
            self.assertFalse(list(self.engine.journal.glob('*.json')))
            self.engine.note_create(source, 'çığ', meta, idempotency_key=key)
            self.assertEqual((self.vault / source).read_bytes(), rendered)
            self.assertIn(source, self.indexed_sources())

    def test_note_create_refuses_what_sync_would_not_index_before_writing(self):
        source, key = 'notes/red.md', 'refused-then-fixed'
        for metadata, reason in (({'kind': 'inference', 'validity': 'bogus'}, 'inference validity'),
                                 ({'kind': 'inference', 'validity': 'rejected', 'rejected_at': '2026-12-26'}, 'rejected_reason'),
                                 ({'workspace_readers': 'a'}, 'workspace_readers'),
                                 ({'workspace_readers': ['a', 'a']}, 'workspace_readers'),
                                 ({'facts': {'status': 'untrusted'}}, 'nested status'),
                                 ({'facts': ['a']}, 'facts must be an object'),
                                 ({'revision': 0}, 'positive revision required'),
                                 ({'id': 'a', 'supersedes': 'a'}, 'cannot supersede itself'),
                                 ({'supersedes': {'a': 1}}, 'supersedes must contain record ids')):
            with self.subTest(metadata=metadata):
                with self.assertRaisesRegex(ValueError, reason):
                    self.engine.note_create(source, 'gövde', metadata, idempotency_key=key)
                self.assertFalse((self.vault / source).exists())
                self.assertFalse(list(self.vault.rglob('*.json')))
                self.assertFalse(list(self.engine.journal.glob('*.json')))
                self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.engine.note_create(source, 'gövde', {'kind': 'inference', 'facts': {'status': 'open'}}, idempotency_key=key)
        self.assertIn(source, self.indexed_sources())

    def test_note_edit_checks_final_utf8_bytes_without_losing_index_or_backup(self):
        source = 'notes/edit.md'
        path = self.write(source, 'ilk\r\n')
        self.engine.sync()
        original = path.read_bytes()
        change = {'source': source, 'expected_sha256': hashlib.sha256(original).hexdigest(),
                  'edits': [{'old': 'ilk', 'new': 'çığx'}], 'idempotency_key': 'edit-size-check'}
        limit = len('çığ\r\n'.encode('utf-8'))
        with mock.patch.object(beyin_v3_sync, 'SOURCE_MAX_BYTES', limit):
            with self.assertRaisesRegex(ValueError, 'source too large'):
                self.engine.note_edit(change)
            self.assertEqual(path.read_bytes(), original)
            self.assertIn(source, self.indexed_sources())
            self.assertFalse(list(self.vault.rglob('backups/*.json')))
            change['edits'][0]['new'] = 'çığ'
            self.assertEqual(self.engine.note_edit(change)['status'], 'written')
            self.assertEqual(path.read_bytes(), 'çığ\r\n'.encode('utf-8'))

    def test_note_edit_cannot_create_an_oversized_new_file(self):
        source = 'notes/new.md'
        with mock.patch.object(beyin_v3_sync, 'SOURCE_MAX_BYTES', 7):
            with self.assertRaisesRegex(ValueError, 'source too large'):
                self.engine.note_edit({'source': source, 'expected_sha256': None, 'content': 'şşşş'})
            self.assertFalse((self.vault / source).exists())

    def test_oversized_task_is_rejected_before_writing(self):
        with mock.patch.object(beyin_v3_sync, 'SOURCE_MAX_BYTES', 64):
            with self.assertRaisesRegex(ValueError, 'source too large'):
                self.engine.task_create('tasks/large.md', 'ç' * 40,
                                        {'id': 'large', 'status': 'active', 'title': 'Large', 'owner': 'user'})
            self.assertFalse((self.vault / 'tasks/large.md').exists())

    def test_oversized_task_update_preserves_existing_source_and_index(self):
        source = 'tasks/existing.md'
        self.engine.task_create(source, 'body', {'id': 'size', 'status': 'active', 'owner': 'user'})
        original = (self.vault / source).read_bytes()
        with mock.patch.object(beyin_v3_sync, 'SOURCE_MAX_BYTES', len(original)):
            with self.assertRaisesRegex(ValueError, 'source too large'):
                self.engine.update_task('size', 1, {'next_action': 'ek bilgi'})
        self.assertEqual((self.vault / source).read_bytes(), original)
        self.assertIn(source, self.indexed_sources())
        self.assertFalse(list(self.engine.journal.glob('*.json')))

    def test_oversized_source_is_one_source_warning_without_reading_it(self):
        self.write('notes/ok.md', '# Zirkon\n\nZirkon toplantisi persembe.\n')
        big = self.vault / 'notes/zeros.md'
        with big.open('wb') as handle:  # sparse where the file system allows it
            handle.write(b'# x\n')
            handle.truncate(getattr(beyin_v3_sync, 'SOURCE_MAX_BYTES', 16 * 1024 * 1024) + 1)
        original = Path.read_bytes

        def guarded(path):
            if Path(path).name == 'zeros.md':
                raise AssertionError('an oversized source was read whole')
            return original(path)

        with mock.patch.object(Path, 'read_bytes', guarded):
            result = self.engine.sync()
        self.assert_only_these_refused(result, {'notes/zeros.md'}, 'too large')

    def test_receipt_bytes_handed_over_obey_the_same_cap(self):
        # receipt-forget validates bytes it already read (raw=); they meet the cap a file read meets.
        name = 'receipts/' + hashlib.sha256(b'olay').hexdigest() + '.md'
        with mock.patch.object(beyin_v3_sync, 'SOURCE_MAX_BYTES', 64):
            with self.assertRaisesRegex(ValueError, 'too large'):
                self.engine._receipt_event(name, raw=b'---\n' + b'x' * 80)

    def test_a_record_sqlite_cannot_store_is_one_source_warning(self):
        self.write('notes/ok.md', '# Zirkon\n\nZirkon toplantisi persembe.\n')
        self.write('notes/long.md', '# Uzun\n\n' + 'zirkon uzun satir\n' * 20000)
        connect = sqlite3.connect

        def limited(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 200_000)
            return db

        with mock.patch.object(beyin_v3.sqlite3, 'connect', limited):
            result = self.engine.sync()
        self.assert_only_these_refused(result, {'notes/long.md'}, 'too large')

    def test_a_record_sqlite_cannot_store_retires_its_older_indexed_copy(self):
        self.write('notes/ok.md', '# Zirkon\n\nZirkon toplantisi persembe.\n')
        self.write('notes/long.md', '# Uzun\n\nZirkonacik ilk surum.\n')
        self.engine.sync()
        self.assertIn('notes/long.md', self.indexed_sources())
        # The note grows and is marked private; the copy indexed before must not keep serving.
        self.write('notes/long.md', '---\nvisibility: private\n---\n# Uzun\n\n' + 'zirkon uzun satir\n' * 20000)
        connect = sqlite3.connect

        def limited(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 200_000)
            return db

        with mock.patch.object(beyin_v3.sqlite3, 'connect', limited):
            result = self.engine.sync()
        self.assert_only_these_refused(result, {'notes/long.md'}, 'too large')
        with closing(sqlite3.connect(str(self.state / 'memory.sqlite3'))) as db:
            payloads = [row[0] for row in db.execute('SELECT payload FROM records')]
        self.assertFalse([p for p in payloads if 'Zirkonacik' in p])
        # Once SQLite can hold it again the note comes back with its current metadata.
        result = self.engine.sync()
        self.assertIn('notes/long.md', self.indexed_sources())

    def test_a_revision_sqlite_cannot_store_is_one_source_warning(self):
        self.write('notes/ok.md', '# Zirkon\n\nZirkon toplantisi persembe.\n')
        self.write('notes/rev63.md', '---\nrevision: 9223372036854775808\n---\nicerik\n')
        self.write('notes/rev-near.md', '---\nrevision: 9223372036854775807\n---\nicerik\n')
        result = self.engine.sync()
        # The second one fits SQLite today, but the next edit adds one and would not.
        self.assert_only_these_refused(result, {'notes/rev63.md', 'notes/rev-near.md'}, 'positive revision required')
        # The same bound holds for records that do not come from Markdown.
        with self.assertRaisesRegex(ValueError, 'positive revision required'):
            self.engine.store.ingest(dict(id='synthetic-rev', kind='note', text='x', source='notes/ok.md', revision=2 ** 63))
        # An ordinary large revision still indexes.
        self.write('notes/rev-ok.md', '---\nrevision: 123456789\n---\nicerik\n')
        self.engine.sync()
        self.assertIn('notes/rev-ok.md', self.indexed_sources())

    def test_homepage_binding_nested_too_deeply_only_gates_that_page(self):
        self.write('notes/ok.md', '# Zirkon\n\nZirkon toplantisi persembe.\n')
        deep = '{"a":' + '[' * DEEP + ']' * DEEP + '}'
        # A plain note: the scan never parses its body, only the homepage projection does.
        self.write('notes/page.md', 'sayfa\n<!-- beyin-field:' + deep + ' -->x<!-- /beyin-field -->\n')
        # A homepage the refresh pass re-reads after the index is written.
        self.write('notes/home.md', '---\n{"workspace_homepage": true}\n---\n# Ev\n\n'
                   '<!-- beyin-field:' + deep + ' -->x<!-- /beyin-field -->\n')
        result = self.engine.sync()
        self.assertEqual(result['status'], 'degraded', result)
        # The refresh pass reports the page it could not read instead of stopping sync.
        self.assertIn({'homepage': 'notes/home.md', 'reason': 'homepage binding nested too deeply'},
                      result['workspace_homepages']['warnings'])
        self.assertTrue({'notes/ok.md', 'notes/page.md', 'notes/home.md'} <= self.indexed_sources())
        with closing(sqlite3.connect(str(self.state / 'memory.sqlite3'))) as db:
            payloads = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records')]
        for source in ('notes/page.md', 'notes/home.md'):
            page = next(record for record in payloads if record['source'] == source)
            # Gated like every other malformed binding: never trusted, never sent remote.
            self.assertIs(page.get('trusted'), False, page)
            self.assertIs(page.get('remote_allowed'), False, page)
        self.assertEqual(self.engine.sync()['status'], result['status'])


class NestingBoundTest(unittest.TestCase):
    """Whether json.loads raises depends on how deep the caller's stack already is, so a note nested
    just below the line where sync's own scan fails was stored, then broke every reader that decodes
    it from a deeper stack (context, audit, the homepage refresh in sync). The bound is fixed instead."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-sync-nesting-bound-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()

    def write(self, relative, content):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode('utf-8'))

    def cli(self, *args, returncode=0):
        proc = subprocess.run(
            [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault), '--state', str(self.state),
             *args], capture_output=True, text=True, encoding='utf-8', timeout=600, env=inherited_env())
        self.assertNotIn('RecursionError', proc.stdout + proc.stderr, args)
        self.assertEqual(proc.returncode, returncode, (args, proc.stdout[-400:], proc.stderr[-400:]))
        return proc

    def test_frontmatter_nested_past_the_bound_is_refused_and_readers_keep_working(self):
        self.write('notes/ok.md', '# Zirkon\n\nZirkon toplantisi persembe.\n')
        # A legitimate workspace homepage makes sync's own refresh pass re-read the index.
        self.write('notes/home.md', '---\nworkspace_homepage: true\n---\n# Calisma alani\n')
        self.write('notes/shallow.md', '---\n{"x": ' + '[' * 40 + ']' * 40 + '}\n---\nsiradan not\n')
        refused = set()
        # Every depth around the decoder's limit on python3.11, whatever the caller's stack.
        for depth in list(range(900, 1000)) + [65, 200, 3000]:
            refused.add(f'notes/gelen/n{depth}.md')
            self.write(f'notes/gelen/n{depth}.md', '---\n{"x": %s}\n---\nsiradan not\n' % ('[' * depth + ']' * depth))
        # Readers that walk facts recursively, at a depth python3.14's decoder accepts.
        refused.add('notes/facts.md')
        self.write('notes/facts.md', '---\n{"facts": {"a": %s}}\n---\nZirkon olgu.\n' % ('[' * 3000 + ']' * 3000))
        synced = json.loads(self.cli('sync').stdout)
        named = {w['source']: w['reason'] for w in synced['warnings'] if w.get('source') in refused}
        self.assertEqual(set(named), refused, synced['warnings'])
        for reason in named.values():
            self.assertIn('nested too deeply', reason)
        self.assertNotEqual(load_entry().unreadable_note_reason(named['notes/gelen/n65.md']), named['notes/gelen/n65.md'])
        self.write('notes/new.md', '# Yeni not\n\nZirkon yeni karar: toplanti iptal.\n')
        self.cli('sync')
        context = self.cli('context', 'Zirkon yeni karar')
        self.assertIn('notes/new.md', context.stdout)
        self.cli('audit')
        self.cli('context', 'Zirkon olgu')
        with closing(sqlite3.connect(str(self.state / 'memory.sqlite3'))) as db:
            sources = {row[0] for row in db.execute('SELECT source FROM markdown_sources')}
        self.assertTrue({'notes/ok.md', 'notes/home.md', 'notes/shallow.md', 'notes/new.md'} <= sources)
        self.assertTrue(sources.isdisjoint(refused))

    def test_the_bound_holds_for_records_that_do_not_come_from_markdown(self):
        self.write('notes/ok.md', 'Zirkon.\n')
        engine = beyin_v3_sync.SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.sync()
        # The record is level 1 and facts level 2: lists nested bound-1 deep inside facts pass it by one.
        value = []
        for _ in range(getattr(beyin_v3, 'MAX_RECORD_DEPTH', 64) - 2):
            value = [value]
        with self.assertRaisesRegex(ValueError, 'nested too deeply'):
            engine.store.ingest(dict(id='synthetic-deep', kind='note', text='x', source='notes/ok.md', facts={'a': value}))
        loop = []
        loop.append(loop)  # never written by a parser; the walk still ends
        with self.assertRaisesRegex(ValueError, 'nested too deeply'):
            engine.store.ingest(dict(id='synthetic-loop', kind='note', text='x', source='notes/ok.md', facts={'a': loop}))
        # One level less is a normal record.
        engine.store.ingest(dict(id='synthetic-ok', kind='note', text='x', source='notes/ok.md', facts={'a': value[0]}))
        # note_create refuses what sync would refuse before it writes anything.
        for metadata, reason in (({'facts': {'a': value}}, 'nested too deeply'),
                                 ({'revision': 2 ** 53 + 5}, 'positive revision required')):
            with self.assertRaisesRegex(ValueError, reason):
                engine.note_create('notes/created.md', 'Zirkon yeni.', metadata)
            self.assertFalse((self.vault / 'notes/created.md').exists())
        engine.note_create('notes/created.md', 'Zirkon yeni.', {'facts': {'a': value[0]}})
        self.assertEqual(engine.sync()['status'], 'succeeded')

    def test_a_reader_recursion_in_the_homepage_refresh_does_not_stop_sync(self):
        self.write('notes/ok.md', 'Zirkon.\n')
        self.write('notes/home.md', '---\nworkspace_homepage: true\n---\n# Calisma alani\n')
        engine = beyin_v3_sync.SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        import beyin_v3_homepages

        def deep(*args, **kwargs):
            raise RecursionError('maximum recursion depth exceeded')

        with mock.patch.object(beyin_v3_homepages, 'reconcile', deep):
            result = engine.sync()
        self.assertEqual(result['status'], 'degraded', result)
        self.assertEqual(result['workspace_homepages']['warnings'], [{'reason': 'homepage data nested too deeply'}])
        with closing(sqlite3.connect(str(self.state / 'memory.sqlite3'))) as db:
            sources = {row[0] for row in db.execute('SELECT source FROM markdown_sources')}
        self.assertIn('notes/ok.md', sources)

    def test_a_deeply_nested_project_scopes_file_fails_closed_like_any_malformed_one(self):
        self.write('notes/ok.md', '# Zirkon\n\nZirkon toplantisi persembe.\n')
        outputs = []
        for content in ('{"folders": ', '{"folders": ' + '[' * DEEP + ']' * DEEP + '}'):
            self.write('.beyin-projects.json', content)
            for module in (beyin_v3, importlib.import_module('beyin_v3_projects')):
                with self.assertRaisesRegex(ValueError, 'invalid project scopes file'):
                    module.read_project_scopes(self.vault)
            self.cli('sync')
            context = self.cli('context', 'Zirkon toplantisi', returncode=1)
            error = json.loads(context.stderr)
            self.assertIn('.beyin-projects.json geçerli JSON değil', error.pop('hint'))  # only the position differs
            outputs.append((context.stdout, error))
        self.assertIn('invalid project scopes file', outputs[1][1]['message'])
        self.assertEqual(outputs[0], outputs[1])


class DeepVaultJsonFileTest(unittest.TestCase):
    """Sync, context and doctor also decode small JSON files from the vault itself (receipt view
    provenance sidecars, quarantine markers, scope and workspace files, query aliases, exclusions).
    Nested past the decoder's limit, each one must fail like any malformed file: a warning or the
    reader's usual error for that file alone, never a RecursionError that stops everything."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-sync-deep-vault-json-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/ok.md').write_bytes(b'---\nid: note-ok\n---\nZirkon temel not.\n')
        self.engine = beyin_v3_sync.SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def write(self, relative, content):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode('utf-8'))

    def sync_names(self, planted, reason):
        (self.vault / 'notes/new.md').write_bytes(b'Zirkon yeni not.\n')
        result = self.engine.sync()
        self.assertEqual(result['status'], 'degraded', result)
        named = {w['source']: w['reason'] for w in result['warnings'] if w.get('source') in planted}
        self.assertEqual(set(named), set(planted), result['warnings'])
        for text in named.values():
            self.assertIn(reason, text)
        with closing(sqlite3.connect(str(self.state / 'memory.sqlite3'))) as db:
            sources = {row[0] for row in db.execute('SELECT source FROM markdown_sources')}
        self.assertIn('notes/new.md', sources)
        return result

    def test_the_shared_loader_turns_deep_nesting_into_malformed_json(self):
        for text in ('[' * DEEP + ']' * DEEP, '{"a":' * DEEP + '1' + '}' * DEEP):
            with self.assertRaisesRegex(json.JSONDecodeError, 'nested too deeply'):
                beyin_v3.load_json(text)
            with self.assertRaises(ValueError):
                beyin_v3.load_json(text.encode('utf-8'))
        self.assertEqual(beyin_v3.load_json('[[1]]'), [[1]])

    def test_a_deep_receipt_view_provenance_sidecar_is_one_warning(self):
        # Each sidecar stays under the reader's 64 KiB cap.
        planted = {'daily/.archive/2026-12-10.md.provenance.json': '[' * 30000 + ']' * 30000,
                   'knowledge/v3/.archive/x.md.provenance.json': '[' * 2040 + ']' * 2040}
        for relative, content in planted.items():
            self.write(relative, content)
        self.sync_names(planted, 'receipt view provenance unreadable')
        self.assertEqual(self.engine.sync()['status'], 'degraded')

    def test_a_deep_receipt_quarantine_marker_is_one_warning_and_stays_closed(self):
        event_id = 'evt-planted'
        digest = hashlib.sha256(event_id.encode()).hexdigest()
        meta = {'kind': 'receipt', 'event_id': event_id, 'harness': 'manual', 'refs': ['notes/ok.md']}
        self.write(f'receipts/{digest}.md', '---\n' + json.dumps(meta) + '\n---\nplanted summary\n')
        marker = f'receipts/{digest}.md.view-provenance.json'
        self.write(marker, '[' * 2048 + ']' * 2048)  # the reader's 4096-byte cap
        self.sync_names({marker}, 'receipt quarantine provenance unavailable')
        with closing(sqlite3.connect(str(self.state / 'memory.sqlite3'))) as db:
            withheld = {row[0] for row in db.execute('SELECT id FROM receipt_view_receipts')}
        self.assertIn(event_id, withheld)  # an unreadable marker keeps its receipt fail-closed

    def test_deep_vault_settings_files_fail_like_malformed_ones(self):
        import beyin_v3_exclusions
        import beyin_v3_workspaces
        readers = (
            ('.beyin-workspaces.json', lambda: beyin_v3_workspaces._read_registry(self.vault), 'invalid workspace registry'),
            ('.beyin-projects.json', lambda: beyin_v3.read_project_scopes(self.vault), 'invalid project scopes file'),
            ('.beyin-projects.json', lambda: beyin_v3_workspaces._read_scopes(self.vault), 'invalid project scopes file'),
            ('knowledge/v3/query-aliases.json', lambda: beyin_v3._dictation_aliases(self.vault),
             r'\(char \d+\)|dictation aliases'),  # its JSONDecodeError or its shape error
            ('.beyin-exclusions.json', lambda: beyin_v3_exclusions.read_exclusions(self.vault), 'is not valid JSON'),
        )
        for relative, read, reason in readers:
            # query-aliases.json has a 64 KiB cap: there 60 KB, past python3.11's nesting limit.
            depth = 30000 if relative.endswith('query-aliases.json') else DEEP
            for content in ('[[[ kirik', '[' * depth + ']' * depth):
                self.write(relative, content)
                with self.assertRaisesRegex(ValueError, reason, msg=(relative, content[:8])):
                    read()
            (self.vault / relative).unlink()
        # doctor reads the exclusions file too and reports it instead of stopping.
        self.write('.beyin-exclusions.json', '[' * DEEP + ']' * DEEP)
        proc = subprocess.run(
            [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault), '--state', str(self.state),
             'doctor'], capture_output=True, text=True, encoding='utf-8', timeout=600, env=inherited_env())
        self.assertNotIn('RecursionError', proc.stdout + proc.stderr)
        self.assertEqual(proc.returncode, 0, proc.stdout[-400:] + proc.stderr[-400:])


class NonUtf8NameTest(unittest.TestCase):
    """A file name that is not UTF-8 (an unzip of a Windows archive, a Latin-1 checkout on Linux)
    reaches Python as surrogate escapes, which SQLite cannot store: one such name must not stop sync."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-sync-non-utf8-name-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/ok.md').write_bytes(b'---\nid: note-ok\n---\nZirkon temel not.\n')
        self.engine = beyin_v3_sync.SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.engine.sync()

    def check(self, result, expected):
        self.assertEqual(result['status'], 'degraded', result)
        named = {w['source']: w['reason'] for w in result['warnings'] if 'UTF-8' in w.get('reason', '')}
        self.assertEqual(set(named), expected, result['warnings'])
        # The report, the stored unreadable list and every stored row stay encodable.
        json.dumps(result, ensure_ascii=False).encode('utf-8')
        for source in self.engine.unreadable_sources:
            source.encode('utf-8')
        with closing(sqlite3.connect(str(self.state / 'memory.sqlite3'))) as db:
            sources = {row[0] for row in db.execute('SELECT source FROM markdown_sources')}
        self.assertIn('notes/new.md', sources)
        entry = load_entry()
        for reason in named.values():
            self.assertNotEqual(entry.unreadable_note_reason(reason), reason)

    def test_a_name_the_walk_returns_as_surrogate_escapes_is_one_warning(self):
        real_walk = os.walk

        def walk(top, *args, **kwargs):
            for directory, dirs, files in real_walk(top, *args, **kwargs):
                if Path(directory) == Path(top) / 'notes':
                    files = list(files) + ['caf\udce9.md', 'lone\ud800.md']
                    dirs.append('klas\udcf6r')
                yield directory, dirs, files

        (self.vault / 'notes/new.md').write_bytes(b'Zirkon yeni not.\n')
        with mock.patch.object(beyin_v3_sync.os, 'walk', walk):
            result = self.engine.sync()
        self.check(result, {'notes/caf\\xe9.md', 'notes/lone\\ud800.md', 'notes/klas\\xf6r'})

    @unittest.skipIf(os.name == 'nt', 'Windows file names are UTF-16')
    def test_a_real_non_utf8_file_name_is_one_warning(self):
        directory = os.fsencode(self.vault / 'notes')
        try:
            with open(os.path.join(directory, b'caf\xe9.md'), 'wb') as handle:
                handle.write(b'Zirkon latin1 adli not.\n')
            os.mkdir(os.path.join(directory, b'klas\xf6r'))
            with open(os.path.join(directory, b'klas\xf6r', b'ic.md'), 'wb') as handle:
                handle.write(b'Zirkon ic not.\n')
        except OSError as exc:  # APFS and other UTF-8-only file systems refuse such names
            self.skipTest(f'file system refuses non-UTF-8 names: {exc}')
        (self.vault / 'notes/new.md').write_bytes(b'Zirkon yeni not.\n')
        self.check(self.engine.sync(), {'notes/caf\\xe9.md', 'notes/klas\\xf6r'})


class QuarantinedPrivateIdTest(unittest.TestCase):
    PRIVATE = 'notlar/gizli.md'
    SECRET = 'Zirkongizli ayrinti kaydi.'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-sync-quarantine-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        (self.vault / 'notlar').mkdir()
        (self.vault / 'notlar/genel.md').write_bytes(b'Genel not.\n')
        (self.vault / self.PRIVATE).write_bytes(b'---\nvisibility: private\n---\nGizli not.\n')
        self.engine = beyin_v3_sync.SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.engine.sync()
        self.engine.receipt('synthetic-general', 'Zirkongenel karar kaydi.', ['notlar/genel.md'], 'manual')
        self.engine.receipt('synthetic-private', self.SECRET, [self.PRIVATE], 'manual')
        self.assertNotIn(self.SECRET, self.receipt_summaries())

    def receipt_summaries(self):
        with closing(sqlite3.connect(str(self.state / 'memory.sqlite3'))) as db:
            latest = [event['summary'] for _, event in beyin_v3_projections.latest_receipts(db, self.vault)]
            recap = [item['summary'] for item in beyin_v3_projections.recent_receipts(db, vault=self.vault)['items']]
        views = [path.read_text(encoding='utf-8') for path in self.vault.rglob('*.md') if 'receipts' not in path.parts]
        return '\n'.join(latest + recap + views)

    def test_duplicate_id_keeps_private_receipts_withheld(self):
        victim = 'md-' + hashlib.sha256(self.PRIVATE.encode()).hexdigest()[:24]
        (self.vault / 'inbox-planted.md').write_bytes(f'---\nid: {victim}\n---\nzararsiz not\n'.encode())
        result = self.engine.sync()
        self.assertEqual({w['source'] for w in result['warnings'] if w.get('kind') == 'duplicate_id' and w['id'] == victim},
                         {self.PRIVATE, 'inbox-planted.md'})
        self.assertTrue({self.PRIVATE, 'inbox-planted.md'} <= self.engine.unreadable_sources)
        self.assertNotIn(self.SECRET, self.receipt_summaries())

    def test_id_owned_by_another_record_keeps_private_receipts_withheld(self):
        victim = 'md-' + hashlib.sha256(self.PRIVATE.encode()).hexdigest()[:24]
        # A record no Markdown source owns (ingest, capture) takes the private note's id while
        # the note is out of the index for a moment.
        (self.vault / self.PRIVATE).rename(self.vault / 'notlar/gizli.md.bak')
        self.engine.sync()
        foreign = beyin_v3._json(dict(id=victim, revision=1, source='notlar/genel.md', text='baska kayit', kind='note'))
        with self.engine.store._connect() as db:
            db.execute('INSERT INTO records VALUES (?,?)', (victim, foreign))
        (self.vault / 'notlar/gizli.md.bak').rename(self.vault / self.PRIVATE)
        result = self.engine.sync()
        self.assertIn({'id': victim, 'reason': 'id already owned by another record'}, result['conflicts'])
        self.assertIn(self.PRIVATE, self.engine.unreadable_sources)
        self.assertNotIn(self.SECRET, self.receipt_summaries())


class RefusedPrivacyPathTest(unittest.TestCase):
    TITLES = ('Terapi Gizlideger', 'Terapi Ozeldeger', 'Terapi Liste', 'Terapi Icgizli')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-sync-refused-privacy-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        for relative, content in {
            'notes/Terapi Gizlideger.md': '---\nvisibility: gizli\n---\nZirkon seans.\n',
            'notes/Terapi Ozeldeger.md': '---\nvisibility: özel\n---\nZirkon seans.\n',
            'notes/Terapi Liste.md': '---\nvisibility: [private]\n---\nZirkon seans.\n',
            'notes/Terapi Icgizli.md': '---\nmetadata:\n  visibility: private\n---\nZirkon seans.\n',
            'notes/broken.md': '---\ninvalid: [\n---\nZirkon kirik.\n',
            'notes/open.md': 'Zirkon acik not.\n',
        }.items():
            path = self.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode('utf-8'))

    def cli(self, *args):
        proc = subprocess.run(
            [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault), '--state', str(self.state),
             *args], capture_output=True, text=True, encoding='utf-8', timeout=300, env=inherited_env())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc

    def test_only_sync_names_a_note_whose_privacy_value_was_refused(self):
        synced = json.loads(self.cli('sync').stdout)
        self.assertEqual(synced['status'], 'degraded')
        named = {w['source'] for w in synced['warnings']}
        self.assertTrue({f'notes/{title}.md' for title in self.TITLES} <= named, synced['warnings'])
        for label, args in (('context', ('context', 'tamamen alakasiz sorgu')), ('recap', ('recap', '--days', '7'))):
            proc = self.cli(*args)
            for title in self.TITLES:
                self.assertNotIn(title, proc.stdout + proc.stderr, label)
            source_sync = json.loads(proc.stdout)['source_sync']
            # Still counted and still actionable; only the path is held back.
            sources = [w.get('source') for w in source_sync['warnings']]
            self.assertEqual(sources.count(None), len(self.TITLES), (label, source_sync))
            self.assertIn('notes/broken.md', sources, label)
        withheld, _ = beyin_v3.agent_sync_warnings(synced['warnings'])
        self.assertEqual(len(withheld), len(synced['warnings']))


class OlderEngineBesideTest(unittest.TestCase):
    """An interrupted update or a rollback can leave these modules beside an engine without
    load_json; importing them must not fail, and a deep file still fails as malformed JSON.
    The sync module needs newer names of the engine anyway, so it is not one of them."""

    def test_modules_import_and_keep_their_bounds_beside_an_engine_without_the_new_names(self):
        with tempfile.TemporaryDirectory(prefix='beyin-older-engine-') as tmp:
            scripts = Path(tmp) / 'scripts'
            scripts.mkdir()
            source = ROOT / 'template/.claude/scripts'
            for path in source.glob('beyin_v3*.py'):
                (scripts / path.name).write_bytes(path.read_bytes())
            engine = (scripts / 'beyin_v3.py').read_text(encoding='utf-8')
            self.assertEqual(engine.count('\ndef load_json('), 1)
            engine = engine.replace('\ndef load_json(', '\ndef _older_load_json(')
            (scripts / 'beyin_v3.py').write_text(engine, encoding='utf-8')
            probe = (
                'import json, sys\n'
                'sys.path.insert(0, sys.argv[1])\n'
                'import beyin_v3\n'
                'assert not hasattr(beyin_v3, "load_json")\n'
                'import beyin_v3_projections, beyin_v3_workspaces, beyin_v3_projects\n'
                'deep = "[" * 400000\n'
                'for module in (beyin_v3_projections, beyin_v3_workspaces):\n'
                '    try:\n'
                '        module.load_json(deep)\n'
                '    except json.JSONDecodeError:\n'
                '        print(module.__name__)\n')
            proc = subprocess.run([sys.executable, '-c', probe, str(scripts)], capture_output=True, text=True,
                                  env=inherited_env(), timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.split(), ['beyin_v3_projections', 'beyin_v3_workspaces'])


if __name__ == '__main__':
    unittest.main()
