#!/usr/bin/env python3
"""Sync's per-source boundary: one hostile or oversized note costs only itself; synthetic local fixtures only.

A note the user did not write (a synced device, a shared vault, a captured page, an agent that
followed injected text) must not stop the index for every other note, and must not open what the
privacy gates keep closed:
- deeply nested frontmatter, a lone surrogate escape and an oversized file each become a warning
  that names the source, while every other note is still indexed;
- a note that copies a private note's record id quarantines both, and the receipts that describe
  the private note stay withheld;
- a note the user tried to hide with a visibility value the engine does not know keeps its path
  (in Obsidian, its title) out of the outputs agents read; `sync`, where the user fixes it, names it.
"""
from contextlib import closing
import hashlib
import importlib.util
import json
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

DEEP = 100000  # past the JSON decoder's nesting limit on every supported Python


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
        self.assertIn({'id': victim, 'reason': 'duplicate source id; all copies quarantined'}, result['conflicts'])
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


if __name__ == '__main__':
    unittest.main()
