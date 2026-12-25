#!/usr/bin/env python3
"""Backups of hook and client settings stay owner-only and git-ignored.

hook-reconcile and the global bridge copy a whole settings file (env keys included) next to the
original before they rewrite it. The copy must never be readable by other local accounts, and a
numbered copy must still match the ignore rules a synced vault already has.
"""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from v3_package_helpers import clean_environ, inherited_env, install

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
CLI = ROOT / 'scripts/beyin_v3.py'
DOC = ROOT / 'docs/v3/MULTI-MACHINE.md'
MARKER = 'BACKUP-MODE-MARKER-not-a-real-key'
POSIX_MODES = os.name == 'posix'


def recommended_gitignore():
    text = DOC.read_text(encoding='utf-8')
    section = text.split('## Önerilen `.gitignore`', 1)[1]
    return section.split('```gitignore\n', 1)[1].split('```', 1)[0]


class BackupPrivateModesTest(unittest.TestCase):
    def setUp(self):
        kwargs = {'ignore_cleanup_errors': True} if sys.version_info >= (3, 10) else {}
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-backup-modes-', **kwargs)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault, self.state, self.home = self.root / 'vault', self.root / 'state', self.root / 'home'
        self.project = self.root / 'project'
        for folder in (self.vault, self.home, self.project):
            folder.mkdir()
        self.env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                                 APPDATA=str(self.home / 'appdata'), LOCALAPPDATA=str(self.home / 'local'),
                                 XDG_CONFIG_HOME=str(self.home / '.config'),
                                 BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        for key in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME'):
            self.env.pop(key, None)
        self.env = {k: v for k, v in self.env.items() if not k.startswith('GIT_')}
        # The usual interactive umask: a file created without an explicit mode becomes 0644.
        previous = os.umask(0o022)
        self.addCleanup(os.umask, previous)

    def run_cli(self, *args):
        result = subprocess.run([sys.executable, str(CLI), '--vault', str(self.vault), '--state', str(self.state),
                                 '--json', *args], env=self.env, capture_output=True, text=True,
                                encoding='utf-8', timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def assert_private(self, backups):
        self.assertTrue(backups)
        for backup in backups:
            self.assertIn(MARKER, backup.read_text(encoding='utf-8'), backup.name)
            if POSIX_MODES:
                mode = stat.S_IMODE(backup.stat().st_mode)
                self.assertEqual(mode & 0o077, 0, f'{backup.name} is {oct(mode)}, readable by others')

    def assert_numbered_keep_suffix(self, backups):
        for backup in backups:
            self.assertTrue(backup.name.endswith('.bak'), f'{backup.name}: numbered copy hides the .bak suffix')

    def write_secret(self, path):
        data = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
        data['env'] = {'EXAMPLE_API_KEY': MARKER}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        path.chmod(0o600)

    def test_hook_reconcile_backups_are_private_and_ignored(self):
        self.assertEqual(install(str(self.vault), str(self.state), self.env).returncode, 0)
        local = self.vault / '.claude/settings.local.json'
        self.write_secret(local)
        for _ in range(3):
            # The installed entry the doctor points users to; it sets no umask of its own.
            result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'hook-reconcile', '--force',
                                     '--json'], cwd=self.vault, env=self.env, capture_output=True, text=True,
                                    encoding='utf-8', timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)
            local.chmod(0o600)
        backups = sorted(p for p in local.parent.iterdir()
                         if p.name.startswith('settings.local.json') and p.name != local.name)
        self.assertEqual(len(backups), 3, [p.name for p in backups])
        self.assert_private(backups)
        self.assert_numbered_keep_suffix(backups)
        if shutil.which('git'):
            self.assert_ignored([p.relative_to(self.vault).as_posix() for p in backups])

    def assert_ignored(self, names):
        names = list(names) + ['.claude/settings.local.json.bak.1', '.codex/hooks.json.bak.2']
        for label, rules in (('template', (ROOT / 'template/.gitignore').read_text(encoding='utf-8')),
                             ('MULTI-MACHINE.md', recommended_gitignore())):
            with tempfile.TemporaryDirectory(prefix='v3-backup-ignore-') as repo:
                (Path(repo) / '.gitignore').write_text(rules, encoding='utf-8')
                subprocess.run(['git', 'init', '-q', repo], env=self.env, check=True, timeout=30)
                check = subprocess.run(['git', '-C', repo, 'check-ignore', '--no-index', '--stdin', '-z'],
                                       input='\0'.join(names) + '\0', env=self.env, capture_output=True,
                                       text=True, encoding='utf-8', timeout=30)
                ignored = {name for name in check.stdout.split('\0') if name}
                self.assertEqual(sorted(set(names) - ignored), [], f'{label} .gitignore leaves backups trackable')

    def test_global_bridge_backups_are_private(self):
        self.assertEqual(install(str(self.vault), str(self.state), self.env).returncode, 0)
        settings = self.home / '.claude/settings.json'
        self.write_secret(settings)
        for action in ('--install', '--uninstall', '--install'):
            self.run_cli('bridge', '--harness', 'claude', action, '--project-root', str(self.project))
        backups = sorted(settings.parent.glob('settings.json*.bak*'))
        self.assertEqual(len(backups), 3, [p.name for p in backups])
        self.assert_private(backups)
        self.assert_numbered_keep_suffix(backups)

    @unittest.skipUnless(POSIX_MODES, 'POSIX file modes')
    def test_state_files_with_private_text_are_owner_only_and_older_ones_are_closed(self):
        self.run_cli('init')
        note = self.vault / 'elma.md'
        note.write_text('# Elma\n\nSentetik karar.\n', encoding='utf-8')
        session = 'a' * 24
        names = ('note-usage.sqlite3', 'learning-state.jsonl')

        def write(number):
            self.run_cli('receipt', '--harness', 'claude', '--event-id', f'modes-{number}', '--session', session,
                         '--summary', 'Sentetik sonuç', '--ref', 'elma.md')
            self.run_cli('learn', '--candidate', f'Sentetik aday {number}', '--session', session)

        def modes(files):
            return {name: oct(stat.S_IMODE((self.state / name).stat().st_mode)) for name in files}

        write(1)
        self.run_cli('preferences', '--session-goal', 'on')
        self.run_cli('preferences', '--receipt-notice', 'on')
        created = names + ('learning-state.lock', 'session-goal.enabled', 'receipt-notice.enabled')
        self.assertEqual(modes(created), dict.fromkeys(created, '0o600'))
        for name in names:
            (self.state / name).chmod(0o644)  # as an earlier version left it
        write(2)
        self.assertEqual(modes(names), dict.fromkeys(names, '0o600'))
        self.run_cli('learn', '--resolve', 'discarded', '--session', session)  # replaces the whole ledger
        self.assertEqual(modes(names), dict.fromkeys(names, '0o600'))

    @unittest.skipUnless(POSIX_MODES, 'POSIX file modes')
    def test_a_refused_mode_change_does_not_stop_the_write(self):
        self.run_cli('init')
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import beyin_v3_learning as learning
        import beyin_v3_usage as usage
        ledger = self.state / 'learning-state.jsonl'
        with mock.patch('os.chmod', side_effect=PermissionError), \
                mock.patch.object(Path, 'chmod', side_effect=PermissionError):
            learning._atomic_append(ledger, {'id': 'a', 'session': 's', 'status': 'candidate'})
            learning.resolve_candidates(self.state, session='s', target_status='discarded')
            with usage._connect(self.state, mode='rwc') as db:
                db.execute('CREATE TABLE deneme (a)')
        self.assertIn('discarded', ledger.read_text(encoding='utf-8'))
        self.assertTrue((self.state / usage.DATABASE).is_file())

    def test_gemini_md_backup_is_private(self):
        gemini = self.home / '.gemini/config/GEMINI.md'
        gemini.parent.mkdir(parents=True)
        gemini.write_text(f'# private instructions {MARKER}\n', encoding='utf-8')
        gemini.chmod(0o600)
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import beyin_v3_bridge as bridge
        with clean_environ(HOME=str(self.home), USERPROFILE=str(self.home)):
            bridge.install_bridge(self.vault, self.state, 'antigravity', [self.project], home=self.home)
        self.assert_private(sorted(gemini.parent.glob('GEMINI.md*.bak*')))


if __name__ == '__main__':
    unittest.main()
