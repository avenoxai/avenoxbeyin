"""Task-create regression for double-frontmatter and metadata loss."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine, parse, render


class TaskCreateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name)/'vault'
        self.vault.mkdir()
        self.state = Path(self.tmp.name)/'state'
        self.engine = SyncEngine(self.vault, self.state)
        self.metadata = {'id': 'atlas-task', 'title': 'Prepare launch', 'status': 'active', 'owner': 'Synthetic Owner', 'project': 'atlas', 'visibility': 'internal', 'facts': {'reason': 'Approved synthetic task'}}

    def test_cli_creates_one_frontmatter_and_readbacks_all_task_fields(self):
        payload = {'source': 'tasks/atlas.md', 'text': 'Prepare the synthetic launch.', 'metadata': self.metadata}
        r = subprocess.run([sys.executable,str(ROOT/'scripts/beyin_v3.py'),'--vault',str(self.vault),'--state',str(self.state),'task-create'],input=json.dumps(payload),text=True,capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        record = json.loads(r.stdout)
        self.assertEqual(record['revision'], 1)
        self.assertEqual(record['kind'], 'task')
        for name, value in self.metadata.items():
            self.assertEqual(record[name], value)
        metadata, body = parse((self.vault/'tasks/atlas.md').read_text())
        self.assertEqual(metadata['status'], 'active')
        self.assertEqual(body, 'Prepare the synthetic launch.\n')
        self.assertEqual((self.vault/'tasks/atlas.md').read_text().count('---'), 2)

    def test_the_skill_sample_accepts_the_due_date_field_it_names(self):
        skill = (ROOT/'template/.claude/scripts/beyin_v3_rehber.py').read_text(encoding='utf-8')
        sample = json.loads(next(line for line in skill.splitlines() if line.startswith('{"source":"tasks/')))
        self.assertIn('`due_at`', skill)
        metadata = {**sample['metadata'], 'id': 'due-task', 'project': 'atlas', 'due_at': '2027-01-15'}
        record = self.engine.task_create(sample['source'], sample['text'], metadata)
        self.assertEqual(record['due_at'], '2027-01-15')

    def test_note_create_rejects_embedded_frontmatter_without_writes(self):
        with self.assertRaisesRegex(ValueError, 'frontmatter'):
            self.engine.note_create('notes/bad.md', '---\n{"status":"active"}\n---\nTask body', {'kind': 'fact'})
        self.assertFalse((self.vault/'notes/bad.md').exists())

    def test_note_create_requires_dedicated_task_command(self):
        with self.assertRaisesRegex(ValueError, 'task-create'):
            self.engine.note_create('notes/bad.md', 'Task body', {'kind': 'task'})
        self.assertFalse((self.vault/'notes/bad.md').exists())

    def test_unrelated_bad_source_does_not_turn_new_note_or_task_into_false_failure(self):
        (self.vault/'unrelated.md').write_text('---\nproject: [a, b]\n---\nUnrelated malformed metadata.\n')
        note = self.engine.note_create('notes/good.md', 'Usable note', {'project': None})
        self.assertEqual(note['status'], 'succeeded')
        self.assertEqual(note['source_sync']['status'], 'degraded')
        self.assertEqual((note['warnings'], note['source_sync']['warning_count']), ([], 1))  # it is about another note
        task = self.engine.task_create('tasks/good.md', 'Usable task', self.metadata)
        self.assertEqual(task['source_sync']['status'], 'degraded')
        self.assertEqual((task['warnings'], task['source_sync']['warning_count']), ([], 1))
        self.assertTrue((self.vault/'notes/good.md').is_file())
        self.assertTrue((self.vault/'tasks/good.md').is_file())

    def test_task_create_rejects_unreadable_markdown_before_writing(self):
        for name, body, facts, reason in (
            ('nested', 'Task body', {'visibility': 'internal'}, 'nested visibility'),
            ('markers', '<<<<<<< HEAD\nfirst\n=======\nsecond\n>>>>>>> branch', {}, 'unresolved git conflict'),
        ):
            with self.subTest(reason=reason):
                source = f'tasks/{name}.md'
                metadata = dict(self.metadata, id=name, facts=facts)
                with self.assertRaisesRegex(ValueError, reason):
                    self.engine.task_create(source, body, metadata)
                self.assertFalse((self.vault / source).exists())
                self.assertEqual(self.engine.sync()['status'], 'succeeded')
                self.assertFalse((self.vault / source).exists())
                task = self.engine.task_create(source, 'Corrected body', dict(self.metadata, id=name))
                self.assertEqual(task['revision'], 1)

    def test_task_update_keeps_the_readable_revision_when_new_frontmatter_is_invalid(self):
        task = self.engine.task_create('tasks/atlas.md', 'Original body', self.metadata)
        path = self.vault / task['source']
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'nested visibility'):
            self.engine.update_task(task['id'], 1, {'facts': {'visibility': 'internal'}})
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(path.read_bytes(), before)
        updated = self.engine.update_task(task['id'], 1, {'status': 'waiting'})
        self.assertEqual((updated['revision'], updated['status']), (2, 'waiting'))

    def test_invalid_required_task_metadata_never_writes(self):
        for patch in ({'id': ''}, {'owner': ''}, {'status': 'almost-done'}, {'revision': 2}):
            with self.subTest(patch=patch):
                with self.assertRaises(ValueError):
                    self.engine.task_create('tasks/bad.md', 'Task body', dict(self.metadata, **patch))
                self.assertFalse((self.vault/'tasks/bad.md').exists())

    def test_task_update_rejects_invalid_supplied_text_fields_before_writing(self):
        task = self.engine.task_create('tasks/good.md', 'Task body', self.metadata)
        path = self.vault / task['source']
        for changes, message in (
            ({'owner': None}, 'explicit task owner required'),
            ({'owner': '  '}, 'explicit task owner required'),
            ({'title': []}, 'task metadata text fields must be strings'),
            ({'next_action': 42}, 'task metadata text fields must be strings'),
        ):
            with self.subTest(changes=changes):
                original = path.read_bytes()
                metadata, _ = parse(original.decode('utf-8'))
                revision = metadata['revision']
                with self.assertRaisesRegex(ValueError, message):
                    self.engine.update_task(task['id'], revision, changes)
                self.assertEqual(path.read_bytes(), original)
                with self.engine.store._connect() as db:
                    payload, = db.execute('SELECT payload FROM records WHERE id=?', (task['id'],)).fetchone()
                self.assertEqual(json.loads(payload)['revision'], revision)

    def test_task_update_closes_a_task_and_clears_its_next_action_with_null(self):
        self.engine.task_create('tasks/good.md', 'Task body', dict(self.metadata, next_action='Call Ada'))
        task = self.engine.update_task(self.metadata['id'], 1, {'status': 'done', 'next_action': None})
        self.assertEqual((task['status'], task['next_action'], task['revision']), ('done', None, 2))
        with self.assertRaisesRegex(ValueError, 'must be strings: title'):  # the refusal names the field
            self.engine.update_task(self.metadata['id'], 2, {'title': 2026, 'next_action': None})

    def test_task_update_keeps_the_bom_and_line_endings_of_the_task_file(self):
        header = '---\nid: atlas-task\nkind: task\nrevision: 1\nstatus: active\nowner: ben\n---\n'
        body = 'Birinci satır\n\n| a | b |\n---\nson satır, satır sonu yok'
        path = self.vault / 'tasks/atlas.md'
        path.parent.mkdir()
        for bom, newline in (('\ufeff', '\r\n'), ('', '\r\n'), ('\ufeff', '\n'), ('', '\n')):
            with self.subTest(bom=bool(bom), newline=newline):
                path.write_bytes((bom + (header + body).replace('\n', newline)).encode('utf-8'))
                self.engine.sync()
                revision = next(r for r in self.engine.store._records() if r['id'] == 'atlas-task')['revision']
                self.engine.update_task('atlas-task', revision, {'status': 'waiting'})
                text = path.read_bytes().decode('utf-8')
                self.assertEqual(text.startswith('\ufeff'), bool(bom))
                self.assertEqual(text.count('\ufeff'), len(bom))
                self.assertEqual(text.count('\r\n'), text.count('\n') if newline == '\r\n' else 0)
                self.assertTrue(text.endswith('---' + newline + body.replace('\n', newline)))
                self.assertEqual(parse(text)[0]['status'], 'waiting')

    def test_task_update_allows_unrelated_changes_to_legacy_invalid_fields(self):
        path = self.vault / 'tasks/legacy.md'
        path.parent.mkdir()
        metadata = dict(self.metadata, kind='task', revision=1, owner=None, title=[], next_action=42)
        path.write_text(render(metadata, 'Legacy body\n'), encoding='utf-8')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        task = self.engine.update_task(metadata['id'], 1, {'status': 'waiting'})
        self.assertEqual((task['status'], task['revision']), ('waiting', 2))
        stored, _ = parse(path.read_text(encoding='utf-8'))
        for field in ('owner', 'title', 'next_action'):
            self.assertEqual(stored[field], metadata[field])
        repaired = self.engine.update_task(metadata['id'], 2, {'owner': 'Ada', 'title': 'Repaired'})
        self.assertEqual((repaired['owner'], repaired['title'], repaired['revision']), ('Ada', 'Repaired', 3))

    def test_task_create_rejects_embedded_frontmatter_and_existing_file(self):
        with self.assertRaisesRegex(ValueError, 'frontmatter'):
            self.engine.task_create('tasks/bad.md', '---\nstatus: active\n---\nTask', self.metadata)
        self.engine.task_create('tasks/good.md', 'Original body', self.metadata)
        original = (self.vault/'tasks/good.md').read_bytes()
        with self.assertRaises(ValueError):
            self.engine.task_create('tasks/good.md', 'Overwrite', dict(self.metadata, id='other'))
        self.assertEqual((self.vault/'tasks/good.md').read_bytes(), original)

    def test_existing_double_frontmatter_task_is_not_partial_success(self):
        p = self.vault/'notes/legacy-bad.md'
        p.parent.mkdir()
        original = '---\n{"kind":"task"}\n---\n---\n{"id":"wrong-task","status":"active"}\n---\nTask body'
        p.write_text(original, encoding='utf-8')
        result = self.engine.sync()
        self.assertEqual(result['status'], 'degraded')
        self.assertTrue(self.engine.store.retrieve('Task body')['abstained'])
        self.assertEqual(p.read_text(), original)

    def test_task_create_auto_populates_timestamps_and_preserves_explicit_dates(self):
        # Default behavior: no updated_at or created_at passed in metadata
        task = self.engine.task_create('tasks/auto-date.md', 'Auto dated task body.', self.metadata)
        self.assertEqual(task['status'], 'active')
        meta, _ = parse((self.vault / 'tasks/auto-date.md').read_text(encoding='utf-8'))
        self.assertIn('updated_at', meta)
        self.assertIn('created_at', meta)
        self.assertEqual(meta['updated_at'], meta['created_at'])

        # Explicit dates preserved
        explicit_meta = dict(self.metadata, id='explicit-task', created_at='2026-09-01', updated_at='2026-09-15')
        task2 = self.engine.task_create('tasks/explicit-date.md', 'Explicit dated task.', explicit_meta)
        self.assertEqual(task2['status'], 'active')
        meta2, _ = parse((self.vault / 'tasks/explicit-date.md').read_text(encoding='utf-8'))
        self.assertEqual(meta2['created_at'], '2026-09-01')
        self.assertEqual(meta2['updated_at'], '2026-09-15')

    def test_default_dates_are_the_local_day(self):
        for hours, instant, day in ((3, '2026-12-24T22:30:00+00:00', '2026-12-25'),
                                    (-9, '2026-12-25T03:00:00+00:00', '2026-12-24')):
            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return cls.fromisoformat(instant).astimezone(tz)

                def astimezone(self, tz=None):
                    return super().astimezone(tz or timezone(timedelta(hours=hours)))

            with self.subTest(hours=hours):
                source = 'tasks/local-day%d.md' % hours
                with patch('beyin_v3_sync.datetime', Clock):
                    self.engine.task_create(source, 'Task body.', dict(self.metadata, id='local-day%d' % hours))
                meta, _ = parse((self.vault / source).read_text(encoding='utf-8'))
                self.assertEqual((meta['created_at'], meta['updated_at']), (day, day))


if __name__ == '__main__':
    unittest.main()
