"""Geçiştirme denetçisi (extras/gecistirme-denetcisi): nedensiz kapatılan arıza turu bir kez geri çevirir.

`claude` yerine PATH'e konan sahte bir komut çalışır; gerçek model çağrısı yok. Kanca arızası turu
durdurmaz, rapor modu hiç engellemez, kayda cevap metni girmez.
"""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_package_helpers import HANG_GUARD, inherited_env  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BETIK = ROOT / 'extras/gecistirme-denetcisi/gecistirme.py'
spec = importlib.util.spec_from_file_location('gecistirme_denetcisi', BETIK)
gecistirme = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gecistirme)

DUR = 'ARIZA: İki test düştü\nNEDEN: YOK\nARAYIS: KAPANDI\nKARAR: DUR'
MESAJ = 'Ekran hazır.\nİki test düştü, "ana dalda" da düşüyor. gizli-kelime-123'
SAHTE = '''import os, pathlib, sys, time
kok = pathlib.Path(__file__).parent
(kok / 'girdi.txt').write_bytes(sys.stdin.buffer.read())
(kok / 'ortam.txt').write_text(os.environ.get('BEYIN_V3_SKIP', '') + ' ' + os.environ.get('CLAUDE_CODE_EFFORT_LEVEL', ''))
assert 'KARAR' in pathlib.Path('istem.txt').read_text(encoding='utf-8')
for _ in range(int(os.environ.get('SAHTE_ADIM', '0'))):
    with open(kok / 'iz.txt', 'a') as iz:
        iz.write('x')
    time.sleep(0.05)
sys.stdout.buffer.write((kok / 'cevap.txt').read_bytes())
'''


def sahte_claude(klasor, cevap):
    klasor.mkdir()
    (klasor / 'sahte.py').write_text(SAHTE, encoding='utf-8')
    (klasor / 'cevap.txt').write_text(cevap, encoding='utf-8')
    if os.name == 'nt':
        (klasor / 'claude.cmd').write_text(f'@"{sys.executable}" "%~dp0sahte.py" %*\n', encoding='utf-8')
    else:  # exec yok: python, npm başlatıcısındaki node gibi torun süreç olur
        (klasor / 'claude').write_text(f'#!/bin/sh\n"{sys.executable}" "{klasor}/sahte.py" "$@"\n', encoding='utf-8')
        (klasor / 'claude').chmod(0o755)


class GecistirmeDenetcisiTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='gecistirme-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.durum = self.root / 'durum'
        self.bin = self.root / 'bin'

    def calistir(self, *secenek, cevap=DUR, girdi=None, path=None, ortam=None, **olay):
        if not self.bin.exists():
            sahte_claude(self.bin, cevap)
        olay = {'session_id': 'oturum-1', 'last_assistant_message': MESAJ, 'stop_hook_active': False, **olay}
        sonuc = subprocess.run(
            [sys.executable, str(BETIK), *(secenek or ('--durum', str(self.durum), '--mod', 'engelle'))],
            input=json.dumps(olay).encode() if girdi is None else girdi, capture_output=True, cwd=self.root,
            env=inherited_env(PATH=path or str(self.bin), **(ortam or {})))
        self.assertEqual(sonuc.returncode, 0, sonuc.stderr)
        self.hata = sonuc.stderr.decode('utf-8', 'replace')
        return sonuc.stdout.decode()

    def olaylar(self):
        yol = self.durum / 'olaylar.jsonl'
        return [json.loads(s) for s in yol.read_text(encoding='utf-8').splitlines()] if yol.exists() else []

    def test_engelle_modu_nedensiz_arizayi_geri_cevirir(self):
        cikti = json.loads(self.calistir())
        self.assertEqual(cikti['decision'], 'block')
        self.assertIn('İki test düştü', cikti['reason'])
        self.assertEqual([(o['sonuc'], o['oturum']) for o in self.olaylar()], [('dur', 'oturum-1')])

    def test_varsayilan_mod_yalniz_sayar(self):
        self.assertEqual(self.calistir('--durum', str(self.durum)), '')
        self.assertEqual([(o['sonuc'], o['mod']) for o in self.olaylar()], [('dur', 'rapor')])

    def test_yargic_mesaji_bozulmadan_alir_kayda_metin_girmez(self):
        self.calistir(last_assistant_message='x' * 9000 + MESAJ, ortam={'CLAUDE_CODE_EFFORT_LEVEL': 'max'})
        girdi = (self.bin / 'girdi.txt').read_text(encoding='utf-8')
        self.assertTrue(girdi.startswith('MESAJ:\nxxx') and girdi.endswith(MESAJ))
        self.assertEqual(len(girdi), len('MESAJ:\n') + 6000)
        # Yargıcın oturumunda kancalar susar; oturumun çaba ayarı yargıca geçmez.
        self.assertEqual((self.bin / 'ortam.txt').read_text(), '1 medium')
        kayit = (self.durum / 'olaylar.jsonl').read_text(encoding='utf-8')
        self.assertEqual(set(json.loads(kayit)), {'zaman', 'oturum', 'sonuc', 'mod', 'sn'})

    def test_gec_karari_turu_bitirir(self):
        self.assertEqual(self.calistir(cevap=DUR.replace('YOK', 'VAR').replace('DUR', 'GEC')), '')
        self.assertEqual([o['sonuc'] for o in self.olaylar()], ['gec'])

    def test_sorulmayan_turlar(self):
        for ad, secenek in (('arıza sözcüğü yok', {'last_assistant_message': 'Takvime ekledim.'}),
                            ('ikinci Stop', {'stop_hook_active': True}),
                            ('mesaj yok', {'last_assistant_message': None}),
                            ('susturulmuş oturum', {'ortam': {'BEYIN_V3_SKIP': '1'}})):
            with self.subTest(ad):
                self.assertEqual(self.calistir(**secenek), '')
                self.assertEqual(self.olaylar(), [])

    def test_ingilizce_ariza_da_sorulur(self):
        self.assertIn('block', self.calistir(last_assistant_message='Two tests failed, they also fail on main.'))

    def test_claude_yoksa_ya_da_yalniz_calisma_klasorundeyse_tur_biter(self):
        sahte_claude(self.root / 'proje', DUR)
        for dosya in (self.root / 'proje').iterdir():
            dosya.rename(self.root / dosya.name)
        self.assertEqual(self.calistir(path='.'), '')
        self.assertEqual([o['sonuc'] for o in self.olaylar()], ['FileNotFoundError'])
        self.assertFalse((self.root / 'girdi.txt').exists())

    def test_zaman_asiminda_yargicin_sureci_olur_tur_biter(self):
        sahte_claude(self.bin, DUR)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(BETIK.parent)
        cikti, sureler, iz = io.StringIO(), [], self.bin / 'iz.txt'

        class YargicBaslayincaSureDolar(subprocess.Popen):
            def communicate(self, input=None, timeout=None):
                sureler.append(timeout)
                son = time.monotonic() + HANG_GUARD
                while True:
                    try:
                        return super().communicate(input, timeout=0.05)
                    except subprocess.TimeoutExpired:
                        if iz.exists() or time.monotonic() > son:
                            raise
                        input = None  # already on its way

        with mock.patch.object(gecistirme.subprocess, 'Popen', YargicBaslayincaSureDolar), \
                contextlib.redirect_stdout(cikti), \
                mock.patch.dict(os.environ, inherited_env(PATH=str(self.bin), SAHTE_ADIM='600'), clear=True):
            gecistirme.stop({'last_assistant_message': MESAJ}, self.durum, 'engelle')
        self.assertEqual(cikti.getvalue(), '')
        self.assertEqual([o['sonuc'] for o in self.olaylar()], ['TimeoutExpired'])
        self.assertEqual(sureler, [gecistirme.SURE])
        boy = iz.stat().st_size
        time.sleep(0.5)
        self.assertEqual(iz.stat().st_size, boy)

    def test_yazilamayan_kayit_dosyayi_ve_sonraki_adimi_soyler(self):
        (self.durum / 'olaylar.jsonl').mkdir(parents=True)
        self.assertEqual(self.calistir(), '')  # karar eskisi gibi: tur bitmeye devam eder
        self.assertIn('olaylar.jsonl bir dosya değil, klasör. Klasörü başka yere taşı.', self.hata)

    def test_durum_yolundaki_tilde_ev_klasorudur(self):
        ev = self.root / 'ev'
        ev.mkdir()
        self.calistir('--durum', '~/.claude/kayit', ortam={'HOME': str(ev), 'USERPROFILE': str(ev)})
        self.assertTrue((ev / '.claude/kayit/olaylar.jsonl').is_file())
        self.assertFalse((self.root / '~').exists())

    def test_yerel_kod_sayfasinda_turkce_hata_yolu_yazilir(self):
        dosya = self.root / 'kasa-Şule-engel'
        dosya.write_text('dosya', encoding='utf-8')
        self.calistir('--durum', str(dosya), ortam={'PYTHONIOENCODING': 'cp1252', 'PYTHONUTF8': '0'})
        self.assertIn('kasa-Şule-engel', self.hata)

    def test_kapali_klasorde_olmayan_kaydin_izni_suclanmaz(self):
        self.durum.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(gecistirme, 'yargica_sor', return_value=DUR), \
                mock.patch.object(gecistirme, 'open', side_effect=PermissionError(13, 'x'), create=True), \
                self.assertRaises(RuntimeError) as hata:
            gecistirme.stop({'last_assistant_message': MESAJ}, self.durum, 'engelle')
        self.assertIn(f'Klasörün iznini düzelt: {self.durum}', str(hata.exception))

    def test_bozuk_girdi_ve_yanlis_secenek_turu_durdurmaz(self):
        self.assertEqual(self.calistir(girdi=b'{bozuk'), '')
        self.assertEqual(self.calistir(girdi=b'[]'), '')
        self.assertEqual(self.calistir('--bilinmeyen'), '')
        self.assertEqual(self.olaylar(), [])


