"""Superseded records must never shadow or leak through their replacements in `journey`."""
from datetime import date
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'scripts') not in sys.path:
    sys.path.insert(0, str(ROOT / 'scripts'))
if str(ROOT / 'template/.claude/scripts') not in sys.path:
    sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_v3_journey as journey


class _FakeStore:
    def __init__(self, superseded):
        self._superseded = set(superseded)

    def _superseded_ids(self):
        return set(self._superseded)


def _make_db(records):
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE records (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
    for record in records:
        db.execute('INSERT INTO records VALUES (?, ?)', (record['id'], json.dumps(record)))
    return db


class JourneySupersededShadowTest(unittest.TestCase):
    def _build_vault(self, root: Path):
        vault, state = root / 'vault', root / 'state'
        (vault / 'tasks').mkdir(parents=True)
        (vault / 'knowledge' / 'concepts').mkdir(parents=True)
        (vault / 'notes').mkdir(parents=True)
        (vault / 'tasks' / 'done.md').write_text('# Done\n', encoding='utf-8')
        (vault / 'tasks' / 'reclassified.md').write_text('# Reclassified\n', encoding='utf-8')
        (vault / 'knowledge' / 'concepts' / 'topic.md').write_text('# Topic\n', encoding='utf-8')
        (vault / 'notes' / 'now-private.md').write_text('# Private\n', encoding='utf-8')
        (vault / 'notes' / 'dated-later.md').write_text('# Dated Later\n', encoding='utf-8')
        return vault, state

    def test_superseded_records_do_not_shadow_current_tasks_or_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = self._build_vault(Path(tmp))
            records = [
                # Task whose superseded id sorts before its current id.
                {'id': 'a-old-task', 'kind': 'task', 'source': 'tasks/done.md', 'status': 'done',
                 'completed_at': '2026-09-01', 'visibility': 'internal', 'trusted': True},
                {'id': 'z-new-task', 'kind': 'task', 'source': 'tasks/done.md', 'status': 'done',
                 'completed_at': '2026-10-15', 'supersedes': 'a-old-task', 'visibility': 'internal', 'trusted': True},
                # Note whose superseded id sorts before its current id with an earlier date.
                {'id': 'a-old-note', 'kind': 'note', 'source': 'knowledge/concepts/topic.md',
                 'created': '2026-08-10', 'visibility': 'internal', 'trusted': True},
                {'id': 'z-new-note', 'kind': 'note', 'source': 'knowledge/concepts/topic.md',
                 'created': '2026-11-02', 'supersedes': 'a-old-note', 'visibility': 'internal', 'trusted': True},
                # Superseded public note replaced by a private record must not leak.
                {'id': 'a-old-public', 'kind': 'note', 'source': 'notes/now-private.md',
                 'created': '2026-07-05', 'visibility': 'internal', 'trusted': True},
                {'id': 'z-new-private', 'kind': 'note', 'source': 'notes/now-private.md',
                 'created': '2026-07-06', 'supersedes': 'a-old-public', 'visibility': 'private', 'trusted': True},
                # Superseded undated note replaced by a dated note must not inflate undated counts.
                {'id': 'a-old-undated', 'kind': 'note', 'source': 'notes/dated-later.md',
                 'visibility': 'internal', 'trusted': True},
                {'id': 'z-new-dated', 'kind': 'note', 'source': 'notes/dated-later.md',
                 'created': '2026-10-20', 'supersedes': 'a-old-undated', 'visibility': 'internal', 'trusted': True},
                # Superseded note replaced by a completed task at the same source.
                {'id': 'a-old-kind', 'kind': 'note', 'source': 'tasks/reclassified.md',
                 'created': '2026-09-12', 'visibility': 'internal', 'trusted': True},
                {'id': 'z-new-kind', 'kind': 'task', 'source': 'tasks/reclassified.md', 'status': 'done',
                 'completed_at': '2026-11-18', 'supersedes': 'a-old-kind', 'visibility': 'internal', 'trusted': True},
            ]
            store = _FakeStore({'a-old-task', 'a-old-note', 'a-old-public', 'a-old-undated', 'a-old-kind'})
            db = _make_db(records)
            try:
                result = journey.collect_journey(vault, state, store, db, today=date(2026, 12, 1))
            finally:
                db.close()

            by_month = {row['month']: row for row in result['months']}
            self.assertEqual(sorted(by_month), ['2026-10', '2026-11'])
            self.assertEqual(by_month['2026-10']['completed_tasks'], 1)
            self.assertEqual(by_month['2026-10']['notes'], 1)
            self.assertEqual(by_month['2026-10']['knowledge_notes'], 0)
            self.assertEqual(by_month['2026-11']['completed_tasks'], 1)
            self.assertEqual(by_month['2026-11']['notes'], 1)
            self.assertEqual(by_month['2026-11']['knowledge_notes'], 1)
            self.assertEqual(result['omitted']['undated']['total'], 0)
            self.assertEqual(result['totals']['total'], 4)


if __name__ == '__main__':
    unittest.main()
