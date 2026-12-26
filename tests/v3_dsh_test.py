"""DeepSeek Harness: the client has no shell hook, so its name must be known to the commands it calls,
and its receipts must stay readable for older versions."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import unittest

from v3_in_process import beyin_here
from v3_package_helpers import ScratchDirectory, install, isolated_env, run_python


class DshClientTest(unittest.TestCase):
    def test_receipt_and_context_with_dsh(self):
        tmp = ScratchDirectory(prefix='v3-dsh-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        vault, state, env = root / 'Beyin Test', root / 'state', isolated_env(root / 'home')
        vault.mkdir()
        installed = install(vault, state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8'))
        (vault / 'notes').mkdir()
        (vault / 'notes/kaynak.md').write_text('# Kaynak\n\nKarar metni.\n', encoding='utf-8')
        (vault / 'notes/private.md').write_text(
            '---\nvisibility: private\n---\n# Gizli\nDSH_PRIVATE_CANARY kaynak', encoding='utf-8')

        def done(result):
            self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8'))
            return result.stdout

        receipt = ('receipt', '--harness', 'dsh', '--event-id', 'dsh-1',
                   '--summary', 'DSH makbuz testi', '--ref', 'notes/kaynak.md')
        done(run_python(vault / 'beyin.py', receipt, vault, env))
        source, = (vault / 'receipts').glob('*.md')
        text = source.read_bytes()
        metadata = json.loads(text.decode('utf-8').split('---', 2)[1])
        self.assertEqual((metadata['harness'], metadata['client']), ('manual', 'dsh'))
        done(beyin_here(vault, env, *receipt))  # the same event again
        self.assertEqual(list((vault / 'receipts').glob('*.md')), [source])
        self.assertEqual(json.loads(done(beyin_here(vault, env, 'sync')))['status'], 'succeeded')
        self.assertEqual(source.read_bytes(), text)
        with closing(sqlite3.connect(state / 'memory.sqlite3')) as db:
            payload, = db.execute('SELECT payload FROM receipts WHERE id=?', ('dsh-1',)).fetchone()
        self.assertEqual(json.loads(payload)['harness'], 'dsh')

        context = done(run_python(vault / 'beyin.py', ['context', '--harness', 'dsh', 'kaynak'], vault, env))
        self.assertIn(b'notes/kaynak.md', context)
        self.assertNotIn(b'DSH_PRIVATE_CANARY', context)
        self.assertNotIn(b'notes/private.md', context)


if __name__ == '__main__':
    unittest.main()
