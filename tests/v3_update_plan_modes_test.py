"""The install plan never asks for a wider mode than an existing file already has.

`beyin.py update` runs the updater that is already installed. An updater from an older release
chmods every planned file to the mode the new package's installer plans, as it is. The plan itself
must therefore keep an existing file's group and other bits, the same rule the current updater
applies in `_apply`, or the update into a new release turns a private 0600 config into 0644.
"""
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

from v3_package_helpers import ROOT, changed_runtime_release, install, isolated_env

MODULE = ROOT / 'template/.claude/scripts/beyin_v3_update.py'
INSTALLER = ROOT / 'scripts/install_v3.py'
CONFIGS = ('.claude/settings.local.json', '.codex/config.toml', '.codex/hooks.json', 'AGENTS.md')


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def released_updater():
    """The updater as released up to 3.25.0: it applies the planned mode without a cap."""
    updater = load(MODULE, 'beyin_v3_update_plan_modes_subject')
    updater._planned_mode = lambda new_mode, old_mode: new_mode
    return updater


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def capped(wanted, current):
    return (wanted & ~0o077) | (wanted & current & 0o077)


@unittest.skipIf(os.name == 'nt', 'POSIX permission bits; Windows only has a read-only flag')
class UpdatePlanModesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-update-plan-modes-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.vault = self.base / 'Synthetic Vault'
        self.state = self.base / 'runtime'
        self.vault.mkdir()
        self.env = isolated_env(self.base / 'home')
        environ = mock.patch.dict(os.environ, {key: self.env[key] for key in ('HOME', 'USERPROFILE', 'APPDATA',
                                                                              'LOCALAPPDATA', 'TEMP', 'TMP')})
        environ.start()
        self.addCleanup(environ.stop)

    def install(self):
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))

    def launchers(self):
        return sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*')
                      if path.is_file() and path.suffix in ('.command', '.sh', '.desktop')
                      and mode(path) & stat.S_IXUSR)

    def plan(self):
        installer = load(INSTALLER, 'beyin_release_installer_plan_modes_subject')
        return installer.install(self.vault, self.state, plan_only=True, version='3.0.1')

    def test_released_updater_keeps_existing_modes(self):
        self.install()
        launchers = self.launchers()
        wanted = {'.claude/settings.local.json': 0o600, '.codex/config.toml': 0o640,
                  '.codex/hooks.json': 0o600, 'AGENTS.md': 0o755}
        expected = {'.claude/settings.local.json': 0o600, '.codex/config.toml': 0o640,
                    '.codex/hooks.json': 0o600, 'AGENTS.md': 0o644}
        for index, name in enumerate(launchers):
            wanted[name] = (0o600, 0o700, 0o750)[index % 3]
            expected[name] = (0o700, 0o700, 0o750)[index % 3]
        for name, value in wanted.items():
            (self.vault / name).chmod(value)
        before = {name: mode(self.vault / name) for name in wanted}

        updater = released_updater()
        package = self.base / 'release.zip'
        package.write_bytes(changed_runtime_release())
        self.assertEqual(updater.update(self.vault, self.state, package)['status'], 'updated')
        for name, value in expected.items():
            self.assertEqual(oct(mode(self.vault / name)), oct(value), f'{name} after update by a released updater')

        self.assertEqual(updater.rollback(self.vault, self.state)['status'], 'rolled_back')
        for name, value in before.items():
            self.assertEqual(oct(mode(self.vault / name)), oct(value), f'{name} after rollback')

    def test_released_updater_recovers_a_locked_file_as_locked(self):
        self.install()
        name = '.claude/scripts/beyin_v3.py'  # the release changes it
        locked = self.vault / name
        locked.chmod(0o444)
        updater = released_updater()
        package = self.base / 'release.zip'
        package.write_bytes(changed_runtime_release())
        journal = self.state / 'update-journal.json'

        def stop(phase, index=None):
            if json.loads(journal.read_text(encoding='utf-8'))['operations'][index]['name'] == name:
                raise OSError('Synthetic interruption')
        with mock.patch.object(updater, 'transaction_hook', side_effect=stop):
            with self.assertRaises(OSError):
                updater.update(self.vault, self.state, package)
        locked.chmod(0o600)  # killed right after the replacement, before any mode was set
        self.assertEqual(updater.recover(self.vault, self.state)['status'], 'recovered')
        self.assertEqual(oct(mode(locked)), oct(0o444))
        self.assertEqual(updater.rollback(self.vault, self.state)['status'], 'rolled_back')
        self.assertEqual(oct(mode(locked)), oct(0o444))

    def test_plan_caps_existing_files_like_the_current_updater(self):
        self.install()
        launchers = self.launchers()
        self.assertTrue(launchers or sys.platform not in ('darwin', 'linux'), 'no launcher installed')
        defaults = {name: 0o755 for name in launchers}
        installed, self.vault, self.state = self.vault, self.base / 'New Vault', self.base / 'new-runtime'
        self.vault.mkdir()
        self.assertEqual(self.plan()['modes'], defaults, 'a new vault gets the modes it always got')
        self.vault, self.state = installed, self.base / 'runtime'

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
        plan = self.plan()
        self.assertEqual(plan, self.plan(), 'the plan is deterministic for the same vault')
        self.assertIn('Private/agents.md', plan['planned'])
        updater = load(MODULE, 'beyin_v3_update_plan_modes_current')
        for name, content in plan['planned'].items():
            path = self.vault / name
            wanted = defaults.get(name, 0o644)
            if content is None or path.is_symlink() or not path.exists():
                self.assertEqual(plan['modes'].get(name, 0o644), wanted, name)
                continue
            current = mode(path)
            planned = plan['modes'].get(name, 0o644)
            self.assertEqual(planned & 0o077 & ~current, 0, f'{name}: plan widens {oct(current)}')
            self.assertEqual(planned, capped(wanted, current), name)
            # The current updater lands on exactly the mode it gave for the uncapped plan.
            self.assertEqual(updater._planned_mode(planned, current), updater._planned_mode(wanted, current), name)
        self.assertEqual(plan['modes']['Private/agents.md'], 0o600)
        for name in launchers:
            self.assertEqual(plan['modes'][name], 0o700, name)

if __name__ == '__main__':
    unittest.main()
