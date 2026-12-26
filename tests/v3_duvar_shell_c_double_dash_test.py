"""Kesin sınırlar: bash/sh -c -- "<komut>" seçeneği sonlandırıcısını atlama."""
from pathlib import Path
import sys
import tempfile
import unittest

DUVAR_DIZIN = str(Path(__file__).resolve().parents[1] / 'extras' / 'kesin-sinirlar')
if DUVAR_DIZIN not in sys.path:
    sys.path.insert(0, DUVAR_DIZIN)

import duvar  # noqa: E402


class ShellCDoubleDashTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.kasa = (Path(self.tmp.name) / 'kasa-ornek').as_posix()
        Path(self.kasa).mkdir(parents=True, exist_ok=True)
        self.dis = (Path(self.tmp.name) / 'dis-proje').as_posix()
        Path(self.dis).mkdir(parents=True, exist_ok=True)
        self.acik = {'git-destructive', 'no-code-in-vault'}

    def tearDown(self):
        self.tmp.cleanup()

    def test_shell_c_cift_tire_git_destructive_durur(self):
        komutlar = [
            'bash -c -- "git reset --hard"',
            'sh -c -- "git push --force"',
            'bash -c -- "git clean -fd"',
            'bash -o pipefail -c -- "git reset --hard"',
            'sh -ec -- "git reset --hard"',
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                sonuc = duvar.kabuk_nedeni(komut, self.dis, self.acik, self.kasa)
                self.assertIsNotNone(sonuc)
                self.assertEqual(sonuc[0], 'git-destructive')

    def test_shell_c_cift_tire_kasada_kod_yazimi_durur(self):
        komut = f'bash -c -- "echo x > {self.kasa}/app.py"'
        sonuc = duvar.kabuk_nedeni(komut, self.kasa, self.acik, self.kasa)
        self.assertIsNotNone(sonuc)
        self.assertEqual(sonuc[0], 'no-code-in-vault')

    def test_shell_c_cift_tire_guvenli_ve_eksik_komut_serbest(self):
        komutlar = [
            'bash -c -- "echo merhaba"',
            f'sh -c -- "echo not > {self.kasa}/not.md"',
            'bash -c --',
            'sh -c -- -- "git reset --hard"',
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertIsNone(duvar.kabuk_nedeni(komut, self.dis, self.acik, self.kasa))


if __name__ == '__main__':
    unittest.main()
