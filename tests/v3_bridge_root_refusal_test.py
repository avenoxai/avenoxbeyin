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

    def invoke(self, extra=()):
        command = [sys.executable, str(SCRIPTS / 'beyin_v3_bridge.py'),
                   '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude',
                   '--project-root', str(self.home), *extra]
        return subprocess.run(command, input=json.dumps(self.payload), text=True, encoding='utf-8',
                              capture_output=True, env=self.env, cwd=self.project, timeout=20)

    def test_helper_reasons(self):
        self.assertIsNone(bridge.refused_root(self.project, self.vault, home=self.home))
        self.assertEqual(bridge.refused_root(self.home, self.vault, home=self.home),
                         'home directory or one of its parents')
        self.assertEqual(bridge.refused_root(self.home_parent, self.vault, home=self.home),
                         'home directory or one of its parents')
        self.assertEqual(bridge.refused_root(self.vault, self.vault, home=self.home), 'contains the vault')
        self.assertEqual(bridge.refused_root(self.vault_parent, self.vault, home=self.home), 'contains the vault')
        self.assertEqual(bridge.refused_root(Path(self.tmp.anchor), self.vault, home=self.home), 'filesystem root')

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

    def test_cli_print_config_refuses_home(self):
        result = self.invoke(('--print-config',))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('too broad', result.stdout + result.stderr)

    def test_cli_runtime_with_broad_root_is_unchanged(self):
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('too broad', result.stdout + result.stderr)
