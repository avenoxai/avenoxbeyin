"""Both string and Path vault arguments accept ~."""
from pathlib import Path
import unittest

from v3_kullanim_paneli_helpers import PanelCase, panel


class LoadCliTildeTests(PanelCase):
    def test_load_cli_expands_tilde(self):
        script = self.home / 'kasa/.claude/scripts/beyin_v3_cli.py'
        script.parent.mkdir(parents=True)
        script.write_text("MARKER = 'from-tilde-vault'\n", encoding='utf-8')
        for vault in ('~/kasa', Path('~/kasa')):
            with self.subTest(vault):
                self.assertEqual(panel.load_cli(vault).MARKER, 'from-tilde-vault')


if __name__ == '__main__':
    unittest.main()
