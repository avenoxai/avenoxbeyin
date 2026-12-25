import importlib.util
import os
from pathlib import Path
import tempfile
import unittest


def _load_duvar():
    path = Path(__file__).resolve().parents[1] / 'extras' / 'kesin-sinirlar' / 'duvar.py'
    spec = importlib.util.spec_from_file_location('duvar_copy_move', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


duvar = _load_duvar()


class TestDuvarCopyMoveVault(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'kasa-ornek'
        self.vault.mkdir()
        self.proj = self.root / 'proje'
        self.proj.mkdir()
        (self.proj / 'app.py').write_text('print(1)\n', encoding='utf-8')
        self.notes = self.vault / 'notlar'
        self.notes.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _check(self, cmd, *, powershell=False):
        event = {
            'tool_name': 'PowerShell' if powershell else 'Bash',
            'tool_input': {'command': cmd},
            'cwd': str(self.proj),
        }
        return duvar.karar(event, {'no-code-in-vault'}, str(self.vault), (), powershell=powershell)

    def test_cp_and_mv_code_file_to_vault_blocked(self):
        target = self.vault / 'app.py'
        for cmd in (
            f'cp app.py "{target}"',
            f'mv app.py "{target}"',
            f'install -m 755 app.py "{target}"',
        ):
            with self.subTest(cmd=cmd):
                res = self._check(cmd)
                self.assertIsNotNone(res)
                self.assertEqual(res[0], 'no-code-in-vault')

    def test_cp_and_mv_code_file_to_vault_dir_blocked(self):
        for cmd in (
            f'cp app.py "{self.vault}/"',
            f'cp app.py "{self.notes}"',
            f'mv app.py "{self.notes}"',
            f'cp -t "{self.notes}" app.py',
            f'cp --target-directory="{self.notes}" app.py',
        ):
            with self.subTest(cmd=cmd):
                res = self._check(cmd)
                self.assertIsNotNone(res)
                self.assertEqual(res[0], 'no-code-in-vault')

    def test_powershell_copy_and_move_item_blocked(self):
        target = self.vault / 'app.py'
        for cmd in (
            f'Copy-Item app.py "{target}"',
            f'Copy-Item -Path app.py -Destination "{target}"',
            f'Copy-Item -LiteralPath app.py -Destination "{self.notes}"',
            f'Move-Item -Path app.py -Destination "{target}"',
            f'cpi app.py "{target}"',
            f'copy app.py "{target}"',
            f'move app.py "{target}"',
            f'mi app.py "{target}"',
        ):
            with self.subTest(cmd=cmd):
                res = self._check(cmd, powershell=True)
                self.assertIsNotNone(res)
                self.assertEqual(res[0], 'no-code-in-vault')

    def test_copy_markdown_or_outside_vault_allowed(self):
        note = self.vault / 'ozet.md'
        outside = self.root / 'other.py'
        for cmd, ps in (
            (f'cp ozet.md "{note}"', False),
            (f'cp app.py "{outside}"', False),
            (f'Copy-Item -Path app.py -Destination "{outside}"', True),
            (f'Copy-Item -Path app.py -Destination "{self.vault / "app.py"}" -WhatIf', True),
            (f'cp app.py "{self.vault / ".claude" / "hook.py"}"', False),
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self._check(cmd, powershell=ps))


if __name__ == '__main__':
    unittest.main()
