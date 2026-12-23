"""Issue #1161 (items 2-3): recap privacy defense in depth."""
from datetime import date
import json
from pathlib import Path
import sqlite3
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_v3_recap as recap


class _Store:
    def _superseded_ids(self):
        return set()


class RecapPrivacyTest(unittest.TestCase):
    def test_privacy_frontmatter_never_reaches_unreadable_notes(self):
        result = {'warnings': [
            {'kind': 'privacy_frontmatter', 'source': 'Secret Title.md', 'reason': 'invalid frontmatter'},
            {'source': 'broken.md', 'reason': 'invalid frontmatter'},
        ]}
        checked_sources = []
        items = recap._collect_unreadable_notes(result, lambda source: checked_sources.append(source) or True)
        self.assertEqual(items, [{'source': 'broken.md', 'kind': 'frontmatter'}])
        self.assertEqual(checked_sources, ['broken.md'])

    def test_tasks_reject_alias_private_records(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE records(id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
        rows = [
            {'id': 'a', 'kind': 'task', 'source': 'tasks/a.md', 'title': 'Open public'},
            {'id': 'b', 'kind': 'task', 'source': 'tasks/b.md', 'title': 'Hidden bool', 'private': True},
            {'id': 'c', 'kind': 'task', 'source': 'tasks/c.md', 'title': 'Hidden tag', 'tags': ['gizli']},
        ]
        for row in rows:
            db.execute('INSERT INTO records(payload) VALUES (?)', (json.dumps(row),))
        open_tasks, overdue, _incomplete = recap._collect_tasks(_Store(), db, date(2026, 12, 2), lambda s: True)
        self.assertEqual([t['title'] for t in open_tasks], ['Open public'])
        self.assertEqual(overdue, [])


    def test_task_title_skips_a_tag_line(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE records(id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
        for row in ({'id': 'a', 'kind': 'task', 'source': 'tasks/fatura.md', 'text': '#gorev #acil\n\n# Faturayı öde\n'},
                    {'id': 'b', 'kind': 'task', 'source': 'tasks/etiket.md', 'text': '#yalniz-etiket\nmetin\n'}):
            db.execute('INSERT INTO records(payload) VALUES (?)', (json.dumps(row),))
        open_tasks, _, _ = recap._collect_tasks(_Store(), db, date(2026, 12, 2), lambda s: True)
        self.assertEqual(sorted(t['title'] for t in open_tasks), ['Faturayı öde', 'etiket'])


if __name__ == '__main__':
    unittest.main()
