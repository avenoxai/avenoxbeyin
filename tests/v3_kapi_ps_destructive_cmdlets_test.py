"""Tests for PowerShell destructive cmdlets and .NET delete calls in extras/silme-kapisi/kapi.py."""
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
    def test_blocks_dotnet_static_delete_calls(self):
        for cmd in (
            "[System.IO.File]::Delete('/home/user/kasa-ornek/not.md')",
            "[IO.File]::Delete('/home/user/kasa-ornek/not.md')",
            "[System.IO.Directory]::Delete('/home/user/kasa-ornek/klasor', $true)",
            "[IO.Directory]::Delete('/home/user/kasa-ornek/klasor', $true)",
            "pwsh -Command \"[System.IO.File]::Delete('/home/user/kasa-ornek/not.md')\"",
            "powershell -c \"[io.directory]::delete('/home/user/kasa-ornek/dir', $true)\"",
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(kapi.neden(cmd, CWD), f'expected block for: {cmd}')

    def test_blocks_remove_item_property_and_remove_item(self):
        for cmd in (
            "Remove-ItemProperty -Path 'HKCU:\\Software\\Test' -Name Val",
            "Remove-Item -Recurse -Force /home/user/kasa-ornek/klasor",
            'ri -r -fo /home/user/kasa-ornek/klasor',
            'Clear-Content /home/user/kasa-ornek/not.md',
            'powershell -NoProfile -Command "Remove-Item -Recurse -Force /home/user/kasa-ornek/klasor"',
            'pwsh -c "Remove-ItemProperty -Path HKCU:\\Software\\A -Name B"',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(kapi.neden(cmd, CWD), f'expected block for: {cmd}')

    def test_allows_whatif_and_tmp_and_benign_echo(self):
        for cmd in (
            'Remove-Item -Recurse -Force /home/user/kasa-ornek/klasor -WhatIf',
            'Remove-Item /tmp/gecici.txt',
            'Remove-ItemProperty -Path HKCU:\\Software\\A -Name B -WhatIf',
            'echo "ri is not a delete here"',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(kapi.neden(cmd, CWD), f'unexpected block for: {cmd}')

    def test_blocks_whatif_false(self):
        cmd = 'Remove-Item /home/user/kasa-ornek/not.md -WhatIf:$false'
        self.assertIsNotNone(kapi.neden(cmd, CWD))


if __name__ == '__main__':
    unittest.main()
