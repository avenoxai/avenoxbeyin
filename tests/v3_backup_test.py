"""Backups: a configured Git remote is a hint and no proof (#678), and the copies that hook-reconcile and the
bridge keep of a settings file stay owner-only and ignored by git."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ROOT, ScratchDirectory, install, isolated_env, run_python, snapshot

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_bridge as bridge
import beyin_v3_learning as learning
import beyin_v3_usage as usage
from beyin_v3_scheduled import issues

CLI = ROOT / 'scripts/beyin_v3.py'
SPEC = importlib.util.spec_from_file_location('backup_cli', CLI)
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)
MARKER = 'BACKUP-MODE-MARKER-not-a-real-key'
needs_git = unittest.skipUnless(shutil.which('git'), 'Git optional; executable unavailable')


def recommended_gitignore():
    text = (ROOT / 'docs/v3/MULTI-MACHINE.md').read_text(encoding='utf-8')
    return text.split('## Önerilen `.gitignore`', 1)[1].split('```gitignore\n', 1)[1].split('```', 1)[0]


class BackupCase(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-backup-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state, self.home = self.root / 'Ölçüm vault', self.root / 'state', self.root / 'home'
        self.vault.mkdir()
        self.env = dict(isolated_env(self.home), XDG_CONFIG_HOME=str(self.home / '.config'),
                        PATH=os.environ.get('PATH', os.defpath), GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)

    def install(self):
        install(self.vault, self.state, self.env).check_returncode()

    def git(self, *args, **options):
        done = subprocess.run(['git', '-C', str(self.vault), *args], env=self.env, capture_output=True, text=True,
                              encoding='utf-8', timeout=30, **options)
        self.assertEqual(done.returncode, 0, done.stderr)
        return {name for name in done.stdout.split('\0') if name}

    def beyin(self, *args, process=False, script=None):
        done = (run_python if process else run_here)(script or self.vault / 'beyin.py', args, self.root, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode('utf-8')


@needs_git
class BackupAdvisoryTest(BackupCase):
    def test_only_a_remote_with_an_address_counts_and_nothing_proves_a_backup(self):
        def advice():
            before = snapshot(self.vault)
            report = cli.backup_advisory(self.vault)
            self.assertEqual(snapshot(self.vault), before)
            self.assertFalse(report['backup_verified'])
            return report

        report = advice()
        self.assertEqual((report['status'], report['reason']), ('unknown', 'not_git_repository'))
        self.git('init')
        report = advice()
        self.assertEqual((report['reason'], report['remote_configured']), ('no_remote_url', False))
        self.git('config', 'remote.empty.url', '')
        trace = self.root / 'must-not-write'
        with patch.dict(os.environ, {'GIT_DIR': '/missing', 'GIT_TRACE': str(trace),
                                     'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'remote.fake.url',
                                     'GIT_CONFIG_VALUE_0': 'https://example.invalid'}):
            self.assertEqual(advice()['reason'], 'no_remote_url')
        self.assertFalse(trace.exists())
        self.git('remote', 'add', 'SECRET-NAME', 'https://SECRET-TOKEN@example.invalid/PRIVATE.git')
        report = advice()
        self.assertEqual((report['status'], report['remote_configured']), ('remote_configured', True))
        self.assertNotRegex(json.dumps(report), 'SECRET|PRIVATE')

    def test_installed_doctor_is_informational_and_human_output_explains_limits(self):
        self.install()
        initial = json.loads(self.beyin('doctor', process=True))
        self.assertEqual(initial['backup']['status'], 'unknown')
        self.assertIn('Yedek (bilgi)', self.beyin('doctor', '--human'))
        self.git('init')
        self.git('remote', 'add', 'origin', 'https://example.invalid/private.git')
        before = snapshot(self.vault)
        later = json.loads(self.beyin('doctor'))
        self.assertEqual(later['status'], initial['status'])
        self.assertFalse(later['backup']['backup_verified'])
        self.assertIn('doğrulanmadı', self.beyin('doctor', '--human'))
        self.assertEqual(snapshot(self.vault), before)


class BackupFailuresTest(unittest.TestCase):
    def test_errors_are_bounded_private_and_do_not_suppress_doctor(self):
        for error in (FileNotFoundError('PRIVATE'), subprocess.TimeoutExpired('git', 2), OSError('PRIVATE')):
            with self.subTest(error=error), patch.object(cli.subprocess, 'run', side_effect=error):
                report = cli.backup_advisory(Path.cwd())
                self.assertEqual(report['status'], 'unavailable')
                self.assertFalse(report['backup_verified'])
                self.assertNotIn('PRIVATE', json.dumps(report))

    def test_advisory_does_not_change_scheduled_issue_policy(self):
        self.assertEqual(issues({}, {}), issues({}, {'backup': {'status': 'unknown'}}))


class PrivateCopiesTest(BackupCase):
    def setUp(self):
        super().setUp()
        # The usual interactive umask: a file created without an explicit mode becomes 0644.
        self.addCleanup(os.umask, os.umask(0o022))

    def write_secret(self, path):
        data = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
        data['env'] = {'EXAMPLE_API_KEY': MARKER}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        path.chmod(0o600)

    def assert_private(self, path, count):
        backups = sorted(found for found in path.parent.iterdir() if found.name.startswith(path.name) and found != path)
        self.assertEqual(len(backups), count, backups)
        for backup in backups:
            self.assertIn(MARKER, backup.read_text(encoding='utf-8'), backup.name)
            self.assertTrue(backup.name.endswith('.bak'), backup.name + ': the ignore rules know the suffix .bak')
            if os.name == 'posix':
                self.assertEqual(stat.S_IMODE(backup.stat().st_mode) & 0o077, 0, backup.name + ' is readable by others')
        return backups

    def test_hook_reconcile_backups_are_private_and_ignored(self):
        self.install()
        local = self.vault / '.claude/settings.local.json'
        self.write_secret(local)
        for turn in range(3):
            # The installed entry the doctor points users to; it sets no umask of its own.
            self.beyin('hook-reconcile', '--force', '--json', process=not turn)
            local.chmod(0o600)
        backups = self.assert_private(local, 3)
        if shutil.which('git'):
            names = {path.relative_to(self.vault).as_posix() for path in backups}
            names |= {'.claude/settings.local.json.bak.1', '.codex/hooks.json.bak.2'}
            self.git('init')
            for rules in ((ROOT / 'template/.gitignore').read_text(encoding='utf-8'), recommended_gitignore()):
                (self.vault / '.gitignore').write_text(rules, encoding='utf-8')
                ignored = self.git('check-ignore', '--no-index', '--stdin', '-z', input='\0'.join(names) + '\0')
                self.assertEqual(ignored, names)

    @needs_git
    def test_the_recommended_gitignore_leaves_only_user_files_of_a_fresh_install(self):
        self.install()
        (self.vault / '.gitignore').write_text(recommended_gitignore(), encoding='utf-8')
        self.git('init')
        untracked = self.git('-c', 'core.quotepath=false', 'ls-files', '--others', '--exclude-standard', '-z')
        # Note folders from the template are user content; installer files sit at the vault root or under
        # a client's dot folder. In these three the managed part is a marked region of the user's own file.
        installed = {name for name in untracked if '/' not in name or name.startswith('.')}
        self.assertEqual(installed - {'.gitignore', 'AGENTS.md', 'CLAUDE.md'}, set())

    def test_bridge_backups_are_private(self):
        self.install()
        project, settings = self.root / 'project', self.home / '.claude/settings.json'
        project.mkdir()
        self.write_secret(settings)
        for action in ('--install', '--uninstall', '--install'):
            self.beyin('bridge', '--harness', 'claude', action, '--project-root', project,
                       process=action == '--uninstall')
        self.assert_private(settings, 3)
        gemini = self.home / '.gemini/config/GEMINI.md'
        gemini.parent.mkdir(parents=True)
        gemini.write_text(f'# private instructions {MARKER}\n', encoding='utf-8')
        gemini.chmod(0o600)
        with patch.dict(os.environ, self.env, clear=True):
            bridge.install_bridge(self.vault, self.state, 'antigravity', [project], home=self.home)
        self.assert_private(gemini, 1)

    @unittest.skipUnless(os.name == 'posix', 'POSIX file modes')
    def test_state_files_with_private_text_are_owner_only_and_older_ones_are_closed(self):
        def source(*args, process=False):
            self.beyin('--vault', self.vault, '--state', self.state, *args, script=CLI, process=process)

        source('init', process=True)
        (self.vault / 'elma.md').write_text('# Elma\n\nSentetik karar.\n', encoding='utf-8')
        session, names = 'a' * 24, ('note-usage.sqlite3', 'learning-state.jsonl')

        def write(number):
            source('receipt', '--harness', 'claude', '--event-id', f'modes-{number}', '--session', session,
                   '--summary', 'Sentetik sonuç', '--ref', 'elma.md', process=number == 1)
            source('learn', '--candidate', f'Sentetik aday {number}', '--session', session, process=number == 1)

        def assert_owner_only(files):
            self.assertEqual({name: oct(stat.S_IMODE((self.state / name).stat().st_mode)) for name in files},
                             dict.fromkeys(files, '0o600'))

        write(1)
        source('preferences', '--session-goal', 'on')
        source('preferences', '--receipt-notice', 'on')
        assert_owner_only(names + ('learning-state.lock', 'session-goal.enabled', 'receipt-notice.enabled'))
        for name in names:
            (self.state / name).chmod(0o644)  # as an earlier version left it
        write(2)
        assert_owner_only(names)
        source('learn', '--resolve', 'discarded', '--session', session)  # replaces the whole ledger
        assert_owner_only(names)

    @unittest.skipUnless(os.name == 'posix', 'POSIX file modes')
    def test_a_refused_mode_change_does_not_stop_the_write(self):
        self.state.mkdir()
        ledger = self.state / 'learning-state.jsonl'
        with patch('os.chmod', side_effect=PermissionError), patch.object(Path, 'chmod', side_effect=PermissionError):
            learning._atomic_append(ledger, {'id': 'a', 'session': 's', 'status': 'candidate'})
            learning.resolve_candidates(self.state, session='s', target_status='discarded')
            with usage._connect(self.state, mode='rwc') as db:
                db.execute('CREATE TABLE deneme (a)')
        self.assertIn('discarded', ledger.read_text(encoding='utf-8'))
        self.assertTrue((self.state / usage.DATABASE).is_file())


if __name__ == '__main__':
    unittest.main()
