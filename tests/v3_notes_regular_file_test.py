"""note-read/note-edit refuse special files; mutation-queue conflict copies keep the note's privacy."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_v3_mutation as mutation
import beyin_v3_yakala as yakala
from beyin_v3_sync import SyncEngine, parse
from v3_in_process import run_here
from v3_package_helpers import inherited_env, run_python

CLI = ROOT / 'scripts/beyin_v3.py'
# Generous: the machine running the suite may be busy. A hang never ends on its own.
TIMEOUT = 120


class _Vault(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='beyin-regular-file-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.fresh('')

    def fresh(self, name):
        self.vault, self.state = self.tmp / name / 'vault', self.tmp / name / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.state.mkdir()

    def cli(self, *args, request=None, run=run_here):
        try:
            return run(CLI, ['--vault', self.vault, '--state', self.state, '--json', *args], self.vault,
                       inherited_env(BEYIN_UPDATES_OFF='1'), request, timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            self.fail('beyin %s did not return within %d s' % (' '.join(args), TIMEOUT))

    def done(self, *args, **options):
        done = self.cli(*args, **options)
        self.assertEqual(done.returncode, 0, (done.stdout + done.stderr).decode('utf-8'))
        return json.loads(done.stdout)


class SpecialFileNoteTest(_Vault):
    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'named pipes are POSIX only')
    def test_a_named_pipe_is_refused_kept_and_blocks_no_later_edit(self):
        ok, fifo = self.vault / 'notes/ok.md', self.vault / 'notes/invite.md'
        ok.write_text('hello\n', encoding='utf-8')
        self.done('sync')
        os.mkfifo(fifo)
        # Processes of their own: a command that waits for the pipe can only be ended from outside.
        for args, request in (
                (('note-read', 'notes/invite.md'), None),
                (('note-edit', '--file', '-'), {'source': 'notes/invite.md', 'expected_sha256': None,
                                                'content': 'new\n'}),
                (('note-edit', '--file', '-'), {'source': 'notes/invite.md', 'expected_sha256': '0' * 64,
                                                'edits': [{'old': 'a', 'new': 'b'}]})):
            with self.subTest(args=args, request=request):
                refused = self.cli(*args, request=request, run=run_python)
                self.assertNotEqual(refused.returncode, 0, refused.stdout)
                self.assertIn(b'not a regular file', refused.stdout + refused.stderr)
                self.assertNotIn(b'Traceback', refused.stderr)
                before = ok.read_text(encoding='utf-8')
                self.done('note-edit', '--file', '-', run=run_python, request={
                    'source': 'notes/ok.md', 'expected_sha256': hashlib.sha256(ok.read_bytes()).hexdigest(),
                    'edits': [{'old': before, 'new': 'x' + before}]})
                self.assertEqual(ok.read_text(encoding='utf-8'), 'x' + before)
        self.assertTrue(fifo.is_fifo())

    def test_a_markdown_named_directory_is_refused_as_a_note(self):
        (self.vault / 'notes/folder.md').mkdir()
        engine = SyncEngine(self.vault, self.state)
        with self.assertRaisesRegex(ValueError, 'not a regular file'):
            engine.note_read('notes/folder.md')


class ConflictCopyPrivacyTest(_Vault):
    CANARY = 'KUYRUKKANARYA41'

    def conflict_copy(self, header, change, metadata=None, record_names_privacy=True, run=run_here):
        """The copy that a queued update leaves when its note was renamed, deleted or edited meanwhile."""
        self.done('mutation-queue', '--enable', run=run)
        note = self.vault / 'notes/plan.md'
        note.write_text(f'---\n{header}\n---\n# Plan\neski metin\n', encoding='utf-8')
        self.note_is_closed = self.agent_refuses(note)
        self.done('sync')
        payload = {'text': f'# Plan\n{self.CANARY} yeni metin\n',
                   'expected_hash': hashlib.sha256(note.read_bytes()).hexdigest()}
        if metadata:
            payload['metadata'] = metadata
        if record_names_privacy:
            self.done('mutation-queue', '--enqueue', '--file', '-', run=run, request={
                'action': 'note_update', 'source': 'notes/plan.md', 'payload': payload})
        else:  # queued by an older release, or without a vault
            mutation.enqueue_mutation(self.state, 'note_update', 'notes/plan.md', payload)
        if change == 'renamed':
            note.rename(self.vault / 'notes/plan-2026.md')
        elif change == 'deleted':
            note.unlink()
        else:
            note.write_text(note.read_text(encoding='utf-8') + 'baska cihaz\n', encoding='utf-8')
        result = self.done('mutation-queue', '--replay', run=run)
        self.assertEqual((result['applied'], result['conflicts'], result['failed']), (0, 1, 0), result)
        copy = self.vault / result['mutations'][0]['conflict_path']
        self.assertIn(self.CANARY, copy.read_text(encoding='utf-8'))
        return copy

    def agent_refuses(self, path):
        try:
            yakala._agent_read_note(path)
        except ValueError:
            return True
        return False

    def test_the_copy_is_as_closed_as_the_note(self):
        private, no_remote = {'visibility': 'private'}, {'remote_allowed': False}
        for number, (header, change, kept) in enumerate((
                ('visibility: private', 'renamed', private),
                ('trust: untrusted\nremote_allowed: false\nsensitivity: secret', 'deleted',
                 {'trust': 'untrusted', 'remote_allowed': False, 'sensitivity': 'secret'}),
                ('tags: [gizli]', 'deleted', private),
                # Spellings the note gate of the background agent folds (key case, Turkish dotted I).
                ('Remote_Allowed: false', 'renamed', no_remote), ('REMOTE_ALLOWED: "no"', 'renamed', no_remote),
                ('Sensitivity: secret', 'renamed', {'sensitivity': 'secret'}),
                ('SENSİTİVİTY: Gizli', 'renamed', {'sensitivity': 'Gizli'}),
                ('Kaynak_Guveni: yasak', 'renamed', {'kaynak_guveni': 'yasak'}),
                ('kaynak_guveni: ENGELLENDİ', 'renamed', {'kaynak_guveni': 'engellendi'}))):
            with self.subTest(header=header):
                self.fresh(str(number))
                copy = self.conflict_copy(header, change, run=run_here if number else run_python)
                metadata = parse(copy.read_text(encoding='utf-8'))[0]
                self.assertEqual({key: metadata.get(key) for key in kept}, kept)
                self.assertEqual((self.note_is_closed, self.agent_refuses(copy)), (True, True))

    def test_payload_metadata_cannot_open_the_copy_of_a_private_note(self):
        copy = self.conflict_copy('visibility: private', 'renamed', metadata={'visibility': 'internal'})
        self.assertEqual(parse(copy.read_text(encoding='utf-8'))[0].get('visibility'), 'private')

    def test_record_without_privacy_fails_closed_when_the_note_is_gone(self):
        copy = self.conflict_copy('visibility: internal', 'deleted', record_names_privacy=False)
        metadata = parse(copy.read_text(encoding='utf-8'))[0]
        self.assertEqual(metadata.get('visibility'), 'private')
        self.assertIs(metadata.get('remote_allowed'), False)

    def test_copy_of_a_moved_untrusted_source_note_is_still_labelled_untrusted(self):
        trust = {}
        yakala._agent_read_note(self.conflict_copy('Kaynak_Guveni: Güvenilmeyen', 'renamed'), trust=trust)
        self.assertTrue(trust['untrusted'])

    def test_copy_of_a_present_internal_note_is_not_narrowed(self):
        copy = self.conflict_copy('visibility: internal\nproject: plan', 'edited')
        metadata = parse(copy.read_text(encoding='utf-8'))[0]
        self.assertEqual((metadata.get('visibility'), metadata.get('project')), ('internal', 'plan'))
        self.assertNotIn('remote_allowed', metadata)


if __name__ == '__main__':
    unittest.main()
