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

    def task_screen(self):
        return lambda record: record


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

    def test_only_public_tasks_are_shown_and_tag_lines_are_not_titles(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE records(id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
        for name, fields in [('a', dict(title='Open public')), ('b', dict(title='Hidden bool', private=True)),
                             ('c', dict(title='Hidden tag', tags=['gizli'])),
                             ('fatura', dict(text='#gorev #acil\n\n# Faturayı öde\n')),
                             ('etiket', dict(text='#yalniz-etiket\nmetin\n'))]:
            row = dict(id=name, kind='task', source=f'tasks/{name}.md', **fields)
            db.execute('INSERT INTO records(payload) VALUES (?)', (json.dumps(row),))
        tasks, overdue, _ = recap._collect_tasks(_Store(), db, date(2026, 12, 2), lambda s: True)
        self.assertEqual(sorted(t['title'] for t in tasks), ['Faturayı öde', 'Open public', 'etiket'])
        self.assertEqual(overdue, [])


if __name__ == '__main__':
    unittest.main()
