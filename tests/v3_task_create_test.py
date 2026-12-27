"""task-create and task-update: fields, dates, ids, and what a refused request leaves behind."""
from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

from beyin_v3_journey import collect_journey
from beyin_v3_sync import SyncEngine, _hash, parse, render
from v3_in_process import as_text
from v3_package_helpers import inherited_env, run_python

SPEC = importlib.util.spec_from_file_location('task_create_cli', ROOT / 'scripts/beyin_v3.py')
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)


def today():
    return datetime.now().strftime('%Y-%m-%d')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.vault.mkdir()
        self.state = Path(self.tmp.name) / 'state'
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.metadata = {'id': 'atlas-task', 'title': 'Prepare launch', 'status': 'active', 'owner': 'Synthetic Owner',
                         'project': 'atlas', 'visibility': 'internal', 'facts': {'reason': 'Approved synthetic task'}}

    def create(self, source='tasks/atlas.md', text='Task body.', **metadata):
        return self.engine.task_create(source, text, dict(self.metadata, **metadata))

    def update(self, revision, task='atlas-task', **changes):
        return self.engine.update_task(task, revision, changes)

    def write(self, name, fields, body='Elle.\n'):
        """A task file as a person or an older version wrote it."""
        path = self.vault / f'tasks/{name}.md'
        path.parent.mkdir(exist_ok=True)
        head = f'---\nid: {name}\nkind: task\nrevision: 1\nowner: Tester\n'
        path.write_text(f'{head}{fields}---\n{body}', encoding='utf-8')
        return path

    def stored(self, source='tasks/atlas.md'):
        return parse((self.vault / source).read_text(encoding='utf-8'))[0]

    def invoke(self, command, payload):
        """(result, exit code) of one command in this process."""
        argv = ['--vault', str(self.vault), '--state', str(self.state), command]
        with patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))):
            return cli.main(argv, return_result=True)


