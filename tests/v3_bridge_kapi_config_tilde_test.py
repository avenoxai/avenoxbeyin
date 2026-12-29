"""Expand ~ in CLAUDE_CONFIG_DIR, CODEX_HOME, XDG_CONFIG_HOME for bridge and Kapı."""
from contextlib import chdir
import os
from pathlib import Path
import sys
import unittest

from v3_package_helpers import ScratchDirectory, clean_environ

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_bridge as bridge
import beyin_v3_kapi as kapi


class ConfigDirTildeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory(ignore_cleanup_errors=True))).resolve()
        self.home = self.root / 'home'
        self.cwd = self.root / 'workdir'
        self.vault = self.root / 'Beyin Vault'
        self.state = self.root / 'state'
        self.project = self.root / 'proje-a'
        for folder in (self.home, self.cwd, self.vault, self.state, self.project):
            folder.mkdir(parents=True)
        # Kapı resolves the installed bridge script inside the vault.
        target_scripts = self.vault / '.claude/scripts'
        target_scripts.mkdir(parents=True)
        (target_scripts / 'beyin_v3_bridge.py').write_text('# stub\n', encoding='utf-8')
        self.env = {
            'HOME': str(self.home),
            'USERPROFILE': str(self.home),
            'CLAUDE_CONFIG_DIR': '~/.claude-work',
            'CODEX_HOME': '~/.codex-work',
            'XDG_CONFIG_HOME': '~/.config-work',
            'BEYIN_V3_NO_SPAWN': '1',
        }
        self.enterContext(clean_environ(**self.env))

    def test_bridge_and_kapi_expand_tilde_config_env_vars(self):
        with chdir(self.cwd):
            self.assertEqual(bridge.global_hook_path('claude'),
                             (self.home / '.claude-work/settings.json').resolve())
            self.assertEqual(bridge.global_hook_path('codex'),
                             (self.home / '.codex-work/hooks.json').resolve())
            self.assertEqual(bridge.global_hook_path('opencode'),
                             (self.home / '.config-work/opencode/plugins/beyin-v3-bridge.js').resolve())
            self.assertEqual(kapi._config_home('claude'), (self.home / '.claude-work').resolve())
            self.assertEqual(kapi._config_home('codex'), (self.home / '.codex-work').resolve())
            self.assertEqual(kapi._config_home('opencode'), (self.home / '.config-work/opencode').resolve())
            self.assertEqual(kapi.skill_path('claude'),
                             (self.home / '.claude-work/skills/beyin-bagla/SKILL.md').resolve())
            self.assertEqual(kapi.skill_path('opencode'),
                             (self.home / '.config-work/opencode/skills/beyin-bagla/SKILL.md').resolve())
        self.assertFalse((self.cwd / '~').exists())

    def test_bridge_install_and_kapi_read_links_stay_consistent_across_cwds(self):
        (self.home / '.claude-work').mkdir()
        with chdir(self.cwd):
            installed = bridge.install_bridge(self.vault, self.state, 'claude', [self.project])
            self.assertEqual(Path(installed['hook_file']),
                             (self.home / '.claude-work/settings.json').resolve())
            self.assertTrue((self.home / '.claude-work/settings.json').is_file())
            self.assertFalse((self.cwd / '~').exists())
            paths = bridge.global_bridge_paths(self.vault, self.state, only_harness='claude')
            self.assertIsNotNone(paths)
            self.assertGreater(paths['checked'], 0)
            bridge.uninstall_bridge('claude', state=self.state, vault=self.vault)

            res = kapi.install(self.vault, self.state, harnesses=['claude'])
            self.assertEqual(res['status'], 'installed')
            kapi.link(self.vault, self.state, self.project, confirm=lambda _text: 'yes')
        # Calling read_links from inside the linked project must still match the recorded profile.
        with chdir(self.project):
            links = kapi.read_links(self.state, self.vault, 'claude')
            self.assertEqual(len(links), 1)
            self.assertEqual(links[0]['root'], os.path.realpath(self.project))
        self.assertFalse((self.cwd / '~').exists())
        self.assertFalse((self.project / '~').exists())

    def test_explicit_home_argument_overrides_env_and_expands_tilde(self):
        alt = self.home / 'alt-home'
        alt.mkdir()
        with chdir(self.cwd):
            self.assertEqual(bridge.global_hook_path('claude', home='~/alt-home'),
                             (alt / '.claude/settings.json').resolve())
            self.assertEqual(bridge.global_opencode_plugin_path(home='~/alt-home'),
                             (alt / '.config/opencode/plugins/beyin-v3-bridge.js').resolve())
            # Negative control: absolute non-tilde path continues to resolve directly.
            plain = self.root / 'plain-claude'
            with clean_environ(**dict(self.env, CLAUDE_CONFIG_DIR=str(plain))):
                self.assertEqual(bridge.global_hook_path('claude'), (plain / 'settings.json').resolve())
                self.assertEqual(kapi._config_home('claude'), plain.resolve())


if __name__ == '__main__':
    unittest.main()
