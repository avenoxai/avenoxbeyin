"""Kesin sınırlar: sed -i, dd of=, curl -o, wget -O, touch ve ek sarmalayıcılar."""
from pathlib import Path
import sys
import tempfile
import unittest

DUVAR_DIZIN = str(Path(__file__).resolve().parents[1] / 'extras' / 'kesin-sinirlar')
if DUVAR_DIZIN not in sys.path:
    sys.path.insert(0, DUVAR_DIZIN)

import duvar  # noqa: E402


class InplaceDownloadWriteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.kasa = (Path(self.tmp.name) / 'kasa-ornek').as_posix()
        Path(self.kasa).mkdir(parents=True, exist_ok=True)
        self.dis = (Path(self.tmp.name) / 'dis-proje').as_posix()
        Path(self.dis).mkdir(parents=True, exist_ok=True)
        self.acik = {'git-destructive', 'no-code-in-vault'}

    def tearDown(self):
        self.tmp.cleanup()

    def test_yerinde_ve_indirme_ile_kasaya_kod_yazimi_durur(self):
        komutlar = [
            f"sed -i 's/a/b/' {self.kasa}/app.py",
            f"sed -i'' -e 's/a/b/' {self.kasa}/app.py",
            f"sed -i '' 's/a/b/' {self.kasa}/app.py",
            f"sed --in-place=.bak 's/a/b/' {self.kasa}/app.py",
            f"dd if=/dev/zero of={self.kasa}/app.py count=1",
            f"curl -o {self.kasa}/app.py https://example.com/a.py",
            f"curl -o{self.kasa}/app.py https://example.com/a.py",
            f"curl --output={self.kasa}/app.py https://example.com/a.py",
            f"curl -fsSLo {self.kasa}/app.py https://example.com/a.py",
            f"curl -fsSLo{self.kasa}/app.py https://example.com/a.py",
            f"wget -O {self.kasa}/app.py https://example.com/a.py",
            f"wget -O{self.kasa}/app.py https://example.com/a.py",
            f"wget -qO {self.kasa}/app.py https://example.com/a.py",
            f"wget -qO{self.kasa}/app.py https://example.com/a.py",
            f"wget --output-document={self.kasa}/app.py https://example.com/a.py",
            f"touch {self.kasa}/app.py",
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                sonuc = duvar.kabuk_nedeni(komut, self.kasa, self.acik, self.kasa)
                self.assertIsNotNone(sonuc)
                self.assertEqual(sonuc[0], 'no-code-in-vault')

    def test_not_dosyasi_ve_kasa_disi_ve_serbest_izinli(self):
        komutlar = [
            f"sed -i 's/a/b/' {self.kasa}/not.md",
            f"sed -i '' 's/eski.py/yeni.py/' {self.kasa}/not.md",  # macOS: ifade dosya adı sanılmaz
            f"sed 's/a/b/' {self.kasa}/app.py",  # -i yok, stdout'a yazar
            f"dd if=/dev/zero of={self.dis}/app.py count=1",
            f"curl -o {self.kasa}/not.md https://example.com/a.md",
            f"curl -o{self.kasa}/not.md https://example.com/a.md",
            f"curl -o {self.dis}/app.py https://example.com/a.py",
            f"curl -o{self.dis}/app.py https://example.com/a.py",
            f"wget -O {self.kasa}/not.md https://example.com/a.md",
            f"wget -O{self.kasa}/not.md https://example.com/a.md",
            f"touch {self.kasa}/not.md",
            f"touch {self.dis}/app.py",
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertIsNone(duvar.kabuk_nedeni(komut, self.kasa, self.acik, self.kasa))

    def test_bitisik_bayrak_hedef_adi_ve_uzun_secenekler(self):
        self.assertEqual(duvar.yazma_hedefleri('curl', ['-ofoo.py', 'https://example.com']), ['foo.py'])
        self.assertEqual(duvar.yazma_hedefleri('curl', ['-fsSLoout.py', 'https://example.com']), ['out.py'])
        self.assertEqual(duvar.yazma_hedefleri('wget', ['-qOOUT.py', 'https://example.com']), ['OUT.py'])
        self.assertEqual(duvar.yazma_hedefleri('curl', ['--other=app.py', 'https://example.com']), [])
        self.assertEqual(duvar.yazma_hedefleri('wget', ['--Output=app.py', 'https://example.com']), [])

    def test_ek_sarmalayicilar_git_destructive_gizlemez(self):
        komutlar = [
            'runuser -u user -- git push --force',
            'flock /tmp/kilit git push --force',
            "busybox sh -c 'git push --force'",
            'systemd-run --scope git reset --hard',
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                sonuc = duvar.kabuk_nedeni(komut, self.dis, self.acik, self.kasa)
                self.assertIsNotNone(sonuc)
                self.assertEqual(sonuc[0], 'git-destructive')


if __name__ == '__main__':
    unittest.main()
