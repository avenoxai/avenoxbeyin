#!/usr/bin/env python3
"""A renamed or deleted private note must keep its receipts withheld; synthetic local fixtures only.

The receipt gate decides from the indexed record at the ref's path. Renaming, moving or deleting
the note leaves the receipt's ref pointing at a path with no file and, after sync, no record. "No
record" must not read as "not private": the summary stays out of the SessionStart hook, the
global bridge reader, recap and the generated daily/v3 and outcomes views. The same holds when a
link at the old folder name still reaches the moved note: sync never indexes through it. Real
install, real database rows, real hook.

The SessionStart reader walks receipts newest first past withheld ones; after a reorganization
every older receipt can be withheld, so the walk is bounded and shows nothing past the bound.
"""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env, install

ROOT = Path(__file__).resolve().parents[1]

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
    GENERAL = 'Zirkongenel karar kaydi.'
    CODE = 'Zirkonarac betigi guncellendi.'
    RENAMED = 'Zirkontasinan gizli ayrinti kaydi.'
    DELETED = 'Zirkonsilinen gizli ayrinti kaydi.'
    LINKED = 'Zirkonklasoru tasinan gizli ayrinti kaydi.'

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='beyin-moved-refs-')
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

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def beyin(self, *arguments):
        done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *arguments, '--json'], cwd=self.vault,
                              env=self.env, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout.decode('utf-8'))

    def latest(self):
        done = subprocess.run([sys.executable, '-c', RECEIPT_READER, str(self.vault), str(self.state)],
                              cwd=self.vault, env=self.env, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout.decode('utf-8'))['latest']

    def session_start(self):
        done = subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(self.vault),
                               '--state', str(self.state), '--harness', 'claude'], cwd=self.vault, env=self.env,
                              input=json.dumps({'hook_event_name': 'SessionStart', 'session_id': 'synthetic-moved',
                                                'prompt': 'Zirkon kayitlari'}).encode('utf-8'),
                              capture_output=True, timeout=120)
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
        temp = tempfile.TemporaryDirectory(prefix='receipt-walk-')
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

    def test_a_short_withheld_run_still_reaches_the_live_receipt(self):
        self.receipts(100)
        self.assertEqual(self.walk()[0], 'walk-00000')

    def test_a_long_withheld_run_stops_and_shows_nothing(self):
        self.receipts(3000)
        found, examined = self.walk()
        self.assertIsNone(found, 'past the bound the walk shows nothing (fails closed)')
        self.assertLessEqual(examined, 3 * 1024, 'the walk must not check every receipt in the table')


if __name__ == '__main__':
    unittest.main()
