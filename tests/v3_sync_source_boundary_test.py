#!/usr/bin/env python3
"""One hostile, oversized or half-written source costs only itself; synthetic local fixtures only.

A note the user did not write (a synced device, a shared vault, a captured page) must not stop the index for
every other note, and must not open what the privacy gates keep closed. A write that died halfway never comes
back over what the person did afterwards.
"""
from contextlib import closing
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
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))

import beyin_v3  # noqa: E402
import beyin_v3_homepages  # noqa: E402
import beyin_v3_note_metadata  # noqa: E402
import beyin_v3_projections  # noqa: E402
import beyin_v3_sync  # noqa: E402
from v3_in_process import run_here  # noqa: E402
from v3_package_helpers import inherited_env  # noqa: E402

CLI = ROOT / 'scripts/beyin_v3.py'
# Past the JSON decoder's nesting limit on every supported Python: from 3.14 it follows the C stack
# size, and Python 3.15 on macOS decodes about 130,000 levels.
DEEP = 400000


def nested(depth):
    return '[' * depth + ']' * depth


def load_entry():
    spec = importlib.util.spec_from_file_location('beyin_entry_source_boundary', ROOT / 'scripts/beyin_entry.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BoundaryCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-sync-source-boundary-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.write('notes/ok.md', '# Zirkon\n\nZirkon toplantisi persembe.\n')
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

    def rows(self, query):
        with closing(sqlite3.connect(str(self.state / 'memory.sqlite3'))) as db:
            return [row[0] for row in db.execute(query)]

    def cli(self, *args, returncode=0, process=False):
        args = ['--vault', str(self.vault), '--state', str(self.state), *args]
        if process:
            result = subprocess.run([sys.executable, str(CLI), *args], capture_output=True, timeout=600,
                                    env=inherited_env())
        else:
            result = run_here(CLI, args, cwd=self.root, env=inherited_env())
        out, err = result.stdout.decode('utf-8'), result.stderr.decode('utf-8')
        self.assertNotIn('RecursionError', out + err, args)
        self.assertEqual(result.returncode, returncode, (args, out[-400:], err[-400:]))
        return out, err

    def assert_only_these_refused(self, result, refused, reason):
        self.assertEqual(result['status'], 'degraded', result)
        named = {w['source']: w['reason'] for w in result['warnings'] if w.get('source') in refused}
        self.assertEqual(set(named), set(refused), result['warnings'])
        for source in refused:
            self.assertIn(reason, named[source])
            # doctor --human, where the user learns which note to fix, says it in plain Turkish.
            self.assertNotEqual(load_entry().unreadable_note_reason(named[source]), named[source])
        self.assertIn('notes/ok.md', self.indexed_sources())
        self.assertTrue(self.indexed_sources().isdisjoint(refused))


class RefusedSourceTest(BoundaryCase):
    def test_deeply_nested_frontmatter_is_one_source_warning(self):
        self.write('notes/deep-yaml.md', '---\ntitle: ' + '[' * DEEP + '\n---\nicerik\n')
        self.write('notes/deep-json.md', '---\n{"x": ' + nested(DEEP) + '}\n---\nicerik\n')
        # A receipt source from another device goes through the receipt scan, not the note scan.
        receipt = 'receipts/' + hashlib.sha256(b'synthetic-deep').hexdigest() + '.md'
        self.write(receipt, '---\n{"kind": "receipt", "refs": ' + nested(DEEP) + '}\n---\nozet\n')
        result = self.engine.sync()
        self.assert_only_these_refused(result, {'notes/deep-yaml.md', 'notes/deep-json.md'}, 'nested too deeply')
        self.assertIn(receipt, {w.get('source') for w in result['warnings']})
        self.assertLessEqual({'notes/deep-yaml.md', 'notes/deep-json.md'}, self.engine.unreadable_sources)

    def test_lone_surrogate_escape_is_one_source_warning(self):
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

    def test_an_oversized_new_file_is_rejected_before_writing(self):
        task = {'id': 'large', 'status': 'active', 'title': 'Large', 'owner': 'user'}
        for limit, source, create in (
                (7, 'notes/new.md', lambda source: self.engine.note_edit(
                    {'source': source, 'expected_sha256': None, 'content': 'şşşş'})),
                (64, 'tasks/large.md', lambda source: self.engine.task_create(source, 'ç' * 40, task))):
            with self.subTest(source=source), mock.patch.object(beyin_v3_sync, 'SOURCE_MAX_BYTES', limit):
                with self.assertRaisesRegex(ValueError, 'source too large'):
                    create(source)
                self.assertFalse((self.vault / source).exists())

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
        big = self.vault / 'notes/zeros.md'
        with big.open('wb') as handle:  # sparse where the file system allows it
            handle.write(b'# x\n')
            handle.truncate(beyin_v3_sync.SOURCE_MAX_BYTES + 1)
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

    def test_a_record_sqlite_cannot_store_is_one_source_warning_and_retires_its_older_copy(self):
        self.write('notes/long.md', '# Uzun\n\nZirkonacik ilk surum.\n')
        self.engine.sync()
        self.assertIn('notes/long.md', self.indexed_sources())
        # The note grows and is marked private; the copy indexed before must not keep serving.
        long = '# Uzun\n\n' + 'zirkon uzun satir\n' * 20000
        self.write('notes/long.md', '---\nvisibility: private\n---\n' + long)
        self.write('notes/long-new.md', long)
        connect = sqlite3.connect

        def limited(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 200_000)
            return db

        with mock.patch.object(beyin_v3.sqlite3, 'connect', limited):
            result = self.engine.sync()
        self.assert_only_these_refused(result, {'notes/long.md', 'notes/long-new.md'}, 'too large')
        self.assertFalse([p for p in self.rows('SELECT payload FROM records') if 'Zirkonacik' in p])
        # Once SQLite can hold it again the note comes back with its current metadata.
        self.engine.sync()
        self.assertIn('notes/long.md', self.indexed_sources())

    def test_a_revision_sqlite_cannot_store_is_one_source_warning(self):
        self.write('notes/rev63.md', '---\nrevision: 9223372036854775808\n---\nicerik\n')
        self.write('notes/rev-near.md', '---\nrevision: 9223372036854775807\n---\nicerik\n')
        result = self.engine.sync()
        # The second one fits SQLite today, but the next edit adds one and would not.
        self.assert_only_these_refused(result, {'notes/rev63.md', 'notes/rev-near.md'}, 'positive revision required')
        # The same bound holds for records that do not come from Markdown.
        with self.assertRaisesRegex(ValueError, 'positive revision required'):
            self.engine.store.ingest(dict(id='rev', kind='note', text='x', source='notes/ok.md', revision=2 ** 63))
        # An ordinary large revision still indexes.
        self.write('notes/rev-ok.md', '---\nrevision: 123456789\n---\nicerik\n')
        self.engine.sync()
        self.assertIn('notes/rev-ok.md', self.indexed_sources())

    def test_homepage_binding_nested_too_deeply_only_gates_that_page(self):
        deep = '<!-- beyin-field:{"a":' + nested(DEEP) + '} -->x<!-- /beyin-field -->\n'
        # A plain note: the scan never parses its body, only the homepage projection does.
        self.write('notes/page.md', 'sayfa\n' + deep)
        # A homepage the refresh pass re-reads after the index is written.
        self.write('notes/home.md', '---\n{"workspace_homepage": true}\n---\n# Ev\n\n' + deep)
        result = self.engine.sync()
        self.assertEqual(result['status'], 'degraded', result)
        # The refresh pass reports the page it could not read instead of stopping sync.
        self.assertIn({'homepage': 'notes/home.md', 'reason': 'homepage binding nested too deeply'},
                      result['workspace_homepages']['warnings'])
        self.assertTrue({'notes/ok.md', 'notes/page.md', 'notes/home.md'} <= self.indexed_sources())
        payloads = [json.loads(payload) for payload in self.rows('SELECT payload FROM records')]
        for source in ('notes/page.md', 'notes/home.md'):
            page = next(record for record in payloads if record['source'] == source)
            # Gated like every other malformed binding: never trusted, never sent remote.
            self.assertIs(page.get('trusted'), False, page)
            self.assertIs(page.get('remote_allowed'), False, page)
        self.assertEqual(self.engine.sync()['status'], result['status'])

    def test_a_reader_recursion_in_the_homepage_refresh_does_not_stop_sync(self):
        self.write('notes/home.md', '---\nworkspace_homepage: true\n---\n# Calisma alani\n')
        with mock.patch.object(beyin_v3_homepages, 'reconcile', side_effect=RecursionError('maximum depth')):
            result = self.engine.sync()
        self.assertEqual(result['status'], 'degraded', result)
        self.assertEqual(result['workspace_homepages']['warnings'], [{'reason': 'homepage data nested too deeply'}])
        self.assertIn('notes/ok.md', self.indexed_sources())


class NestingBoundTest(BoundaryCase):
    """Whether json.loads raises depends on how deep the caller's stack already is. A note just below that
    line was stored, then broke every reader that decodes it from a deeper stack. The bound is fixed instead."""

    def test_frontmatter_nested_past_the_bound_is_refused_and_readers_keep_working(self):
        # A legitimate workspace homepage makes sync's own refresh pass re-read the index.
        self.write('notes/home.md', '---\nworkspace_homepage: true\n---\n# Calisma alani\n')
        self.write('notes/shallow.md', '---\n{"x": ' + nested(40) + '}\n---\nsiradan not\n')
        # Readers that walk facts recursively, at a depth python3.14's decoder accepts.
        refused = {'notes/facts.md'}
        self.write('notes/facts.md', '---\n{"facts": {"a": %s}}\n---\nZirkon olgu.\n' % nested(3000))
        # Every depth around the decoder's limit on python3.11, whatever the caller's stack.
        for depth in list(range(900, 1000)) + [65, 200, 3000]:
            refused.add(f'notes/gelen/n{depth}.md')
            self.write(f'notes/gelen/n{depth}.md', '---\n{"x": %s}\n---\nsiradan not\n' % nested(depth))
        synced = json.loads(self.cli('sync', process=True)[0])
        named = {w['source']: w['reason'] for w in synced['warnings'] if w.get('source') in refused}
        self.assertEqual(set(named), refused, synced['warnings'])
        for reason in named.values():
            self.assertIn('nested too deeply', reason)
        self.write('notes/new.md', '# Yeni not\n\nZirkon yeni karar: toplanti iptal.\n')
        self.assertIn('notes/new.md', self.cli('context', 'Zirkon yeni karar', process=True)[0])
        self.cli('audit')
        self.cli('context', 'Zirkon olgu')
        sources = self.indexed_sources()
        self.assertTrue({'notes/ok.md', 'notes/home.md', 'notes/shallow.md', 'notes/new.md'} <= sources)
        self.assertTrue(sources.isdisjoint(refused))

    def test_the_bound_holds_for_records_that_do_not_come_from_markdown(self):
        self.engine.sync()
        # The record is level 1 and facts level 2: lists nested bound-1 deep inside facts pass it by one.
        value = []
        for _ in range(beyin_v3.MAX_RECORD_DEPTH - 2):
            value = [value]
        loop = []
        loop.append(loop)  # never written by a parser; the walk still ends
        record = dict(id='synthetic', kind='note', text='x', source='notes/ok.md')
        for deep in (value, loop):
            with self.assertRaisesRegex(ValueError, 'nested too deeply'):
                self.engine.store.ingest(dict(record, facts={'a': deep}))
        # One level less is a normal record.
        self.engine.store.ingest(dict(record, facts={'a': value[0]}))
        # note_create refuses what sync would refuse before it writes anything.
        for metadata, reason in (({'facts': {'a': value}}, 'nested too deeply'),
                                 ({'revision': 2 ** 53 + 5}, 'positive revision required')):
            with self.assertRaisesRegex(ValueError, reason):
                self.engine.note_create('notes/created.md', 'Zirkon yeni.', metadata)
            self.assertFalse((self.vault / 'notes/created.md').exists())
        self.engine.note_create('notes/created.md', 'Zirkon yeni.', {'facts': {'a': value[0]}})
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def test_a_deeply_nested_project_scopes_file_fails_closed_like_any_malformed_one(self):
        outputs = []
        for content in ('{"folders": ', '{"folders": ' + nested(DEEP) + '}'):
            self.write('.beyin-projects.json', content)
            for module in (beyin_v3, importlib.import_module('beyin_v3_projects')):
                with self.assertRaisesRegex(ValueError, 'invalid project scopes file'):
                    module.read_project_scopes(self.vault)
            self.cli('sync')
            out, err = self.cli('context', 'Zirkon toplantisi', returncode=1)
            error = json.loads(err)
            self.assertIn('.beyin-projects.json geçerli JSON değil', error.pop('hint'))  # only the position differs
            outputs.append((out, error))
        self.assertIn('invalid project scopes file', outputs[1][1]['message'])
        self.assertEqual(outputs[0], outputs[1])


class DeepVaultJsonFileTest(BoundaryCase):
    """Sync, context and doctor also decode small JSON files of the vault itself. Nested past the decoder's
    limit, each one fails like any malformed file: for itself alone, never with a RecursionError."""

    def setUp(self):
        super().setUp()
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def sync_names(self, planted, reason):
        self.write('notes/new.md', 'Zirkon yeni not.\n')
        result = self.engine.sync()
        self.assertEqual(result['status'], 'degraded', result)
        named = {w['source']: w['reason'] for w in result['warnings'] if w.get('source') in planted}
        self.assertEqual(set(named), set(planted), result['warnings'])
        for text in named.values():
            self.assertIn(reason, text)
        self.assertIn('notes/new.md', self.indexed_sources())

    def test_the_shared_loader_turns_deep_nesting_into_malformed_json(self):
        for text in (nested(DEEP), '{"a":' * DEEP + '1' + '}' * DEEP):
            with self.assertRaisesRegex(json.JSONDecodeError, 'nested too deeply'):
                beyin_v3.load_json(text)
            with self.assertRaises(ValueError):
                beyin_v3.load_json(text.encode('utf-8'))
        self.assertEqual(beyin_v3.load_json('[[1]]'), [[1]])

    def test_a_deep_receipt_view_provenance_sidecar_is_one_warning(self):
        # Each sidecar stays under the reader's 64 KiB cap.
        planted = {'daily/.archive/2026-12-10.md.provenance.json': nested(30000),
                   'knowledge/v3/.archive/x.md.provenance.json': nested(2040)}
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
        self.write(marker, nested(2048))  # the reader's 4096-byte cap
        self.sync_names({marker}, 'receipt quarantine provenance unavailable')
        # An unreadable marker keeps its receipt closed.
        self.assertIn(event_id, self.rows('SELECT id FROM receipt_view_receipts'))

    def test_deep_vault_settings_files_fail_like_malformed_ones(self):
        import beyin_v3_exclusions
        import beyin_v3_workspaces
        scopes = 'invalid project scopes file'
        readers = (
            ('.beyin-workspaces.json', beyin_v3_workspaces._read_registry, 'invalid workspace registry'),
            ('.beyin-projects.json', beyin_v3.read_project_scopes, scopes),
            ('.beyin-projects.json', beyin_v3_workspaces._read_scopes, scopes),
            ('knowledge/v3/query-aliases.json', beyin_v3._dictation_aliases,
             r'\(char \d+\)|dictation aliases'),  # its JSONDecodeError or its shape error
            ('.beyin-exclusions.json', beyin_v3_exclusions.read_exclusions, 'is not valid JSON'),
        )
        for relative, read, reason in readers:
            # query-aliases.json has a 64 KiB cap: there 60 KB, past python3.11's nesting limit.
            depth = 30000 if relative.endswith('query-aliases.json') else DEEP
            for content in ('[[[ kirik', nested(depth)):
                self.write(relative, content)
                with self.assertRaisesRegex(ValueError, reason, msg=(relative, content[:8])):
                    read(self.vault)
            (self.vault / relative).unlink()
        # doctor reads the exclusions file too and reports it instead of stopping.
        self.write('.beyin-exclusions.json', nested(DEEP))
        self.cli('doctor')


class NonUtf8NameTest(BoundaryCase):
    """A file name that is not UTF-8 (an unzip of a Windows archive, a Latin-1 checkout on Linux)
    reaches Python as surrogate escapes, which SQLite cannot store: one such name must not stop sync."""

    def setUp(self):
        super().setUp()
        self.engine.sync()
        self.write('notes/new.md', 'Zirkon yeni not.\n')

    def check(self, result, expected):
        self.assertEqual(result['status'], 'degraded', result)
        named = {w['source']: w['reason'] for w in result['warnings'] if 'UTF-8' in w.get('reason', '')}
        self.assertEqual(set(named), expected, result['warnings'])
        # The report, the stored unreadable list and every stored row stay encodable.
        json.dumps(result, ensure_ascii=False).encode('utf-8')
        for source in self.engine.unreadable_sources:
            source.encode('utf-8')
        self.assertIn('notes/new.md', self.indexed_sources())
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
        self.check(self.engine.sync(), {'notes/caf\\xe9.md', 'notes/klas\\xf6r'})


class QuarantinedPrivateIdTest(BoundaryCase):
    """Another record under the id of a private note must not open the receipts about that note."""
    PRIVATE = 'notlar/gizli.md'
    SECRET = 'Zirkongizli ayrinti kaydi.'
    VICTIM = 'md-' + hashlib.sha256(PRIVATE.encode()).hexdigest()[:24]

    def setUp(self):
        super().setUp()
        self.write('notlar/genel.md', 'Genel not.\n')
        self.write(self.PRIVATE, '---\nvisibility: private\n---\nGizli not.\n')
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
        self.write('inbox-planted.md', f'---\nid: {self.VICTIM}\n---\nzararsiz not\n')
        named = {w['source'] for w in self.engine.sync()['warnings']
                 if w.get('kind') == 'duplicate_id' and w['id'] == self.VICTIM}
        self.assertEqual(named, {self.PRIVATE, 'inbox-planted.md'})
        self.assertLessEqual(named, self.engine.unreadable_sources)
        self.assertNotIn(self.SECRET, self.receipt_summaries())

    def test_id_owned_by_another_record_keeps_private_receipts_withheld(self):
        # A record no Markdown source owns (ingest, capture) takes the private note's id while
        # the note is out of the index for a moment.
        aside = self.vault / 'notlar/gizli.md.bak'
        (self.vault / self.PRIVATE).rename(aside)
        self.engine.sync()
        foreign = dict(id=self.VICTIM, revision=1, source='notlar/genel.md', text='baska kayit', kind='note')
        with self.engine.store._connect() as db:
            db.execute('INSERT INTO records VALUES (?,?)', (self.VICTIM, beyin_v3._json(foreign)))
        aside.rename(self.vault / self.PRIVATE)
        self.assertIn({'id': self.VICTIM, 'reason': 'id already owned by another record'},
                      self.engine.sync()['conflicts'])
        self.assertIn(self.PRIVATE, self.engine.unreadable_sources)
        self.assertNotIn(self.SECRET, self.receipt_summaries())


class RefusedPrivacyPathTest(BoundaryCase):
    """A note the user tried to hide with an unknown value: its path, in Obsidian its title, is for sync alone."""
    REFUSED = {'Terapi Gizlideger': 'visibility: gizli', 'Terapi Ozeldeger': 'visibility: özel',
               'Terapi Liste': 'visibility: [private]', 'Terapi Icgizli': 'metadata:\n  visibility: private'}

    def test_only_sync_names_a_note_whose_privacy_value_was_refused(self):
        for title, header in self.REFUSED.items():
            self.write(f'notes/{title}.md', f'---\n{header}\n---\nZirkon seans.\n')
        self.write('notes/broken.md', '---\ninvalid: [\n---\nZirkon kirik.\n')
        synced = json.loads(self.cli('sync')[0])
        self.assertEqual(synced['status'], 'degraded')
        named = {w['source'] for w in synced['warnings']}
        self.assertTrue({f'notes/{title}.md' for title in self.REFUSED} <= named, synced['warnings'])
        for args in (('context', 'tamamen alakasiz sorgu'), ('recap', '--days', '7')):
            with self.subTest(args[0]):
                out, err = self.cli(*args)
                for title in self.REFUSED:
                    self.assertNotIn(title, out + err)
                # Still counted and still actionable; only the path is held back.
                sources = [w.get('source') for w in json.loads(out)['source_sync']['warnings']]
                self.assertEqual(sources.count(None), len(self.REFUSED), sources)
                self.assertIn('notes/broken.md', sources)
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


# The writer is killed in the sync that follows its journaled rename, where a timeout lands.
CHILD = r'''
import json, os, sys
sys.path.insert(0, sys.argv[1])
from beyin_v3_sync import SyncEngine
engine = SyncEngine(sys.argv[2], sys.argv[3])
real_sync = engine.sync
def dying_sync(*args, **kwargs):
    if any(engine.journal.glob('*.json')):
        os._exit(137)
    return real_sync(*args, **kwargs)
engine.sync = dying_sync
op = json.loads(sys.argv[4])
if op['kind'] == 'note':
    engine.note_create(op['source'], 'Draft the agent wrote; the person removes it.\n', {})
elif op['kind'] == 'task-create':
    engine.task_create(op['source'], 'Ship the synthetic build.',
                       {'id': 'synthetic-task', 'title': 'Ship', 'owner': 'Synthetic Owner', 'status': 'active'})
elif op['kind'] == 'task-update':
    engine.update_task('synthetic-task', op['revision'], {'status': 'done'})
else:
    engine.receipt('synthetic-event', 'Synthetic work reviewed.', ['notes/ref.md'], 'codex')
'''

# A recovery sync replays a journaled write and is killed before it commits.
RECOVERING_CHILD = r'''
import os, sys
sys.path.insert(0, sys.argv[1])
from beyin_v3_sync import SyncEngine
engine = SyncEngine(sys.argv[2], sys.argv[3])
real_recover = engine._recover
def dying_recover(*args, **kwargs):
    real_recover(*args, **kwargs)
    os._exit(137)
engine._recover = dying_recover
engine.sync()
'''


class PublishedIntentTest(BoundaryCase):
    """A write that reached its file is not replayed over the person's later undo; one that did not is finished."""

    def setUp(self):
        super().setUp()
        self.write('notes/ref.md', 'Synthetic reference note.\n')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def entries(self):
        return list(self.engine.journal.glob('*.json'))

    def child(self, code, *args):
        child = subprocess.run([sys.executable, '-c', code, str(SCRIPTS), str(self.vault), str(self.state), *args],
                               capture_output=True, text=True, timeout=300,
                               env=inherited_env(PYTHONDONTWRITEBYTECODE='1', BEYIN_V3_NO_SPAWN='1'))
        self.assertEqual(child.returncode, 137, child.stdout + child.stderr)
        entry, = self.entries()
        return entry

    def killed(self, **op):
        """(journal entry, intent, written file) of a writer that died after its rename."""
        entry = self.child(CHILD, json.dumps(op))
        intent = json.loads(entry.read_text(encoding='utf-8'))
        path = self.vault / intent['source']
        self.assertTrue(path.exists())
        return entry, intent, path

    def task(self):
        path = self.vault / 'tasks/t1.md'
        created = self.engine.task_create('tasks/t1.md', 'Ship the synthetic build.', {
            'id': 'synthetic-task', 'title': 'Ship', 'owner': 'Synthetic Owner', 'status': 'active'})
        return path, created['revision'], path.read_bytes()

    def killed_recovery(self):
        """A task update whose rename fails, then a sync that replays it and dies before it commits."""
        path, revision, before = self.task()
        original = os.replace

        def refused(src, dst):
            if Path(dst).resolve() == path.resolve():
                raise PermissionError(13, 'synthetic sharing violation', str(dst))
            return original(src, dst)

        with mock.patch.object(os, 'replace', side_effect=refused):
            with self.assertRaises(PermissionError):
                self.engine.update_task('synthetic-task', revision, {'status': 'done'})
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(len(self.entries()), 1)
        entry = self.child(RECOVERING_CHILD)
        self.assertIn('"status": "done"', path.read_text(encoding='utf-8'))
        return entry, path, before

    def assert_undo_kept(self, path, undone, entry):
        reported = len(list(self.engine.journal.glob('*.diverged')))
        for again in (False, True):
            result = self.engine.sync()
            self.assertEqual(path.read_bytes() if path.exists() else None, undone)
            # The abandoned intent is reported once and kept for inspection, outside the replay glob.
            source = path.relative_to(self.vault).as_posix()
            self.assertEqual(any(item.get('source') == source for item in result['conflicts']), not again, result)
            self.assertEqual(self.entries(), [])
            self.assertEqual(len(list(self.engine.journal.glob('*.diverged'))), reported + 1)
        self.assertEqual(result['status'], 'succeeded', result)

    def assert_completes_quietly(self, path):
        written = path.read_bytes()
        result = self.engine.sync()
        self.assertEqual((result['status'], result['conflicts']), ('succeeded', []))
        self.assertEqual(path.read_bytes(), written)
        self.assertEqual(list(self.engine.journal.iterdir()), [])

    def test_what_a_killed_writer_left_and_the_person_undid_stays_undone(self):
        for op in (dict(kind='note', source='notes/agent-draft.md'), dict(kind='task-create', source='tasks/t2.md'),
                   dict(kind='receipt')):
            with self.subTest(**op):
                entry, _, path = self.killed(**op)
                path.unlink()
                self.assert_undo_kept(path, None, entry)
        path, revision, before = self.task()
        entry, _, _ = self.killed(kind='task-update', revision=revision)
        self.assertNotEqual(path.read_bytes(), before)
        path.write_bytes(before)
        self.assert_undo_kept(path, before, entry)

    def test_a_published_write_without_undo_completes_quietly(self):
        _, intent, path = self.killed(kind='note', source='notes/agent-draft.md')
        # After a rollback the previous engine replays an entry whose source equals old_hash.
        # A published entry must name the published bytes there, never the bytes it replaced.
        self.assertEqual(intent['old_hash'], beyin_v3_sync._hash(path.read_bytes()))
        self.assertEqual(intent['old_hash'], beyin_v3_sync._hash(intent['content']))
        self.assert_completes_quietly(path)
        _, intent, path = self.killed(kind='receipt')
        self.assert_completes_quietly(path)
        self.assertEqual(self.rows('SELECT id FROM receipts'), [intent['event']['event_id']])

    def test_undo_after_a_killed_recovery_replay_is_not_rewritten(self):
        # The replay inside a recovery sync is a publication too.
        entry, path, before = self.killed_recovery()
        path.write_bytes(before)
        self.assert_undo_kept(path, before, entry)

    def test_killed_recovery_replay_without_undo_completes_quietly(self):
        _, path, _ = self.killed_recovery()
        self.assert_completes_quietly(path)

    def test_renamed_ref_does_not_strand_a_published_receipt(self):
        _, intent, path = self.killed(kind='receipt')
        (self.vault / 'notes/ref.md').rename(self.vault / 'notes/moved.md')
        for _ in range(2):
            self.assert_completes_quietly(path)
        self.assertEqual([json.loads(row) for row in self.rows('SELECT payload FROM receipts')], [intent['event']])
        with self.engine.store._connect() as db:
            # Missing refs stay withheld.
            self.assertEqual(list(beyin_v3_projections.latest_receipts(db, self.vault)), [])
        with self.assertRaises(ValueError):
            self.engine.receipt('new-event', 'Not a historical ref.', ['notes/ref.md'], 'codex')

    def test_recovery_keeps_a_receipt_journal_whose_refs_disagree_with_the_source(self):
        entry, intent, source = self.killed(kind='receipt')
        original, expected = source.read_bytes(), intent['event'].copy()
        for ref in ('notes/never.md', '../outside.md'):
            intent['event']['refs'] = [ref]
            entry.write_text(json.dumps(intent), encoding='utf-8')
            for full in (False, True):
                with self.subTest(ref=ref, full=full):
                    result = self.engine.sync(full=full)
                    self.assertEqual(result['status'], 'conflict')
                    self.assertTrue(entry.exists())
                    self.assertTrue(any(item.get('journal') == entry.name for item in result['conflicts']))
                    self.assertEqual(source.read_bytes(), original)
                    rows = self.rows('SELECT payload FROM receipts')
                    self.assertEqual([json.loads(row) for row in rows], [expected])

    def test_recovery_does_not_publish_a_receipt_with_inconsistent_journal_refs(self):
        original = beyin_v3_note_metadata.publish_new

        def interrupted(src, dst):
            if Path(dst).parent.resolve() == (self.vault / 'receipts').resolve():
                raise OSError('synthetic interrupted receipt')
            return original(src, dst)

        with mock.patch.object(beyin_v3_note_metadata, 'publish_new', side_effect=interrupted):
            with self.assertRaisesRegex(OSError, 'synthetic interrupted receipt'):
                self.engine.receipt('synthetic-event', 'Reviewed.', ['notes/ref.md'], 'codex')
        entry, = self.engine.journal.glob('*.json')
        intent = json.loads(entry.read_text(encoding='utf-8'))
        intent['event']['refs'] = ['notes/never.md']
        entry.write_text(json.dumps(intent), encoding='utf-8')
        source = self.vault / intent['source']
        self.assertFalse(source.exists())

        self.assertEqual(self.engine.sync()['status'], 'conflict')
        self.assertFalse(source.exists())
        self.assertTrue(entry.exists())
        self.assertEqual(self.rows('SELECT id FROM receipts'), [])


if __name__ == '__main__':
    unittest.main()
