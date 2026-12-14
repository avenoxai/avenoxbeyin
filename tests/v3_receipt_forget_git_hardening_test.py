"""receipt-forget starts Git only the way devices and doctor do: never from the vault or current folder."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from v3_package_helpers import ROOT, install, isolated_env, run_python

SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
HOOKS = ('post-index-change', 'reference-transaction', 'post-checkout', 'pre-commit', 'post-commit',
         'pre-auto-gc', 'fsmonitor-watchman', 'post-rewrite', 'push-to-checkout')


@unittest.skipIf(os.name == 'nt', 'the planted git and hook fixtures are POSIX shell scripts')
class ReceiptForgetGitLauncherTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.env = isolated_env(self.root / 'home')
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.assertEqual(install(self.vault, self.state, self.env).returncode, 0)
        (self.vault / 'note.md').write_text('Synthetic note', encoding='utf-8')
        self.key = 'synthetic-git-launcher-id'
        self.digest = hashlib.sha256(self.key.encode()).hexdigest()
        self.source = self.vault / 'receipts' / (self.digest + '.md')
        self.command('receipt', '--event-id', self.key, '--ref', 'note.md', '--summary', 'Synthetic receipt')
        self.ran = self.root / 'ran'

    def command(self, *args):
        done = run_python(self.vault / 'beyin.py', ['--json', *args], self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def plant(self, folder, label):
        folder.mkdir(parents=True, exist_ok=True)
        script = folder / 'git'
        script.write_text('#!/bin/sh\necho "' + label + ' $*" >> "' + str(self.ran) + '"\nexit 1\n', encoding='utf-8')
        script.chmod(0o755)

    def ran_text(self):
        return self.ran.read_text(encoding='utf-8') if self.ran.exists() else ''

    def test_untrusted_git_is_never_started(self):
        base = self.env['PATH']
        cases = (
            ('relative entry in the vault', self.vault / 'tools', 'tools'),
            ('relative entry outside the vault', self.root / 'planted', os.path.join('..', 'planted')),
            ('empty entry (current folder)', self.vault, ''),
            ('absolute entry inside the vault', self.vault / 'bin', str(self.vault / 'bin')),
        )
        for label, folder, entry in cases:
            with self.subTest(label):
                self.ran.unlink(missing_ok=True)
                self.plant(folder, label)
                self.env['PATH'] = entry + os.pathsep + base
                self.command('receipt-forget-preview', '--hash', self.digest)
                dry = self.command('receipt-forget', '--hash', self.digest)
                self.assertFalse(self.ran.exists(), 'receipt-forget ran a planted git: ' + self.ran_text())
                self.assertIn(dry['git']['status'], ('unavailable', 'not_in_worktree_or_unavailable'))
                (folder / 'git').unlink()
        self.ran.unlink(missing_ok=True)
        self.plant(self.vault / 'tools', 'apply')
        self.env['PATH'] = 'tools' + os.pathsep + base
        self.assertEqual(self.command('receipt-forget', '--hash', self.digest, '--apply')['status'], 'forgotten')
        self.assertFalse(self.ran.exists(), 'receipt-forget --apply ran a planted git: ' + self.ran_text())

    def test_real_git_evidence_unchanged_and_repository_programs_stay_off(self):
        git = shutil.which('git')
        self.assertIsNotNone(git, 'Git is required for the local history fixture')
        hooks = self.root / 'hooks'
        hooks.mkdir()
        for name in (*HOOKS, 'monitor'):
            script = hooks / name
            script.write_text('#!/bin/sh\necho "' + name + '" >> "' + str(self.ran) + '"\nexit 0\n', encoding='utf-8')
            script.chmod(0o755)
        fixture_env = dict(self.env, PATH=os.pathsep.join((str(Path(git).parent), self.env['PATH'])))
        name = self.source.relative_to(self.vault).as_posix()
        for args in (['init', '-q'], ['add', '--', name],
                     ['-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'one'],
                     ['config', 'core.hooksPath', str(hooks)],
                     ['config', 'core.fsmonitor', str(hooks / 'monitor')],
                     ['config', 'core.untrackedCache', 'true']):
            subprocess.run([git, *args], cwd=self.vault, env=fixture_env, check=True, capture_output=True)
        # A planted git on a relative entry comes first; the real git on an absolute entry is used.
        self.plant(self.vault / 'tools', 'planted')
        self.env['PATH'] = os.pathsep.join(('tools', str(Path(git).parent), self.env['PATH']))
        self.env['GIT_DIR'] = str(self.root / 'elsewhere.git')
        history = self.command('receipt-forget', '--hash', self.digest)['git']
        self.assertEqual(history, {'status': 'checked_local_refs', 'in_index': True,
                                   'seen_in_local_refs': True, 'seen_in_remote_tracking_refs': False})
        self.assertEqual(self.command('receipt-forget', '--hash', self.digest, '--apply')['status'], 'forgotten')
        self.assertFalse(self.ran.exists(), 'a repository program or planted git ran: ' + self.ran_text())


class ReceiptForgetGitInvocationTest(unittest.TestCase):
    """In-process view of the launch, so the Windows job checks argv[0] and the environment too."""

    def setUp(self):
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import beyin_v3_receipt_forget
        self.module = beyin_v3_receipt_forget
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.vault = Path(scratch.name).resolve()

    def test_launch_uses_found_git_and_hardened_config(self):
        import beyin_v3_devices
        calls = []

        def fake_run(argv, **kwargs):
            calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, b'false\n', b'')
        found = str(self.vault.parent / ('git.exe' if os.name == 'nt' else 'git'))
        with mock.patch.object(beyin_v3_devices, 'find_git', return_value=found) as finder, \
                mock.patch.object(self.module.subprocess, 'run', fake_run), \
                mock.patch.dict(os.environ, {'GIT_DIR': 'elsewhere', 'GIT_INDEX_FILE': 'other'}):
            self.assertEqual(self.module._evidence(self.vault, 'receipts/x.md'),
                             {'status': 'not_in_worktree_or_unavailable'})
        finder.assert_called_with(self.vault)
        argv, kwargs = calls[0]
        self.assertEqual(argv[0], found)
        joined = list(argv)
        for pair in zip(beyin_v3_devices.HARDENED_GIT_CONFIG[::2], beyin_v3_devices.HARDENED_GIT_CONFIG[1::2]):
            self.assertTrue(any(joined[i:i + 2] == list(pair) for i in range(len(joined) - 1)), pair)
        self.assertIs(kwargs.get('stdin'), subprocess.DEVNULL)
        self.assertNotIn('GIT_DIR', kwargs['env'])
        self.assertNotIn('GIT_INDEX_FILE', kwargs['env'])
        if os.name == 'nt':
            self.assertEqual(kwargs['env'].get('NoDefaultCurrentDirectoryInExePath'), '1')

    def test_no_trusted_git_means_unavailable_without_a_launch(self):
        import beyin_v3_devices
        with mock.patch.object(beyin_v3_devices, 'find_git', return_value=None), \
                mock.patch.object(self.module.subprocess, 'run', side_effect=AssertionError('git started')):
            self.assertEqual(self.module._evidence(self.vault, 'receipts/x.md'), {'status': 'unavailable'})

    def test_older_devices_module_without_finder_means_unavailable(self):
        # An interrupted update can pair this module with a devices module that has no find_git.
        old = types.ModuleType('beyin_v3_devices')
        old._GIT_REPO_ENV = frozenset({'GIT_DIR'})
        with mock.patch.dict(sys.modules, {'beyin_v3_devices': old}), \
                mock.patch.object(self.module.subprocess, 'run', side_effect=AssertionError('git started')):
            self.assertEqual(self.module._evidence(self.vault, 'receipts/x.md'), {'status': 'unavailable'})


if __name__ == '__main__':
    unittest.main()
