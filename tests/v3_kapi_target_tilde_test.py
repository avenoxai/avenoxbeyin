"""Expand ~ in target folder arguments for Kapı bagla, ayir, durum and kapi baglam."""
from contextlib import chdir
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ScratchDirectory, clean_environ

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_kapi as kapi


class KapiTargetTildeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory(ignore_cleanup_errors=True))).resolve()
        self.home = self.root / 'home'
        self.cwd = self.root / 'workdir'
        self.vault = self.root / 'Beyin Vault'
        self.state = self.root / 'state'
        self.project = self.home / 'proje-tilde'
        for folder in (self.home, self.cwd, self.vault, self.state, self.project):
            folder.mkdir(parents=True)
        self.enterContext(clean_environ(HOME=str(self.home), USERPROFILE=str(self.home), BEYIN_V3_NO_SPAWN='1'))
        for key in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'XDG_CONFIG_HOME'):
            os.environ.pop(key, None)
        has_git, above = kapi._has_git, self.root.parents
        self.enterContext(patch.object(kapi, '_has_git', lambda path: Path(path) not in above and has_git(path)))

    def test_link_status_context_and_unlink_expand_tilde_target(self):
        with chdir(self.cwd):
            linked = kapi.link(self.vault, self.state, '~/proje-tilde', confirm=lambda _text: 'yes')
            self.assertEqual(linked['status'], 'linked')
            self.assertEqual(linked['root'], os.path.realpath(self.project))

            state_info = kapi.status(self.vault, self.state, '~/proje-tilde')
            self.assertEqual(state_info['here']['state'], 'linked')
            self.assertEqual(state_info['here']['root'], os.path.realpath(self.project))

            ctx = kapi.folder_context(self.vault, self.state, '~/proje-tilde')
            self.assertEqual(ctx['project'], 'proje-tilde')

            removed = kapi.unlink(self.state, '~/proje-tilde', self.vault)
            self.assertEqual(removed['status'], 'unlinked')
            self.assertEqual(removed['root'], os.path.realpath(self.project))

            # Missing folder unlink with ~ still matches the recorded path.
            kapi.link(self.vault, self.state, '~/proje-tilde', confirm=lambda _text: 'yes')
            self.project.rmdir()
            removed_missing = kapi.unlink(self.state, '~/proje-tilde', self.vault)
            self.assertEqual(removed_missing['status'], 'unlinked')
            self.assertEqual(removed_missing['root'], os.path.realpath(self.project))
        self.assertFalse((self.cwd / '~').exists())

    def test_negative_controls_missing_and_home_refused(self):
        with chdir(self.cwd):
            with self.assertRaises(kapi.KapiError) as missing:
                kapi.link(self.vault, self.state, '~/olmayan-proje', confirm=lambda _text: 'yes')
            self.assertEqual(missing.exception.code, 'missing')
            self.assertIn(os.path.realpath(self.home / 'olmayan-proje'), str(missing.exception))

            # Home directory itself (~) must still be refused as too broad.
            with self.assertRaises(kapi.KapiError) as broad:
                kapi.link(self.vault, self.state, '~', confirm=lambda _text: 'yes')
            self.assertEqual(broad.exception.code, 'refused')
        self.assertFalse((self.cwd / '~').exists())


if __name__ == '__main__':
    unittest.main()
