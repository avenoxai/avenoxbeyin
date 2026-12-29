"""#139. A pre-#114 state root stays put while MSIX redirects its children. Links out must still fail."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from v3_in_process import install_here
from v3_package_helpers import INSTALLER, ScratchDirectory, changed_runtime_release, isolated_env

from v3_update_test import load, load_updater, prove_releases_once

ORIGINAL_RESOLVE = Path.resolve


class RedirectedChildrenTest(unittest.TestCase):
    def setUp(self):
        self.updater = load_updater()
        prove_releases_once(self.updater)
        self.base = ORIGINAL_RESOLVE(Path(self.enterContext(ScratchDirectory(prefix='v3-update-redirect-'))))
        self.vault = self.base / 'Synthetic Vault Ölçüm'
        self.vault.mkdir()
        self.local = self.base / 'AppData' / 'Local'
        self.state = self.local / 'beyin-v3' / 'a1b2c3'
        self.container = self.base / 'AppData' / 'Local' / 'Packages' / 'Claude_pzs8sxrjxfjjc' / 'LocalCache' / 'Local'
        self.outside = self.base / 'outside'
        self.outside.mkdir()
        (self.outside / 'v3-install.json').write_text('{"outside": true}\n', encoding='utf-8')
        self.env = isolated_env(self.base / 'home')

    def install(self):
        result = install_here(self.vault, self.state, self.env, '--version', '3.0.0', repeated=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.package = self.base / 'release.zip'
        self.package.write_bytes(changed_runtime_release())

    def redirected(self):
        """Resolve children of the state root into the package container, but not the root."""
        root = ORIGINAL_RESOLVE(self.state)
        local, container = self.local, self.container
        if not container.exists():
            container.parent.mkdir(parents=True)
            try:
                container.symlink_to(local, target_is_directory=True)
            except OSError:
                self.skipTest('symlinks unavailable on this runner')

        def resolve(path, strict=False):
            real = ORIGINAL_RESOLVE(path, strict=strict)
            if real != root and real.is_relative_to(root):
                return container / real.relative_to(local)
            return real
        return patch.object(Path, 'resolve', resolve)

    def version(self):
        return (self.vault / '.beyin-version').read_text(encoding='utf-8').strip()

    def check_updated(self):
        self.assertEqual(self.version(), '3.0.1')
        self.assertFalse((self.state / 'update-journal.json').exists())
        self.assertEqual(json.loads((self.state / 'v3-install.json').read_bytes())['version'], '3.0.1')

    def test_update_completes_when_state_children_resolve_into_the_package_container(self):
        self.install()
        with self.redirected():
            result = self.updater.update(self.vault, self.state, self.package)
        self.assertEqual(result['status'], 'updated')
        self.check_updated()
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ['v3-install.json'])

    def test_recover_finishes_a_journal_left_by_the_redirected_view(self):
        self.install()
        # Stop right before the first state-scope write (#139).
        operations = []
        def crash(phase, index=None):
            if not operations:
                operations.extend(json.loads((self.state / 'update-journal.json').read_bytes())['operations'])
            if phase == 'after_replace' and operations[index + 1]['scope'] == 'state':
                raise OSError('at state')
        with patch.object(self.updater, 'transaction_hook', crash), self.assertRaisesRegex(OSError, 'at state'):
            self.updater.update(self.vault, self.state, self.package)
        self.assertEqual(self.version(), '3.0.0')
        self.assertTrue((self.state / 'update-journal.json').exists())
        with self.redirected():
            result = self.updater.recover(self.vault, self.state)
        self.assertEqual(result, {'status': 'recovered', 'version': '3.0.1'})
        self.check_updated()
        with self.redirected():
            rolled = self.updater.rollback(self.vault, self.state)
        self.assertEqual(rolled['status'], 'rolled_back')
        self.assertEqual(self.version(), '3.0.0')

    def test_installer_resume_recovers_through_the_same_check(self):
        # install_v3.py hands a pending journal to recover(); that path must not be a closed loop.
        self.install()
        with patch.object(self.updater, 'transaction_hook', side_effect=OSError('stop')), self.assertRaises(OSError):
            self.updater.update(self.vault, self.state, self.package)
        installer = load(INSTALLER, 'beyin_install_redirect_test_subject')
        with self.redirected():
            result = installer.install(self.vault, self.state)
        self.assertTrue(result['install_resumed'])
        self.assertEqual(result['status'], 'recovered')
        self.assertEqual(self.version(), '3.0.1')
        pin = (self.vault / '.beyin-runtime.json').read_bytes()
        # The second run of a newer installer is how a stuck vault gets the fixed updater.
        with self.redirected():
            again = installer.install(self.vault, self.state, version='3.0.2')
        self.assertEqual(again['status'], 'installed')
        self.assertEqual(self.version(), '3.0.2')
        self.assertEqual((self.vault / '.beyin-runtime.json').read_bytes(), pin, 'the pin keeps its keys and value')
        self.assertFalse((self.state / 'update-journal.json').exists())

    def test_nested_targets_below_the_redirected_root_are_accepted(self):
        (self.state / 'hook-queue').mkdir(parents=True)
        (self.state / 'hook-queue' / 'entry.json').write_text('{}\n', encoding='utf-8')
        with self.redirected():
            for name in ('v3-install.json', 'hook-queue/entry.json', 'hook-queue/new/absent.json'):
                with self.subTest(name=name):
                    operation = {'scope': 'state', 'name': name}
                    self.assertEqual(self.updater._destination(self.vault, self.state, operation), self.state / name)

    def test_links_that_leave_the_root_are_still_rejected_under_the_redirected_view(self):
        self.state.mkdir(parents=True)
        (self.state / 'plain').mkdir()  # outside the try: a fixture error must fail, not skip
        try:
            os.symlink(self.outside, self.state / 'escape', target_is_directory=True)
            os.symlink(self.outside / 'v3-install.json', self.state / 'leaf.json')
            os.symlink(self.outside, self.vault / '.claude', target_is_directory=True)
            os.symlink(self.outside, self.state / 'plain' / 'deeper', target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable on this runner')
        cases = [('state', 'escape/v3-install.json'), ('state', 'leaf.json'),
                 ('state', 'plain/deeper/v3-install.json'), ('state', 'escape/new/absent.json'),
                 ('vault', '.claude/scripts/beyin_v3.py')]
        with self.redirected():
            for scope, name in cases:
                with self.subTest(scope=scope, name=name):
                    with self.assertRaisesRegex(ValueError, 'transaction target escapes root'):
                        self.updater._destination(self.vault, self.state, {'scope': scope, 'name': name})
            for name in ('../outside/v3-install.json', 'plain/../../outside/v3-install.json',
                         str(self.outside / 'v3-install.json')):
                with self.subTest(name=name):
                    with self.assertRaisesRegex(ValueError, 'unsafe transaction path'):
                        self.updater._destination(self.vault, self.state, {'scope': 'state', 'name': name})
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ['v3-install.json'])

    @unittest.skipUnless(os.name == 'nt', 'junctions exist only on Windows')
    def test_junctions_that_leave_the_root_are_still_rejected(self):
        import _winapi
        self.state.mkdir(parents=True)
        _winapi.CreateJunction(str(self.outside), str(self.state / 'junction'))
        with self.redirected():
            with self.assertRaisesRegex(ValueError, 'transaction target escapes root'):
                self.updater._destination(self.vault, self.state, {'scope': 'state', 'name': 'junction/v3-install.json'})


if __name__ == '__main__':
    unittest.main()
