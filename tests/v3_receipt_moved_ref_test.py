#!/usr/bin/env python3
"""A renamed or deleted private note must keep its receipts withheld; synthetic local fixtures only.

The receipt gate decides from the indexed record at the ref's path. Renaming, moving or deleting
the note leaves the receipt's ref pointing at a path with no file and, after sync, no record. "No
record" must not read as "not private": the summary stays out of the SessionStart hook, the
global bridge reader, recap and the generated daily/v3 and outcomes views. Real install, real
database rows, real hook.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env, install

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
                               ('notlar/gizli-a.md', PRIVATE_NOTE), ('notlar/gizli-b.md', PRIVATE_NOTE)):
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
        for private in (self.RENAMED, self.DELETED):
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
        self.beyin('sync')
        self.assert_withheld('the indexed private records withhold their receipts')

        # An ordinary rename and delete: the receipts keep the old path, which no longer resolves.
        (self.vault / 'notlar/gizli-a.md').rename(self.vault / 'notlar/gizli-a-2026.md')
        (self.vault / 'notlar/gizli-b.md').unlink()
        self.assertEqual(self.beyin('sync')['status'], 'succeeded')
        self.assert_withheld('a ref that no longer resolves has unknown visibility: withheld')
        items = {item['summary']: item for item in self.beyin('recap', '--days', '1')['items']}
        self.assertEqual(items[WITHHELD]['refs'], [])
        self.assertEqual(items[WITHHELD]['refs_withheld'], {'private': 0, 'missing': 1})


if __name__ == '__main__':
    unittest.main()
