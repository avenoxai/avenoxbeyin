"""Install, update and rollback never widen the permission bits of a file that already exists.

A user may keep a client config that holds credentials (Claude `env`, Codex MCP tokens) or
private agent notes at 0600. The installer and updater merge their hooks into those files; the
merge must not hand group or other users a read bit the file did not have.

`beyin.py update` runs the updater that is already installed, and one from an older release chmods
every planned file to the mode the new package plans, as it is. So the plan itself must not ask
for more either.
"""
import json
import os
from pathlib import Path
import stat
import sys
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import INSTALLER
from v3_update_test import CORE, MODULE, UpdateCase, load, prove_releases_once

PRIVATE = {
    '.claude/settings.local.json': ('{"env": {"EXAMPLE_KEY": "synthetic-placeholder"}}\n', 'synthetic-placeholder'),
    '.codex/config.toml': ('[mcp_servers.demo]\ncommand = "demo"\nenv = { DEMO_TOKEN = "synthetic-token" }\n',
                           'synthetic-token'),
    'AGENTS.md': ('# Synthetic private agent notes\n', 'Synthetic private agent notes'),
}
CONFIGS = ('.claude/settings.local.json', '.codex/config.toml', '.codex/hooks.json', 'AGENTS.md')


def released_updater():
    """The updater as released up to 3.25.0: it applies the planned mode without a cap."""
    updater = load(MODULE, 'beyin_v3_update_plan_modes_subject')
    updater._planned_mode = lambda new_mode, old_mode: new_mode
    prove_releases_once(updater)
    return updater


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def capped(wanted, current):
    return (wanted & ~0o077) | (wanted & current & 0o077)


