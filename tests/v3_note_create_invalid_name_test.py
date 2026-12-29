"""note-create, and the names and folders where note-create, task-create and note-edit may open a new file."""
import hashlib
import runpy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine
from v3_package_helpers import ScratchDirectory, clean_environ, install, isolated_env, run_python
from v3_in_process import as_text, run_here

main = runpy.run_path(str(ROOT / 'scripts/beyin_v3.py'))['main']
TEXT = 'Synthetic calibration rule.\n'


def nfd(text):
    return unicodedata.normalize('NFD', text)


class PortableNameTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='beyin-note-create-'))).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir()
        self.enterContext(clean_environ(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'))
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def invoke(self, command, payload, *args):
        argv = ['--vault', str(self.vault), '--state', str(self.state), command, *args]
        with patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))):
            return main(argv, return_result=True)

    def request(self, command, source):
        if command == 'note-edit':
            return {'source': source, 'expected_sha256': None, 'content': TEXT}
        metadata = {'id': 'synthetic-' + hashlib.sha256(source.encode()).hexdigest()[:12]}
        if command == 'task-create':
            metadata.update(owner='Synthetic Reviewer', status='active')
        return {'source': source, 'text': TEXT, 'metadata': metadata}

    def written(self, command, source):
        result, code = self.invoke(command, self.request(command, source))
        self.assertEqual((code, result['source']), (0, source), result)
        self.assertIn(TEXT, (self.vault / source).read_text(encoding='utf-8'))

    def files(self):
        return sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*')
                      if '.beyin-note-write' not in path.parts)

    def refused(self, command, source, message):
        """Refused before the journal: nothing is left that a later sync would finish or report."""
        before = self.files()
        result, code = self.invoke(command, self.request(command, source))
        self.assertEqual((code, result['error']), (1, 'ValueError'), result)
        self.assertIn(message, result['message'])
        self.assertFalse(list((self.state / 'markdown-journal').glob('*')))
        self.assertEqual(self.files(), before)

    def test_names_windows_cannot_store_are_refused(self):
        long = 'ç' * 130
        for command, folder, cases in (
                ('note-create', 'knowledge/', {
                    'Windows cannot store (:)': ('a.md:akis.md',),
                    'reserved Windows device name': ('CON.md', 'nul.md', 'COM1.md', 'LPT9.md', 'AUX/note.md',
                                                     'COM0.md', 'lpt0.md', 'Con.tar.md', 'prn'),
                    'device paths are not sources': ('CONIN$.md', 'CONOUT$.md', 'COM¹.md', 'LPT².md', 'con .md'),
                    'ends with a dot or space': ('nokta.', 'nokta./note.md', 'bosluk /note.md', 'not.md '),
                    'characters Windows cannot store': ('a<b.md', 'a>b.md', 'a"b.md', 'a|b.md', 'a?b.md', 'a*b.md',
                                                        'no\x01te.md', 'sek\tme.md', 'alt/sat\nir.md'),
                    'use a vault-relative Markdown path with / separators': ('geri\\bolu.md',),
                    'at most 255': ('ş' * 128 + '.md', 'a' * 300 + '.md', long + '/not.md'),
                    'at most 512': (('ç' * 100 + '/') * 3 + 'not.md',)}),
                ('task-create', 'tasks/', {
                    'Windows cannot store (:)': ('a.md:akis.md',),
                    'device paths are not sources': ('CON.md', 'NUL.md'),
                    'ends with a dot or space': ('nokta./task.md', 'bosluk /task.md'),
                    'Windows cannot store (?)': ('a?b.md',),
                    'at most 255': ('b' * 300 + '.md',)}),
                ('note-edit', 'notes/', {'Windows cannot store (?)': ('Yeni?.md',)})):
            for message, names in cases.items():
                for name in names:
                    with self.subTest(command=command, name=name):
                        self.refused(command, folder + name, message)
        # A name refused after journaling left every later sync in conflict.
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def test_names_near_the_rules_are_still_created(self):
        limit = 'ş' * 126 + '.md'
        for name in ('CONSOLE.md', 'COM10.md', 'lpt.md', 'auxiliary.md', 'nokta..md', '\U0001F3AF Hedef notu.md',
                     'Arşiv/Müşteri Şifre notu.md', 'İŞ-ığüşöç.md', limit):
            with self.subTest(name=name):
                self.written('note-create', 'knowledge/' + name)
        self.written('task-create', 'tasks/Görev-çığ.md')
        self.written('note-edit', 'notes/Yeni-çığ.md')

    def test_note_create_refuses_managed_receipt_kinds_in_any_case(self):
        before = self.files()
        for kind in ('receipt', 'Receipt', 'RECEIPT', 'receipt-index', 'Receipt-Index', ' RECEIPT-INDEX '):
            with self.subTest(kind=kind):
                result, code = self.invoke('note-create', {
                    'source': 'notes/managed-kind.md', 'text': TEXT, 'metadata': {'kind': kind}
                })
                self.assertEqual((code, result['error']), (1, 'ValueError'), result)
                self.assertIn('managed note kinds require their dedicated command', result['message'])
        self.assertEqual(self.files(), before)
        self.assertFalse(list((self.state / 'markdown-journal').glob('*')))
        # Negative control: ordinary kinds still create notes readable by note-read.
        for index, kind in enumerate(('note', 'decision', 'receipt-summary')):
            source = f'notes/ordinary-{index}.md'
            result, code = self.invoke('note-create', {'source': source, 'text': TEXT, 'metadata': {'kind': kind}})
            self.assertEqual((code, result['source']), (0, source), result)
            read, rcode = self.invoke('note-read', None, source)
            self.assertEqual((rcode, read['exists']), (0, True), read)

    @unittest.skipIf(os.name == 'nt', 'These names cannot be created on Windows.')
    def test_existing_notes_with_portable_punctuation_still_read_and_edit(self):
        # Legal on macOS and Linux, and sync already indexes them.
        (self.vault / 'knowledge').mkdir()
        for name in ('Neden?.md', 'A|B.md', '"Alıntı".md'):
            with self.subTest(name=name):
                source, path = 'knowledge/' + name, self.vault / 'knowledge' / name
                path.write_bytes('Ad duruyor.\n'.encode())
                read, code = self.invoke('note-read', None, source)
                self.assertEqual((code, read['source'], read['content']), (0, source, 'Ad duruyor.\n'))
                edited, code = self.invoke('note-edit', {'source': source, 'expected_sha256': read['sha256'],
                                                         'edits': [{'old': 'duruyor', 'new': 'güncellendi'}]})
                self.assertEqual((code, edited['status']), (0, 'written'))
                self.assertEqual(path.read_text(encoding='utf-8'), 'Ad güncellendi.\n')

    def test_a_name_from_macos_is_found_as_it_is_typed(self):
        # Finder stores ş as two characters; an agent types one. Linux and Windows see two different names.
        typed = 'knowledge/Çalışma/Sipariş.md'
        stored = self.vault / nfd(typed)
        stored.parent.mkdir(parents=True)
        stored.write_bytes('Zeytin alınacak.\n'.encode())
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        read, code = self.invoke('note-read', None, typed)
        self.assertEqual((code, read['source'], read['content']), (0, nfd(typed), 'Zeytin alınacak.\n'))
        edited, code = self.invoke('note-edit', {'source': typed, 'expected_sha256': read['sha256'],
                                                 'edits': [{'old': 'Zeytin', 'new': 'Peynir'}]})
        self.assertEqual((code, edited['source'], stored.read_bytes()), (0, nfd(typed), 'Peynir alınacak.\n'.encode()))
        self.engine.receipt('siparis', 'Liste düzeltildi', [typed], 'claude')
        self.assertEqual([path.name for path in stored.parent.iterdir()], [nfd('Sipariş.md')])
        # A note that is really missing stays missing.
        self.assertFalse(self.invoke('note-read', None, 'knowledge/Çalışma/Şişe.md')[0]['exists'])
        for missing in ('knowledge/Çalışma/Şişe.md', typed + '/Şişe.md'):
            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, 'source missing'):
                self.engine.receipt('sise', 'Yok', [missing], 'claude')

    def test_another_unicode_form_of_an_existing_name_is_never_added(self):
        folder, tasks = 'knowledge/Çalışma', 'tasks/Çalışma'
        note = 'knowledge/Özet.md'
        for name in (folder, tasks):
            (self.vault / name).mkdir(parents=True)
        (self.vault / folder / 'var.md').write_bytes('Var olan not.\n'.encode('utf-8'))
        (self.vault / note).write_bytes('Var olan ozet.\n'.encode('utf-8'))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        for command, source, existing in (('note-create', nfd(folder) + '/yeni.md', folder),
                                          ('note-create', nfd(note), note),
                                          ('task-create', nfd(tasks + '/görev.md'), tasks)):
            with self.subTest(source=source):
                self.refused(command, source, repr(existing) + ' already exists in another Unicode form')
        self.assertEqual((self.vault / folder / 'var.md').read_text(encoding='utf-8'), 'Var olan not.\n')
        self.assertEqual((self.vault / note).read_bytes(), 'Var olan ozet.\n'.encode('utf-8'))

        source = nfd(folder) + '/yeni.md'
        result, code = self.invoke('note-edit', self.request('note-edit', source))
        if os.path.lexists(self.vault / nfd(folder)):
            # macOS opens the existing folder for either form; note-edit writes under its stored spelling.
            self.assertEqual((code, result['source']), (0, folder + '/yeni.md'), result)
        else:
            self.assertEqual((code, result['error']), (1, 'ValueError'))
            self.assertIn('already exists in another Unicode form', result['message'])
        # One folder and one note per name remain, whatever the volume does with Unicode forms.
        self.assertEqual(len(list((self.vault / 'knowledge').iterdir())), 2)
        self.assertFalse(list((self.state / 'markdown-journal').glob('*')))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')


