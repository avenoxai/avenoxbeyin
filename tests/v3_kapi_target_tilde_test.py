"""Expand ~ in target folder arguments for Kapı bagla, ayir, durum and kapi baglam."""
from contextlib import chdir, redirect_stderr, redirect_stdout
import io
import json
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

        # The confirmation window is not under test; everything else runs as typed on the command line.
        real_link = kapi.link
        self.enterContext(patch.object(kapi, 'link', lambda *given: real_link(*given, confirm=lambda _text: 'yes')))
        self.enterContext(chdir(self.cwd))

    def run_cli(self, *argv, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(kapi.main([*argv, '--json'], self.vault, self.state), code, err.getvalue())
        self.assertFalse((self.cwd / '~').exists())
        return json.loads(out.getvalue())

    def test_link_status_context_and_unlink_expand_tilde_target(self):
        root = os.path.realpath(self.project)
        self.assertEqual(self.run_cli('bagla', '~/proje-tilde')['root'], root)
        self.assertEqual(self.run_cli('durum', '~/proje-tilde')['here']['root'], root)
        self.assertEqual(self.run_cli('kapi', 'baglam', '~/proje-tilde')['project'], 'proje-tilde')
        self.assertEqual(self.run_cli('ayir', '~/proje-tilde')['status'], 'unlinked')

        # A missing folder still matches the recorded path.
        self.run_cli('bagla', '~/proje-tilde')
        self.project.rmdir()
        self.assertEqual(self.run_cli('ayir', '~/proje-tilde')['root'], root)

    def test_negative_controls_missing_and_home_refused(self):
        missing = self.run_cli('bagla', '~/olmayan-proje', code=1)
        self.assertEqual(missing['error'], 'missing')
        self.assertIn(os.path.realpath(self.home / 'olmayan-proje'), missing['message'])
        # Home directory itself (~) must still be refused as too broad.
        self.assertEqual(self.run_cli('bagla', '~', code=1)['error'], 'refused')

    def test_without_a_folder_the_current_one_is_used(self):
        self.assertEqual(self.run_cli('bagla')['root'], os.path.realpath(self.cwd))


if __name__ == '__main__':
    unittest.main()
