import json
from contextlib import closing
import sqlite3
from v3_entry_test import InstalledCase
from v3_package_helpers import run_python

class DshClientTest(InstalledCase):
    vault_name = 'Beyin Test'

    def test_receipt_replay_sync_and_attribution(self):
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes' / 'kaynak.md').write_text('# Kaynak\n\nKarar metni.\n', encoding='utf-8')
        args = ('receipt', '--harness', 'dsh', '--event-id', 'dsh-replay',
                '--summary', 'DSH replay', '--ref', 'notes/kaynak.md')
        first = run_python(self.vault / 'beyin.py', args, self.vault, self.env)
        self.assertEqual(first.returncode, 0, first.stderr)
        source, = (self.vault / 'receipts').glob('*.md')
        before = source.read_bytes()
        meta = json.loads(before.split(b'---', 2)[1])
        self.assertEqual((meta['harness'], meta['client']), ('manual', 'dsh'))
        self.beyin(*args)
        self.assertEqual((list(source.parent.glob('*.md')), self.beyin_json('sync')['status']), ([source], 'succeeded'))
        self.assertEqual(source.read_bytes(), before)
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            row = db.execute('SELECT payload FROM receipts WHERE id=?', ('dsh-replay',)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(json.loads(row[0])['harness'], 'dsh')
    def test_context_keeps_private_sources_out(self):
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes' / 'kaynak.md').write_text('# Kaynak\n\nKarar metni.\n', encoding='utf-8')
        (self.vault / 'notes/private.md').write_text(
            '---\nvisibility: private\n---\n# Gizli\nDSH_PRIVATE_CANARY kaynak', encoding='utf-8')
        result = run_python(self.vault / 'beyin.py', ['context', '--harness', 'dsh', 'kaynak'], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b'notes/kaynak.md', result.stdout)
        self.assertNotIn(b'DSH_PRIVATE_CANARY', result.stdout)
        self.assertNotIn(b'notes/private.md', result.stdout)
