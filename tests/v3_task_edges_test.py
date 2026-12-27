import json
import unittest
import tempfile
from pathlib import Path
import sys
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine, parse

class TaskEdgesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.vault.mkdir()
        self.state = Path(self.tmp.name) / 'state'
        self.engine = SyncEngine(self.vault, self.state)
        self.metadata = {
            'id': 'edge-task',
            'kind': 'task',
            'title': 'Edge case task',
            'status': 'active',
            'owner': 'Tester',
            'project': 'atlas',
            'visibility': 'internal'
        }

    def test_invalid_status_in_update_task(self):
        self.engine.task_create('tasks/edge.md', 'Test body.', self.metadata)
        with self.assertRaisesRegex(ValueError, "valid explicit task status required"):
            self.engine.update_task('edge-task', 1, {'status': 'archived'})

    def test_duplicate_task_id(self):
        self.engine.task_create('tasks/edge.md', 'Test body.', self.metadata)
        t2 = self.vault / 'tasks/t2.md'
        t2.write_text('---\n' + json.dumps(self.metadata) + '\n---\nTest body 2.', encoding='utf-8')
        result = self.engine.sync()
        self.assertEqual((result['status'], result['conflicts']), ('degraded', []))
        self.assertEqual([(w['source'], w['id']) for w in result['warnings'] if w['kind'] == 'duplicate_id'],
                         [('tasks/edge.md', 'edge-task'), ('tasks/t2.md', 'edge-task')])
        with self.assertRaisesRegex(ValueError, 'task not found'):  # no copy is picked, so neither can be updated
            self.engine.update_task('edge-task', 1, {'status': 'done'})

    def test_an_update_deletes_neither_side_of_a_merge_that_kept_both(self):
        path = self.vault / 'tasks/aidat.md'
        path.parent.mkdir()
        note = '---\n{\n  "id": "aidat",\n  "kind": "task",\n  "status": "active",\n%s}\n---\nAidat.\n'
        both = note % '  "next_action": "Elif ile konuş",\n  "next_action": "Hakanı ara"\n'
        path.write_text(both, encoding='utf-8')
        self.engine.sync()
        with self.assertRaisesRegex(ValueError, 'iki ayrı değerle'):
            self.engine.update_task('aidat', 1, {'owner': 'Duygu'})
        self.assertEqual(path.read_text(encoding='utf-8'), both)
        path.write_text(note % '  "next_action": "Ara",\n  "next_action": "Ara"\n', encoding='utf-8')
        self.engine.sync()
        self.engine.update_task('aidat', 2, {'owner': 'Duygu'})
        self.assertIn('Duygu', path.read_text(encoding='utf-8'))

    def test_invalid_date_format_in_due_at(self):
        self.engine.task_create('tasks/edge.md', 'Test body.', self.metadata)
        with self.assertRaisesRegex(ValueError, "due_at must be an ISO date or timestamp"):
            self.engine.update_task('edge-task', 1, {'due_at': '2025-13-45'})

    def test_invalid_date_format_in_updated_at(self):
        self.engine.task_create('tasks/edge.md', 'Test body.', self.metadata)
        with self.assertRaisesRegex(ValueError, "updated_at must be an ISO date or timestamp"):
            self.engine.update_task('edge-task', 1, {'updated_at': '2025-13-45'})

    def test_task_update_refreshes_updated_at_unless_one_is_given(self):
        old = dict(self.metadata, created_at='2026-01-05', updated_at='2026-01-05')
        self.engine.task_create('tasks/edge.md', 'Test body.', old)
        before = datetime.now().strftime('%Y-%m-%d')
        updated = self.engine.update_task('edge-task', 1, {'status': 'waiting'})
        self.assertIn(updated['updated_at'], (before, datetime.now().strftime('%Y-%m-%d')))
        self.assertEqual(updated['created_at'], '2026-01-05')
        meta, _ = parse((self.vault / 'tasks/edge.md').read_text(encoding='utf-8'))
        self.assertEqual(meta['updated_at'], updated['updated_at'])
        given = self.engine.update_task('edge-task', 2, {'updated_at': '2026-02-01'})
        self.assertEqual(given['updated_at'], '2026-02-01')

    def test_task_update_keeps_a_timestamp_that_is_not_older_than_today(self):
        stamp = datetime.now().strftime('%Y-%m-%d') + 'T23:59:00+03:00'
        future = '2999-01-01'
        for number, value in enumerate((stamp, future)):
            with self.subTest(value=value):
                name = f'edge-{number}'
                self.engine.task_create(f'tasks/{name}.md', 'Test body.', dict(self.metadata, id=name, updated_at=value))
                self.assertEqual(self.engine.update_task(name, 1, {'status': 'waiting'})['updated_at'], value)

    def test_task_update_replaces_an_updated_at_that_is_no_date(self):
        (self.vault / 'tasks').mkdir()
        for name, value in (('bad', '2099-99-99'), ('written', '05.01.2026')):
            with self.subTest(value=value):
                hand = self.vault / f'tasks/{name}.md'
                hand.write_text(f'---\nid: {name}\nkind: task\nrevision: 1\nstatus: active\nowner: Tester\n'
                                f'updated_at: "{value}"\n---\nElle.\n', encoding='utf-8')
                self.engine.sync()
                updated = self.engine.update_task(name, 1, {'status': 'waiting'})['updated_at']
                self.assertRegex(updated, r'\A20\d\d-(?:0\d|1[0-2])-[0-3]\d\Z')

    def test_task_update_adds_no_updated_at_to_a_task_without_one(self):
        (self.vault / 'tasks').mkdir()
        hand = self.vault / 'tasks/hand.md'
        hand.write_text('---\nid: hand-task\nkind: task\nrevision: 1\nstatus: active\nowner: Tester\n---\nElle.\n',
                        encoding='utf-8')
        self.engine.sync()
        self.engine.update_task('hand-task', 1, {'status': 'waiting'})
        self.assertNotIn('updated_at', parse(hand.read_text(encoding='utf-8'))[0])

    def _counted(self):
        """(finished tasks by month, finished tasks without a date) as journey counts them."""
        from beyin_v3_journey import collect_journey
        with self.engine.store._connect() as db:
            result = collect_journey(self.vault, self.state, self.engine.store, db)
        return ({row['month']: row['completed_tasks'] for row in result['months'] if row['completed_tasks']},
                result['omitted']['undated']['completed_tasks'])

    def test_a_task_closed_with_task_update_is_counted_on_the_day_it_was_closed(self):
        self.engine.task_create('tasks/edge.md', 'Test body.', dict(self.metadata, created_at='2026-01-05'))
        for revision, status in enumerate(('done', 'active', 'done', 'cancelled', 'done'), start=1):
            with self.subTest(revision=revision, status=status):
                days = [datetime.now().strftime('%Y-%m-%d')]
                self.engine.update_task('edge-task', revision, {'status': status})
                days.append(datetime.now().strftime('%Y-%m-%d'))
                meta, _ = parse((self.vault / 'tasks/edge.md').read_text(encoding='utf-8'))
                if status == 'done':
                    self.assertIn(meta['completed_at'], days)
                    self.assertEqual(self._counted(), ({meta['completed_at'][:7]: 1}, 0))
                else:
                    self.assertNotIn('completed_at', meta)
                    self.assertEqual(self._counted(), ({}, 0))

    def test_a_completion_date_is_neither_replaced_nor_guessed(self):
        (self.vault / 'tasks').mkdir()
        head = '---\nkind: task\nrevision: 1\nowner: Tester\n'
        cases = {'written': ('status: active\ncompleted_at: 2026-03-04\n', 'done', '2026-03'),
                 'other-name': ('status: active\ntamamlanma_tarihi: 2026-04-05\n', 'done', '2026-04'),
                 'closed-before': ('status: done\n', 'done', None), 'closed-by-hand': ('durum: bitti\n', 'done', None)}
        for name, (fields, status, _) in cases.items():
            (self.vault / f'tasks/{name}.md').write_text(f'{head}id: {name}\n{fields}---\nElle.\n', encoding='utf-8')
        self.engine.sync()
        for name, (_, status, month) in cases.items():
            with self.subTest(name):
                stored = self.engine.update_task(name, 1, {'status': status, 'title': 'Yeni ad'})
                self.assertEqual(stored.get('completed_at'), '2026-03-04' if name == 'written' else None)
        self.assertEqual(self._counted(), ({'2026-03': 1, '2026-04': 1}, 2))

    def test_task_create_dates_only_a_task_that_starts_and_ends_today(self):
        new = self.engine.task_create('tasks/edge.md', 'Test body.', dict(self.metadata, status='done'))
        self.assertEqual(new['completed_at'], new['created_at'])
        old = self.engine.task_create('tasks/old.md', 'Test body.',
                                      dict(self.metadata, id='old-task', status='done', created_at='2026-01-05'))
        self.assertNotIn('completed_at', old)
        self.assertEqual(self._counted(), ({new['created_at'][:7]: 1}, 1))

    def test_task_files_from_older_versions_stay_indexed(self):
        """Status and date checks guard task-create/task-update only. A task file an older
        version wrote (or a hand edit) and an Obsidian `updated` date must not drop out of
        the index on the next sync."""
        (self.vault / 'tasks').mkdir()
        (self.vault / 'tasks/hand.md').write_text(
            '---\nid: legacy-task\nkind: task\ntitle: Elle\nstatus: todo\nowner: Tester\n'
            'due_at: 2026-10-10 sabah\nrevision: 1\n---\nElle yazilmis gorev.\n', encoding='utf-8')
        (self.vault / 'obsidian.md').write_text(
            '---\nupdated: 2026-10-08 (Persembe)\n---\nObsidian notu.\n', encoding='utf-8')
        result = self.engine.sync()
        self.assertEqual(result['warnings'], [])
        with self.engine.store._connect() as db:
            ids = {row[0] for row in db.execute('SELECT id FROM records')}
        self.assertIn('legacy-task', ids)
        self.assertEqual(len(ids), 2)

    def test_task_update_points_to_sync_when_the_task_is_missing(self):
        with self.assertRaisesRegex(ValueError, "^task not found: 'edge-task'; check the id, then run sync"):
            self.engine.update_task('edge-task', 1, {'status': 'done'})
        self.engine.task_create('tasks/edge.md', 'Ödeme şartı.', self.metadata)
        task = self.vault / 'tasks/edge.md'
        task.write_bytes(task.read_text(encoding='utf-8').encode('cp1254'))
        self.assertIn('tasks/edge.md', [warning.get('source') for warning in self.engine.sync()['warnings']])
        with self.assertRaisesRegex(ValueError, "task not found: 'edge-task'; .*run sync"):
            self.engine.update_task('edge-task', 1, {'status': 'done'})

    def test_a_missing_task_does_not_name_an_unindexed_private_note(self):
        for folder in ('Oda', 'tasks'):
            (self.vault / folder).mkdir(exist_ok=True)
        for name, visibility in (('Oda/ilac.md', 'private'), ('tasks/b.md', 'internal')):
            (self.vault / name).write_text(
                f'---\nid: same-id\nkind: task\ntitle: Deneme\nstatus: todo\nowner: Tester\nrevision: 1\n'
                f'visibility: {visibility}\n---\nGovde.\n', encoding='utf-8')
        self.engine.sync()
        with self.assertRaises(ValueError) as caught:
            self.engine.update_task('typo', 1, {'status': 'done'})
        self.assertNotIn('ilac', str(caught.exception))

    def test_task_create_checks_dates_the_same_on_every_python(self):
        for due in ('2026-10-10 sabah', '2026-10-15T24:00:00', '2025-13-45'):
            with self.subTest(due=due), self.assertRaisesRegex(ValueError, 'due_at must be an ISO date or timestamp'):
                self.engine.task_create('tasks/dated.md', 'Body.', dict(self.metadata, due_at=due))
        created = self.engine.task_create('tasks/dated.md', 'Body.',
                                          dict(self.metadata, due_at='2026-10-15T09:30:00+03:00'))
        self.assertEqual(created['due_at'], '2026-10-15T09:30:00+03:00')

if __name__ == '__main__':
    unittest.main()
