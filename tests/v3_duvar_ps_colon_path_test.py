"""Kesin sınırlar: PowerShell iki nokta ile bağlanan yol parametreleri ve tee --."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
DUVAR = ROOT / 'extras/kesin-sinirlar/duvar.py'
spec = importlib.util.spec_from_file_location('kesin_sinirlar_ps_colon', DUVAR)
duvar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(duvar)

HEPSI = set(duvar.GUARDS)


class DuvarPsColonPathTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='duvar-ps-colon-')
        self.addCleanup(tmp.cleanup)
        self.kasa = Path(tmp.name).resolve() / 'kasa-ornek'
        self.kasa.mkdir()

    def bak(self, komut, acik=HEPSI, arac='PowerShell'):
        olay = {'tool_name': arac, 'tool_input': {'command': komut}, 'cwd': str(self.kasa)}
        sonuc = duvar.karar(olay, acik, str(self.kasa))
        return sonuc and sonuc[0]

    def test_ps_colon_path_blocks_code_in_vault(self):
        tam_yol = self.kasa / 'alt' / 'uygulama.py'
        for komut in (
            'Set-Content -Path:app.py -Value x',
            f'Set-Content -Path:{tam_yol} -Value x',
            'Out-File -FilePath:script.ps1',
            'Add-Content -LiteralPath:helper.js -Value x',
            'Set-Content -Encoding:utf8 app.py -Value x',
            'Set-Content -WhatIf:$false -Path:app.py -Value x',
        ):
            with self.subTest(komut=komut):
                self.assertEqual(self.bak(komut, arac='PowerShell'), 'no-code-in-vault')

    def test_tee_double_dash_blocks_dash_prefixed_code_file(self):
        self.assertEqual(self.bak('echo x | tee -- -weird.py', arac='Bash'), 'no-code-in-vault')

    def test_ps_colon_path_allows_markdown_and_whatif(self):
        for komut in (
            'Set-Content -Path:notlar.md -Value x',
            'Out-File -FilePath:gunluk.md',
            'Set-Content -WhatIf -Path:app.py -Value x',
            'Set-Content -WhatIf:$true -Path:app.py -Value x',
            'Set-Content -Encoding:utf8 notlar.md -Value x',
        ):
            with self.subTest(komut=komut):
                self.assertIsNone(self.bak(komut, arac='PowerShell'))


if __name__ == '__main__':
    unittest.main()
