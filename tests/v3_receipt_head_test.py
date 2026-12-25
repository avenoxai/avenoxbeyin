"""SessionStart may skip decoding history but never the live receipt gates."""
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_sync_test import load_module


class ReceiptHeadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-receipt-head-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'receipts').mkdir(parents=True)
        for ref in ('one.md', 'two.md'):
            (self.vault / ref).write_text('Public control.', encoding='utf-8')
        sync = load_module()
        sys.path.insert(0, str(Path(sync.__file__).parent))
        self.addCleanup(sys.path.pop, 0)
        import beyin_v3_projections as views
        self.views = views
        self.engine = sync.SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.db = sqlite3.connect(self.state / "memory.sqlite3")
        self.addCleanup(self.db.close)

    def add(self, ident, stamp='2026-05-06T00:00:00Z', *, ref='one.md', session='alpha', legacy=False):
        event = dict(event_id=ident, created_at=stamp, session=session, harness='claude',
                     refs=[ref], summary='Claim for ' + ident)
        path = self.vault / 'receipts' / (hashlib.sha256(ident.encode()).hexdigest() + '.md')
        path.write_text(self.views.render_receipt(event), encoding='utf-8')
        if legacy:
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO receipts VALUES (?,?)', (ident, json.dumps(event)))
        return path

    def sync(self):
        self.assertEqual(self.engine.sync(full=True)['status'], 'succeeded')

    def latest(self, sessions=None, *, reads=None):
        loaded = []
        original = json.loads
        def decode(payload, *args, **kwargs):
            obj = original(payload, *args, **kwargs)
            if isinstance(obj, dict) and 'event_id' in obj and 'summary' in obj:
                loaded.append(obj['event_id'])
            return obj
        with patch.object(self.views.json, 'loads', decode):
            result = self.views.current_receipt(self.db, self.vault, self.state, sessions)
        if reads is not None:
            self.assertEqual(len(loaded), reads)
        return result[1]['event_id'] if result else None

    def test_warm_session_loads_one_claim_even_for_equal_instants(self):
        for i in range(40):
            self.add(f'b-{i:03d}')
        self.add('c', '2026-05-05T22:00:00-02:00', session='beta')
        self.add('z', '2026-05-06T01:59:59.999999+02:00')
        self.add('a', '2026-05-06T00:00:00')
        self.sync()
        self.db.execute('PRAGMA query_only=ON')
        self.assertEqual(self.latest(reads=1), 'c')
        self.assertEqual(self.latest({'beta'}, reads=1), 'c')
        self.assertEqual(self.latest({'alpha'}), 'b-039')
        self.assertIsNone(self.latest(set()))

    def test_old_writer_replay_edit_and_forget_invalidate_even_before_sync(self):
        self.add('initial')
        self.sync()
        self.add('z-last', legacy=True)
        self.assertEqual(self.latest(), 'z-last')
        self.sync()
        self.assertEqual(self.latest(reads=1), 'z-last')
        with self.db:
            raw = self.db.execute("SELECT payload FROM receipts WHERE id='initial'").fetchone()[0]
            self.db.execute("UPDATE receipts SET payload=? WHERE id='initial'",
                            (raw.replace('2026-05-06', '2026-05-07'),))
        self.assertEqual(self.latest(), 'initial')
        self.add('initial', legacy=True)
        self.assertEqual(self.latest(), 'z-last')
        self.sync()
        with self.db:
            self.db.execute("DELETE FROM receipts WHERE id='z-last'")
        self.assertEqual(self.latest(), 'initial')
        self.assertFalse(self.db.execute("SELECT 1 FROM metadata WHERE key='receipt_head_v1'").fetchone())

    def test_private_changed_removed_and_quarantined_heads_do_not_shadow_other_work(self):
        self.add('earlier')
        head = self.add('newest', ref='two.md')
        self.sync()
        self.assertEqual(self.latest(reads=1), 'newest')
        other = self.vault / 'two.md'
        original = other.read_bytes()
        other.write_text('---\nvisibility: private\n---\nNo longer visible.', encoding='utf-8')
        self.assertEqual(self.latest(), 'earlier')
        other.write_bytes(original)
        self.assertEqual(self.latest(reads=1), 'newest')
        raw = head.read_bytes()
        head.write_bytes(raw.replace(b'"internal"', b'"private"'))
        self.assertEqual(self.latest(), 'earlier')
        head.unlink()
        self.assertEqual(self.latest(), 'earlier')
        head.write_bytes(raw)
        with self.db:
            self.db.execute("INSERT INTO receipt_view_receipts VALUES ('newest')")
        self.assertEqual(self.latest(), 'earlier')

    def test_a_receipt_from_a_clock_that_ran_ahead_is_not_the_latest(self):
        now = 1_778_000_000  # 2026-05-05
        with patch.object(self.views.time, 'time', lambda: now + 365 * 86400):
            self.add('earlier', '2026-05-04T10:00:00Z')
            self.add('wrong-year', '2027-05-05T10:00:00Z')
            self.sync()
            self.assertEqual(self.latest(), 'wrong-year')
        with patch.object(self.views.time, 'time', lambda: now):
            self.assertEqual(self.latest(), 'earlier')  # the stored hint still names the other one
            self.add('today', '2026-05-05T16:00:00Z')
            self.engine.sync(full=True)  # reports the stored sync time in the future once
            self.assertEqual(self.latest(reads=1), 'today')
            self.assertEqual(self.latest({'alpha'}), 'today')
        with patch.object(self.views.time, 'time', lambda: now - 7 * 365 * 86400):
            self.assertIsNotNone(self.latest())  # a clock that runs behind still shows a receipt

    def test_rollback_corrupt_or_missing_hints_and_disabled_trigger_are_safe(self):
        self.add('earlier')
        self.add('newest')
        self.sync()
        query = "SELECT value FROM metadata WHERE key='receipt_head_v1'"
        row = self.db.execute(query).fetchone()
        self.assertTrue(row)
        self.assertRegex(row[0], r'^[0-9]+:[0-9a-f]{64}$')
        with self.assertRaises(RuntimeError), self.db:
            self.db.execute("DELETE FROM receipts WHERE id='newest'")
            self.assertEqual(self.latest(), 'earlier')
            raise RuntimeError('abort')
        self.assertEqual(self.latest(reads=1), 'newest')
        older = self.db.execute("SELECT rowid FROM receipts WHERE id='earlier'").fetchone()[0]
        for bad in ('', 'not a locator', str(older) + ':' + row[0].split(':')[1]):
            with self.db:
                self.db.execute("UPDATE metadata SET value=? WHERE key='receipt_head_v1'", (bad,))
            self.assertEqual(self.latest(), 'newest')
        with self.db:
            self.db.execute("DELETE FROM metadata WHERE key='receipt_head_v1'")
        self.assertEqual(self.latest(), 'newest')
        self.sync()
        with self.db:
            self.db.execute("DROP TRIGGER invalidate_receipt_head_insert")
        self.add('z-new', legacy=True)
        self.assertEqual(self.latest(), 'z-new')
        self.sync()
        self.assertEqual(self.latest(reads=1), 'z-new')

    def test_older_restored_locator_is_ignored_and_full_sync_repairs_it(self):
        self.add('earlier')
        self.sync()
        old, = self.db.execute("SELECT value FROM metadata WHERE key='receipt_head_v1'").fetchone()
        self.add('newest')
        self.sync()
        for stale in (old, 'broken'):
            with self.db:
                self.db.execute("UPDATE metadata SET value=? WHERE key='receipt_head_v1'", (stale,))
            self.assertEqual(self.latest(), 'newest')
            self.sync()
            self.assertEqual(self.latest(reads=1), 'newest')

    def test_hint_does_not_extend_candidate_or_reference_budget(self):
        self.add('earlier')
        path = self.add('newest')
        self.sync()
        path.unlink()
        with patch.object(self.views, 'LATEST_RECEIPT_CANDIDATES', 1):
            self.assertIsNone(self.latest())
        with patch.object(self.views, 'LATEST_RECEIPT_REFS', 3):
            self.assertIsNone(self.latest())
        self.assertEqual(self.latest(), 'earlier')


if __name__ == '__main__':
    unittest.main()
