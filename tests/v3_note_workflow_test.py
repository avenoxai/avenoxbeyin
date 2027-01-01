"""Note writes, retries and recovery through the source CLI."""
from contextlib import chdir
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import isolated_env

cli_main = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/beyin_v3.py'))['main']


class NoteWorkflowTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.args = ['--vault', str(self.vault), '--state', str(self.state)]
        self.enterContext(patch.dict(os.environ, isolated_env(root / 'home'), clear=True))
        self.enterContext(patch.multiple(sys, path=sys.path.copy(), dont_write_bytecode=True))
        self.enterContext(chdir(self.vault))

    def cli(self, *args, data=None, expect=0):
        with patch.object(sys, 'stdin', io.StringIO(json.dumps(data))):
            result, code = cli_main([*self.args, *args], return_result=True)
        self.assertEqual(code, expect, result)
        return result

    def read_note(self, source):
        prefix, header, body = Path(source).read_text(encoding='utf-8').split('---', 2)
        self.assertEqual(prefix, '')  # No extra BOM before the header.
        return json.loads(header), body

    def test_create_retry_leaves_published_file_alone_and_detects_later_edits(self):
        request = dict(source='notes/plan.md', text='Plan', idempotency_key='retry')
        self.cli('sync')
        from beyin_v3_sync import SyncEngine
        sync = SyncEngine.sync
        path = Path(request['source'])
        with patch.object(SyncEngine, 'sync', side_effect=InterruptedError):
            self.cli('note-create', data=request, expect=1)
        os.utime(path, (1_600_000_000,) * 2)  # A second write of identical bytes still changes mtime.
        stamp = path.stat().st_mtime_ns
        self.assertTrue(self.cli('note-create', data=request).get('idempotent'))
        self.assertEqual(path.stat().st_mtime_ns, stamp)

        def edit_after_sync(engine, *args, **kwargs):
            report = sync(engine, *args, **kwargs)
            path.write_bytes(b'Yeni plan')
            return report

        with patch.object(SyncEngine, 'sync', edit_after_sync):
            error = self.cli('note-create', data=request, expect=1)
        self.assertEqual(error['error'], 'NoteConflict')
        self.assertEqual(path.read_bytes(), b'Yeni plan')

    def test_task_update_preserves_each_comment_and_distinguishes_one_from_true(self):
        path = Path('notes/teklif.md')
        before = ('---\nid: teklif\nkind: task\nrevision: 1\nstatus: active\nowner: ben\n'
                  'description: |\n  Teklif\nfacts:\n  adet: true  # toplam\n  tutar: 4  # toplam\n'
                  '  liste: ["iş #1"]\n---\nGövde').encode()
        path.write_bytes(before)
        self.cli('sync')
        task = dict(id='teklif', expected_revision=1)
        lose_comment = dict(adet=True, liste=['iş #1'])
        error = self.cli('task-update', data=dict(task, changes=dict(facts=lose_comment)), expect=1)
        self.assertIn('# comments', error['message'])
        self.assertEqual(path.read_bytes(), before)
        self.cli('task-update', data=dict(task, changes=dict(facts=dict(adet=1, tutar=4))))
        expected = before.replace(b'revision: 1', b'revision: 2').replace(b'true', b'1')
        self.assertEqual(path.read_bytes(), expected.replace('  liste: ["iş #1"]\n'.encode(), b''))

    def test_update_existing_private_task_and_clear_due_date(self):
        metadata = dict(id='is-1', status='active', owner='ben', visibility='Private', due_at='2027-01-01')
        request = dict(source='tasks/is.md', text='Akşam', metadata=metadata)
        self.assertEqual(self.cli('task-create', data=request)['visibility'], 'private')
        self.assertEqual(self.read_note(request['source'])[0]['visibility'], 'private')
        error = self.cli('task-create', data=dict(request, source='tasks/copy.md'), expect=1)
        self.assertIn('task-update', error['message'])
        self.assertFalse(Path('tasks/copy.md').exists())
        task = dict(id=metadata['id'], expected_revision=1)
        error = self.cli('task-update', data=dict(task, changes=dict(due_at='20270101')), expect=1)
        self.assertIn('due_at', error['message'])
        self.cli('task-update', data=dict(task, changes=dict(visibility='PRIVATE', due_at=None)))
        stored, body = self.read_note(request['source'])
        self.assertEqual((stored['visibility'], stored.get('due_at'), body), ('private', None, '\nAkşam\n'))

    def test_task_update_replaces_body_and_metadata_at_one_revision(self):
        path = Path('tasks/rapor.md')
        path.parent.mkdir()
        header = ('\ufeff---\r\nid: rapor\r\nkind: task\r\nrevision: 1\r\nstatus: active\r\n'
                  'owner: ben  # sorumlu\r\n---\r\n')
        path.write_bytes((header + 'Eski').encode())
        self.cli('sync')
        request = dict(id='rapor', expected_revision=1, changes=dict(text='Yeni\n\nİkinci satır', visibility='private'))
        result = self.cli('task-update', data=request)
        body = 'Yeni\r\n\r\nİkinci satır\r\n'
        self.assertEqual((result['text'], result['revision'], result['visibility']), (body, 2, 'private'))
        expected = header.replace('revision: 1', 'revision: 2').replace('\r\n---', '\r\nvisibility: "private"\r\n---')
        self.assertEqual(path.read_bytes(), (expected + body).encode())
        error = self.cli('task-update', data=dict(request, changes=dict(text='Eski istek')), expect=1)
        self.assertIn('revision conflict', error['message'])
        self.assertEqual(path.read_bytes(), (expected + body).encode())
        edited = path.read_bytes() + 'Elle eklenen satır'.encode()
        path.write_bytes(edited)
        error = self.cli('task-update', data=dict(request, expected_revision=2), expect=1)
        self.assertIn('source changed', error['message'])
        self.assertEqual(path.read_bytes(), edited)

    def test_conflict_copy_keeps_restrictions_from_both_versions(self):
        self.cli('mutation-queue', '--enable')
        path = Path('notes/plan.md')
        path.write_bytes(b'---\nkaynak_guveni: yasak\n---\nPlan\n')
        payload = dict(text='Çevrimdışı', expected_hash=sha256(path.read_bytes()).hexdigest(),
                       metadata=dict(title='Taslak', visibility='public', kaynak_guveni='untrusted'))
        request = dict(action='note_update', source=path.as_posix(), mutation_id='kuyruk-1', payload=payload)
        self.cli('mutation-queue', '--enqueue', data=request)
        live = b'---\nvisibility: private\nkaynak_guveni: untrusted\n---\nYeni\n'
        path.write_bytes(live)
        result = self.cli('mutation-queue', '--replay')
        self.assertEqual(result['conflicts'], 1, result)
        self.assertEqual(path.read_bytes(), live)
        meta, body = self.read_note(result['mutations'][0]['conflict_path'])
        self.assertEqual((meta['visibility'], meta['kaynak_guveni']), ('private', 'yasak'))
        self.assertEqual((meta.get('title'), body), ('Taslak', '\nÇevrimdışı\n'))

    def test_only_the_reviewed_request_can_roll_back_an_interrupted_archive(self):
        os.environ['CLAUDE_CODE_SESSION_ID'] = 'work'
        a, b = 'notes/a.md', 'notes/b.md'
        for name in (a, b):
            self.cli('note-create', data=dict(source=name, text=name))
        original, other = Path(a).read_bytes(), Path(b).read_bytes()
        args = ['session-undo', '--session', 'work', '--client', 'claude', '--audience', 'internal', '--note', a]
        args.extend(['--apply', self.cli(*args)['plan_id']])
        with patch('beyin_v3_sync.SyncEngine.sync', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.cli(*args)
        self.assertFalse(Path(a).exists())
        self.assertEqual(Path(b).read_bytes(), other)
        for flag, value in (('--session', 'other'), ('--client', 'codex'), ('--audience', 'public'), ('--note', b)):
            changed = args.copy()
            changed[args.index(flag) + 1] = value
            self.assertIn('does not match', self.cli(*changed, expect=1)['message'])
            self.assertFalse(Path(a).exists())
        self.assertEqual(self.cli(*args)['status'], 'rolled_back')
        self.assertEqual(Path(a).read_bytes(), original)

    def test_occupied_archive_blocks_undo_before_any_writes(self):
        os.environ['CLAUDE_CODE_SESSION_ID'] = 'work'
        source = 'notes/draft.md'
        self.cli('note-create', data=dict(source=source, text='Taslak'))
        original = Path(source).read_bytes()
        token = self.cli('session-undo', '--session', 'work')['plan_id']
        folder = Path('.beyin-note-write/session-undo') / token
        folder.mkdir(parents=True)
        archive = folder / (sha256(source.encode()).hexdigest() + '.md')
        archive.write_bytes(b'Older draft')
        self.cli('session-undo', '--session', 'work', '--apply', token, expect=1)
        self.assertEqual(archive.read_bytes(), b'Older draft')
        self.assertEqual(Path(source).read_bytes(), original)
        self.assertEqual(list(folder.iterdir()), [archive])


if __name__ == '__main__':
    unittest.main()
