"""State paths entered with ~ must stay under the user's home."""
from contextlib import chdir
import unittest

from v3_kullanim_paneli_helpers import PanelCase, usage


class UsageStateTildeTests(PanelCase):
    def test_state_paths_and_cli_expand_tilde(self):
        self.projects.mkdir()
        with chdir(self.root):
            self.assertEqual(usage.db_path('~/durum'), self.home / 'durum' / usage.DB_NAME)
            self.assertEqual(usage.prepare_state('~/durum'), self.home / 'durum')
            self.assertTrue((self.home / 'durum').is_dir())
            self.assertEqual(usage.main(['~/cli', '--projects-dir', str(self.projects)]), 0)
            self.assertTrue((self.home / 'cli' / usage.DB_NAME).is_file())
            self.assertFalse((self.root / '~').exists())


if __name__ == '__main__':
    unittest.main()