class RequestTest(Base):
    def test_commands_answer_on_stdout_and_refuse_on_stderr(self):
        def run(command, payload, code=0):
            done = as_text(run_python(ROOT / 'scripts/beyin_v3.py', [
                '--vault', self.vault, '--state', self.state, command], ROOT,
                inherited_env(PYTHONIOENCODING='utf-8'), payload))
            self.assertEqual(done.returncode, code, done.stdout + done.stderr)
            self.assertNotIn('Traceback', done.stderr)
            return json.loads(done.stderr if code else done.stdout)
        record = run('task-create', {'source': 'tasks/atlas.md', 'content': 'Prepare the synthetic launch.',
                                     'metadata': self.metadata})
        self.assertEqual((record['revision'], record['kind']), (1, 'task'))
        self.assertEqual({name: record[name] for name in self.metadata}, self.metadata)
        text = (self.vault / 'tasks/atlas.md').read_text(encoding='utf-8')
        metadata, body = parse(text)
        self.assertEqual((metadata['status'], body), ('active', 'Prepare the synthetic launch.\n'))
        self.assertEqual(text.count('---'), 2)
        for command, payload in (('task-create', {'source': 'tasks/no-meta.md', 'content': 'Body'}),
                                 ('task-update', {'id': 'atlas-task', 'expected_revision': 1})):
            with self.subTest(command=command):
                self.assertEqual(run(command, payload, code=1)['error'], 'ValueError')

    def test_content_is_an_alias_of_text(self):
        for index, body in enumerate(({'content': 'Same body.'}, {'text': 'Same body.', 'content': 'Same body.'},
                                      {'text': 'Same body.', 'content': None})):
            with self.subTest(body=body):
                source = f'tasks/{index}.md'
                result, code = self.invoke('task-create', {
                    'source': source, 'metadata': dict(self.metadata, id=f't{index}'), **body})
                self.assertEqual((code, result['id'], result['kind']), (0, f't{index}', 'task'), result)
                metadata, text = parse((self.vault / source).read_text(encoding='utf-8'))
                self.assertEqual((metadata['id'], text), (f't{index}', 'Same body.\n'))

    def test_missing_conflicting_or_malformed_fields_return_value_error(self):
        source, meta = {'source': 'tasks/a.md'}, {'metadata': self.metadata}
        done = {'changes': {'status': 'done'}}
        for command, payload, message in (
                *((command, payload, 'JSON object') for command in ('task-create', 'task-update')
                  for payload in ([], 'not-a-dict', None)),
                ('task-create', {}, 'source'),
                ('task-create', {'text': 'body', **meta}, 'source'),
                ('task-create', {'source': '', 'text': 'body', **meta}, 'source'),
                ('task-create', {'source': 123, 'text': 'body', **meta}, 'source'),
                ('task-create', {**source, **meta}, 'text'),
                ('task-create', {**source, 'content': '   ', **meta}, 'text'),
                ('task-create', {**source, 'text': 'a', 'content': 'b', **meta}, 'not both with different values'),
                ('task-create', {**source, 'text': 'body'}, 'metadata'),
                ('task-create', {**source, 'content': 'body'}, 'metadata'),
                ('task-create', {**source, 'text': 'body', 'metadata': None}, 'metadata'),
                ('task-create', {**source, 'text': 'body', 'metadata': ['bad']}, 'metadata'),
                ('task-update', {}, 'id'),
                ('task-update', {'expected_revision': 1, **done}, 'id'),
                ('task-update', {'id': '', 'expected_revision': 1, **done}, 'id'),
                ('task-update', {'id': 123, 'expected_revision': 1, **done}, 'id'),
                ('task-update', {'id': 't1', **done}, 'expected_revision'),
                ('task-update', {'id': 't1', 'expected_revision': '1', **done}, 'expected_revision'),
                ('task-update', {'id': 't1', 'expected_revision': True, **done}, 'expected_revision'),
                ('task-update', {'id': 't1', 'expected_revision': 1}, 'changes'),
                ('task-update', {'id': 't1', 'expected_revision': 1, 'changes': ['bad']}, 'changes'),
                ('task-update', {'id': 'no-such-task', 'expected_revision': 1, **done}, 'no-such-task')):
            with self.subTest(command=command, payload=payload):
                result, code = self.invoke(command, payload)
                self.assertEqual((code, result['error']), (1, 'ValueError'), result)
                self.assertIn(message, result['message'])
        self.assertFalse((self.vault / 'tasks/a.md').exists())
        self.create()
        result, code = self.invoke('task-update', {'id': 'atlas-task', 'expected_revision': 1,
                                                   'changes': {'status': 'waiting'}})
        self.assertEqual((code, result['status'], result['revision']), (0, 'waiting', 2))

    def test_unsupported_task_metadata_names_the_fields_and_never_a_value(self):
        secret = 'sk-ant-api03-' + 'Ab1Cd2Ef3Gh4Ij5Kl6Mn7'
        self.create()
        for fields, named in (
                (['remote_allowed'], 'remote_allowed'),
                (['remote_allowed', 'öncelik'], 'remote_allowed, öncelik'),
                (['Müşteri Ayşe 5000 TL', secret, 'x' * 41, 'etiket'], 'etiket, 3 more'),
                ([secret], '1 more'),
                ([f'alan{i:02}' for i in range(12)], ', '.join(f'alan{i:02}' for i in range(10)) + ', 2 more')):
            with self.subTest(named):
                extra = dict.fromkeys(fields, 'DEGER')
                with self.assertRaises(ValueError) as refused:
                    self.create('tasks/yeni.md', id='yeni', **extra)
                self.assertEqual(str(refused.exception), 'unsupported task metadata: ' + named)
                with self.assertRaises(ValueError) as refused:
                    self.update(1, status='done', **extra)
                self.assertEqual(str(refused.exception), 'unsupported task metadata changes: ' + named)
        result, code = self.invoke('task-create', {'source': 'tasks/yeni.md', 'text': 'Metin.',
                                                   'metadata': dict(self.metadata, id='yeni', remote_allowed=False)})
        self.assertEqual((code, result['message']), (1, 'unsupported task metadata: remote_allowed'))
        self.assertFalse((self.vault / 'tasks/yeni.md').exists())
        with self.assertRaisesRegex(ValueError, '^unsupported task metadata changes$'):
            self.engine.update_task('atlas-task', 1, ['status'])

    def test_the_skill_sample_accepts_the_due_date_field_it_names(self):
        skill = (ROOT / 'template/.claude/scripts/beyin_v3_rehber.py').read_text(encoding='utf-8')
        sample = json.loads(next(line for line in skill.splitlines() if line.startswith('{"source":"tasks/')))
        self.assertIn('`due_at`', skill)
        metadata = {**sample['metadata'], 'id': 'due-task', 'project': 'atlas', 'due_at': '2027-01-15'}
        self.assertEqual(self.engine.task_create(sample['source'], sample['text'], metadata)['due_at'], '2027-01-15')