class InstalledTest(unittest.TestCase):
    def test_installed_commands_create_edit_index_and_refuse(self):
        root = Path(self.enterContext(ScratchDirectory(prefix='beyin-note-create-'))).resolve()
        vault, state, env = root / 'vault', root / 'state', isolated_env(root / 'home')
        vault.mkdir()
        installed = install(vault, state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

        def beyin(*args, payload=None, run=run_here, code=0):
            done = as_text(run(vault / 'beyin.py', [*args, '--json'], vault, env, payload))
            self.assertEqual(done.returncode, code, done.stdout + done.stderr)
            return json.loads(done.stderr if code else done.stdout)

        (vault / 'ilk.md').write_bytes('Önceki not.\n'.encode('utf-8'))
        self.assertEqual(beyin('note-read', 'ilk.md')['content'], 'Önceki not.\n')
        source = 'knowledge/İş-çığ.md'
        self.assertEqual(beyin('note-create', run=run_python, payload={'source': source, 'text': TEXT})['source'], source)
        raw = (vault / source).read_bytes()
        edited = beyin('note-edit', '--file', '-', payload={
            'source': source, 'expected_sha256': hashlib.sha256(raw).hexdigest(),
            'edits': [{'old': 'calibration rule', 'new': 'calibration updated'}]})
        self.assertEqual(edited['status'], 'written')
        self.assertIn(b'calibration updated', (vault / source).read_bytes())
        task = {'source': 'tasks/a.md:akis.md', 'text': TEXT, 'metadata': {'id': 'a', 'owner': 'a', 'status': 'active'}}
        self.assertIn('Windows cannot store (:)', beyin('task-create', payload=task, code=1)['message'])
        self.assertEqual(list((state / 'markdown-journal').glob('*')), [])
        self.assertEqual(beyin('sync')['status'], 'succeeded')
        self.assertIn(source, json.dumps(beyin('context', 'Synthetic calibration'), ensure_ascii=False))


if __name__ == '__main__':
    unittest.main()
