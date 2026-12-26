"""Kesin sınırlar (extras/kesin-sinirlar/duvar.py): kasaya kod yazan komutlar, ek sarmalayıcılar ve ~ yolları."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.v3_package_helpers import inherited_env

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
            f"sed -i -e's/a/b/' {self.kasa}/app.py",
            f"sed -i --expression='s/a/b/' {self.kasa}/app.py",
            f"sed --in-place --file=degisim.sed {self.kasa}/app.py",
            f"dd if=/dev/zero of={self.kasa}/app.py count=1",
            f"curl -o {self.kasa}/app.py https://example.com/a.py",
            f"curl --output={self.kasa}/app.py https://example.com/a.py",
            f"curl -fsSLo {self.kasa}/app.py https://example.com/a.py",
            f"wget -O {self.kasa}/app.py https://example.com/a.py",
            f"wget -qO {self.kasa}/app.py https://example.com/a.py",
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
            f"sed -i -e's/eski.py/yeni.py/' {self.kasa}/not.md",
            f"sed -e'i\\\\baslik' {self.kasa}/app.py",  # -e'nin ifadesi, -i değil
            f"dd if=/dev/zero of={self.dis}/app.py count=1",
            f"curl -o {self.kasa}/not.md https://example.com/a.md",
            f"curl -o {self.dis}/app.py https://example.com/a.py",
            f"wget -O {self.kasa}/not.md https://example.com/a.md",
            f"touch {self.kasa}/not.md",
            f"touch {self.dis}/app.py",
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertIsNone(duvar.kabuk_nedeni(komut, self.kasa, self.acik, self.kasa))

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


class TildeTest(unittest.TestCase):
    """~ means the home folder in --kasa, --kurallar and in the path a tool wants to write."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ev = Path(tmp.name).resolve()
        self.kasa = self.ev / 'kasa-Şule'
        self.kasa.mkdir()
        self.is_klasoru = self.ev / 'work'
        self.is_klasoru.mkdir()
        self.kurallar = self.kasa / 'Kurallar.md'
        self.kurallar.write_text('- Beyinde kod yazılmaz. <!-- beyin-guard: no-code-in-vault -->\n', encoding='utf-8')
        (self.ev / 'Kurallar.md').write_text('- Kod yazma <!-- beyin-guard:no-code-in-vault -->\n', encoding='utf-8')

    def test_kasaya_kod_yazimi_durur(self):
        yama = '*** Begin Patch\n*** Add File: ~/kasa-Şule/betik.py\n+print(1)\n*** End Patch\n'
        tam = (str(self.kurallar), str(self.kasa))
        for (kurallar, kasa), arac, girdi in (
                (('~/Kurallar.md', '~/kasa-Şule'), 'Write', {'file_path': str(self.kasa / 'script.py')}),
                (tam, 'Write', {'file_path': '~/kasa-Şule/arac.py'}),
                (tam, 'apply_patch', {'command': yama})):
            with self.subTest(kasa=kasa, arac=arac):
                olay = {'tool_name': arac, 'cwd': str(self.is_klasoru), 'tool_input': girdi}
                sonuc = subprocess.run(
                    [sys.executable, str(Path(DUVAR_DIZIN) / 'duvar.py'), 'kanca', '--kurallar', kurallar,
                     '--kasa', kasa],
                    input=json.dumps(olay, ensure_ascii=False).encode('utf-8'), cwd=self.is_klasoru,
                    env=inherited_env(HOME=str(self.ev), USERPROFILE=str(self.ev)), capture_output=True, timeout=60)
                hata = sonuc.stderr.decode('utf-8', 'replace')
                self.assertEqual(sonuc.returncode, 2, hata)
                self.assertIn('no-code-in-vault', hata)


if __name__ == '__main__':
    unittest.main()
