"""Kesin sinirlar: env -S/--split-string, eval ve find -exec/-execdir/-ok/-okdir baypaslari."""
from pathlib import Path
import sys
import tempfile
import unittest

DUVAR_DIZIN = str(Path(__file__).resolve().parents[1] / 'extras' / 'kesin-sinirlar')
if DUVAR_DIZIN not in sys.path:
    sys.path.insert(0, DUVAR_DIZIN)

import duvar  # noqa: E402


class IndirectExecGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.kasa = (Path(self.tmp.name) / 'kasa-ornek').as_posix()
        Path(self.kasa).mkdir(parents=True, exist_ok=True)
        self.dis = (Path(self.tmp.name) / 'dis-proje').as_posix()
        Path(self.dis).mkdir(parents=True, exist_ok=True)
        self.acik = {'git-destructive', 'no-code-in-vault'}

    def tearDown(self):
        self.tmp.cleanup()

    def test_env_split_string_git_destructive_ve_kod_yazimi_durur(self):
        engellenen = [
            ('git-destructive', 'env -S "git reset --hard"'),
            ('git-destructive', 'env -S"git reset --hard"'),
            ('git-destructive', "env -S 'git push --force origin main'"),
            ('git-destructive', 'env --split-string "git clean -fd"'),
            ('git-destructive', 'env --split-string="git reset --hard"'),
            ('git-destructive', 'env -u FOO -S "git reset --hard"'),
            ('git-destructive', 'env -S "FOO=1 git push --force origin main"'),
            ('git-destructive', 'env -vS "git reset --hard"'),
            ('no-code-in-vault', f'env -S "touch {self.kasa}/app.py"'),
            ('no-code-in-vault', f'env --split-string="tee {self.kasa}/app.py"'),
            ('git-destructive', 'env -S "git push" --force origin main'),
        ]
        for beklenen, komut in engellenen:
            with self.subTest(komut=komut):
                sonuc = duvar.kabuk_nedeni(komut, self.dis, self.acik, self.kasa)
                self.assertIsNotNone(sonuc, f'Engellenmedi: {komut}')
                self.assertEqual(sonuc[0], beklenen)

    def test_env_split_string_serbest_komutlar_gecer(self):
        serbest = [
            'env -S "git status"',
            f'env -S "touch {self.kasa}/not.md"',
            'env -u SSH_AUTH_SOCK git status',
            'env -C /tmp git status',
        ]
        for komut in serbest:
            with self.subTest(komut=komut):
                self.assertIsNone(duvar.kabuk_nedeni(komut, self.dis, self.acik, self.kasa))

    def test_eval_git_destructive_ve_kod_yazimi_durur(self):
        engellenen = [
            ('git-destructive', 'eval "git reset --hard"'),
            ('git-destructive', 'eval git push --force origin main'),
            ('git-destructive', 'sudo env FOO=1 eval "git clean -fd"'),
            ('no-code-in-vault', f'eval "echo x > {self.kasa}/app.py"'),
            ('no-code-in-vault', f'eval "cd {self.kasa} && touch app.py"'),
        ]
        for beklenen, komut in engellenen:
            with self.subTest(komut=komut):
                sonuc = duvar.kabuk_nedeni(komut, self.dis, self.acik, self.kasa)
                self.assertIsNotNone(sonuc, f'Engellenmedi: {komut}')
                self.assertEqual(sonuc[0], beklenen)

    def test_eval_serbest_komutlar_gecer(self):
        serbest = [
            'eval "git status"',
            f'eval "echo x > {self.kasa}/not.md"',
        ]
        for komut in serbest:
            with self.subTest(komut=komut):
                self.assertIsNone(duvar.kabuk_nedeni(komut, self.dis, self.acik, self.kasa))

    def test_find_exec_git_destructive_ve_kod_yazimi_durur(self):
        engellenen = [
            ('git-destructive', r'find . -exec git reset --hard \;'),
            ('git-destructive', 'find . -execdir git clean -f +'),
            ('git-destructive', r'find . -ok git push --force origin main \;'),
            ('no-code-in-vault', rf'find . -okdir touch {self.kasa}/app.py \;'),
            ('no-code-in-vault', rf'find {self.kasa} -exec touch {self.kasa}/app.py \;'),
        ]
        for beklenen, komut in engellenen:
            with self.subTest(komut=komut):
                sonuc = duvar.kabuk_nedeni(komut, self.dis, self.acik, self.kasa)
                self.assertIsNotNone(sonuc, f'Engellenmedi: {komut}')
                self.assertEqual(sonuc[0], beklenen)

    def test_find_exec_serbest_komutlar_gecer(self):
        serbest = [
            r"find . -name '*.md' -exec cat {} \;",
            rf'find . -exec touch {self.kasa}/not.md \;',
        ]
        for komut in serbest:
            with self.subTest(komut=komut):
                self.assertIsNone(duvar.kabuk_nedeni(komut, self.dis, self.acik, self.kasa))

    def test_ic_ice_dolayli_calistirma_durur(self):
        komutlar = [
            'bash -c \'env -S "git reset --hard"\'',
            'env -S "eval \'git reset --hard\'"',
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                sonuc = duvar.kabuk_nedeni(komut, self.dis, self.acik, self.kasa)
                self.assertIsNotNone(sonuc, f'Engellenmedi: {komut}')
                self.assertEqual(sonuc[0], 'git-destructive')


if __name__ == '__main__':
    unittest.main()
