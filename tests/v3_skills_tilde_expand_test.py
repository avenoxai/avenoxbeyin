"""Tests for tilde expansion of vault and state paths in beyin_v3_skills."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_skills as skills


class SkillsTildeExpandTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='avx-skills-tilde-')
        self.home = Path(self._tmp.name)
        self.cwd = self.home / 'work'
        self.cwd.mkdir()
        self.vault = self.home / 'kasa-Şule'
        self.state = self.home / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.source = self.home / 'ornek-skill'
        self.source.mkdir()
        (self.source / 'SKILL.md').write_text('# Ornek\n', encoding='utf-8')
        self.env = mock.patch.dict(os.environ, {
            'HOME': str(self.home),
            'USERPROFILE': str(self.home),
            'APPDATA': str(self.home / 'appdata'),
        })
        self.env.start()
        self._orig_cwd = os.getcwd()
        os.chdir(self.cwd)

    def tearDown(self):
        os.chdir(self._orig_cwd)
        self.env.stop()
        self._tmp.cleanup()

    def test_import_and_sync_expand_tilde_vault_and_state(self):
        imported = skills.import_skill('~/kasa-Şule', '~/state', '~/ornek-skill', mode='copy')
        self.assertIn('ornek-skill', imported['synced'])
        self.assertTrue((self.vault / '.agents' / 'skills' / 'ornek-skill' / 'SKILL.md').is_file())
        self.assertTrue((self.state / 'skills.sqlite3').is_file())
        self.assertFalse((self.cwd / '~').exists())

        synced = skills.sync_skills('~/kasa-Şule', '~/state', mode='copy')
        self.assertIn('ornek-skill', synced['synced'])
        self.assertFalse((self.cwd / '~').exists())


if __name__ == '__main__':
    unittest.main()
