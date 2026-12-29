"""Agent instruction files are never note writes: note-edit, note-create, moc and sync refuse them.

Clients load these files as trusted project instructions (Claude Code reads CLAUDE.local.md next to
CLAUDE.md; Codex reads AGENTS.override.md in place of AGENTS.md). The cooperative writers refuse
configuration files by name, so every name a supported client loads must be on that list.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import hashlib
import shutil

from v3_in_process import as_text, run_here

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_mutation as mutation
from beyin_v3_source_paths import EXCLUDED_FILES
from beyin_v3_sync import SyncEngine, parse
from v3_package_helpers import inherited_env

CLI = ROOT / 'scripts/beyin_v3.py'
TEXT = 'Synthetic calibration rule for the instruction file guard.\n'
# Names a supported client loads as instructions, in any letter case.
CLIENT_FILES = ('CLAUDE.md', 'CLAUDE.local.md', 'AGENTS.override.md', 'claude.LOCAL.md', 'Agents.Override.MD')


class InstructionFileWriteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-instruction-files-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state, home = root / 'vault', root / 'state', root / 'home'
        for folder in (self.vault, self.state, home):
            folder.mkdir()
        self.env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                 LOCALAPPDATA=str(home / 'localappdata'), BEYIN_V3_NO_SPAWN='1',
                                 BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1',
                                 PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        for name in ('CLAUDE_CODE_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'PI_SESSION_ID'):
            self.env.pop(name, None)

    def run_cli(self, *args, payload=None):
        return as_text(run_here(CLI, ['--vault', str(self.vault), '--state', str(self.state), '--json', *args],
                                self.vault, self.env, payload=payload))

    def refused(self, done, source):
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn('configuration or excluded source rejected', done.stdout + done.stderr)
        # A case-insensitive disk answers for every spelling, so this also proves no sibling spelling exists.
        self.assertFalse(os.path.lexists(self.vault / source), source)

    def test_every_client_instruction_file_is_on_the_excluded_list(self):
        for name in CLIENT_FILES:
            with self.subTest(name=name):
                self.assertIn(name.casefold(), EXCLUDED_FILES)

    def test_note_edit_refuses_to_create_client_instruction_files(self):
        for name in CLIENT_FILES:
            for source in (name, 'notes/' + name):
                with self.subTest(source=source):
                    done = self.run_cli('note-edit', '--file', '-',
                                        payload={'source': source, 'expected_sha256': None, 'content': TEXT})
                    self.refused(done, source)
        # An ordinary note at the same place is still written.
        done = self.run_cli('note-edit', '--file', '-',
                            payload={'source': 'notes/local.md', 'expected_sha256': None, 'content': TEXT})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.vault / 'notes/local.md').read_text(encoding='utf-8'), TEXT)

    def test_note_create_refuses_client_instruction_files(self):
        # note-create takes only a lowercase .md suffix; other spellings are refused before this check.
        for name in (name for name in CLIENT_FILES if name.endswith('.md')):
            source = 'notes/sub/' + name
            with self.subTest(source=source):
                self.refused(self.run_cli('note-create', '--file', '-', payload={'source': source, 'text': TEXT}),
                             source)
        done = self.run_cli('note-create', '--file', '-', payload={'source': 'notes/sub/override.md', 'text': TEXT})
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_task_create_refuses_client_instruction_files(self):
        # task-create writes under tasks/ with a caller-chosen name; sync never indexes these names,
        # so the refusal must come before anything is written, not as a failed read-back.
        names = [name for name in CLIENT_FILES if name.endswith('.md')]
        sources = (['tasks/' + name for name in names] + ['tasks/sub/' + name for name in names] +
                   ['tasks/setup-notes.md', 'tasks/node_modules/plan.md'])
        for index, source in enumerate(dict.fromkeys(sources)):
            with self.subTest(source=source):
                done = self.run_cli('task-create', '--file', '-', payload={
                    'source': source, 'text': TEXT,
                    'metadata': {'id': 'guard%d' % index, 'status': 'active', 'owner': 'tester'}})
                self.refused(done, source)
                self.assertFalse(os.path.lexists(self.vault / 'tasks' / 'sub'), source)
        # An ordinary task, also in a subfolder, is still created and indexed.
        for index, source in enumerate(('tasks/override.md', 'tasks/sub/local.md')):
            done = self.run_cli('task-create', '--file', '-', payload={
                'source': source, 'text': TEXT,
                'metadata': {'id': 'plain%d' % index, 'status': 'active', 'owner': 'tester'}})
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertTrue((self.vault / source).is_file(), source)

    def test_moc_refuses_client_instruction_file_names(self):
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge/a.md').write_text('# A\n', encoding='utf-8')
        for name in CLIENT_FILES:
            with self.subTest(name=name):
                done = self.run_cli('moc', '--folder', 'knowledge', '--file', name)
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertIn('reserved for instruction', done.stdout + done.stderr)
                self.assertFalse(os.path.lexists(self.vault / 'knowledge' / name))

    def test_sync_does_not_index_client_instruction_files(self):
        for source in ('CLAUDE.local.md', 'AGENTS.override.md', 'notes/CLAUDE.local.md', 'notes/plain.md'):
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(TEXT, encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.sync(full=True)
        with engine.store._connect() as db:
            indexed = sorted(row[0] for row in db.execute('SELECT source FROM markdown_sources'))
        self.assertEqual(indexed, ['notes/plain.md'])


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
        payload = json.loads(stdin) if stdin is not None else None
        return as_text(run_here(CLI, ['--vault', str(self.vault), '--state', str(self.state), '--json', *args],
                                str(self.vault), inherited_env(BEYIN_UPDATES_OFF='1'), payload=payload))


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
