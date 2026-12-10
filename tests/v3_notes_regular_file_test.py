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
from beyin_v3_sync import SyncEngine, parse
from v3_package_helpers import inherited_env

CLI = ROOT / 'scripts/beyin_v3.py'
# Generous: the machine running the suite may be busy. A hang never ends on its own.
TIMEOUT = 120


class _Vault(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='beyin-regular-file-test-'))
        self.vault = self.tmp / 'vault'
        self.state = self.tmp / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.state.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *args, stdin=None):
        try:
            return subprocess.run([sys.executable, str(CLI), '--vault', str(self.vault), '--state', str(self.state),
                                   '--json', *args], input=stdin, capture_output=True, text=True, encoding='utf-8',
                                  cwd=str(self.vault), env=inherited_env(BEYIN_UPDATES_OFF='1'), timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            self.fail('beyin %s did not return within %d s' % (' '.join(args), TIMEOUT))


@unittest.skipUnless(hasattr(os, 'mkfifo'), 'named pipes are POSIX only')
class SpecialFileNoteTest(_Vault):
    def setUp(self):
        super().setUp()
        (self.vault / 'notes/ok.md').write_text('hello\n', encoding='utf-8')
        self.assertEqual(self.cli('sync').returncode, 0)
        self.fifo = self.vault / 'notes/invite.md'
        os.mkfifo(self.fifo)

    def assert_refused(self, proc):
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        self.assertIn('not a regular file', proc.stdout + proc.stderr)
        self.assertNotIn('Traceback', proc.stderr)

    def assert_writer_free(self):
        ok = self.vault / 'notes/ok.md'
        sha = hashlib.sha256(ok.read_bytes()).hexdigest()
        edit = self.cli('note-edit', '--file', '-', stdin=json.dumps(
            {'source': 'notes/ok.md', 'expected_sha256': sha, 'edits': [{'old': 'hello', 'new': 'bye'}]}))
        self.assertEqual(edit.returncode, 0, edit.stdout + edit.stderr)
        self.assertEqual(ok.read_text(encoding='utf-8'), 'bye\n')

    def test_note_read_refuses_a_named_pipe_and_releases_the_writer_lock(self):
        self.assert_refused(self.cli('note-read', 'notes/invite.md'))
        self.assert_writer_free()

    def test_note_edit_refuses_a_named_pipe_without_replacing_it(self):
        for request in ({'source': 'notes/invite.md', 'expected_sha256': None, 'content': 'new\n'},
                        {'source': 'notes/invite.md', 'expected_sha256': '0' * 64,
                         'edits': [{'old': 'a', 'new': 'b'}]}):
            self.assert_refused(self.cli('note-edit', '--file', '-', stdin=json.dumps(request)))
        self.assertTrue(self.fifo.is_fifo())
        self.assert_writer_free()


class DirectoryNoteTest(_Vault):
    def test_a_markdown_named_directory_is_refused_as_a_note(self):
        (self.vault / 'notes/folder.md').mkdir()
        engine = SyncEngine(self.vault, self.state)
        with self.assertRaisesRegex(ValueError, 'not a regular file'):
            engine.note_read('notes/folder.md')


class ConflictCopyPrivacyTest(_Vault):
    CANARY = 'KUYRUKKANARYA41'

    def setUp(self):
        super().setUp()
        self.assertEqual(self.cli('mutation-queue', '--enable').returncode, 0)

    def write_note(self, metadata, body='# Plan\neski metin\n'):
        note = self.vault / 'notes/plan.md'
        note.write_text('---\n%s\n---\n%s' % (json.dumps(metadata), body), encoding='utf-8')
        self.assertEqual(self.cli('sync').returncode, 0)
        return note

    def enqueue_update(self, note, metadata=None):
        payload = {'text': '# Plan\n%s yeni metin\n' % self.CANARY,
                   'expected_hash': hashlib.sha256(note.read_bytes()).hexdigest()}
        if metadata is not None:
            payload['metadata'] = metadata
        proc = self.cli('mutation-queue', '--enqueue', '--file', '-', stdin=json.dumps(
            {'action': 'note_update', 'source': 'notes/plan.md', 'payload': payload}))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def replay_copy(self):
        proc = self.cli('mutation-queue', '--replay')
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual((result['applied'], result['conflicts'], result['failed']), (0, 1, 0), result)
        relative = result['mutations'][0]['conflict_path']
        text = (self.vault / relative).read_text(encoding='utf-8')
        self.assertIn(self.CANARY, text)
        return parse(text)[0]

    def test_copy_of_a_renamed_private_note_stays_private(self):
        note = self.write_note({'visibility': 'private'})
        self.enqueue_update(note)
        note.rename(self.vault / 'notes/plan-2026.md')
        self.assertEqual(self.replay_copy().get('visibility'), 'private')

    def test_copy_of_a_deleted_note_keeps_trust_and_remote_markers(self):
        note = self.write_note({'trust': 'untrusted', 'remote_allowed': False, 'sensitivity': 'secret'})
        self.enqueue_update(note)
        note.unlink()
        metadata = self.replay_copy()
        self.assertEqual(metadata.get('trust'), 'untrusted')
        self.assertIs(metadata.get('remote_allowed'), False)
        self.assertEqual(metadata.get('sensitivity'), 'secret')

    def test_copy_of_an_alias_private_note_stays_private(self):
        note = self.write_note({'tags': ['gizli']})
        self.enqueue_update(note)
        note.unlink()
        self.assertEqual(self.replay_copy().get('visibility'), 'private')

    def test_payload_metadata_cannot_open_the_copy_of_a_private_note(self):
        note = self.write_note({'visibility': 'private'})
        self.enqueue_update(note, metadata={'visibility': 'internal'})
        note.rename(self.vault / 'notes/plan-2026.md')
        self.assertEqual(self.replay_copy().get('visibility'), 'private')

    def test_record_without_privacy_fails_closed_when_the_note_is_gone(self):
        # A record queued by an older release, or without a vault, names no privacy.
        note = self.write_note({'visibility': 'internal'})
        mutation.enqueue_mutation(self.state, 'note_update', 'notes/plan.md', {
            'text': '# Plan\n%s yeni metin\n' % self.CANARY,
            'expected_hash': hashlib.sha256(note.read_bytes()).hexdigest()})
        note.unlink()
        metadata = self.replay_copy()
        self.assertEqual(metadata.get('visibility'), 'private')
        self.assertIs(metadata.get('remote_allowed'), False)

    def test_copy_of_a_moved_note_keeps_restrictions_in_any_key_or_value_casing(self):
        # Spellings the background agent's note gate folds (key case, Turkish dotted I):
        # the copy of a moved note must stay as closed to that gate as the note was.
        import beyin_v3_yakala as yakala
        cases = {
            'Remote_Allowed: false': ('remote_allowed', False),
            'Sensitivity: secret': ('sensitivity', 'secret'),
            'Kaynak_Guveni: yasak': ('kaynak_guveni', 'yasak'),
            'kaynak_guveni: ENGELLENDİ': ('kaynak_guveni', 'engellendi'),
            'REMOTE_ALLOWED: "no"': ('remote_allowed', False),
            'SENSİTİVİTY: Gizli': ('sensitivity', 'Gizli'),
        }
        for number, (header, (key, value)) in enumerate(cases.items()):
            with self.subTest(header=header):
                self.vault = self.tmp / ('vault-%d' % number)
                self.state = self.tmp / ('state-%d' % number)
                (self.vault / 'notes').mkdir(parents=True)
                self.state.mkdir()
                self.assertEqual(self.cli('mutation-queue', '--enable').returncode, 0)
                note = self.vault / 'notes/plan.md'
                note.write_text('---\n%s\n---\n# Plan\neski metin\n' % header, encoding='utf-8')
                with self.assertRaises(ValueError):
                    yakala._agent_read_note(note)  # the gate refuses the note itself
                self.assertEqual(self.cli('sync').returncode, 0)
                self.enqueue_update(note)
                note.rename(self.vault / 'notes/plan-2026.md')
                proc = self.cli('mutation-queue', '--replay')
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                result = json.loads(proc.stdout)
                self.assertEqual(result['conflicts'], 1, result)
                copy = self.vault / result['mutations'][0]['conflict_path']
                self.assertIn(self.CANARY, copy.read_text(encoding='utf-8'))
                self.assertEqual(parse(copy.read_text(encoding='utf-8'))[0].get(key), value)
                with self.assertRaises(ValueError):
                    yakala._agent_read_note(copy)

    def test_copy_of_a_moved_untrusted_source_note_is_still_labelled_untrusted(self):
        import beyin_v3_yakala as yakala
        note = self.vault / 'notes/plan.md'
        note.write_text('---\nKaynak_Guveni: Güvenilmeyen\n---\n# Plan\neski metin\n', encoding='utf-8')
        self.assertEqual(self.cli('sync').returncode, 0)
        self.enqueue_update(note)
        note.rename(self.vault / 'notes/plan-2026.md')
        self.replay_copy()
        copy = next(path for path in (self.vault / 'notes').iterdir() if '.sync-conflict-' in path.name)
        trust = {}
        yakala._agent_read_note(copy, trust=trust)
        self.assertTrue(trust['untrusted'])

    def test_copy_of_a_present_internal_note_is_not_narrowed(self):
        note = self.write_note({'visibility': 'internal', 'project': 'plan'})
        self.enqueue_update(note)
        note.write_text(note.read_text(encoding='utf-8') + 'baska cihaz\n', encoding='utf-8')
        metadata = self.replay_copy()
        self.assertEqual(metadata.get('visibility'), 'internal')
        self.assertEqual(metadata.get('project'), 'plan')
        self.assertNotIn('remote_allowed', metadata)


if __name__ == '__main__':
    unittest.main()
