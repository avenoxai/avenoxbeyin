"""Field name normalization and descriptive errors for write commands (#957)."""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_notes import LOCAL_DIRECTORY, Utf8InputError
from beyin_v3_sync import SyncEngine, parse
from v3_package_helpers import clean_environ, inherited_env, run_python
from v3_write_log_test import source_cli

cli = source_cli()


class WriteFieldErrorsTest(unittest.TestCase):
    task_meta = dict(id='synthetic-task-1', title='Synthetic Task', status='active',
                     owner='Synthetic Owner', project='alpha', visibility='internal')

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.enterContext(clean_environ(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'))
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.args = ['--vault', str(self.vault), '--state', str(self.state)]

    def invoke(self, command, payload, *extra_args):
        with patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))):
            return cli.main([*self.args, command, *extra_args], return_result=True)

    def refused(self, command, payload, field, error='ValueError'):
        with self.subTest(command=command, payload=payload):
            result, code = self.invoke(command, payload)
            self.assertEqual((code, result['error']), (1, error), result)
            self.assertIn(field, result['message'])

    def write(self, source='Threads.md', raw=b'alpha\nbeta\n'):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path

    def test_create_body_aliases(self):
        for kind in ('note', 'task'):
            for index, fields in enumerate((dict(content='Body'), dict(text='Body', content='Body'),
                                            dict(text='Body', content=None))):
                source = f'{kind}s/{index}.md'
                metadata = dict(self.task_meta if kind == 'task' else {}, id=f'{kind}-{index}')
                result, code = self.invoke(kind + '-create', dict(fields, source=source, metadata=metadata))
                self.assertEqual(code, 0, result)
                meta, body = parse((self.vault / source).read_text(encoding='utf-8'))
                self.assertEqual((meta['id'], body), (metadata['id'], 'Body\n'))
                if kind == 'note':
                    self.assertEqual(result['status'], 'succeeded')
                else:
                    self.assertEqual((result['kind'], result['id']), ('task', metadata['id']))

    def test_creation_retries_across_aliases_must_match_the_original(self):
        request = dict(source='notes/a.md', idempotency_key='create')
        for fields in (dict(content='Body'), dict(text='Body')):
            result, code = self.invoke('note-create', dict(request, **fields))
            self.assertEqual(code, 0, result)
        self.assertTrue(result['idempotent'])
        self.refused('note-create', dict(request, text='changed'), 'different request')

        body = '# Created via text\r\n'
        request = dict(source='notes/edit.md', expected_sha256=None, idempotency_key='edit')
        first = self.engine.note_edit(dict(request, text=body))
        self.assertEqual(first['status'], 'written')
        for fields in (dict(content=body), dict(content=body, text=body)):
            retry = self.engine.note_edit(dict(request, **fields))
            self.assertTrue(retry['idempotent'])
            self.assertEqual(retry['sha256'], first['sha256'])
        with self.assertRaisesRegex(ValueError, 'different request'):
            self.engine.note_edit(dict(request, text='changed'))
        self.assertEqual((self.vault / 'notes/edit.md').read_bytes(), body.encode())

    def test_invalid_create_and_update_requests(self):
        for command in ('note-create', 'task-create', 'task-update'):
            for value in ([], 'bad', None):
                self.refused(command, value, 'JSON object')
            self.refused(command, {}, 'id' if command == 'task-update' else 'source')
        for kind in ('note', 'task'):
            command, source = kind + '-create', f'{kind}s/a.md'
            request = dict(source=source)
            if kind == 'task':
                request.update(metadata=self.task_meta)
            for fields in ({}, dict(source=''), dict(source=123)):
                self.refused(command, dict(fields, text='body', metadata=self.task_meta), 'source')
            for fields in ({}, dict(text=''), dict(content='   '), dict(content=42), dict(text=None, content=None)):
                self.refused(command, dict(request, **fields), "'text' (or 'content')")
            for text, content in (('one', 'two'), (1, True)):
                self.refused(command, dict(request, text=text, content=content), 'different values')
            self.refused(command, dict(request, text='body', metadata=['bad']), 'metadata')
            self.assertFalse((self.vault / source).exists())
        for fields in (dict(text='body'), dict(content='body'), dict(text='body', metadata=None)):
            self.refused('task-create', dict(fields, source='tasks/a.md'), 'metadata')
        self.refused('note-create', dict(source='notes/a.md', content='bad \ud800'), 'UTF-8', 'Utf8InputError')
        self.assertFalse((self.vault / 'notes/a.md').exists())
        self.assertFalse((self.vault / 'tasks/a.md').exists())

    def test_new_source_errors_leave_no_note_or_lock(self):
        base = dict(source='new.md', expected_sha256=None)
        for content, text in (('a', 'b'), (None, 'b'), (1, True)):
            with self.assertRaisesRegex(ValueError, 'different values'):
                self.engine.note_edit(dict(base, content=content, text=text))
        with self.assertRaisesRegex(Utf8InputError, r'text .*UTF-8.*unpaired surrogate U\+D800'):
            self.engine.note_edit(dict(base, text='bad \ud800'))
        self.assertEqual(list(self.vault.iterdir()), [])
        for fields in ({}, dict(text=None), dict(text=123), dict(text='hi', edits=[])):
            with self.assertRaisesRegex(ValueError, r'content \(or text\) and expected_sha256:null'):
                self.engine.note_edit(dict(base, **fields))
        self.assertFalse((self.vault / 'new.md').exists())
        for path, fields, body in (('new.md', dict(text=''), b''),
                                   ('null.md', dict(content='hello\n', text=None), b'hello\n')):
            result = self.engine.note_edit(dict(base, source=path, **fields))
            self.assertEqual(result['status'], 'written')
            self.assertEqual((self.vault / path).read_bytes(), body)

    def test_existing_source_requires_targeted_edits(self):
        path = self.write()
        base = dict(source='Threads.md', expected_sha256=self.engine.note_read('Threads.md')['sha256'])
        edits = [{'old': 'alpha', 'new': 'ALPHA'}]
        for bad in (edits[0], 'alpha->ALPHA', 123, None, []):
            expected = 'nonempty targeted edits' if bad == [] else 'edits must be a list'
            with self.assertRaisesRegex(ValueError, expected) as caught:
                self.engine.note_edit(dict(base, edits=bad))
            self.assertNotIn('not content', str(caught.exception))
        with self.assertRaisesRegex(ValueError, 'nonempty targeted edits') as caught:
            self.engine.note_edit(base)
        self.assertNotIn('not content', str(caught.exception))
        with self.assertRaisesRegex(ValueError, 'nonempty old and string new'):
            self.engine.note_edit(dict(base, edits=[dict(old_text='alpha', new_text='ALPHA')]))
        for field in ('text', 'content'):
            for extra in ({}, dict(edits=edits)):
                with self.assertRaisesRegex(ValueError, 'targeted edits, not ' + field):
                    self.engine.note_edit({**base, **extra, field: 'replacement'})
        self.assertFalse((self.vault / LOCAL_DIRECTORY / 'backups').exists())
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        request = dict(base, edits=edits, idempotency_key='null-edit')
        self.assertEqual(self.engine.note_edit(dict(request, text=None))['status'], 'written')
        self.assertTrue(self.engine.note_edit(request)['idempotent'])
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')

    def test_task_update(self):
        changes = dict(status='waiting')
        for fields in ({}, dict(id=''), dict(id=123)):
            self.refused('task-update', dict(fields, expected_revision=1, changes=changes), 'id')
        for fields in ({}, dict(expected_revision='1'), dict(expected_revision=True)):
            self.refused('task-update', dict(fields, id='t1', changes=changes), 'expected_revision')
        for fields in ({}, dict(changes=['bad'])):
            self.refused('task-update', dict(fields, id='t1', expected_revision=1), 'changes')
        self.engine.task_create('tasks/t1.md', 'Body.', self.task_meta)
        request = dict(id=self.task_meta['id'], expected_revision=1, changes=changes)
        result, code = self.invoke('task-update', request)
        self.assertEqual((code, result['status'], result['revision']), (0, 'waiting', 2))
        self.refused('task-update', dict(request, id='no-such-task'), 'no-such-task')

    # --- refusals name the next step (#1741) ---

    def test_unsupported_task_metadata_names_the_fields_and_never_a_value(self):
        secret = 'sk-ant-api03-' + 'Ab1Cd2Ef3Gh4Ij5Kl6Mn7'
        created = {'source': 'tasks/filtre.md', 'text': 'Filtreyi değiştir.', 'metadata': self.task_meta}
        self.assertEqual(self.invoke('task-create', created)[1], 0)
        cases = (({'remote_allowed': 'DEGER'}, 'remote_allowed'),
                 ({'remote_allowed': 'DEGER', 'öncelik': 'DEGER'}, 'remote_allowed, öncelik'),
                 ({'Müşteri Ayşe 5000 TL': 'DEGER', secret: 'DEGER', 'x' * 41: 'DEGER', 'etiket': 'DEGER'}, 'etiket, 3 more'),
                 ({secret: 'DEGER'}, '1 more'),
                 ({f'alan{i:02}': 'DEGER' for i in range(12)}, ', '.join(f'alan{i:02}' for i in range(10)) + ', 2 more'))
        for extra, named in cases:
            with self.subTest(named):
                with self.assertRaises(ValueError) as refused:
                    self.engine.task_create('tasks/yeni.md', 'Metin.', dict(self.task_meta, id='yeni', **extra))
                self.assertEqual(str(refused.exception), 'unsupported task metadata: ' + named)
                with self.assertRaises(ValueError) as refused:
                    self.engine.update_task(self.task_meta['id'], 1, dict(extra, status='done'))
                self.assertEqual(str(refused.exception), 'unsupported task metadata changes: ' + named)
        result, code = self.invoke('task-create', dict(created, source='tasks/yeni.md',
                                                       metadata=dict(self.task_meta, id='yeni', remote_allowed=False)))
        self.assertEqual((code, result['message']), (1, 'unsupported task metadata: remote_allowed'))
        self.assertFalse((self.vault / 'tasks/yeni.md').exists())
        with self.assertRaisesRegex(ValueError, '^unsupported task metadata changes$'):
            self.engine.update_task(self.task_meta['id'], 1, ['status'])

    def test_managed_source_refusal_says_what_to_run_for_each_kind(self):
        self.write('notes/a.md')
        self.write('notes/gorev.md', b'---\nkind: task\n---\nx\n')
        self.write('notes/makbuz.md', b'---\nkind: receipt\n---\nx\n')
        self.write('notes/gorunum.md', b'---\nkind: receipt-index\ngenerated: true\n---\nx\n')
        self.write('notes/uretilmis.md', b'---\ngenerated: true\n---\nx\n')
        cases = {'task-create or task-update': ('tasks/a.md', 'Tasks/a.md', 'notes/gorev.md'),
                 'receipt writes a new one': ('receipts/a.md', 'notes/makbuz.md'),
                 'sync writes this view': ('daily/v3/2026-12-23.md', 'knowledge/v3/outcomes.md', 'notes/gorunum.md'),
                 'the command that generated this file': ('notes/uretilmis.md',)}
        for step, sources in cases.items():
            for source in sources:
                with self.subTest(source):
                    result, code = self.invoke('note-read', {}, source)
                    self.assertEqual(code, 1, result)
                    self.assertTrue(result['message'].startswith('managed source; use the dedicated V3 command: ' + step),
                                    result['message'])
                    self.assertIn('open the file itself', result['message'])

    def test_a_tracked_flat_daily_view_is_named_as_a_view(self):
        self.write('daily/2026-12-23.md', b'x\n')
        with self.engine.store._connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS receipt_flat_views(path TEXT PRIMARY KEY, hash TEXT)')
            db.execute("INSERT INTO receipt_flat_views VALUES ('daily/2026-12-23.md', '')")
        result, code = self.invoke('note-read', {}, 'daily/2026-12-23.md')
        self.assertEqual(code, 1, result)
        self.assertIn('sync writes this view', result['message'])

    def test_json_channels(self):
        def invoke(command, code, **payload):
            env = inherited_env(PYTHONIOENCODING='utf-8')
            done = run_python(ROOT / 'scripts/beyin_v3.py', [*self.args, command], ROOT, env, payload)
            self.assertEqual(done.returncode, code, done.stderr)
            self.assertNotIn(b'Traceback', done.stderr)
            result = json.loads(done.stdout if not code or command == 'note-edit' else done.stderr)
            if code:
                self.assertEqual(result['error'], 'ValueError')
            return result

        self.assertEqual(invoke('note-create', 0, source='notes/a.md', content='Body')['status'], 'succeeded')
        invoke('note-create', 1, source='notes/b.md')
        task = invoke('task-create', 0, source='tasks/a.md', metadata=self.task_meta, content='Body')
        self.assertEqual(task['kind'], 'task')
        invoke('task-create', 1, source='tasks/b.md', content='Body')
        invoke('task-update', 1, id=task['id'], expected_revision=1)
        note = invoke('note-edit', 0, source='edit.md', expected_sha256=None, text='Created\n')
        error = invoke('note-edit', 1, source='edit.md', expected_sha256=note['sha256'], edits=dict(old='a', new='b'))
        self.assertEqual(error['status'], 'error')
        self.assertIn('edits must be a list', error['message'])
        self.assertNotIn('not content', error['message'])


if __name__ == '__main__':
    unittest.main()
