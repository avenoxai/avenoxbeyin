"""Atomicity tests for OpenCode global bridge install and uninstall."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_bridge as bridge
import beyin_v3_sync as sync_mod


class OpenCodeBridgeAtomicityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / 'home'
        self.home.mkdir()
        self.vault = self.base / 'vault'
        self.vault.mkdir()
        self.vault2 = self.base / 'vault2'
        self.vault2.mkdir()
        self.state = self.base / 'state'
        self.state.mkdir()
        self.state2 = self.base / 'state2'
        self.state2.mkdir()
        self.project = self.base / 'project'
        self.project.mkdir()
        self.settings = bridge.global_opencode_settings_path(home=self.home)
        self.plugin = bridge.global_opencode_plugin_path(home=self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_fresh_install_plugin_write_failure_rolls_back_settings(self):
        real_atomic = sync_mod.atomic

        def fail_on_plugin(path, content, **kwargs):
            if Path(path).resolve() == self.plugin.resolve():
                raise OSError('simulated plugin write failure')
            return real_atomic(path, content, **kwargs)

        with mock.patch.object(sync_mod, 'atomic', side_effect=fail_on_plugin):
            with self.assertRaises(OSError):
                bridge.install_bridge(self.vault, self.state, 'opencode', [self.project], home=self.home)

        self.assertFalse(self.plugin.exists(), 'plugin must not exist after failed write')
        self.assertFalse(self.settings.exists(), 'fresh settings file must be rolled back on plugin failure')
        self.assertEqual(bridge.bridge_owner('opencode', self.state, home=self.home)['state'], 'absent')

    def test_replace_install_plugin_write_failure_restores_previous_settings(self):
        bridge.install_bridge(self.vault, self.state, 'opencode', [self.project], home=self.home)
        original_settings = self.settings.read_bytes()
        original_plugin = self.plugin.read_bytes()
        real_atomic = sync_mod.atomic

        # Make plugin content differ so install attempts to rewrite both files.
        self.plugin.write_bytes(original_plugin + b'\n// stale copy\n')

        def fail_on_plugin(path, content, **kwargs):
            if Path(path).resolve() == self.plugin.resolve():
                raise OSError('simulated plugin replace failure')
            return real_atomic(path, content, **kwargs)

        with mock.patch.object(sync_mod, 'atomic', side_effect=fail_on_plugin):
            with self.assertRaises(OSError):
                bridge.install_bridge(
                    self.vault2, self.state2, 'opencode', [self.project],
                    home=self.home, replace=True,
                )

        self.assertEqual(self.settings.read_bytes(), original_settings,
                         'settings must be restored to prior owner when plugin rewrite fails')
        self.assertEqual(bridge.bridge_owner('opencode', self.state, home=self.home)['state'], 'mine')

    def test_uninstall_plugin_remove_failure_keeps_settings_for_retry(self):
        bridge.install_bridge(self.vault, self.state, 'opencode', [self.project], home=self.home)
        real_remove = bridge.remove_file

        def fail_on_plugin(path, **kwargs):
            if Path(path).resolve() == self.plugin.resolve():
                raise OSError('simulated locked plugin file')
            return real_remove(path, **kwargs)

        with mock.patch.object(bridge, 'remove_file', side_effect=fail_on_plugin):
            with self.assertRaises(OSError):
                bridge.uninstall_bridge('opencode', home=self.home, state=self.state, vault=self.vault)

        # Settings ownership record must survive so a retry of scoped uninstall still cleans up both.
        self.assertTrue(self.plugin.exists())
        self.assertTrue(self.settings.exists(),
                        'settings must remain until plugin removal succeeds so retry can complete uninstall')
        self.assertEqual(bridge.bridge_owner('opencode', self.state, home=self.home)['state'], 'mine')

        result = bridge.uninstall_bridge('opencode', home=self.home, state=self.state, vault=self.vault)
        self.assertEqual(result['removed_count'], 2)
        self.assertFalse(self.settings.exists())
        self.assertFalse(self.plugin.exists())

    def test_uninstall_succeeds_after_earlier_settings_removal_failure(self):
        bridge.install_bridge(self.vault, self.state, 'opencode', [self.project], home=self.home)
        real_remove = bridge.remove_file

        def fail_on_settings(path, **kwargs):
            if Path(path).resolve() == self.settings.resolve():
                raise OSError('simulated locked settings file')
            return real_remove(path, **kwargs)

        with mock.patch.object(bridge, 'remove_file', side_effect=fail_on_settings):
            with self.assertRaises(OSError):
                bridge.uninstall_bridge('opencode', home=self.home, state=self.state, vault=self.vault)

        self.assertFalse(self.plugin.exists())
        self.assertTrue(self.settings.exists())
        result = bridge.uninstall_bridge('opencode', home=self.home, state=self.state, vault=self.vault)
        self.assertEqual(result['removed_count'], 1)
        self.assertFalse(self.settings.exists())
        self.assertFalse(self.plugin.exists())


if __name__ == '__main__':
    unittest.main()
