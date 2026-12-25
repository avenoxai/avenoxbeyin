"""Tests for PowerShell Remove-Item calls in extras/silme-kapisi/kapi.py."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
KAPI = ROOT / 'extras/silme-kapisi/kapi.py'
sys.path.insert(0, str(KAPI.parent))
spec = importlib.util.spec_from_file_location('silme_kapisi_ps_test', KAPI)
kapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kapi)

CWD = '/home/user/kasa-ornek'


class PsDestructiveCmdletsTest(unittest.TestCase):
    def test_blocks_remove_item(self):
        for cmd in (
            "Remove-Item -Recurse -Force /home/user/kasa-ornek/klasor",
            'powershell -NoProfile -Command "Remove-Item -Recurse -Force /home/user/kasa-ornek/klasor"',
            "powershell.exe -Command \"remove-item 'C:/Users/ornek/not.md'\"",
            'pwsh -c "Get-ChildItem eski | Remove-Item"',
            'powershell -Command "Clear-Content gunluk.txt"',
            'pwsh -c "Remove-Item /tmp/a,C:/b"',
            'cd /tmp && pwsh -c "Remove-Item C:/Users/ornek/not.md"',
            r'cd /tmp && powershell -Command "del C:\Users\ornek\not.md"',
            'pwsh -c "Remove-Item -WhatIf eski; Remove-Item eski"',
            'pwsh -c "Remove-Item -ErrorAction Stop eski"',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(kapi.neden(cmd, CWD), f'expected block for: {cmd}')

    def test_other_cmdlets_and_the_ruby_docs_command_pass(self):
        for cmd in ('ri Array', 'kaydet "Git push --force kullanma"', 'kaydet "RM 500 odendi"',
                    'powershell -Command "Get-ChildItem | Select-Object Name"', 'grep -rn Remove-Item .'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(kapi.neden(cmd, CWD), f'unexpected block for: {cmd}')

    def test_allows_whatif_and_tmp_and_benign_echo(self):
        for cmd in (
            'Remove-Item -Recurse -Force /home/user/kasa-ornek/klasor -WhatIf',
            'Remove-Item /tmp/gecici.txt',
            'powershell -Command "Remove-Item -Recurse eski -WhatIf"',
            'pwsh -c "Remove-Item -Recurse -Force /tmp/deneme; Get-Date"',
            'pwsh -c "if (Test-Path /tmp/x) { ri /tmp/x }"',
            'pwsh -c "Remove-Item Env:FOO"',
            'echo "ri is not a delete here"',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(kapi.neden(cmd, CWD), f'unexpected block for: {cmd}')

    def test_blocks_whatif_false(self):
        cmd = 'Remove-Item /home/user/kasa-ornek/not.md -WhatIf:$false'
        self.assertIsNotNone(kapi.neden(cmd, CWD))


if __name__ == '__main__':
    unittest.main()