class CreateTest(Base):
    def test_a_refused_create_writes_nothing(self):
        conflict = '<<<<<<< HEAD\nfirst\n=======\nsecond\n>>>>>>> branch'
        for text, metadata, message in (
                ('Task body', {'id': ''}, ''), ('Task body', {'owner': ''}, ''),
                ('Task body', {'status': 'almost-done'}, ''), ('Task body', {'revision': 2}, ''),
                ('---\nstatus: active\n---\nTask', {}, 'frontmatter'),
                ('Task body', {'facts': {'visibility': 'internal'}}, 'nested visibility'),
                (conflict, {'facts': {}}, 'unresolved git conflict'),
                # The same answer on every Python version.
                ('Task body', {'due_at': '2026-10-10 sabah'}, 'due_at must be an ISO date or timestamp'),
                ('Task body', {'due_at': '2026-10-15T24:00:00'}, 'due_at must be an ISO date or timestamp'),
                ('Task body', {'due_at': '2025-13-45'}, 'due_at must be an ISO date or timestamp')):
            with self.subTest(text=text, metadata=metadata):
                with self.assertRaisesRegex(ValueError, message):
                    self.create('tasks/bad.md', text, **metadata)
                self.assertFalse((self.vault / 'tasks/bad.md').exists())
                # No journal entry is left that a later sync would finish.
                self.assertEqual(self.engine.sync()['status'], 'succeeded')
                self.assertFalse((self.vault / 'tasks/bad.md').exists())
        created = self.create('tasks/bad.md', 'Corrected body', due_at='2026-10-15T09:30:00+03:00')
        self.assertEqual((created['revision'], created['due_at']), (1, '2026-10-15T09:30:00+03:00'))
        original = (self.vault / 'tasks/bad.md').read_bytes()
        with self.assertRaises(ValueError):
            self.create('tasks/bad.md', 'Overwrite', id='other')
        self.assertEqual((self.vault / 'tasks/bad.md').read_bytes(), original)

    def test_note_create_takes_neither_frontmatter_nor_a_task(self):
        for text, kind, message in (('---\n{"status":"active"}\n---\nTask body', 'fact', 'frontmatter'),
                                    ('Task body', 'task', 'task-create')):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, message):
                self.engine.note_create('notes/bad.md', text, {'kind': kind})
            self.assertFalse((self.vault / 'notes/bad.md').exists())

    def test_unrelated_bad_source_does_not_turn_new_note_or_task_into_false_failure(self):
        (self.vault / 'unrelated.md').write_text('---\nproject: [a, b]\n---\nUnrelated malformed metadata.\n')
        note = self.engine.note_create('notes/good.md', 'Usable note', {'project': None})
        self.assertEqual(note['status'], 'succeeded')
        for result in (note, self.create('tasks/good.md')):
            self.assertEqual(result['source_sync']['status'], 'degraded')
            self.assertEqual((result['warnings'], result['source_sync']['warning_count']), ([], 1))
            self.assertTrue((self.vault / result['source']).is_file())

    def test_existing_double_frontmatter_task_is_not_partial_success(self):
        path = self.vault / 'notes/legacy-bad.md'
        path.parent.mkdir()
        original = '---\n{"kind":"task"}\n---\n---\n{"id":"wrong-task","status":"active"}\n---\nTask body'
        path.write_text(original, encoding='utf-8')
        self.assertEqual(self.engine.sync()['status'], 'degraded')
        self.assertTrue(self.engine.store.retrieve('Task body')['abstained'])
        self.assertEqual(path.read_text(), original)

    def test_dates_are_added_only_when_none_are_given(self):
        self.create()
        self.assertEqual(self.stored()['updated_at'], self.stored()['created_at'])
        self.create('tasks/given.md', id='given', created_at='2026-09-01', updated_at='2026-09-15')
        given = self.stored('tasks/given.md')
        self.assertEqual((given['created_at'], given['updated_at']), ('2026-09-01', '2026-09-15'))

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

    def test_the_id_of_a_deleted_task_is_never_used_again(self):
        for case in ('high-water', 'events-only'):
            with self.subTest(case=case):
                path = self.vault / f'tasks/{case}.md'
                self.create(f'tasks/{case}.md', id=case)
                self.assertEqual(self.update(1, case, status='waiting')['revision'], 2)
                path.unlink()
                self.engine.sync()
                with self.engine.store._connect() as db:
                    self.assertEqual(db.execute('SELECT revision FROM markdown_task_revisions WHERE id_hash=?',
                                                (_hash(case),)).fetchone(), (2,))
                    if case == 'events-only':  # an older release left only the events history
                        db.execute('DELETE FROM markdown_task_revisions WHERE id_hash=?', (_hash(case),))
                for source in (f'tasks/{case}.md', 'tasks/second.md'):
                    with self.assertRaisesRegex(ValueError, 'previously used'):
                        self.create(source, id=case)
                    self.assertFalse((self.vault / source).exists())
                self.assertEqual(list(self.engine.journal.glob('*.json')), [])
                with self.engine.store._connect() as db:
                    self.assertIsNone(db.execute('SELECT payload FROM records WHERE id=?', (case,)).fetchone())
                # The path of the deleted task is free for a new id.
                created = self.create(f'tasks/{case}.md', id=case + '-new')
                self.assertEqual((created['id'], created['revision']), (case + '-new', 1))
                self.assertTrue(path.exists())
                with self.engine.store._connect() as db:
                    row = db.execute('SELECT payload FROM records WHERE id=?', (case + '-new',)).fetchone()
                self.assertEqual(json.loads(row[0])['revision'], 1)


