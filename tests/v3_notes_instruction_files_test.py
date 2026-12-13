"""Agent instruction files are never note writes: note-edit, note-create, moc and sync refuse them.

Clients load these files as trusted project instructions (Claude Code reads CLAUDE.local.md next to
CLAUDE.md; Codex reads AGENTS.override.md in place of AGENTS.md). The cooperative writers refuse
configuration files by name, so every name a supported client loads must be on that list.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_companion import INSTRUCTION_FILES
from beyin_v3_source_paths import EXCLUDED_FILES
from beyin_v3_sync import SyncEngine
from v3_package_helpers import inherited_env

CLI = ROOT / 'scripts/beyin_v3.py'
TEXT = 'Synthetic calibration rule for the instruction file guard.\n'
# Names a supported client loads as instructions, beyond the ones already refused.
CLIENT_FILES = ('CLAUDE.local.md', 'AGENTS.override.md', 'claude.LOCAL.md', 'Agents.Override.MD')


def companion_names():
    return sorted({Path(name).name for names in INSTRUCTION_FILES.values() for name in names})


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
        return subprocess.run([sys.executable, str(CLI), '--vault', str(self.vault), '--state', str(self.state),
                               '--json', *args], cwd=self.vault, env=self.env, capture_output=True,
                              text=True, encoding='utf-8', timeout=120,
                              input=json.dumps(payload) if payload is not None else None)

    def refused(self, done, source):
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn('configuration or excluded source rejected', done.stdout + done.stderr)
        # A case-insensitive disk answers for every spelling, so this also proves no sibling spelling exists.
        self.assertFalse(os.path.lexists(self.vault / source), source)

    def test_every_companion_instruction_file_is_on_the_excluded_list(self):
        # The companion's import discovery and the writers must not drift apart again.
        for name in companion_names() + list(CLIENT_FILES):
            with self.subTest(name=name):
                self.assertIn(name.casefold(), EXCLUDED_FILES)

    def test_note_edit_refuses_to_create_client_instruction_files(self):
        for name in dict.fromkeys(companion_names() + list(CLIENT_FILES)):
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
        for name in dict.fromkeys(name for name in companion_names() + list(CLIENT_FILES) if name.endswith('.md')):
            source = 'notes/sub/' + name
            with self.subTest(source=source):
                self.refused(self.run_cli('note-create', '--file', '-', payload={'source': source, 'text': TEXT}),
                             source)
        done = self.run_cli('note-create', '--file', '-', payload={'source': 'notes/sub/override.md', 'text': TEXT})
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_task_create_refuses_client_instruction_files(self):
        # task-create writes under tasks/ with a caller-chosen name; sync never indexes these names,
        # so the refusal must come before anything is written, not as a failed read-back.
        names = [name for name in companion_names() + list(CLIENT_FILES) if name.endswith('.md')]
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


if __name__ == '__main__':
    unittest.main()
