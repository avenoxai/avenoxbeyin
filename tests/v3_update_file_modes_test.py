"""Install and update never widen the permission bits of a file that already exists."""
import json
import os
from pathlib import Path
import stat
import sys
import unittest
from unittest.mock import patch

from v3_in_process import install_here, run_here
from v3_package_helpers import INSTALLER, ScratchDirectory, changed_runtime_release, isolated_env

from v3_update_test import load, load_updater, prove_releases_once

PRIVATE = {
    '.claude/settings.local.json': ('{"env": {"EXAMPLE_KEY": "synthetic-placeholder"}}\n', 'synthetic-placeholder'),
    '.codex/config.toml': ('[mcp_servers.demo]\ncommand = "demo"\nenv = { DEMO_TOKEN = "synthetic-token" }\n',
                           'synthetic-token'),
    'AGENTS.md': ('# Synthetic private agent notes\n', 'Synthetic private agent notes'),
}


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


@unittest.skipIf(os.name == 'nt', 'POSIX permission bits')
class ModeCase(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(ScratchDirectory(prefix='v3-update-modes-'))).resolve()
        self.vault, self.state = self.base / 'Synthetic Vault', self.base / 'runtime'
        self.vault.mkdir()
        self.env = isolated_env(self.base / 'home')
        self.package = self.base / 'release.zip'
        self.package.write_bytes(changed_runtime_release())
        self.updater = load_updater()
        prove_releases_once(self.updater)

    def install(self):
        result = install_here(self.vault, self.state, self.env, '--version', '3.0.0', repeated=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def launchers(self):
        return sorted(path for path in self.vault.rglob('*') if path.is_file()
                      and path.suffix in ('.command', '.sh', '.desktop') and mode(path) & stat.S_IXUSR)

    def recover_locked_file(self):
        self.install()
        name = '.claude/scripts/beyin_v3.py'
        locked = self.vault / name
        locked.chmod(0o444)
        journal = self.state / 'update-journal.json'

        def stop(phase, index=None):
            if json.loads(journal.read_text(encoding='utf-8'))['operations'][index]['name'] == name:
                raise OSError('Synthetic interruption')
        with patch.object(self.updater, 'transaction_hook', side_effect=stop):
            with self.assertRaises(OSError):
                self.updater.update(self.vault, self.state, self.package)
        for left in (0o600, 0o644):  # killed right after the replacement, or before the lock went back
            with self.subTest(left=oct(left)):
                pending = journal.read_bytes()
                locked.chmod(left)
                self.assertEqual(self.updater.recover(self.vault, self.state)['status'], 'recovered')
                self.assertEqual(oct(mode(locked)), oct(0o444))
                journal.write_bytes(pending)
        self.updater.recover(self.vault, self.state)
        self.assertEqual(self.updater.rollback(self.vault, self.state)['status'], 'rolled_back')
        self.assertEqual(oct(mode(locked)), oct(0o444))


class UpdateFileModesTest(ModeCase):
    def setUp(self):
        super().setUp()
        for name, (text, _) in PRIVATE.items():
            path = self.vault / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
            path.chmod(0o600)

    def preview(self):
        result = run_here(self.vault / 'beyin.py', ['update', '--plan', '--package', self.package], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)['files']

    def assert_private(self, when):
        for name in PRIVATE:
            path = self.vault / name
            self.assertIn(PRIVATE[name][1], path.read_text(encoding='utf-8'), name)
            self.assertEqual(oct(mode(path)), oct(0o600), f'{name} widened {when}')

    def test_install_reinstall_update_and_rollback_keep_private_files_private(self):
        self.install()
        self.assert_private('by install')
        # A user who tightens a merged file again after install keeps it tight on the next run,
        # also when the bytes do not change.
        hooks = self.vault / '.codex/hooks.json'
        hooks.chmod(0o600)
        self.install()
        self.assert_private('by reinstall')
        self.assertEqual(mode(hooks), 0o600)

        report = self.preview()
        for name in [*PRIVATE, '.codex/hooks.json']:
            self.assertNotEqual(report.get(name), 'updated', name)
        for action, expected, args in ((self.updater.update, 'updated', [self.package]),
                                       (self.updater.rollback, 'rolled_back', [])):
            self.assertEqual(action(self.vault, self.state, *args)['status'], expected)
            self.assert_private(expected)
            self.assertEqual(mode(hooks), 0o600)

    def test_recover_keeps_a_read_only_file_read_only(self):
        self.recover_locked_file()

    def test_update_restores_owner_execute_bit_without_widening_launcher(self):
        self.install()
        launchers = self.launchers()
        if not launchers:
            self.skipTest('this platform plans no launcher')
        launcher = launchers[0]
        launcher.chmod(0o600)
        name = launcher.relative_to(self.vault).as_posix()
        self.assertEqual(self.preview()[name], 'updated')
        self.assertEqual(self.updater.update(self.vault, self.state, self.package)['status'], 'updated')
        self.assertEqual(oct(mode(launcher)), oct(0o700))


CONFIGS = ('.claude/settings.local.json', '.codex/config.toml', '.codex/hooks.json', 'AGENTS.md')


class UpdatePlanModesTest(ModeCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, self.env))
        # An updater through 3.25 trusts the installer to cap the mode.
        self.enterContext(patch.object(self.updater, '_planned_mode', lambda new, old: new))

    def plan(self, vault, state):
        installer = load(INSTALLER, 'beyin_release_installer_plan_modes_subject')
        return installer.install(vault, state, plan_only=True, version='3.0.1')

    def test_released_updater_keeps_existing_modes(self):
        self.install()
        launchers = [p.relative_to(self.vault).as_posix() for p in self.launchers()]
        before = dict(zip(CONFIGS, (0o600, 0o640, 0o600, 0o755)))
        before.update((name, (0o600, 0o700, 0o750)[i % 3]) for i, name in enumerate(launchers))
        for name, value in before.items():
            (self.vault / name).chmod(value)
        expected = before | {'AGENTS.md': 0o644} | {name: before[name] | 0o100 for name in launchers}
        self.assertEqual(self.updater.update(self.vault, self.state, self.package)['status'], 'updated')
        self.assertEqual({name: mode(self.vault / name) for name in before}, expected)
        self.assertEqual(self.updater.rollback(self.vault, self.state)['status'], 'rolled_back')
        self.assertEqual({name: mode(self.vault / name) for name in before}, before)

    def test_released_updater_recovers_a_locked_file_as_locked(self):
        self.recover_locked_file()

    def test_plan_caps_existing_files_like_the_current_updater(self):
        self.install()
        launchers = [p.relative_to(self.vault).as_posix() for p in self.launchers()]
        self.assertTrue(launchers or sys.platform not in ('darwin', 'linux'), 'no launcher installed')
        defaults = {name: 0o755 for name in launchers}
        empty = self.base / 'New Vault'
        empty.mkdir()
        self.assertEqual(self.plan(empty, self.base / 'new-runtime')['modes'], defaults)
        for name, value in zip(CONFIGS, (0o600, 0o640, 0o644, 0o755)):
            (self.vault / name).chmod(value)
        for name in launchers:
            (self.vault / name).chmod(0o700)
        # A managed file kept as a link inside the vault: the plan names the file it resolves to.
        real = self.vault / 'Private/agents.md'
        real.parent.mkdir()
        real.write_bytes((self.vault / 'AGENTS.md').read_bytes())
        real.chmod(0o600)
        (self.vault / 'AGENTS.md').unlink()
        try:
            (self.vault / 'AGENTS.md').symlink_to(Path('Private/agents.md'))
        except OSError:
            self.skipTest('symlinks unavailable')
        plan = self.plan(self.vault, self.state)
        self.assertIn('Private/agents.md', plan['planned'])
        for name, content in plan['planned'].items():
            path, expected = self.vault / name, defaults.get(name, 0o644)
            if content is not None and not path.is_symlink() and path.exists():
                expected &= 0o700 | mode(path)
            self.assertEqual(plan['modes'].get(name, 0o644), expected, name)
        self.assertEqual(plan['modes']['Private/agents.md'], 0o600)
        for name in launchers:
            self.assertEqual(plan['modes'][name], 0o700, name)


if __name__ == '__main__':
    unittest.main()
