"""Notes in a folder with a sensitive name (Kasa, Şifreler, private) stay out of the index, the search, the
history and every link to them, also in rows that an older release has indexed."""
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
import unicodedata
import unittest

from v3_in_process import run_here
from v3_package_helpers import ROOT, ScratchDirectory, install, isolated_env, run_python, snapshot

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

CANARY = 'TOP_SECRET_CANARY_TOKEN_987654'
POSSESSIVES = ('Şifrem', 'Parolam', 'Kasam', 'Wi-Fi Şifresi', 'Faturam', 'Müşterim',
               'Vergim', 'Şifren', 'Kasası', 'Elektrik Faturası', 'Şifremiz', 'ŞİFRENİZ',
               'Müşterilerimiz', 'Kimliğiniz', 'Parolalarınız')
# Recreates the older reader before it connected the existing directory rule.
SEED = '''import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / '.claude/scripts'))
from beyin_v3_sync import SyncEngine
from unittest.mock import patch
engine = SyncEngine(sys.argv[1], sys.argv[2])
with patch('beyin_v3_sync.sensitive_excluded', return_value=False):
    result = engine.sync()
assert result['status'] == 'succeeded', result
engine.store.close()
'''
READ_ONLY = '''import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / '.claude/scripts'))
from beyin_v3 import MemoryStore
store = MemoryStore(sys.argv[2], sys.argv[1], read_only=True)
print(json.dumps(store.source_snapshot(['hidden.md'])))
store.close()
'''


def link_folder(link, target):
    if os.name == 'nt':
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)], check=True, capture_output=True)
    else:
        os.symlink(target, link, target_is_directory=True)


class SensitiveFolderRuleTest(unittest.TestCase):
    def test_every_copy_of_the_rule_agrees(self):
        spec = importlib.util.spec_from_file_location('notice_possessive_test', SCRIPTS / 'beyin_v3_yakala_notice.py')
        notice = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(notice)
        for name in POSSESSIVES:
            with self.subTest(name=name):
                self.assertTrue(beyin_v3.sensitive_excluded(name))
                self.assertFalse(notice._inbox_name(name + ' Inbox'))
        # Ordinary words that share a prefix, and the cash register exemption.
        for name in ('Kasım', 'Kasaba', 'Özellikler', 'Yazar Kasası', 'Yazar Kasam', 'Finansman', 'Notlar'):
            with self.subTest(name=name):
                self.assertFalse(beyin_v3.sensitive_excluded(name))
        self.assertTrue(notice._inbox_name('Yazar Kasası Inbox'))

    def test_a_backslash_separates_folders_too(self):
        self.assertTrue(beyin_v3.sensitive_source('gizli\\secret.md'))
        self.assertTrue(beyin_v3.sensitive_source('notes\\Private\\file.md'))
        self.assertFalse(beyin_v3.sensitive_source('notes\\public.md'))


class SensitiveStoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault, self.state = Path(tmp.name) / 'vault', Path(tmp.name) / 'state'
        self.write('gizli/secret.md', CANARY + '\n')
        self.write('notes/public.md', 'Normal public note content about architecture.\n')
        link_folder(self.vault / 'notes/alias', self.vault / 'gizli')
        self.store = beyin_v3.MemoryStore(self.state, self.vault)
        self.addCleanup(self.store.close)

    def write(self, source, text):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def record(self, name, source, text, revision=1):
        """The payload of an indexed note; one that is gone keeps some hash."""
        path = self.vault / source
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else 'a' * 64
        return {'id': name, 'source': source, 'title': name, 'text': text, 'facts': {}, 'project': None,
                'kind': 'note', 'visibility': 'internal', 'trust': 'trusted', 'revision': revision,
                'source_sha256': digest, 'supersedes': [], 'updated_at': '2026-12-25'}

    def insert(self, record, *events):
        with self.store._connect() as db:
            if record:
                db.execute('INSERT INTO records(id, payload) VALUES (?,?)', (record['id'], json.dumps(record)))
            for kind, row in events:
                db.execute('INSERT INTO events(event_type,record_id,revision,record) VALUES (?,?,?,?)',
                           (kind, row['id'], row['revision'], json.dumps(row)))

    def test_singular_possessive_folders_stay_out_of_the_index(self):
        for index, folder in enumerate(POSSESSIVES + ('Notlar',)):
            self.write(f'{folder}/not.md', f'Zirkon KANARYA{index} hesap bilgisi.\n')
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.sync()
        records = engine.store.retrieve('Zirkon', audience='internal', limit=50)['records']
        self.assertEqual({record['source'].split('/')[0] for record in records}, {'Notlar'})

    def test_a_link_inside_the_vault_does_not_open_a_sensitive_folder(self):
        source = 'notes/alias/secret.md'
        with self.assertRaises(ValueError):
            self.store._source(source)
        with self.assertRaises(ValueError):
            self.store.ingest({'id': 'sens-1', 'source': source, 'text': CANARY})
        with self.assertRaises(ValueError):
            self.store.submit_receipt('ev-sens-1', 'touched secret', [source], 'claude')
        self.assertEqual(self.store._source('notes/public.md'), 'notes/public.md')
        record = self.store.ingest({'id': 'ok-1', 'source': 'notes/public.md',
                                    'text': 'Normal public note content about architecture.'})
        self.assertEqual(record['source'], 'notes/public.md')

    def test_an_old_row_behind_the_link_is_not_served(self):
        self.insert(self.record('stale-sens', 'notes/alias/secret.md', CANARY))
        self.assertEqual(self.store._eligible('internal')[0], [])
        self.assertNotIn(CANARY, json.dumps(self.store.retrieve(CANARY, audience='internal')))
        shown = self.store.source_snapshot(['secret.md'], audience='internal')
        self.assertEqual(shown['records'], [])
        self.assertNotIn(CANARY, json.dumps(shown))

    def test_history_shows_no_event_from_a_sensitive_folder(self):
        self.write('private/creds.md', 'SECRET-TOKEN-123')
        current = self.record('current', 'private/creds.md', 'SECRET-TOKEN-123')
        self.insert(current, ('ingest', current))
        self.insert(None, ('delete', self.record('deleted', 'Kasa/hesap.md', 'IBAN-TR-SECRET')))
        for name in ('current', 'deleted'):
            for audience in ('public', 'internal', 'private'):
                with self.subTest(name=name, audience=audience):
                    self.assertEqual(self.store.history(name, audience=audience), [])
        # A note that has moved out keeps only its events from the open folder.
        moved = self.record('moved', 'notes/public.md', 'clean public note', revision=2)
        self.insert(moved, ('ingest', self.record('moved', 'Şifreler/old.md', 'OLD-PASSWORD-999')), ('update', moved))
        history = self.store.history('moved', audience='internal')
        self.assertEqual([item['record']['source'] for item in history], ['notes/public.md'])


class InstalledSensitiveTest(unittest.TestCase):
    def test_rows_of_an_older_release_are_withheld_then_removed_and_the_files_stay(self):
        tmp = ScratchDirectory(prefix='sensitive-installed-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        vault, state, env = root / 'Örnek Beyin', root / 'state', isolated_env(root / 'home')
        vault.mkdir()
        result = install(vault, state, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        files = ['notes/safe.md', '🔐 Kasa/hidden.md', '410-ŞİFRELER/hidden.md',
                 'MÜŞTERİLER/hidden.md', 'notes/Özel/hidden.md',
                 unicodedata.normalize('NFD', 'Şifreler') + '/hidden.md']
        for index, source in enumerate(files):
            (vault / source).parent.mkdir(parents=True, exist_ok=True)
            (vault / source).write_text(f'Quartz rollout CANARY_{index}', encoding='utf-8')

        def script(name, text):
            (root / name).write_text(text, encoding='utf-8')
            done = run_here(root / name, [vault, state], vault, env)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout

        def cli(*args):
            done = run_python(vault / 'beyin.py', args, vault, env)
            self.assertEqual(done.returncode, 0, done.stderr)
            return json.loads(done.stdout)

        def indexed():
            with closing(sqlite3.connect(state / 'memory.sqlite3')) as db:
                return {json.loads(row[0])['source'] for row in db.execute('SELECT payload FROM records')}
        # Rows written by the installed engine itself, not mocked ones.
        script('seed.py', SEED)
        self.assertLessEqual(set(files), indexed())

        before = snapshot(vault), snapshot(state)
        shown = cli('context', 'Quartz rollout', '--no-sync')
        self.assertEqual([record['source'] for record in shown['records']], ['notes/safe.md'])
        self.assertEqual(json.loads(script('read.py', READ_ONLY))['records'], [])
        cli('doctor')
        refused = run_python(vault / 'beyin.py', ['note-create', '--file', '-'], vault, env,
                             {'source': 'notes/Özel/new.md', 'text': 'Quartz rollout new private note'})
        self.assertNotEqual(refused.returncode, 0)
        # Neither the reads nor the refused note change a file or drop the old rows.
        self.assertEqual((snapshot(vault), snapshot(state)), before)
        self.assertLessEqual(set(files), indexed())

        self.assertEqual(cli('sync')['status'], 'succeeded')
        self.assertFalse(set(files[1:]) & indexed())
        self.assertTrue(all((vault / source).is_file() for source in files))


if __name__ == '__main__':
    unittest.main()
