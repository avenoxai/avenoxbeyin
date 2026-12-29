"""A --file request in the vault's own .beyin-note-write folder is taken away by the command that wrote it.

An agent that deleted the file itself made Claude Code ask the user at every write, and a refused question
stopped the receipt that followed."""
from contextlib import chdir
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
FOLDER = Path('.beyin-note-write')
TASK = {'source': 'tasks/fatura.md', 'text': 'Fatura.',
        'metadata': {'id': 'fatura', 'title': 'Fatura', 'status': 'active', 'owner': 'Deniz'}}
RECEIPT = {'event_id': 'is-1', 'summary': 'Plan yazıldı.', 'refs': ['notes/plan.md']}


class RequestFileTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'Örnek Kasa', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, isolated_env(root / 'home'), clear=True))
        self.enterContext(patch.multiple(sys, path=sys.path.copy(), dont_write_bytecode=True))
        self.enterContext(chdir(self.vault))
        Path('notes/plan.md').write_text('# Plan\n\nPazartesi\n', encoding='utf-8')
        FOLDER.mkdir()

    def cli(self, *args, expect=0):
        result, code = cli_main(['--vault', str(self.vault), '--state', str(self.state), *map(str, args)], return_result=True)
        self.assertEqual(code, expect, result)
        return result

    def request(self, data, path=FOLDER / 'istek.json'):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def edit(self, old, new, **more):
        return dict(source='notes/plan.md', expected_sha256=self.cli('note-read', 'notes/plan.md')['sha256'],
                    edits=[{'old': old, 'new': new}], **more)

    def test_each_command_that_writes_its_request_takes_the_file_away(self):
        self.cli('mutation-queue', '--enable')
        calls = [
            ('note-create', {'source': 'notes/yeni.md', 'text': 'Yeni', 'metadata': {'id': 'yeni', 'facts': {'gun': 'Salı'}}}),
            ('note-edit', self.edit('Pazartesi', 'Salı')),
            ('task-create', TASK),
            ('task-update', {'id': 'fatura', 'expected_revision': 1, 'changes': {'status': 'done'}}),
            ('homepage-create', {'source': 'notes/Sayfa.md', 'expected_sha256': None, 'title': 'Sayfa', 'project': None,
                                 'selections': [{'source': 'notes/yeni.md', 'fields': [
                                     {'field': 'facts.gun', 'label': 'Gün', 'editable': False}]}]}),
            ('receipt', RECEIPT),
            ('checkpoint', {'receipt': dict(RECEIPT, event_id='is-2')}),
            ('mutation-queue', {'action': 'note_create', 'source': 'notes/sonra.md', 'payload': {'text': 'Sonra'}}),
        ]
        for command, data in calls:
            with self.subTest(command=command):
                path = self.request(data)
                result = self.cli(command, '--file', path, *['--enqueue'] * (command == 'mutation-queue'))
                self.assertFalse(path.exists())
                self.assertIn('removed by Beyin', result['request_file'])
        self.assertIn('Salı', Path('notes/plan.md').read_text(encoding='utf-8'))
        self.assertTrue((FOLDER / 'writer.lock').exists())

    def test_a_request_that_is_not_written_yet_stays_to_be_corrected(self):
        self.cli('sync')
        stale = dict(self.edit('Pazartesi', 'Salı'), expected_sha256='0' * 64)
        calls = [
            (('note-edit',), stale, 2),
            (('note-edit',), self.edit('Cuma', 'Salı'), 2),
            (('task-update',), {'id': 'yok', 'expected_revision': 1, 'changes': {'status': 'done'}}, 1),
            (('receipt', '--harness', 'claude'), dict(RECEIPT, refs=['notes/yok.md']), 1),
            (('checkpoint', '--dry-run'), {'receipt': RECEIPT}, 0),
            (('checkpoint',), {'receipt': dict(RECEIPT, refs=['notes/yok.md']), 'learn': [{'candidate': 'Ders'}]}, 0),
            (('context',), {'query': 'plan'}, 0),  # only reads: the question is kept nowhere else
        ]
        for command, data, code in calls:
            with self.subTest(command=command, code=code):
                path = self.request(data)
                before = path.read_bytes()
                self.assertNotIn('request_file', self.cli(*command, '--file', path, expect=code))
                self.assertEqual(path.read_bytes(), before)
        path.write_text('{', encoding='utf-8')
        self.cli('note-edit', '--file', path, expect=1)
        self.assertTrue(path.exists())

    def test_text_under_an_unknown_field_is_refused_before_anything_is_written(self):
        self.cli('mutation-queue', '--enable')
        self.cli('task-create', '--file', self.request(TASK))
        note, queued = {'source': 'notes/yeni.md', 'text': 'Yeni'}, {'action': 'note_create', 'source': 'notes/sonra.md'}
        edit = self.edit('Pazartesi', 'Salı')
        calls = [
            ('note-create', note, {'title': 'B'}, {'metadata': {'title': 'B'}}),
            ('note-edit', edit, {'append': 'B'}, {}),
            ('note-edit', edit, {'edits': [dict(edit['edits'][0], after='B')]}, {}),
            ('task-create', dict(TASK, source='tasks/iki.md', metadata=dict(TASK['metadata'], id='iki')), {'next_action': 'B'}, {}),
            ('task-update', {'id': 'fatura', 'expected_revision': 1, 'changes': {'status': 'done'}}, {'text': 'B'}, {}),
            ('receipt', RECEIPT, {'learned': 'B'}, {}),
            ('mutation-queue', dict(queued, payload={'text': 'Sonra'}), {'metadata': {'title': 'B'}}, {}),
            ('mutation-queue', queued, {'payload': {'text': 'Sonra', 'title': 'B'}}, {'payload': {'text': 'Sonra'}}),
        ]
        for command, data, extra, corrected in calls:
            with self.subTest(command=command, extra=extra):
                more = ['--enqueue'] * (command == 'mutation-queue')
                before = {path: path.read_bytes() for path in self.vault.glob('[nrt]*/*.md')}
                path = self.request(dict(data, **extra))
                error = self.cli(command, '--file', path, *more, expect=1)
                self.assertRegex(error['message'], 'has unknown field: (title|append|after|next_action|text|learned|metadata) .*nothing was')
                self.assertEqual({path: path.read_bytes() for path in self.vault.glob('[nrt]*/*.md')}, before)
                self.assertTrue(path.exists())
                # The corrected request meets no trace of the refused one; an empty extra field loses nothing.
                if command != 'note-edit' or 'edits' in extra:
                    self.cli(command, '--file', self.request(dict(data, **corrected, yok=None, bos='')), *more)
                    self.assertFalse(path.exists())

    def test_the_refusal_does_not_repeat_a_name_that_may_be_a_value(self):
        secret = 'sk-ant-api03-' + 'Q7' * 12
        path = self.request({'source': 'notes/yeni.md', 'text': 'Yeni', secret: 'x', 'Kasa şifresi 4821': 'x', 'baslik': 'x'})
        message = self.cli('note-create', '--file', path, expect=1)['message']
        self.assertIn('unknown field: ?, ?, baslik (known: source,', message)

    def test_a_file_kept_anywhere_else_is_never_touched(self):
        paths = [Path('istek.json'), self.vault.parent / 'istek.json', FOLDER / 'backups/istek.json',
                 FOLDER / 'istek.txt', Path('notes') / FOLDER / 'istek.json']
        for number, path in enumerate(paths):
            with self.subTest(path=str(path)):
                self.request({'source': f'notes/n{number}.md', 'text': 'Not'}, path)
                self.assertNotIn('request_file', self.cli('note-create', '--file', path))
                self.assertTrue(path.exists())

    def test_a_link_is_never_followed_or_removed(self):
        target = self.request({'source': 'notes/bag.md', 'text': 'Not'}, self.vault.parent / 'disarida/istek.json')
        try:
            (FOLDER / 'bag.json').symlink_to(target)
        except OSError:
            self.skipTest('this account may not create links')
        self.cli('note-create', '--file', FOLDER / 'bag.json')
        self.assertTrue((FOLDER / 'bag.json').is_symlink() and target.exists())
        # The folder itself leads out of the vault.
        FOLDER.rename('eski')
        FOLDER.symlink_to(target.parent, target_is_directory=True)
        self.request(dict(RECEIPT), target)
        self.cli('receipt', '--file', FOLDER / 'istek.json')
        self.assertTrue(target.exists())

    def test_a_file_that_cannot_be_removed_does_not_fail_the_write(self):
        path = self.request({'source': 'notes/yeni.md', 'text': 'Yeni'})
        with patch.object(Path, 'unlink', side_effect=PermissionError(13, 'held')):
            self.assertNotIn('request_file', self.cli('note-create', '--file', path))
        self.assertTrue(path.exists() and Path('notes/yeni.md').exists())

    def test_the_next_request_saved_under_the_same_name_meanwhile_stays(self):
        path = self.request({'source': 'notes/bir.md', 'text': 'Bir'})
        self.cli('sync')
        from beyin_v3_sync import SyncEngine
        create = SyncEngine.note_create

        def slow(engine, *args, **kwargs):
            self.request({'source': 'notes/iki.md', 'text': 'İkinci istek'}, path)
            return create(engine, *args, **kwargs)
        with patch.object(SyncEngine, 'note_create', slow):
            self.assertNotIn('request_file', self.cli('note-create', '--file', path))
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['source'], 'notes/iki.md')

    def test_a_request_of_the_same_length_saved_within_one_clock_tick_stays(self):
        path = self.request({'source': 'notes/bir.md', 'text': 'Bir'})
        self.cli('sync')
        from beyin_v3_sync import SyncEngine
        create, clock = SyncEngine.note_create, path.stat()

        def slow(engine, *args, **kwargs):
            self.request({'source': 'notes/iki.md', 'text': 'Iki'}, path)
            os.utime(path, ns=(clock.st_atime_ns, clock.st_mtime_ns))  # as HFS+ and exFAT round it
            return create(engine, *args, **kwargs)
        with patch.object(SyncEngine, 'note_create', slow):
            self.assertNotIn('request_file', self.cli('note-create', '--file', path))
        self.assertEqual((path.stat().st_ino, path.stat().st_size), (clock.st_ino, clock.st_size))
        self.assertIn('Iki', path.read_text(encoding='utf-8'))

    def test_the_same_request_sent_again_is_answered_without_a_second_write(self):
        edit = self.edit('Pazartesi', 'Salı', idempotency_key='bir-kez')
        for command, data in (('note-edit', edit), ('receipt', RECEIPT)):
            with self.subTest(command=command):
                self.cli(command, '--file', self.request(data))
                # Sent again although the file is gone: nothing is written, and the answer says where to look.
                error = self.cli(command, '--file', FOLDER / 'istek.json', expect=1)
                self.assertIn('istek dosyasını kendisi kaldırır', error['hint'])
                before = {path: path.read_bytes() for path in self.vault.glob('[nr]*/*.md')}
                self.assertIn('request_file', self.cli(command, '--file', self.request(data)))
                self.assertEqual({path: path.read_bytes() for path in self.vault.glob('[nr]*/*.md')}, before)


if __name__ == '__main__':
    unittest.main()
