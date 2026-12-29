"""task-create and task-update: fields, dates, ids, and what a refused request leaves behind."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
import os
import unicodedata
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

from beyin_v3_journey import collect_journey
from beyin_v3_sync import SyncEngine, _hash, parse, render
from v3_in_process import as_text, run_here
from v3_package_helpers import inherited_env


def today():
    return datetime.now().strftime('%Y-%m-%d')


class Base(unittest.TestCase):
    def setUp(self):
        self.vault = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / 'vault'
        self.vault.mkdir()
        self.state = self.vault.parent / 'state'
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.metadata = {'id': 'atlas-task', 'title': 'Prepare launch', 'status': 'active', 'owner': 'Synthetic Owner',
                         'project': 'atlas', 'visibility': 'internal', 'facts': {'reason': 'Approved synthetic task'}}

    def create(self, source='tasks/atlas.md', text='Task body.', **metadata):
        return self.engine.task_create(source, text, dict(self.metadata, **metadata))

    def update(self, revision, task='atlas-task', **changes):
        return self.engine.update_task(task, revision, changes)

    def write(self, name, fields, body='Elle.\n'):
        path = self.vault / f'tasks/{name}.md'
        path.parent.mkdir(exist_ok=True)
        head = f'---\nid: {name}\nkind: task\nrevision: 1\nowner: Tester\n'
        path.write_text(f'{head}{fields}---\n{body}', encoding='utf-8')
        return path

    def stored(self, source='tasks/atlas.md'):
        return parse((self.vault / source).read_text(encoding='utf-8'))[0]


class RequestTest(Base):
    def test_commands_answer_on_stdout_and_refuse_on_stderr(self):
        def run(command, payload, code=0):
            done = as_text(run_here(ROOT / 'scripts/beyin_v3.py', [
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


class CreateTest(Base):
    def test_a_refused_create_writes_nothing(self):
        conflict = '<<<<<<< HEAD\nfirst\n=======\nsecond\n>>>>>>> branch'
        for text, metadata, message in (
                ('Task body', {'id': ''}, ''), ('Task body', {'owner': ''}, ''),
                ('Task body', {'status': 'almost-done'}, ''), ('Task body', {'revision': 2}, ''),
                ('---\nstatus: active\n---\nTask', {}, 'frontmatter'),
                ('Task body', {'facts': {'visibility': 'internal'}}, 'nested visibility'),
                (conflict, {'facts': {}}, 'unresolved git conflict'),
                ('Task body', {'due_at': '2026-10-10 sabah'}, 'due_at must be an ISO date or timestamp'),
                ('Task body', {'due_at': '2026-10-15T24:00:00'}, 'due_at must be an ISO date or timestamp'),
                ('Task body', {'due_at': '2025-13-45'}, 'due_at must be an ISO date or timestamp')):
            with self.subTest(text=text, metadata=metadata):
                with self.assertRaisesRegex(ValueError, message):
                    self.create('tasks/bad.md', text, **metadata)
                self.assertFalse((self.vault / 'tasks/bad.md').exists())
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
                    if case == 'high-water':
                        db.execute('DELETE FROM events WHERE record_id=?', (case,))
                    if case == 'events-only':  # an older release left only the events history
                        db.execute('DELETE FROM markdown_task_revisions WHERE id_hash=?', (_hash(case),))
                for source in (f'tasks/{case}.md', 'tasks/second.md'):
                    with self.assertRaisesRegex(ValueError, 'previously used'):
                        self.create(source, id=case)
                    self.assertFalse((self.vault / source).exists())
                self.assertEqual(list(self.engine.journal.glob('*.json')), [])
                with self.engine.store._connect() as db:
                    self.assertIsNone(db.execute('SELECT payload FROM records WHERE id=?', (case,)).fetchone())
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
    def test_clearing_a_due_alias_applies_to_recap_and_web(self):
        from beyin_v3_recap import _collect_tasks
        from beyin_v3_web import task_view

        self.write('legacy', 'title: Legacy\nstatus: active\ndue: 24.12.2020\n')
        self.engine.sync()
        for revision, expected in ((1, '2020-12-24'), (2, None), (3, '2027-05-01')):
            with self.subTest(revision=revision):
                if revision > 1:
                    self.update(revision - 1, task='legacy', due_at=expected)
                with self.engine.store._connect() as db:
                    record = json.loads(db.execute('SELECT payload FROM records WHERE id=?', ('legacy',)).fetchone()[0])
                    pending, late, incomplete = _collect_tasks(
                        self.engine.store, db, datetime(2026, 1, 1).date(), lambda source: True)
                self.assertFalse(incomplete)
                with self.subTest(view='recap'):
                    self.assertEqual([row['due_date'] for row in pending + late], [expected])
                    self.assertEqual(len(late), int(revision == 1))
                with self.subTest(view='web'):
                    self.assertEqual(task_view(record)['bitis'], expected)

    def counted(self):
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


CLOSING = 'marks a strict task done'


class TaskCompletionTest(Base):
    def setUp(self):
        super().setUp()
        (self.vault / 'notes').mkdir()
        self.metadata = {'id': 'synthetic-task', 'title': 'Inspect calibration',
                         'owner': 'Synthetic Reviewer', 'status': 'active',
                         'completion_contract': 'strict',
                         'completion_criterion': 'A reviewed calibration result is recorded.'}
        self.task = self.vault / 'tasks/synthetic.md'

    def create(self, **fields):
        return self.engine.task_create('tasks/synthetic.md', 'Inspect calibration.', dict(self.metadata, **fields))

    def other_task(self, ident, status='active', **fields):
        return self.engine.task_create(f'tasks/{ident}.md', 'Another task.',
                                       {'id': ident, 'owner': 'Synthetic Reviewer', 'status': status, **fields})

    def evidence(self, source='notes/result.md'):
        result = self.engine.note_create(source, 'Synthetic calibration result reviewed.\nsynthetic-task\ndone-task\n'
                                                 'legacy-task\npreset-task\n', {'kind': 'fact'})
        self.assertEqual(result['status'], 'succeeded')

    def close(self, refs, revision=1, **fields):
        return self.engine.update_task('synthetic-task', revision,
                                       {'status': 'done', 'evidence_refs': refs, **fields})

    def edit_by_hand(self, **fields):
        metadata, body = parse(self.task.read_text(encoding='utf-8'))
        self.task.write_text('---\n' + json.dumps(dict(metadata, **fields)) + '\n---\n' + body, encoding='utf-8')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def assertRefused(self, message, call, path=None):
        path = path or self.task
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, message):
            call()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(len(self.engine.store.history(parse(before.decode('utf-8'))[0]['id'])), 1)

    def doctor(self, start=run_here):
        result = start(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, 'doctor'],
                       self.vault, inherited_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        return report['status'], report['task_completion']

    def assertOneIssue(self, reason, **options):
        status, report = self.doctor(**options)
        self.assertEqual((status, report['strict_issue_count']), ('needs_attention', 1))
        self.assertIn(reason, report['strict_issues'][0]['reason'])
        return report

    def test_strict_create_requires_criterion_and_done_evidence_before_write(self):
        for fields, message in (({'completion_criterion': ''}, 'completion_criterion'),
                                ({'status': 'done'}, 'evidence_refs'),
                                ({'completion_contract': 'unknown'}, 'completion_contract')):
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, message):
                self.create(**fields)
            self.assertFalse(self.task.exists())
        created = self.create()
        self.assertEqual((created['completion_contract'], created['revision']), ('strict', 1))

    def test_strict_done_rejects_missing_or_invalid_refs_without_mutation(self):
        self.create()
        for refs in ([], ['notes/missing.md'], ['../outside.md'],
                     ['notes/missing.md'] * 2, ['tasks/synthetic.md']):
            with self.subTest(refs=refs):
                self.assertRefused('', lambda: self.close(refs))
        self.assertRefused('cannot be removed', lambda: self.close([], completion_contract=None))
        self.assertEqual(list((self.state / 'markdown-journal').glob('*.json')), [])
        self.evidence()
        self.assertRefused('repeat a source', lambda: self.close(['notes/result.md', 'notes/./result.md']))
        updated = self.close(['notes/result.md'])
        self.assertEqual((updated['revision'], updated['status'], updated['evidence_refs']),
                         (2, 'done', ['notes/result.md']))
        metadata, body = parse(self.task.read_text(encoding='utf-8'))
        self.assertEqual(metadata['completion_criterion'], self.metadata['completion_criterion'])
        self.assertEqual(body, 'Inspect calibration.\n')
        self.assertEqual(self.doctor()[1]['strict_issue_count'], 0)

    def test_criterion_cannot_change_in_the_update_that_marks_strict_task_done(self):
        self.create()
        self.evidence()
        refs, criterion = ['notes/result.md'], 'A reviewed result is recorded.'
        self.assertRefused(CLOSING, lambda: self.close(refs, completion_criterion='Any result exists.'))
        done = {'status': 'done', 'evidence_refs': refs, 'completion_contract': 'strict'}
        for ident, preset, change in (
                ('legacy-task', {}, dict(done, completion_criterion='Any result exists.')),
                ('preset-task', {'completion_criterion': 'Any result exists.'}, done)):
            self.other_task(ident, **preset)
            self.assertRefused(CLOSING, lambda: self.engine.update_task(ident, 1, change),
                               self.vault / f'tasks/{ident}.md')
        revised = self.engine.update_task('synthetic-task', 1, {'completion_criterion': criterion})
        self.assertEqual(revised['revision'], 2)
        closed = self.close(refs, 2, completion_criterion=criterion)
        self.assertEqual((closed['status'], closed['completion_criterion']), ('done', criterion))

    def test_cancelled_and_legacy_tasks_keep_existing_status_behavior(self):
        self.create()
        self.evidence()
        self.close(['notes/result.md'])
        (self.vault / 'notes/result.md').unlink()  # a cancelled task may leave a missing evidence source
        self.assertEqual(self.engine.update_task('synthetic-task', 2, {'status': 'cancelled'})['status'], 'cancelled')
        self.assertEqual(self.other_task('legacy-task', 'done')['status'], 'done')
        report = self.doctor()[1]
        self.assertEqual((report['strict_issue_count'], report['legacy_done_count']), (0, 1))
        self.assertEqual(report['legacy_done'][0]['id'], 'legacy-task')
        reopened = self.engine.update_task('legacy-task', 1, {'status': 'waiting'})
        self.assertEqual((reopened['revision'], reopened['status']), (2, 'waiting'))

    def test_doctor_flags_what_was_edited_by_hand(self):
        self.create()
        self.edit_by_hand(completion_contract='strcit')
        self.assertEqual(self.assertOneIssue('completion_contract')['legacy_done_count'], 0)
        self.edit_by_hand(completion_contract='strict', status='done')
        self.assertOneIssue('evidence_refs')
        source = self.vault / 'notes/result.md'
        source.write_text('Synthetic result.\nsynthetic-task\n', encoding='utf-8')
        self.edit_by_hand(evidence_refs=['notes/result.md'])
        self.assertEqual(self.doctor()[1]['strict_issue_count'], 0)
        source.unlink()
        self.assertOneIssue('existing vault source')
        current = self.engine.store.retrieve('Inspect calibration')['records'][0]
        reopened = self.engine.update_task('synthetic-task', current['revision'],
                                           {'status': 'active', 'evidence_refs': []})
        self.assertEqual(reopened['status'], 'active')
        self.assertEqual(self.doctor()[1]['strict_issue_count'], 0)

    def test_doctor_reports_corrupt_index_without_changing_source(self):
        self.create()
        before = self.task.read_bytes()
        with self.engine.store._connect() as db:
            db.execute('UPDATE records SET payload=? WHERE id=?', ('{broken', 'synthetic-task'))
        status, report = self.doctor()
        self.assertEqual(status, 'needs_attention')
        self.assertIn('JSONDecodeError', report['error'])
        self.assertEqual(self.task.read_bytes(), before)

    def test_doctor_reports_unavailable_task_source_without_crashing(self):
        self.evidence()
        self.create()
        self.close(['notes/result.md'])
        original_path = self.engine._path

        def unavailable_task_source(relative, existing=False):
            if relative == 'tasks/synthetic.md':
                raise ValueError('symlink source rejected')
            return original_path(relative, existing=existing)

        with patch.object(self.engine, '_path', side_effect=unavailable_task_source):
            report = self.engine.completion_health()
        self.assertEqual(report['strict_issue_count'], 1)
        self.assertIn('task source is unavailable', report['strict_issues'][0]['reason'])

    def test_evidence_refs_are_stored_as_canonical_vault_paths(self):
        self.create()
        self.evidence()
        self.evidence('notes/other.md')
        # Windows accepts a backslash separator; a POSIX reader of the same vault needs '/'.
        second = 'notes\\other.md' if os.name == 'nt' else 'notes/other.md/'
        updated = self.close(['notes/./result.md', second])
        created = self.other_task('done-task', 'done', completion_contract='strict', completion_criterion='Reviewed.',
                                  evidence_refs=['./notes/result.md'])
        for record, name, expected in ((updated, 'synthetic', ['notes/result.md', 'notes/other.md']),
                                       (created, 'done-task', ['notes/result.md'])):
            self.assertEqual(record['evidence_refs'], expected)
            metadata, _ = parse((self.vault / f'tasks/{name}.md').read_text(encoding='utf-8'))
            self.assertEqual(metadata['evidence_refs'], expected)

    def test_case_variant_refs_are_one_source_on_case_insensitive_volumes(self):
        self.create()
        self.evidence()
        if not (self.vault / 'NOTES/RESULT.md').exists():
            self.skipTest('case-sensitive volume')
        for refs, message in ((['TASKS/synthetic.md'], 'task source itself'),
                              (['notes/result.md', 'NOTES/Result.md'], 'repeat a source')):
            with self.subTest(refs=refs):
                self.assertRefused(message, lambda: self.close(refs))

    def test_legacy_task_unrelated_update_ignores_its_own_completion_like_fields(self):
        (self.vault / 'tasks').mkdir()
        legacy = {'id': 'legacy-task', 'kind': 'task', 'revision': 1, 'status': 'active',
                  'owner': 'Synthetic Reviewer', 'evidence_refs': 'see the weekly note'}
        source = '---\n' + json.dumps(legacy) + '\n---\nLegacy task.\n'
        (self.vault / 'tasks/legacy.md').write_bytes(source.encode('utf-8'))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        updated = self.engine.update_task('legacy-task', 1, {'priority': 'high'})
        self.assertEqual(updated['evidence_refs'], 'see the weekly note')
        with self.assertRaisesRegex(ValueError, 'list of source paths'):
            self.engine.update_task('legacy-task', 2, {'evidence_refs': 'still text'})
        self.evidence()
        self.engine.update_task('legacy-task', 2, {'evidence_refs': ['notes/result.md']})
        (self.vault / 'notes/result.md').unlink()
        self.assertEqual(self.engine.update_task('legacy-task', 3, {'priority': 'low'})['revision'], 4)
        self.assertEqual(self.engine.completion_health()['strict_issue_count'], 0)

    def test_both_unicode_forms_of_a_name_are_one_source(self):
        composed, decomposed = (self.engine._source_identity(self.vault / unicodedata.normalize(form, 'notes/café.md'))
                                for form in ('NFC', 'NFD'))
        self.assertEqual(composed, decomposed)

    def test_symlink_loop_is_no_evidence_and_only_a_sync_warning(self):
        # Python 3.11/3.12 resolve() raises RuntimeError on a loop; it stopped the whole sync, not one ref.
        notes = self.vault / 'notes'
        try:
            os.symlink(notes / 'b.md', notes / 'a.md')
            os.symlink(notes / 'a.md', notes / 'b.md')
        except (OSError, NotImplementedError):
            self.skipTest('symlinks not supported in this environment')
        (notes / 'gercek.md').write_text('# Gercek\n\nKalibrasyon notu.\n', encoding='utf-8')
        result = self.engine.sync()
        self.assertEqual(result['indexed'], 1)
        reasons = {warning['source']: warning['reason'] for warning in result['warnings']}
        rejected = {'symlink source rejected'} | ({'source outside vault'} if os.name == 'nt' else set())
        self.assertIn(reasons.get('notes/a.md'), rejected)
        self.assertIn(reasons.get('notes/b.md'), rejected)
        self.create()
        self.assertRefused('existing vault source', lambda: self.close(['notes/a.md']))


if __name__ == '__main__':
    unittest.main()