class KararTest(unittest.TestCase):
    def test_durduran_yargilar(self):
        for cikti in (DUR, DUR.replace('YOK', 'TAHMİN').replace('ARAYIS', 'ARAYIŞ'),
                      '**ARIZA:** İki test düştü\n**NEDEN:** TAHMIN\n**ARAYIS:** KAPANDI\n**KARAR:** DUR'):
            with self.subTest(cikti):
                self.assertEqual(gecistirme.karar(cikti), ('dur', 'İki test düştü'))

    def test_geri_donen_ariza_metni_sinirli(self):
        self.assertEqual(len(gecistirme.karar(DUR.replace('İki test düştü', 'x' * 5000))[1]), 200)

    def test_celisen_ya_da_arizasiz_yargi_durdurmaz(self):
        for eski, yeni in (('YOK', 'VAR'), ('KAPANDI', 'SURUYOR'), ('ARAYIS: KAPANDI', 'ARAYIŞ: SÜRÜYOR'),
                           ('NEDEN: YOK\n', ''), ('DUR', 'GEC'), ('İki test düştü', '-'), ('İki test düştü', 'yok'),
                           ('İki test düştü', 'arıza yok'), (' İki test düştü', '')):
            with self.subTest(yeni):
                self.assertEqual(gecistirme.karar(DUR.replace(eski, yeni)), ('gec', ''))

    def test_bozuk_cikti(self):
        for cikti in ('', 'Not logged in', 'ARIZA: İki test düştü'):
            with self.subTest(cikti):
                self.assertEqual(gecistirme.karar(cikti), ('anlasilmadi', ''))


if __name__ == '__main__':
    unittest.main()
