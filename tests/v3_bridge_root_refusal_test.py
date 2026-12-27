"""Do not let a broad project root capture unrelated sessions."""
import json
import os
from pathlib import Path
from unittest.mock import patch

from v3_in_process import run_here, install_here
from v3_bridge_test import BridgeFixture, bridge


class BridgeRootRefusalTest(BridgeFixture):
    home_dir = 'u/home'
    vault_dir = 'v/Brain Space'

    def setUp(self):
        super().setUp()
        self.home_parent, self.vault_parent = self.home.parent, self.vault.parent
        self.settings = self.home / '.claude' / 'settings.json'

    def test_spelling_variant_of_vault_parent_is_refused(self):
        vault_parent = self.vault_parent.with_name('V')
        if not os.path.exists(vault_parent):
            self.skipTest('case-sensitive filesystem')
        self.assertEqual(bridge.refused_root(vault_parent, self.vault, home=self.home), 'contains the vault')
        home_parent = self.home_parent.with_name('U')
        self.assertEqual(bridge.refused_root(home_parent, self.vault, home=self.home),
                         'home directory or one of its parents')

    def test_mount_point_is_refused(self):
        with patch.object(bridge.os.path, 'ismount', return_value=True):
            self.assertEqual(bridge.refused_root(self.project, self.vault, home=self.home),
                             'filesystem root or mount point')

    def test_broad_roots_refuse_the_whole_install(self):
        for roots in ([self.home], [self.home_parent], [self.vault_parent], [self.vault],
                      [self.project, self.home], [Path(self.root.anchor)]):
            with self.subTest(roots=roots):
                reason = 'too broad.*contains the vault' if self.vault in roots else 'too broad'
                with self.assertRaisesRegex(ValueError, reason):
                    bridge.install_bridge(self.vault, self.state, 'claude', roots, home=self.home)
                self.assertFalse(self.settings.exists())

    def test_install_accepts_project(self):
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
        self.assertTrue(self.settings.exists())

    def test_installed_print_config_refuses_home(self):
        installed = install_here(self.vault, self.state, self.env, repeated=False)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        args = ['--harness', 'claude', '--project-root', self.home]
        result = run_here(self.vault / 'beyin.py', ['bridge', *args, '--print-config'], self.project, self.env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'too broad', result.stdout + result.stderr)
        project = self.home / 'Projeler' / 'Örnek'
        project.mkdir(parents=True)
        args.extend(['--vault', self.vault, '--state', self.state, '--event', 'SessionStart'])
        payload = dict(self.payload, cwd=str(project), source='startup')
        result = run_here(self.vault / '.claude/scripts/beyin_v3_bridge.py', args, project, self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)['hookSpecificOutput']['additionalContext'])
