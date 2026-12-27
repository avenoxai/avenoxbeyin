"""Receipts another machine wrote, read by a machine that starts with an empty state folder."""
import hashlib
import json
import os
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

    def restrict(self, event, old=b'"internal"', new=b'"private"'):
        receipt = self.vault / 'receipts' / (hashlib.sha256(event).hexdigest() + '.md')
        receipt.write_bytes(receipt.read_bytes().replace(old, new))
        return receipt, receipt.read_bytes()

    def shown(self, engine):
        from beyin_v3_projections import recent_receipts
        outcomes = self.vault / 'knowledge/v3/outcomes.md'
        with engine.store._connect() as db:
            recap = json.dumps(recent_receipts(db, vault=self.vault), ensure_ascii=False)
        return self.daily(), outcomes.read_text(encoding='utf-8') if outcomes.exists() else '', recap

    def test_a_private_receipt_stays_out_of_views_and_recap_on_the_second_machine(self):
        for path in [*(self.vault / 'daily/v3').glob('*.md'), self.vault / 'knowledge/v3/outcomes.md']:
            path.unlink()  # the notes and receipts travel, the views are made here
        second = self.install()
        for old, new in ((b'"internal"', b'"private"'), (b'"private"', b'"internal", "trust": "untrusted"')):
            receipt, kept = self.restrict(b'is-1', old, new)
            self.assertEqual(second.sync(full=True)['status'], 'succeeded')
            for text in self.shown(second):
                self.assertIn('Randevu alındı', text)
                self.assertNotIn('Kirpi notu yazıldı', text)
                self.assertNotIn('is-1', text)
            self.assertEqual(receipt.read_bytes(), kept)

    def test_a_receipt_made_private_leaves_the_views_with_the_next_scan_of_the_folder(self):
        first = SyncEngine(self.vault, self.root / 'first')
        self.restrict(b'is-1')
        first.receipt('is-3', 'Yeni iş', ['notes/kirpi.md'], 'codex')  # a new file, so the folder is read
        for text in self.shown(first):
            self.assertIn('Yeni iş', text)
            self.assertNotIn('Kirpi notu yazıldı', text)
        for event in (b'is-2', b'is-3'):
            self.restrict(event)
        self.assertEqual(first.sync(full=True)['status'], 'succeeded')
        for text in self.shown(first):
            self.assertNotRegex(text, 'Kirpi notu|Randevu|Yeni iş')
        self.restrict(b'is-2', b'"private"', b'"internal"')  # opened again
        first.sync(full=True)
        for text in self.shown(first):
            self.assertIn('Randevu alındı', text)

    def test_a_receipt_edited_in_place_is_shown_only_as_its_file_now_reads(self):
        folder, internal = self.vault / 'receipts', b'"internal"'
        engine = SyncEngine(self.vault, self.root / 'first')
        path = folder / (hashlib.sha256(b'is-1').hexdigest() + '.md')
        original = path.read_bytes()
        for label, status, *change in (
                ('private', 'succeeded', internal, b'"private"'), ('broken header', 'degraded', internal, b'"private",'),
                ('other id', 'degraded', b'"is-1"', b'"is-9"'), ('words taken out', 'conflict', b'Kirpi notu ', b'')):
            with self.subTest(label):
                path.write_bytes(original)
                os.utime(folder, (1_600_000_000,) * 2)
                self.assertEqual(engine.sync(full=True)['status'], 'succeeded')
                self.assertTrue(all('Kirpi notu yazıldı' in text for text in self.shown(engine)))
                before = folder.stat().st_mtime_ns
                _, kept = self.restrict(b'is-1', *change)
                self.assertEqual(folder.stat().st_mtime_ns, before, 'an editor saves in place')
                for full in (False, False, True):
                    self.assertEqual(engine.sync(full=full)['status'], status)
                    for text in self.shown(engine):
                        self.assertIn('Randevu alındı', text)
                        self.assertNotIn('Kirpi notu', text)
                        self.assertNotIn('is-1', text)
                self.assertEqual(path.read_bytes(), kept)


if __name__ == '__main__':
    unittest.main()
