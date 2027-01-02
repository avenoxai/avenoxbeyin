"""README'deki kanca komutu, betik taşınınca işi durdurmaz (#4323).

Python bulamadığı betik için 2 ile çıkar; Claude Code ve Codex bunu "engelle" sayar. Komutlar
README'den okunur ve kancaları çalıştıran kabukta, Windows'ta Git Bash'te denenir.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import ROOT, inherited_env

KANCALAR = {'silme-kapisi': 1, 'kesin-sinirlar': 2, 'kanit-denetcisi': 1, 'gecistirme-denetcisi': 1}
# System32\bash.exe WSL'i açar; Claude Code Git Bash'i kullanır.
BASH = next((yol for yol in (r'C:\Program Files\Git\bin\bash.exe', r'C:\Program Files\Git\usr\bin\bash.exe')
             if os.path.exists(yol)), None) if os.name == 'nt' else shutil.which('sh')


def komutlar(ek):
    metin = (ROOT / 'extras' / ek / 'README.md').read_text(encoding='utf-8')
    for blok in re.findall(r'```json\n(.*?)```', metin, re.S):
        veri = json.loads(blok)
        olaylar = veri['hooks'].values() if isinstance(veri['hooks'], dict) else [[veri]]
        for olay in olaylar:
            yield from (kanca['command'] for oge in olay for kanca in oge['hooks'])


@unittest.skipUnless(BASH, 'Git Bash yok')
class TasinanBetikTest(unittest.TestCase):
    def setUp(self):
        self.taban = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='Ali Veli Şahin '))).resolve()

    def kos(self, komut, olay):
        komut = komut.replace('python3', f'"{Path(sys.executable).as_posix()}"')
        for ornek in ('/tam/yol', '/home/kullanici', '/kasa'):
            komut = komut.replace(f'"{ornek}', f'"{self.taban.as_posix()}{ornek if ornek == "/kasa" else ""}')
        return subprocess.run([BASH, '-c', komut], input=json.dumps(olay).encode(), capture_output=True,
                              env=inherited_env(), timeout=30)

    def test_tasinan_betik_isi_durdurmaz(self):
        for ek, sayi in KANCALAR.items():
            bulunan = list(komutlar(ek))
            self.assertEqual(len(bulunan), sayi, ek)
            for komut in bulunan:
                with self.subTest(komut):
                    sonuc = self.kos(komut, {'tool_name': 'Bash', 'tool_input': {'command': 'rm -r /srv/a'}})
                    self.assertEqual(sonuc.returncode, 1, sonuc.stderr)  # 0 sessiz kalırdı, 2 durdurur

    def test_yerindeki_betik_yine_durdurur(self):
        for ek in KANCALAR:
            shutil.copytree(ROOT / 'extras' / ek, self.taban / 'extras' / ek)
        kurallar = self.taban / 'kasa/🔮 850-Companion/Kurallar.md'
        kurallar.parent.mkdir(parents=True)
        kurallar.write_text('- Zorla gönderme yok. <!-- beyin-guard: git-destructive -->\n', encoding='utf-8')
        for ek, durur in (('silme-kapisi', 'rm -r /srv/a'), ('kesin-sinirlar', 'git push --force')):
            for komut in komutlar(ek):
                for is_, kod in ((durur, 2), ('ls', 0)):
                    with self.subTest(ek=ek, komut=is_):
                        olay = {'tool_name': 'Bash', 'tool_input': {'command': is_}, 'cwd': self.taban.as_posix()}
                        sonuc = self.kos(komut, olay)
                        self.assertEqual(sonuc.returncode, kod, sonuc.stderr)
        (self.taban / 'kurallar.json').write_bytes((ROOT / 'extras/kanit-denetcisi/ornek-kurallar.json').read_bytes())
        for ek in ('kanit-denetcisi', 'gecistirme-denetcisi'):
            for komut in komutlar(ek):
                with self.subTest(ek=ek):
                    sonuc = self.kos(komut, {})
                    self.assertEqual((sonuc.returncode, sonuc.stderr), (0, b''))


if __name__ == '__main__':
    unittest.main()
