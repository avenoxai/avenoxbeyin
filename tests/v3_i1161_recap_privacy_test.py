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

    def test_source_filter_rejects_drive_relative_rooted_paths(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            vault, state = root / 'vault', root / 'state'
            (vault / 'receipts').mkdir(parents=True)
            (vault / 'TopOnly').mkdir(parents=True)
            state.mkdir()
            receipt = vault / 'receipts' / 'r1.md'
            receipt.write_text('---\nkind: receipt\nvisibility: internal\n---\n# r1\n', encoding='utf-8')
            broken = vault / 'TopOnly' / 'broken.md'
            broken.write_text('---\nunterminated\n', encoding='utf-8')
            (state / 'index-root.json').write_text(
                json.dumps({'schema': 1, 'root_excluded_dirs': ['TopOnly']}), encoding='utf-8')
            allowed = recap.source_filter(vault, state)
            self.assertFalse(allowed('receipts/r1.md', reference=True))
            self.assertFalse(allowed('TopOnly/broken.md', broken=True))
            self.assertFalse(allowed('/receipts/r1.md', reference=True))
            if os.name == 'nt':
                rel_receipt = receipt.relative_to(vault.anchor)
                rel_broken = broken.relative_to(vault.anchor)
                for prefix in ('/', '\\'):
                    self.assertFalse(allowed(prefix + rel_receipt.as_posix(), reference=True))
                    self.assertFalse(allowed(prefix + str(rel_receipt), reference=True))
                    self.assertFalse(allowed(prefix + rel_broken.as_posix(), broken=True))
                    self.assertFalse(allowed(prefix + str(rel_broken), broken=True))
                self.assertFalse(allowed(vault.drive + 'receipts/r1.md', reference=True))


if __name__ == '__main__':
    unittest.main()
