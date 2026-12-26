"""Naive receipt created_at timestamps must be interpreted as UTC, matching _receipt_instant."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_projections as projections  # noqa: E402


class _FixedOffsetDatetime(datetime):
    """Treats naive .timestamp() as UTC+03:00 so the test does not depend on host timezone."""

    def timestamp(self):
        if self.tzinfo is None:
            return self.replace(tzinfo=timezone(timedelta(hours=3))).timestamp()
        return super().timestamp()


class ProjectionsNaiveReceiptUtcTest(unittest.TestCase):
    def test_naive_receipt_created_at_is_treated_as_utc(self):
        naive = '2026-06-01T12:00:00'
        expected = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp()
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE receipts (payload TEXT)')
        db.execute(
            'INSERT INTO receipts (payload) VALUES (?)',
            (json.dumps({'harness': 'claude', 'session': 'abc', 'created_at': naive}),),
        )
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            notes = vault / 'knowledge'
            notes.mkdir()
            # One hour before expected UTC instant, but two hours after UTC+3 interpretation.
            note_ts = expected - 3600
            note = notes / 'summary.md'
            note.write_text('---\nupdated: "2026-06-01T11:00:00Z"\n---\n# Summary\n', encoding='utf-8')
            self.assertAlmostEqual(
                datetime(2026, 6, 1, 11, 0, 0, tzinfo=timezone.utc).timestamp(),
                note_ts,
                places=3,
            )
            with patch.object(projections, 'datetime', _FixedOffsetDatetime):
                latest = projections._latest_receipts(db)
                freshness = projections.knowledge_freshness(vault, db, now=expected + 3600)
        self.assertEqual(latest[('claude', 'abc')], expected)
        self.assertEqual(freshness['total_receipts'], 1)
        self.assertEqual(freshness['receipts_since'], 1)


if __name__ == '__main__':
    unittest.main()
