#!/usr/bin/env python3
"""Modules loaded by path, or beside the older files of a stopped update, still find what they need."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, inherited_env

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3  # noqa: E402
import beyin_v3_projects as projects  # noqa: E402

LOADER = '''
import importlib.util
from pathlib import Path
import sys

scripts, root = map(Path, sys.argv[1:])
vault = root / 'vault'
vault.mkdir()
original_path = sys.path[:]

def load(name):
    spec = importlib.util.spec_from_file_location('isolated_' + name, scripts / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    sys.path.insert(0, str(scripts))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = original_path
    return module

def restore_path():
    sys.path[:] = original_path
    assert str(scripts) not in sys.path
'''


class ImportFixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='beyin-adjacent-')
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()

    def run_code(self, code, scripts=SCRIPTS):
        """Run it in a process of its own: which modules are already loaded is the point here."""
        home = str(self.base)
        result = subprocess.run([sys.executable, '-B', '-c', code, str(scripts), home], cwd=home, capture_output=True,
                                text=True, encoding='utf-8', timeout=30,
                                env=inherited_env(HOME=home, USERPROFILE=home, PYTHONDONTWRITEBYTECODE='1'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout.strip()


class AdjacentImportTest(ImportFixture):
    """Path-loaded modules must work after their loader restores sys.path."""

    def test_sync_and_note_operations_after_loader_restores_path(self):
        self.run_code(LOADER + '''
sync = load('beyin_v3_sync')
engine = sync.SyncEngine(vault, root / 'state')
restore_path()
assert engine.sync()['status'] == 'succeeded'
restore_path()
engine.note_create('notes/first.md', 'Zircon calibration.', {'id': 'first'})
restore_path()
snapshot = engine.note_read('notes/first.md')
assert 'Zircon calibration.' in snapshot['content']
restore_path()
result = engine.note_edit({'source': 'notes/first.md',
    'expected_sha256': snapshot['sha256'],
    'edits': [{'old': 'Zircon calibration.', 'new': 'Zircon calibrated.'}]})
assert result['status'] == 'written', result
assert 'Zircon calibrated.' in (vault / 'notes/first.md').read_text(encoding='utf-8')
''')

    def test_passage_context_after_loader_restores_path(self):
        self.run_code(LOADER + r'''
core = load('beyin_v3')
store = core.MemoryStore(root / 'state', vault)
text = '# Zircon\n\nZircon calibration schedule.'
(vault / 'note.md').write_text(text, encoding='utf-8')
store.ingest({'id': 'first', 'kind': 'note', 'source': 'note.md',
    'text': text, 'facts': {}, 'visibility': 'internal'})
restore_path()
assert 'beyin_v3_passage' not in sys.modules
context = store.context_for('claude', 'Zircon calibration', strict=True)
assert context['records'], context
assert (root / 'state/passages.sqlite3').is_file(), context
''')

    def test_strict_note_fallback_loads_exclusion_policy(self):
        self.run_code(LOADER + '''
core = load('beyin_v3')
store = core.MemoryStore(root / 'state', vault)
for name in ('notes', 'archive'):
    (vault / name).mkdir()
    source = name + '/note.md'
    (vault / source).write_text('Zircon calibration.', encoding='utf-8')
    store.ingest({'id': name, 'kind': 'note', 'source': source,
        'text': 'Zircon calibration.', 'facts': {}, 'visibility': 'internal'})
(root / 'state/retrieval.json').write_text('{"strict_exclude": ["archive/"]}', encoding='utf-8')
store.STRICT_PASSAGES = False
restore_path()
context = store.context_for('claude', 'Zircon calibration', strict=True)
assert [record['source'] for record in context['records']] == ['notes/note.md'], context
''')


class OneScopeReaderTest(ImportFixture):
    """One reader for .beyin-projects.json: beyin_v3_projects.py; the engine borrows it."""

    def test_the_engine_reads_the_file_with_the_projects_module(self):
        (self.base / 'İşler').mkdir()
        (self.base / '.beyin-projects.json').write_text(
            json.dumps({'folders': {'İşler': 'iş', '../dış': 'x'}}), encoding='utf-8')
        with patch.object(projects, '_scope_warning') as warning:
            scopes = beyin_v3.read_project_scopes(self.base)
        self.assertEqual(warning.call_count, 1)  # the entry outside the vault, once
        self.assertEqual(beyin_v3.record_scope({'source': 'İşler/not.md'}, scopes), 'iş')
        self.assertIsNone(beyin_v3.record_scope({'source': 'başka/not.md'}, scopes))

    def test_the_path_rules_live_once_where_every_release_has_them(self):
        # An update writes beyin_v3.py first: the old Jev and projects modules beside it, and the new ones
        # beside an old engine after a stopped rollback, take these names from the engine.
        for name in ('_scope_folder_exists', '_scope_key', '_scope_path'):
            self.assertEqual(getattr(beyin_v3, name).__module__, 'beyin_v3')
            self.assertIs(getattr(projects, name), getattr(beyin_v3, name))

    def test_an_update_stopped_before_the_projects_module_keeps_search_working(self):
        scripts = self.base / 'scripts'
        shutil.copytree(SCRIPTS, scripts, ignore=shutil.ignore_patterns('beyin_v3_projects.py', '__pycache__'))
        (self.base / 'kasa').mkdir()
        self.assertEqual(self.run_code('import sys; sys.path.insert(0, sys.argv[1]); import beyin_v3\n'
                                       's = beyin_v3.MemoryStore(sys.argv[2] + "/durum", sys.argv[2] + "/kasa")\n'
                                       'print(len(s.retrieve("zirkon")["records"]))', scripts), '0')


if __name__ == '__main__':
    unittest.main()
