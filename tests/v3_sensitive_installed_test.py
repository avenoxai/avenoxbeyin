"""Sensitive-directory privacy against an installed release and persisted legacy SQLite rows."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
from unittest.mock import patch
import tempfile
import unittest
import unicodedata
import zipfile

from v3_package_helpers import build_package, inherited_env, run_python, snapshot
from v3_in_process import beyin_here, fresh_runtime, run_here


class InstalledSensitiveTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='sensitive-installed-'))).resolve()
        self.vault = self.root / 'Örnek Beyin'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        package = build_package(self.root / 'release.zip', '3.0.1', self.env)
        extracted = self.root / 'package'
        with zipfile.ZipFile(package) as archive:
            archive.extractall(extracted)
        result = run_here(extracted / 'scripts/install_v3.py',
                          ['--vault', self.vault, '--state', self.state], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.sources = ['notes/safe.md', '🔐 Kasa/hidden.md', '410-ŞİFRELER/hidden.md',
                        'MÜŞTERİLER/hidden.md', 'notes/Özel/hidden.md',
                        unicodedata.normalize('NFD', 'Şifreler') + '/hidden.md']
        for i, source in enumerate(self.sources):
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('Quartz rollout CANARY_' + str(i), encoding='utf-8')
        self.scripts = self.vault / '.claude/scripts'
        with fresh_runtime(self.vault, self.env, self.scripts):
            from beyin_v3_sync import SyncEngine
            engine = SyncEngine(self.vault, self.state)
            with closing(engine.store), patch('beyin_v3_sync.sensitive_excluded', return_value=False):
                self.assertEqual(engine.sync()['status'], 'succeeded')

    def indexed(self):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            return {json.loads(row[0])['source'] for row in db.execute('SELECT payload FROM records')}

    def cli(self, *args):
        result = beyin_here(self.vault, self.env, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_legacy_sensitive_rows_are_hidden_then_unindexed_without_touching_notes(self):
        self.assertLessEqual(set(self.sources), self.indexed())
        before = snapshot(self.vault), snapshot(self.state)
        result = self.cli('context', 'Quartz rollout', '--no-sync')
        self.assertEqual([r['source'] for r in result['records']], ['notes/safe.md'])
        with fresh_runtime(self.vault, self.env, self.scripts):
            from beyin_v3 import MemoryStore
            with closing(MemoryStore(self.state, self.vault, read_only=True)) as store:
                self.assertEqual(store.source_snapshot(['hidden.md'])['records'], [])
        self.cli('doctor')
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)
        self.assertLessEqual(set(self.sources), self.indexed())
        payload = dict(source='notes/Özel/new.md', text='Quartz rollout new private note')
        result = run_here(self.vault / 'beyin.py', ['note-create', '--file', '-'], self.vault, self.env, payload)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.vault / payload['source']).exists())
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

        notes = {source: (self.vault / source).read_bytes() for source in self.sources}
        self.assertEqual(self.cli('sync')['status'], 'succeeded')
        self.assertTrue(self.indexed().isdisjoint(self.sources[1:]))
        for source, data in notes.items():
            self.assertEqual((self.vault / source).read_bytes(), data, source)