class UpdateTest(Base):
    def test_a_refused_update_keeps_the_file_and_its_indexed_revision(self):
        path = self.vault / self.create()['source']
        before = path.read_bytes()
        for changes, message in (
                ({'owner': None}, 'explicit task owner required'),
                ({'owner': '  '}, 'explicit task owner required'),
                ({'title': []}, 'task metadata text fields must be strings'),
                ({'next_action': 42}, 'task metadata text fields must be strings'),
                ({'title': 2026, 'next_action': None}, 'must be strings: title'),  # the refusal names the field
                ({'status': 'archived'}, 'valid explicit task status required'),
                ({'due_at': '2025-13-45'}, 'due_at must be an ISO date or timestamp'),
                ({'updated_at': '2025-13-45'}, 'updated_at must be an ISO date or timestamp'),
                ({'facts': {'visibility': 'internal'}}, 'nested visibility')):
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(ValueError, message):
                    self.update(1, **changes)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(self.engine.sync()['status'], 'succeeded')
                self.assertEqual(path.read_bytes(), before)
                with self.engine.store._connect() as db:
                    payload, = db.execute('SELECT payload FROM records WHERE id=?', ('atlas-task',)).fetchone()
                self.assertEqual(json.loads(payload)['revision'], 1)
        updated = self.update(1, status='waiting')
        self.assertEqual((updated['revision'], updated['status']), (2, 'waiting'))

    def test_task_update_closes_a_task_and_clears_its_next_action_with_null(self):
        self.create(next_action='Call Ada')
        task = self.update(1, status='done', next_action=None)
        self.assertEqual((task['status'], task['next_action'], task['revision']), ('done', None, 2))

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

    def test_neither_copy_of_a_duplicate_id_can_be_updated(self):
        self.create()
        (self.vault / 'tasks/t2.md').write_text('---\n' + json.dumps(dict(self.metadata, kind='task'))
                                                + '\n---\nTest body 2.', encoding='utf-8')
        result = self.engine.sync()
        self.assertEqual((result['status'], result['conflicts']), ('degraded', []))
        self.assertEqual([(w['source'], w['id']) for w in result['warnings'] if w['kind'] == 'duplicate_id'],
                         [('tasks/atlas.md', 'atlas-task'), ('tasks/t2.md', 'atlas-task')])
        with self.assertRaisesRegex(ValueError, 'task not found'):
            self.update(1, status='done')

    def test_a_missing_task_points_to_sync(self):
        with self.assertRaisesRegex(ValueError, "^task not found: 'atlas-task'; check the id, then run sync"):
            self.update(1, status='done')
        self.create(text='Ödeme şartı.')
        task = self.vault / 'tasks/atlas.md'
        task.write_bytes(task.read_text(encoding='utf-8').encode('cp1254'))
        self.assertIn('tasks/atlas.md', [warning.get('source') for warning in self.engine.sync()['warnings']])
        with self.assertRaisesRegex(ValueError, "task not found: 'atlas-task'; .*run sync"):
            self.update(1, status='done')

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

    def test_task_files_from_older_versions_stay_indexed(self):
        # Status and date checks guard the two commands only; sync takes what a person or an older version wrote.
        self.write('legacy-task', 'title: Elle\nstatus: todo\ndue_at: 2026-10-10 sabah\n')
        (self.vault / 'obsidian.md').write_text(
            '---\nupdated: 2026-10-08 (Persembe)\n---\nObsidian notu.\n', encoding='utf-8')
        self.assertEqual(self.engine.sync()['warnings'], [])
        with self.engine.store._connect() as db:
            ids = {row[0] for row in db.execute('SELECT id FROM records')}
        self.assertIn('legacy-task', ids)
        self.assertEqual(len(ids), 2)


