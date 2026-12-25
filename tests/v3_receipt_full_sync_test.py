"""sync --full bypasses receipt_scan_signature so in-place receipt changes are caught."""
from contextlib import closing
import json
import sqlite3
import unittest
from pathlib import Path

from v3_package_helpers import ScratchDirectory, install, isolated_env, run_python


class ReceiptFullSyncRescanTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-receipt-full-sync-')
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

    def rename_linked_note(self, crlf=False):
        """Two receipts link notes/a.md; the person renames it in Obsidian, which updates the links."""
        (self.vault / 'notes/b.md').write_text('# Other source\n', encoding='utf-8')
        summary = 'Seeds listed in [[a]], [[notes/a#Synthetic source|the list]] and [here](notes/a.md).'
        for event_id, ref in (('cites-the-note', 'notes/a.md'), ('links-the-note', 'notes/b.md')):
            created = self.cli('receipt', '--harness', 'claude', payload={
                'event_id': event_id, 'summary': summary, 'refs': [ref]})
        if crlf:  # Git for Windows checks the receipts out like this; the views stay as the engine wrote them.
            for source in (self.vault / 'receipts').glob('*.md'):
                source.write_bytes(source.read_bytes().replace(b'\n', b'\r\n'))
            settled = self.cli('sync', '--full')
            self.assertEqual((settled['status'], settled['warnings']), ('succeeded', []), settled)
        (self.vault / 'notes/a.md').rename(self.vault / 'notes/Bahçe Planı.md')
        for note in self.vault.rglob('*.md'):
            if not any(part.startswith('.') for part in note.relative_to(self.vault).parts):
                text = note.read_bytes().decode('utf-8')
                updated = (text.replace('[[a]]', '[[Bahçe Planı]]').replace('[[notes/a#', '[[notes/Bahçe Planı#')
                           .replace('(notes/a.md)', '(notes/Bah%C3%A7e%20Plan%C4%B1.md)'))
                if updated != text:
                    note.write_bytes(updated.encode('utf-8'))
        self.assertIn('[[Bahçe Planı]]', (self.vault / created['source']).read_text(encoding='utf-8'))

    def test_a_link_updated_after_a_rename_does_not_block_context_and_recap(self):
        self.rename_and_read(crlf=False)

    def test_a_link_updated_in_a_crlf_receipt_keeps_the_views_refreshed(self):
        self.rename_and_read(crlf=True)

    def rename_and_read(self, crlf):
        self.rename_linked_note(crlf)
        full = self.cli('sync', '--full')
        self.assertEqual((full['status'], full['warnings'], full['conflicts']), ('succeeded', [], []), full)
        for args in (('context', 'other source'), ('recap',)):
            result = run_python(self.vault / 'beyin.py', args, self.vault, self.env)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
        # The views took the same update: they are not a manual edit and still receive new receipts.
        self.cli('receipt', '--harness', 'claude', payload={
            'event_id': 'next-event', 'summary': 'Second result', 'refs': ['notes/b.md']})
        outcomes = (self.vault / 'knowledge/v3/outcomes.md').read_text(encoding='utf-8')
        self.assertIn('Seeds listed in [[Bahçe Planı]], [[notes/Bahçe Planı#', outcomes)
        self.assertIn('Second result', outcomes)

    def test_a_view_with_more_than_the_link_update_stays_a_manual_edit(self):
        self.rename_linked_note()
        outcomes = self.vault / 'knowledge/v3/outcomes.md'
        edited = outcomes.read_bytes() + b'\nMy own line\n'
        outcomes.write_bytes(edited)
        full = self.cli('sync', '--full')
        self.assertEqual([item['source'] for item in full['warnings']], ['knowledge/v3/outcomes.md'], full)
        self.assertEqual(outcomes.read_bytes(), edited)

    def test_a_link_to_a_folder_with_parentheses_is_still_a_link(self):
        created = self.cli('receipt', '--harness', 'claude', payload={
            'event_id': 'parentheses', 'summary': 'See [plan](Ornek/plan.md).', 'refs': ['notes/a.md']})
        source = self.vault / created['source']
        source.write_bytes(source.read_bytes().replace(b'(Ornek/', b'(Ornek (1)/'))
        self.assertEqual(self.cli('sync', '--full')['conflicts'], [])

    def test_text_around_an_updated_link_still_diverges(self):
        summary = 'Seeds listed in [[a|the plan]], see [report](https://example.com/1)'
        created = self.cli('receipt', '--harness', 'claude', payload={
            'event_id': 'linked-event-2026-12-24', 'summary': summary, 'refs': ['notes/a.md']})
        source = self.vault / created['source']
        original = source.read_bytes().decode('utf-8')
        for changed in (summary.replace('Seeds listed', 'Nothing listed'), summary.replace('the plan', 'the draft'),
                        summary.replace('example.com/1', 'example.com/2')):
            with self.subTest(changed=changed):
                source.write_bytes(original.replace(summary, changed).replace('[[a|', '[[b|').encode('utf-8'))
                full = self.cli('sync', '--full')
                self.assertEqual([item.get('kind') for item in full['conflicts']
                                  if item['source'] == created['source']], ['receipt_divergence'], full)


if __name__ == '__main__':
    unittest.main()
