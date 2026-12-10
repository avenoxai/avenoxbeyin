"""sync --full bypasses receipt_scan_signature so in-place receipt changes are caught."""
from contextlib import closing
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from v3_package_helpers import install, isolated_env, run_python


class ReceiptFullSyncRescanTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-receipt-full-sync-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/a.md').write_text('# Synthetic source\n', encoding='utf-8')

    def cli(self, *args, payload=None):
        result = run_python(self.vault / 'beyin.py', args, self.vault, self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        return json.loads(result.stdout)

    def _pin_cached_signature(self):
        receipts_dir = self.vault / 'receipts'
        st = receipts_dir.stat()
        signature = f'{st.st_dev}:{st.st_ino}:{st.st_mtime_ns}'
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('receipt_scan_signature', ?)", (signature,))
            db.commit()
        return st.st_mtime_ns

    def test_sync_full_detects_in_place_receipt_divergence_despite_cached_signature(self):
        created = self.cli('receipt', '--harness', 'claude', payload={
            'event_id': 'shared-event-2026-12-03',
            'summary': 'Summary written on device B',
            'refs': ['notes/a.md'],
        })
        receipt_path = self.vault / created['source']
        dir_mtime_before = self._pin_cached_signature()

        # Overwrite the receipt file in place without creating/removing directory entries.
        original = receipt_path.read_text(encoding='utf-8')
        receipt_path.write_text(
            original.replace('Summary written on device B', 'Diverged summary from device A'),
            encoding='utf-8',
            newline='\n',
        )
        self.assertEqual((self.vault / 'receipts').stat().st_mtime_ns, dir_mtime_before)

        # Normal warm sync keeps the cached directory signature fast path.
        warm = self.cli('sync')
        self.assertEqual(warm['status'], 'succeeded', warm)
        self.assertEqual(warm['conflicts'], [], warm)

        # Explicit --full must ignore receipt_scan_signature and surface the divergence.
        full = self.cli('sync', '--full')
        self.assertEqual(full['status'], 'conflict', full)
        self.assertTrue(
            any(c.get('kind') == 'receipt_divergence' and c.get('source') == created['source']
                for c in full['conflicts']),
            full,
        )

    def test_sync_full_clean_vault_keeps_healthy_status(self):
        self.cli('receipt', '--harness', 'claude', payload={
            'event_id': 'clean-event-2026-12-03',
            'summary': 'Unchanged synthetic receipt',
            'refs': ['notes/a.md'],
        })
        self._pin_cached_signature()
        full = self.cli('sync', '--full')
        self.assertEqual(full['status'], 'succeeded', full)
        self.assertEqual(full['conflicts'], [], full)
        self.assertEqual(full['warnings'], [], full)


if __name__ == '__main__':
    unittest.main()