class DateTest(Base):
    def counted(self):
        """(finished tasks by month, finished tasks without a date) as journey counts them."""
        with self.engine.store._connect() as db:
            result = collect_journey(self.vault, self.state, self.engine.store, db)
        return ({row['month']: row['completed_tasks'] for row in result['months'] if row['completed_tasks']},
                result['omitted']['undated']['completed_tasks'])

    def test_task_update_refreshes_updated_at_unless_one_is_given(self):
        self.create(created_at='2026-01-05', updated_at='2026-01-05')
        before = today()
        updated = self.update(1, status='waiting')
        self.assertIn(updated['updated_at'], (before, today()))
        self.assertEqual(updated['created_at'], '2026-01-05')
        self.assertEqual(self.stored()['updated_at'], updated['updated_at'])
        self.assertEqual(self.update(2, updated_at='2026-02-01')['updated_at'], '2026-02-01')

    def test_task_update_keeps_a_timestamp_that_is_not_older_than_today(self):
        for number, value in enumerate((today() + 'T23:59:00+03:00', '2999-01-01')):
            with self.subTest(value=value):
                self.create(f'tasks/{number}.md', id=f'edge-{number}', updated_at=value)
                self.assertEqual(self.update(1, f'edge-{number}', status='waiting')['updated_at'], value)

    def test_task_update_replaces_an_updated_at_that_is_no_date_and_adds_none(self):
        for name, value in (('bad', '2099-99-99'), ('written', '05.01.2026')):
            with self.subTest(value=value):
                self.write(name, f'status: active\nupdated_at: "{value}"\n')
                self.engine.sync()
                self.assertRegex(self.update(1, name, status='waiting')['updated_at'],
                                 r'\A20\d\d-(?:0\d|1[0-2])-[0-3]\d\Z')
        self.write('hand', 'status: active\n')
        self.engine.sync()
        self.update(1, 'hand', status='waiting')
        self.assertNotIn('updated_at', self.stored('tasks/hand.md'))

    def test_a_task_closed_with_task_update_is_counted_on_the_day_it_was_closed(self):
        self.create(created_at='2026-01-05')
        for revision, status in enumerate(('done', 'active', 'done', 'cancelled', 'done'), start=1):
            with self.subTest(revision=revision, status=status):
                before = today()
                self.update(revision, status=status)
                stored = self.stored()
                if status == 'done':
                    self.assertIn(stored['completed_at'], (before, today()))
                    self.assertEqual(self.counted(), ({stored['completed_at'][:7]: 1}, 0))
                else:
                    self.assertNotIn('completed_at', stored)
                    self.assertEqual(self.counted(), ({}, 0))

    def test_a_completion_date_is_neither_replaced_nor_guessed(self):
        cases = {'written': 'status: active\ncompleted_at: 2026-03-04\n',
                 'other-name': 'status: active\ntamamlanma_tarihi: 2026-04-05\n',
                 'closed-before': 'status: done\n', 'closed-by-hand': 'durum: bitti\n'}
        for name, fields in cases.items():
            self.write(name, fields)
        self.engine.sync()
        for name in cases:
            with self.subTest(name):
                stored = self.update(1, name, status='done', title='Yeni ad')
                self.assertEqual(stored.get('completed_at'), '2026-03-04' if name == 'written' else None)
        self.assertEqual(self.counted(), ({'2026-03': 1, '2026-04': 1}, 2))

    def test_task_create_dates_only_a_task_that_starts_and_ends_today(self):
        new = self.create(status='done')
        self.assertEqual(new['completed_at'], new['created_at'])
        self.assertNotIn('completed_at', self.create('tasks/old.md', id='old', status='done', created_at='2026-01-05'))
        self.assertEqual(self.counted(), ({new['created_at'][:7]: 1}, 1))


if __name__ == '__main__':
    unittest.main()
