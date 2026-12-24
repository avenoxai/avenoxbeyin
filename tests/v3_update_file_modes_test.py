"""Install and update never widen the permission bits of a file that already exists.

A user may keep a client config that holds credentials (Claude `env`, Codex MCP tokens) or
private agent notes at 0600. The installer and updater merge their hooks into those files; the
merge must not hand group or other users a read bit the file did not have.
"""
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, changed_runtime_release, install, isolated_env, run_python

MODULE = ROOT / 'template/.claude/scripts/beyin_v3_update.py'
PRIVATE = {
    '.claude/settings.local.json': ('{"env": {"EXAMPLE_KEY": "synthetic-placeholder"}}\n', 'synthetic-placeholder'),
    '.codex/config.toml': ('[mcp_servers.demo]\ncommand = "demo"\nenv = { DEMO_TOKEN = "synthetic-token" }\n',
                           'synthetic-token'),
    'AGENTS.md': ('# Synthetic private agent notes\n', 'Synthetic private agent notes'),
}


def load_updater():
    spec = importlib.util.spec_from_file_location('beyin_v3_update_file_modes_subject', MODULE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


@unittest.skipIf(os.name == 'nt', 'POSIX permission bits; Windows only has a read-only flag')
class UpdateFileModesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-update-modes-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.vault = self.base / 'Synthetic Vault'
        self.state = self.base / 'runtime'
        self.env = isolated_env(self.base / 'home')
        for name, (text, _) in PRIVATE.items():
            path = self.vault / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
            path.chmod(0o600)

    def install(self):
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))

    def preview(self, package):
        result = run_python(self.vault / 'beyin.py', ['update', '--plan', '--package', package], self.vault, self.env)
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
        self.assertEqual(oct(mode(hooks)), oct(0o600))

        updater = load_updater()
        package = self.base / 'release.zip'
        package.write_bytes(changed_runtime_release())
        report = self.preview(package)
        for name in [*PRIVATE, '.codex/hooks.json']:
            self.assertNotEqual(report.get(name), 'updated', name)
        self.assertEqual(updater.update(self.vault, self.state, package)['status'], 'updated')
        self.assert_private('by update')
        self.assertEqual(oct(mode(hooks)), oct(0o600))
        self.assertEqual(updater.rollback(self.vault, self.state)['status'], 'rolled_back')
        self.assert_private('by rollback')
        self.assertEqual(oct(mode(hooks)), oct(0o600))

    def test_recover_keeps_a_read_only_file_read_only(self):
        self.install()
        name = '.claude/scripts/beyin_v3.py'  # the release changes it
        locked = self.vault / name
        locked.chmod(0o444)
        updater = load_updater()
        package = self.base / 'release.zip'
        package.write_bytes(changed_runtime_release())
        journal = self.state / 'update-journal.json'

        def stop(phase, index=None):
            if json.loads(journal.read_text(encoding='utf-8'))['operations'][index]['name'] == name:
                raise OSError('Synthetic interruption')
        with patch.object(updater, 'transaction_hook', side_effect=stop):
            with self.assertRaises(OSError):
                updater.update(self.vault, self.state, package)
        for left in (0o600, 0o644):  # killed right after the replacement, or before the lock went back
            with self.subTest(left=oct(left)):
                pending = journal.read_bytes()
                locked.chmod(left)
                self.assertEqual(updater.recover(self.vault, self.state)['status'], 'recovered')
                self.assertEqual(oct(mode(locked)), oct(0o444))
                journal.write_bytes(pending)
        updater.recover(self.vault, self.state)
        self.assertEqual(updater.rollback(self.vault, self.state)['status'], 'rolled_back')
        self.assertEqual(oct(mode(locked)), oct(0o444))

    def test_update_restores_owner_execute_bit_without_widening_launcher(self):
        self.install()
        launchers = sorted(path for path in self.vault.rglob('*')
                           if path.is_file() and path.suffix in ('.command', '.sh', '.desktop')
                           and mode(path) & stat.S_IXUSR)
        if not launchers:
            self.skipTest('this platform plans no launcher')
        launcher = launchers[0]
        launcher.chmod(0o600)
        updater = load_updater()
        package = self.base / 'release.zip'
        package.write_bytes(changed_runtime_release())
        name = launcher.relative_to(self.vault).as_posix()
        self.assertEqual(self.preview(package)[name], 'updated')
        self.assertEqual(updater.update(self.vault, self.state, package)['status'], 'updated')
        self.assertEqual(oct(mode(launcher)), oct(0o700))


if __name__ == '__main__':
    unittest.main()
