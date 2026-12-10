import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.v3_package_helpers import inherited_env


ROOT = Path(__file__).resolve().parents[1]
MARKER = b'# Beyin user launcher'


@unittest.skipIf(os.name == 'nt', 'Windows registers its own Beyin folder in the registry')
class SharedCommandFolderRemovalTest(unittest.TestCase):
    """The PATH block publishes the whole user bin folder, which other installers share."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.vault = self.home / 'vault'
        self.vault.mkdir()
        self.env = inherited_env(HOME=str(self.home), SHELL='/bin/zsh', CODEX_HOME=str(self.home / 'codex-profile'),
                                 CLAUDE_CONFIG_DIR=str(self.home / 'claude-profile'),
                                 XDG_CONFIG_HOME=str(self.home / 'config'), PYTHONIOENCODING='utf-8')
        self.profile = self.home / '.zshrc'
        self.bin = self.home / '.local/bin'
        self.install = [sys.executable, ROOT / 'scripts/install_v3.py', '--vault', self.vault,
                        '--state', self.home / 'state']

    def run_ok(self, *argv):
        result = subprocess.run(argv, env=self.env, cwd=self.home, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def add_other_tool(self):
        other = self.bin / 'othertool'
        other.write_text('#!/bin/sh\necho other\n')
        other.chmod(0o755)
        return other

    def test_launcher_uninstall_keeps_a_created_profile_while_other_tools_use_the_folder(self):
        self.run_ok(*self.install, '--launcher-default', 'codex', '--launcher-add-path')
        self.assertEqual(self.profile.read_bytes().count(MARKER), 1)
        added = self.profile.read_bytes()
        other = self.add_other_tool()
        result = self.run_ok(sys.executable, self.vault / 'beyin.py', 'launcher', 'uninstall')
        self.assertFalse((self.bin / 'beyin').exists())
        self.assertTrue(other.is_file())
        self.assertEqual(self.profile.read_bytes() if self.profile.exists() else None, added)
        self.assertIn('PATH', result.stderr)
        self.assertIn(str(self.profile), result.stderr)

    def test_vault_uninstall_keeps_the_block_in_a_user_profile_while_other_tools_use_the_folder(self):
        self.profile.write_bytes(b'export EDITOR=vi\n')
        self.run_ok(*self.install, '--launcher-default', 'codex', '--launcher-add-path')
        self.add_other_tool()
        result = self.run_ok(*self.install, '--uninstall')
        self.assertFalse((self.bin / 'beyin').exists())
        self.assertEqual(self.profile.read_bytes().count(MARKER), 1)
        self.assertTrue(self.profile.read_bytes().startswith(b'export EDITOR=vi\n'))
        self.assertIn('PATH', result.stderr)

    def test_beyin_only_folder_still_loses_the_block_and_the_created_profile(self):
        self.run_ok(*self.install, '--launcher-default', 'codex', '--launcher-add-path')
        # A temporary file left by an interrupted Beyin write is Beyin's own, not another tool.
        (self.bin / '.beyin-launcher-leftover').write_bytes(b'')
        result = self.run_ok(sys.executable, self.vault / 'beyin.py', 'launcher', 'uninstall')
        self.assertFalse(self.profile.exists())
        self.assertNotIn('PATH', result.stderr)


if __name__ == '__main__':
    unittest.main()
