"""Global boundary adapters exercised in isolated homes, never user hook settings."""
import contextlib
import io
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from v3_package_helpers import clean_environ, inherited_env, install, snapshot, without_hook_clock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_bridge as bridge
import beyin_v3_hook as hook
from beyin_v3_sync import SyncEngine


class BridgeRootRefusalTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()
        self.home_parent = self.tmp / 'u'
        self.home = self.home_parent / 'home'
        self.home.mkdir(parents=True)
        self.vault_parent = self.tmp / 'v'
        self.vault = self.vault_parent / 'Brain Space'
        self.vault.mkdir(parents=True)
        self.project = self.tmp / 'p' / 'Örnek Proje'
        self.project.mkdir(parents=True)
        self.state = self.tmp / 's' / 'state'
        self.settings = self.home / '.claude' / 'settings.json'
        self.env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                                 BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        self.payload = dict(hook_event_name='SessionStart', session_id='one-session', event_id='start',
                            cwd=str(self.project), prompt='TRANSCRIPT_CANARY')

    def install_vault(self):
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

    def test_helper_reasons(self):
        self.assertIsNone(bridge.refused_root(self.project, self.vault, home=self.home))
        self.assertEqual(bridge.refused_root(self.home, self.vault, home=self.home),
                         'home directory or one of its parents')
        self.assertEqual(bridge.refused_root(self.home_parent, self.vault, home=self.home),
                         'home directory or one of its parents')
        self.assertEqual(bridge.refused_root(self.vault, self.vault, home=self.home), 'contains the vault')
        self.assertEqual(bridge.refused_root(self.vault_parent, self.vault, home=self.home), 'contains the vault')
        self.assertEqual(bridge.refused_root(Path(self.tmp.anchor), self.vault, home=self.home),
                         'filesystem root or mount point')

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

    def test_install_refuses_home(self):
        with self.assertRaisesRegex(ValueError, 'too broad'):
            bridge.install_bridge(self.vault, self.state, 'claude', [self.home], home=self.home)
        self.assertFalse(self.settings.exists())

    def test_install_refuses_home_parent(self):
        with self.assertRaisesRegex(ValueError, 'too broad'):
            bridge.install_bridge(self.vault, self.state, 'claude', [self.home_parent], home=self.home)
        self.assertFalse(self.settings.exists())

    def test_install_refuses_vault_parent(self):
        with self.assertRaisesRegex(ValueError, 'too broad'):
            bridge.install_bridge(self.vault, self.state, 'claude', [self.vault_parent], home=self.home)
        self.assertFalse(self.settings.exists())

    def test_install_refuses_vault_itself(self):
        with self.assertRaisesRegex(ValueError, 'too broad'):
            bridge.install_bridge(self.vault, self.state, 'claude', [self.vault], home=self.home)
        self.assertFalse(self.settings.exists())

    def test_install_refuses_mixed_list(self):
        with self.assertRaisesRegex(ValueError, 'too broad'):
            bridge.install_bridge(self.vault, self.state, 'claude', [self.project, self.home], home=self.home)
        self.assertFalse(self.settings.exists())

    def test_install_accepts_project(self):
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
        self.assertTrue(self.settings.exists())

    def test_installed_print_config_refuses_home(self):
        self.install_vault()
        command = [sys.executable, str(self.vault / 'beyin.py'), 'bridge', '--harness', 'claude',
                   '--project-root', str(self.home), '--print-config']
        result = subprocess.run(command, text=True, encoding='utf-8', capture_output=True,
                                env=self.env, cwd=self.project, timeout=20)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('too broad', result.stdout + result.stderr)

    def test_installed_runtime_with_broad_root_still_serves_a_project_under_home(self):
        self.install_vault()
        project = self.home / 'Projeler' / 'Örnek'
        project.mkdir(parents=True)
        command = [sys.executable, str(self.vault / '.claude/scripts/beyin_v3_bridge.py'),
                   '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude',
                   '--context-chars', '1500', '--project-root', str(self.home), '--event', 'SessionStart']
        payload = dict(self.payload, cwd=str(project), source='startup')
        result = subprocess.run(command, input=json.dumps(payload), text=True, encoding='utf-8',
                                capture_output=True, env=self.env, cwd=project, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        context = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
        self.assertIsInstance(context, str)
        self.assertTrue(context)