@unittest.skipIf(os.name == 'nt', 'POSIX permission bits; Windows only has a read-only flag')
class UpdateFileModesTest(UpdateCase):
    @classmethod
    def before_install(cls, vault):
        for name, (text, _) in PRIVATE.items():
            path = vault / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
            path.chmod(0o600)

    def launchers(self):
        return sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*')
                      if path.is_file() and path.suffix in ('.command', '.sh', '.desktop')
                      and mode(path) & stat.S_IXUSR)

    def assert_modes(self, expected, when):
        for name, value in expected.items():
            self.assertEqual(oct(mode(self.vault / name)), oct(value), f'{name} {when}')

    def test_install_reinstall_update_and_rollback_keep_private_files_private(self):
        private = dict.fromkeys(PRIVATE, 0o600)

        def assert_private(when):
            self.assert_modes(private, when)
            for name, (_, secret) in PRIVATE.items():
                self.assertIn(secret, (self.vault / name).read_text(encoding='utf-8'), name)
        assert_private('after install')
        # A user who tightens a merged file again after install keeps it tight on the next run,
        # also when the bytes do not change.
        (self.vault / '.codex/hooks.json').chmod(0o600)
        private['.codex/hooks.json'] = 0o600
        self.install(self.vault, self.state)
        assert_private('after reinstall')

        launchers = self.launchers()[:1]  # none on some platforms; an update gives the owner's execute bit back
        for name in launchers:
            (self.vault / name).chmod(0o600)
        plan = run_here(self.vault / 'beyin.py', ['update', '--plan', '--package', self.package], self.vault, self.env,
                        prepare=self.without_probes)
        self.assertEqual(plan.returncode, 0, plan.stderr)
        planned = json.loads(plan.stdout)['files']
        for name in private:
            self.assertNotEqual(planned.get(name), 'updated', name)
        self.assertEqual([planned[name] for name in launchers], ['updated'] * len(launchers))
        self.assertEqual(self.module.update(self.vault, self.state, self.package)['status'], 'updated')
        assert_private('after update')
        self.assert_modes(dict.fromkeys(launchers, 0o700), 'after update')
        self.assertEqual(self.module.rollback(self.vault, self.state)['status'], 'rolled_back')
        assert_private('after rollback')

    def test_recover_keeps_a_read_only_file_read_only(self):
        locked, journal = self.vault / CORE, self.state / 'update-journal.json'  # the release changes this file

        def stop(phase, index=None):
            if json.loads(journal.read_text(encoding='utf-8'))['operations'][index]['name'] == CORE:
                raise OSError('Synthetic interruption')

        def interrupted():
            locked.chmod(0o444)
            with patch.object(self.module, 'transaction_hook', side_effect=stop), self.assertRaises(OSError):
                self.module.update(self.vault, self.state, self.package)
        # Killed right after the replacement, or before the lock went back.
        for case, updater, left in (('current', self.module, 0o600), ('current', self.module, 0o644),
                                    ('released', released_updater(), 0o600)):
            with self.subTest(updater=case, left=oct(left)):
                self.at('interrupted with a locked file', interrupted)
                locked.chmod(left)
                self.assertEqual(updater.recover(self.vault, self.state)['status'], 'recovered')
                self.assertEqual(oct(mode(locked)), oct(0o444))
                self.assertEqual(updater.rollback(self.vault, self.state)['status'], 'rolled_back')
                self.assertEqual(oct(mode(locked)), oct(0o444))

    def test_released_updater_keeps_existing_modes(self):
        before = {'.claude/settings.local.json': 0o600, '.codex/config.toml': 0o640,
                  '.codex/hooks.json': 0o600, 'AGENTS.md': 0o755}
        updated = dict(before, **{'AGENTS.md': 0o644})
        for index, name in enumerate(self.launchers()):
            before[name] = (0o600, 0o700, 0o750)[index % 3]
            updated[name] = (0o700, 0o700, 0o750)[index % 3]
        for name, value in before.items():
            (self.vault / name).chmod(value)
        updater = released_updater()
        self.assertEqual(updater.update(self.vault, self.state, self.package)['status'], 'updated')
        self.assert_modes(updated, 'after update by a released updater')
        self.assertEqual(updater.rollback(self.vault, self.state)['status'], 'rolled_back')
        self.assert_modes(before, 'after rollback')

    def test_plan_caps_existing_files_like_the_current_updater(self):
        environ = patch.dict(os.environ, {key: self.env[key] for key in ('HOME', 'USERPROFILE', 'APPDATA',
                                                                         'LOCALAPPDATA', 'TEMP', 'TMP')})
        environ.start()
        self.addCleanup(environ.stop)
        installer = load(INSTALLER, 'beyin_release_installer_plan_modes_subject')

        def planned(vault, state):
            return installer.install(vault, state, plan_only=True, version='3.0.1')
        launchers = self.launchers()
        self.assertTrue(launchers or sys.platform not in ('darwin', 'linux'), 'no launcher installed')
        defaults = {name: 0o755 for name in launchers}
        new = self.base / 'New Vault'
        new.mkdir()
        self.assertEqual(planned(new, self.base / 'new-runtime')['modes'], defaults,
                         'a new vault gets the modes it always got')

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
        plan = planned(self.vault, self.state)
        self.assertEqual(plan, planned(self.vault, self.state), 'the plan is deterministic for the same vault')
        self.assertIn('Private/agents.md', plan['planned'])
        for name, content in plan['planned'].items():
            path = self.vault / name
            wanted = defaults.get(name, 0o644)
            asked = plan['modes'].get(name, 0o644)
            if content is None or path.is_symlink() or not path.exists():
                self.assertEqual(asked, wanted, name)
                continue
            current = mode(path)
            self.assertEqual(asked, capped(wanted, current), name)
            # The current updater lands on exactly the mode it gave for the uncapped plan.
            lands = self.module._planned_mode
            self.assertEqual(lands(asked, current), lands(wanted, current), name)
        self.assertEqual(plan['modes']['Private/agents.md'], 0o600)
        for name in launchers:
            self.assertEqual(plan['modes'][name], 0o700, name)


if __name__ == '__main__':
    unittest.main()
