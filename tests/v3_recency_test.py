"""Recency tie-break over Obsidian frontmatter aliases, synthetic local fixtures only."""
from pathlib import Path
import sys
import unittest

from v3_product_test import VaultCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_sync as sync

BODY = 'Nebula calibration toplanti kararlari owner Synthetic Reviewer.\n'

class RecencyAliasTest(VaultCase):
    def setUp(self):
        super().setUp()
        self.engine = sync.SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def write(self, name, frontmatter, body=BODY):
        return self.seed(name, '---\n' + frontmatter.strip() + '\n---\n' + body)

    def ranked(self):
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        return self.engine.store.retrieve('Nebula calibration toplanti kararlari', project='nebula')['records']

    def test_dates_break_ties_without_touching_either_source(self):
        for newer, older in (('modified: 2026-09-18', 'updated'), ('updated_at: 20.12.2026', 'updated_at')):
            with self.subTest(newer):
                paths = [self.write('notes/old.md', f'id: zzz\nproject: nebula\n{older}: 2020-01-01'),
                         self.write('notes/new.md', 'id: aaa\nproject: nebula\n' + newer)]
                before = [path.read_bytes() for path in paths]
                new, old = self.ranked()
                self.assertEqual((new['id'], old['id']), ('aaa', 'zzz'))
                if older == 'updated':
                    self.assertEqual((new['updated_at'], old['updated_at']), ('2026-09-18', '2020-01-01'))
                self.engine.sync()
                self.assertEqual([path.read_bytes() for path in paths], before)

    def test_explicit_date_then_alias_order_and_unsupported_values(self):
        for name, fields in {'explicit': 'updated_at: 2026-01-02\nmodified: 2019-05-05\nupdated: 2018-03-04',
            'aliases': 'date_modified: 2011-01-01\nmodified: 2022-02-02\nlast_modified: 2033-03-03',
            'prose': 'modified: 18 September 2026\nupdated: 2026',}.items():
            self.write(name + '.md', f'id: {name}\nproject: nebula\n{fields}')
        records = {r['id']: r for r in self.ranked()}
        self.assertEqual(records['explicit']['updated_at'], '2026-01-02')
        self.assertEqual(records['aliases']['updated_at'], '2022-02-02')
        prose = records['prose']
        self.assertNotIn('updated_at', prose)
        self.assertEqual((prose['modified'], prose['updated']), ('18 September 2026', 2026))

    def test_task_update_round_trip_keeps_the_alias_out_of_frontmatter(self):
        path = self.write('tasks/nebula.md', 'id: nebula-task\nkind: task\nrevision: 1\n'
                                             'project: nebula\nstatus: active\nowner: Synthetic Reviewer\n'
                                             'modified: 2026-09-18')
        self.assertEqual(self.ranked()[0]['updated_at'], '2026-09-18')
        updated = self.engine.update_task('nebula-task', 1, {'status': 'waiting'})
        self.assertEqual((updated['status'], updated['updated_at']), ('waiting', '2026-09-18'))
        metadata, body = sync.parse(path.read_text(encoding='utf-8'))
        self.assertEqual(metadata['modified'], '2026-09-18')
        self.assertNotIn('updated_at', metadata)
        self.assertEqual(body, BODY)

    def test_invalid_calendar_iso_dates_are_rejected_and_fall_through_to_valid_alias(self):
        import beyin_v3 as runtime
        for invalid in ('2026-02-30', '2026-13-45', '2026-00-00', '2026-02-30T10:00:00Z'):
            self.assertIsNone(runtime.iso_date_text(invalid), invalid)
        for valid, expected in (('2026-02-28', '2026-02-28'),
                                ('2026-12-31T10:30:00Z', '2026-12-31T10:30:00Z'),
                                ('2026/02/28', '2026-02-28'),
                                ('28.02.2026', '2026-02-28')):
            self.assertEqual(runtime.iso_date_text(valid), expected, valid)
        self.write('notes/bad-alias.md', 'id: bad-alias\nproject: nebula\nupdated: 2026-13-45\nmodified: 2026-02-28')
        self.write('notes/only-bad.md', 'id: only-bad\nproject: nebula\nupdated: 2026-02-30')
        self.write('notes/newer.md', 'id: newer\nproject: nebula\nupdated_at: 2026-06-15')
        ranked = self.ranked()
        self.assertEqual([r['id'] for r in ranked][:2], ['newer', 'bad-alias'])
        by_id = {r['id']: r for r in ranked}
        self.assertEqual(by_id['bad-alias']['updated_at'], '2026-02-28')
        self.assertNotIn('updated_at', by_id['only-bad'])
        self.assertTrue(runtime.is_task_form({'source': '📋 Templates/Görev.md', 'kind': 'task', 'due': '2026-00-00'}))
        self.assertFalse(runtime.is_task_form({'source': '📋 Templates/Görev.md', 'kind': 'task', 'due': '2026-06-15'}))

if __name__ == '__main__':
    unittest.main()
