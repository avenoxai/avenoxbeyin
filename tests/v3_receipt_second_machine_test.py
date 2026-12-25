"""Receipts another machine wrote, read by a machine that starts with an empty state folder."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_migrate as migrate
from beyin_v3_sync import SyncEngine


class SecondMachineReceiptTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vault = self.root / 'vault'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/kirpi.md').write_text('# Kirpi\n', encoding='utf-8')
        first = SyncEngine(self.vault, self.root / 'first')
        first.sync()
        first.receipt('is-1', 'Kirpi notu yazıldı', ['notes/kirpi.md'], 'codex')
        first.receipt('is-2', 'Randevu alındı', [], 'codex', evidence='none', reason='Belediyede iş')
        self.outside = self.vault / 'receipts' / (hashlib.sha256(b'is-2').hexdigest() + '.md')

    def install(self):
        """The cutover record every first install writes, with the receipts that are already there."""
        state = self.root / 'second'
        state.mkdir()
        with migrate.migration_guard(self.vault, state) as plan:
            migrate.finalize_migration(self.vault, state, plan)
        return SyncEngine(self.vault, state)

    def daily(self):
        return ''.join(path.read_text(encoding='utf-8') for path in (self.vault / 'daily/v3').glob('*.md'))

    def test_daily_page_keeps_growing_on_the_second_machine(self):
        second = self.install()
        result = second.sync()
        self.assertEqual(result['status'], 'succeeded', result)
        second.receipt('is-3', 'İkinci makinede çalışıldı', ['notes/kirpi.md'], 'codex')
        self.assertEqual(second.sync()['status'], 'succeeded')
        page = self.daily()
        for text in ('Kirpi notu yazıldı', 'Randevu alındı', 'İkinci makinede çalışıldı'):
            self.assertIn(text, page)

    def test_crlf_checkout_keeps_work_outside_the_vault_visible(self):
        for path in (self.vault / 'receipts').glob('*.md'):
            path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        for path in (self.vault / 'daily/v3').glob('*.md'):
            path.unlink()  # a repository that shares receipts/ only
        self.install().sync()
        self.assertEqual(sorted((self.vault / 'receipts').glob('*.private-*')), [])
        self.assertIn('Randevu alındı', self.daily())


if __name__ == '__main__':
    unittest.main()
