#!/usr/bin/env python3
"""Root-only index exclusions: a top-level directory name kept out of the index (#1367).

An agent that leaves a copy of a task note under the vault root's `tmp/` folder can
quarantine the real task, because the copy carries the same task identity. The existing
`excluded_dirs` list matches a bare name at any depth, so `tmp` there also drops every
`tmp` folder below the root. This list names a directory of the vault root only.

Synthetic local fixtures only.
"""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env, install

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'

# The engine and its index module are imported by their real names: the engine reads
# the exclusion list through `from beyin_v3_index import ...`, so a copy loaded under
# another name would read a different module than the one the test writes.
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_index as index_settings
from beyin_v3_sync import SyncEngine


class RootExclusionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='beyin-root-exclude-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'runtime'
        self.state.mkdir()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(self.engine.store, 'close', lambda: None)())

    def note(self, relative, body='Nebula calibration note.\n'):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode('utf-8'))
        return path

    def sources(self):
        with self.engine.store._connect() as db:
            return sorted(row[0] for row in db.execute('SELECT source FROM markdown_sources'))

    def test_root_only_name_keeps_the_top_level_folder_out(self):
        self.note('tmp/gorev-kopyasi.md')
        self.note('notlar/gercek.md')
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.sources(), ['notlar/gercek.md'])

    def test_root_only_name_leaves_the_same_name_below_the_root(self):
        self.note('notlar/gercek.md')
        self.note('proje/tmp/derin-not.md')
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.sources(), ['notlar/gercek.md', 'proje/tmp/derin-not.md'])

    def test_without_the_list_the_root_folder_is_indexed(self):
        self.note('tmp/gorev-kopyasi.md')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.sources(), ['tmp/gorev-kopyasi.md'])

    def test_the_two_lists_are_independent(self):
        self.note('tmp/kok-kopyasi.md')
        self.note('notlar/tmp/derin-kopya.md')
        index_settings.save(self.state, self.vault, add=('notlar',), root_add=('tmp',))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.sources(), [])

    def test_a_root_only_name_covers_the_notes_under_that_folder(self):
        # The root-only list covers the top-level directory and everything under it.
        self.note('notlar/gercek.md')
        index_settings.save(self.state, self.vault, root_add=('notlar',))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.sources(), [])

    def test_the_written_file_keeps_the_old_shape_when_no_root_name_is_listed(self):
        index_settings.save(self.state, self.vault, add=('Wallet',))
        document = json.loads((self.state / 'index.json').read_text(encoding='utf-8'))
        self.assertEqual(document, {'schema': 1, 'excluded_dirs': ['Wallet']})

    def test_the_written_file_carries_the_root_names_when_there_are_some(self):
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        document = json.loads((self.state / 'index.json').read_text(encoding='utf-8'))
        self.assertEqual(document, {'schema': 1, 'excluded_dirs': [], 'root_excluded_dirs': ['tmp']})

    def test_a_root_name_can_be_taken_off_the_list(self):
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        index_settings.save(self.state, self.vault, root_remove=('tmp',))
        document = json.loads((self.state / 'index.json').read_text(encoding='utf-8'))
        self.assertNotIn('root_excluded_dirs', document)

    def test_a_name_the_engine_reads_back_is_refused(self):
        with self.assertRaises(ValueError):
            index_settings.save(self.state, self.vault, root_add=('notes',))

    def test_a_path_is_refused(self):
        with self.assertRaises(ValueError):
            index_settings.save(self.state, self.vault, root_add=('tmp/gecici',))

    def test_the_root_list_is_reported_next_to_the_other_one(self):
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        _keys, report = index_settings.exclusions(self.state, self.vault)
        self.assertEqual(report['root_excluded_dirs'], ['tmp'])
        self.assertEqual(report['excluded_dirs'], [])
        self.assertEqual(index_settings.root_keys(report), frozenset({'tmp'}))

    def test_the_settings_module_keeps_its_two_value_contract(self):
        # exclusions() answers with the keys and the report. A caller that unpacks three values
        # breaks every reader of the setting, so the shape is pinned here.
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        self.assertEqual(len(index_settings.exclusions(self.state, self.vault)), 2)

    def test_a_file_that_is_not_fully_valid_keeps_the_readable_names_out(self):
        # A file that is not fully valid keeps every name it still lists out of the index.
        self.note('tmp/gorev-kopyasi.md')
        self.note('notlar/gercek.md')
        (self.state / 'index.json').write_text(
            json.dumps({'schema': 1, 'excluded_dirs': [], 'root_excluded_dirs': ['tmp', 'notlar/bozuk']}),
            encoding='utf-8')
        result = self.engine.sync()
        self.assertEqual(self.sources(), ['notlar/gercek.md'])
        self.assertEqual(result['index_exclusions']['root_excluded_dirs'], ['tmp'])
        self.assertIn('error', result['index_exclusions'])


class InstalledCliTest(unittest.TestCase):
    """The real install: preferences sets the root-only list, sync applies and shows it."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='beyin-root-cli-')
        root = Path(cls.tmp.name).resolve()
        cls.vault, cls.state, home = root / 'vault', root / 'state', root / 'home'
        cls.vault.mkdir()
        home.mkdir()
        cls.env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                LOCALAPPDATA=str(home / 'localappdata'), BEYIN_V3_NO_SPAWN='1',
                                PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        for relative in ('tmp/gorev-kopyasi.md', 'notlar/gercek.md', 'proje/tmp/derin-not.md'):
            path = cls.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(('Nebula calibration ' + relative + '\n').encode('utf-8'))
        installed = install(cls.vault, cls.state, cls.env)
        assert installed.returncode == 0, installed.stderr

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def beyin(self, *arguments, human=False):
        done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *arguments, '--human' if human else '--json'],
                              cwd=self.vault, env=self.env, capture_output=True, timeout=120)
        text = (done.stdout if not done.returncode else done.stderr).decode('utf-8', errors='replace')
        return done.returncode, text if human else json.loads(text)

    def indexed(self):
        db = sqlite3.connect(str(self.state / 'memory.sqlite3'))
        try:
            return sorted(row[0] for row in db.execute('SELECT source FROM markdown_sources'))
        finally:
            db.close()

    def test_the_root_only_list_is_set_reported_and_applied(self):
        code, saved = self.beyin('preferences', '--index-exclude-root-dir', 'tmp')
        self.assertEqual(code, 0, saved)
        self.assertEqual(saved['index_exclusions'],
                         {'excluded_dirs': [], 'root_excluded_dirs': ['tmp']})
        self.assertIn('İndeks dışı kök klasör adları (yalnız vault kökünde): tmp.',
                      self.beyin('preferences', human=True)[1])
        code, synced = self.beyin('sync')
        self.assertEqual(code, 0, synced)
        sources = self.indexed()
        self.assertEqual([source for source in sources if source.startswith('tmp/')], [],
                         'the root-only list keeps the vault root tmp/ out of the index')
        self.assertIn('notlar/gercek.md', sources)
        self.assertIn('proje/tmp/derin-not.md', sources, 'the same name below the root stays in')
        self.assertEqual(synced['index_exclusions']['root_excluded_dirs'], ['tmp'])
        code, removed = self.beyin('preferences', '--index-include-root-dir', 'tmp')
        self.assertEqual(code, 0, removed)
        self.assertNotIn('root_excluded_dirs', removed['index_exclusions'])
        code, synced = self.beyin('sync')
        self.assertEqual(code, 0, synced)
        self.assertIn('tmp/gorev-kopyasi.md', self.indexed(),
                      'a name taken off the list comes back with the next sync')


if __name__ == '__main__':
    unittest.main()
