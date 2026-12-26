"""Kanıt denetçisi (extras/kanit-denetcisi): Stop kancası niyeti kanıta bağlar.

Sentetik dökümler ve geçici klasörler; gerçek Claude süreci yok. Kanca arızası turu durdurmaz,
rapor modu hiç engellemez, engelle modu bir kez engeller, kayıtlara istek metni girmez.
"""
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest import mock

from v3_in_process import as_text, run_here
from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
KANIT = ROOT / 'extras/kanit-denetcisi/kanit.py'
spec = importlib.util.spec_from_file_location('kanit_denetcisi', KANIT)
kanit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kanit)

GIZLI_ISTEK = 'gelen mail var mı kontrol et lütfen gizli-kelime-123'
KUYRUK_ISTEGI = 'yeni mail var mı kontrol et'


def iso(dt):
    return dt.isoformat().replace('+00:00', 'Z')


class KanitDenetcisiTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='kanit-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.durum = self.root / 'durum'
        self.kurallar = self.root / 'kurallar.json'
        self.istek_zamani = datetime.now(timezone.utc) - timedelta(minutes=1)
        self.yaz_kurallar()

    def yaz_kurallar(self, mod='engelle', **ek):
        kural = {'ad': 'posta', 'niyet': [r'mail.{0,30}(var m[ıi]|kontrol)'], 'haric': ['gönder'],
                 'kanit': 'posta-kontrol', 'mod': mod}
        kural.update(ek)
        self.kurallar.write_text(json.dumps({'kurallar': [kural]}, ensure_ascii=False), encoding='utf-8')

    def dokum(self, istek=GIZLI_ISTEK, yanit='Gmail boş.', ek=()):
        yol = self.root / 'oturum.jsonl'
        kayitlar = [
            {'type': 'user', 'timestamp': iso(self.istek_zamani - timedelta(hours=1)),
             'message': {'role': 'user', 'content': 'eski istek: mail var mı kontrol et'}},
            {'type': 'user', 'timestamp': iso(self.istek_zamani), 'message': {'role': 'user', 'content': istek}},
            {'type': 'user', 'timestamp': iso(self.istek_zamani + timedelta(seconds=5)),
             'message': {'role': 'user', 'content': [{'type': 'tool_result', 'content': 'x'}]}},
            {'type': 'user', 'timestamp': iso(self.istek_zamani + timedelta(seconds=6)),
             'message': {'role': 'user', 'content': '<system-reminder>kanca</system-reminder>'}},
            {'type': 'assistant', 'timestamp': iso(self.istek_zamani + timedelta(seconds=9)),
             'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': yanit}]}},
            *ek,
        ]
        yol.write_text('\n'.join(json.dumps(k, ensure_ascii=False) for k in kayitlar) + '\nbozuk satır\n',
                       encoding='utf-8')
        return {'session_id': 'oturum-1', 'transcript_path': str(yol), 'stop_hook_active': False}

    def kanit_yaz(self, saniye, parcalar=None):
        """İstekten bu kadar saniye sonra kaydedilmiş kanıt."""
        self.durum.mkdir(parents=True, exist_ok=True)
        with open(self.durum / kanit.KANIT_DOSYASI, 'a', encoding='utf-8') as cikti:
            cikti.write(json.dumps({'zaman': iso(self.istek_zamani + timedelta(seconds=saniye)), 'ad': 'posta-kontrol',
                                    'parcalar': parcalar or {}}) + '\n')

    def calistir(self, **dokum):
        return kanit.stop(self.dokum(**dokum), self.kurallar, self.durum)

    def engeller(self, **dokum):
        cikti = self.calistir(**dokum)
        self.assertEqual(cikti.get('decision'), 'block')
        return cikti['reason']

    def gecer(self, **dokum):
        self.assertEqual(self.calistir(**dokum), {})

    def sonuclar(self):
        return [olay['sonuc'] for olay in kanit.satirlar(self.durum / kanit.OLAY_DOSYASI)]

    def test_niyet_yoksa_ya_da_haric_deseni_varsa_sessiz_ve_kayitsiz(self):
        for istek in ('bugün ne yapıyoruz', 'şu mail var mı diye bakıp cevabı gönder'):
            self.gecer(istek=istek)
        self.assertEqual(self.sonuclar(), [])

    def test_rapor_modu_engellemez_ama_sayar(self):
        self.yaz_kurallar('rapor')
        self.gecer()
        self.assertEqual(self.sonuclar(), ['eksik'])
        self.kanit_yaz(7)
        self.gecer()
        self.assertEqual(kanit.rapor(self.durum)['posta'], {'istek': 2, 'tamam': 1, 'eksik': 1, 'bildirilmedi': 0})

    def test_engelle_modu_eksik_kanitta_bir_kez_geri_cevirir(self):
        self.yaz_kurallar(mesaj='posta-kontrol çalışmadı')
        self.kanit_yaz(-30 * 60)  # istekten önceki kanıt sayılmaz
        self.assertIn('posta-kontrol çalışmadı', self.engeller())
        olay = dict(self.dokum(), stop_hook_active=True)
        self.assertEqual(kanit.stop(olay, self.kurallar, self.durum), {})

    def test_unicode_satir_ayirici_istegi_gizlemez(self):
        # JSON bu karakterleri ham taşıyabilir; bir JSONL kaydını yalnız \n bitirir.
        # Niyet yalnız son istekte geçer: kayıt bölünürse kural eski isteğe bakıp susar.
        self.yaz_kurallar(niyet=['fatura geldi mi'])
        for ayirici in ('\u2028', '\u2029', '\x85'):
            with self.subTest(ayirici=hex(ord(ayirici))):
                self.engeller(istek='şunu yapıştırdım' + ayirici + 'fatura geldi mi')

    def sonradan(self, yazi, **ek):
        return {'type': 'user', 'timestamp': iso(self.istek_zamani + timedelta(seconds=20)), **ek,
                'message': {'role': 'user', 'content': yazi}}

    def test_sikistirma_ozeti_ve_alt_gorev_istek_sayilmaz(self):
        self.engeller(ek=[self.sonradan('Önceki konuşmanın devamı.', isCompactSummary=True)])
        self.engeller(ek=[self.sonradan('Alt görev: dosyaları özetle', isSidechain=True)])
        # Özet isteği alıntılar ve kanıttan sonra yazılır; istek sayılırsa kanıt eski görünür.
        self.kanit_yaz(7)
        self.gecer(ek=[self.sonradan('Kullanıcının isteği: ' + GIZLI_ISTEK, isCompactSummary=True)])
        self.assertEqual(self.sonuclar(), ['eksik', 'eksik', 'tamam'])

    def test_istemcinin_ondeki_blogu_istegi_gizlemez(self):
        self.yaz_kurallar(niyet=['fatura geldi mi'])
        ek = '<ide_opened_file>Kullanıcı a.md dosyasını açtı.</ide_opened_file>'
        secim = '<ide_selection>seçili\nsatır</ide_selection>'
        ses = ('<system-reminder>The first line of text after this note that is not a system reminder came from '
               'a voice call that the user started from this session.</system-reminder>\n')
        durum = '<system-reminder>Linked sessions now: deneme idle</system-reminder>\n'
        for istek in ([{'type': 'text', 'text': ek}, {'type': 'text', 'text': 'fatura geldi mi'}],
                      ek + secim + '\nfatura geldi mi', ek + 'fatura geldi mi ' + secim,
                      ses + durum + 'fatura geldi mi'):
            with self.subTest(istek=istek):
                self.engeller(istek=istek)

    def test_istemci_blogunun_metni_istek_sayilmaz(self):
        self.yaz_kurallar(niyet=['fatura geldi mi'])
        for istek in ('<ide_selection>fatura geldi mi</ide_selection>',
                      '<ide_selection>fatura geldi mi</ide_selection> bunu çevir',
                      '<system-reminder>not</system-reminder> fatura geldi mi',
                      '<ide_selection>a</ide_selection> fatura geldi mi</ide_selection>\nbunu çevir',
                      '<system-reminder>That line came from a voice call earlier.</system-reminder> fatura geldi mi'):
            with self.subTest(istek=istek):
                self.gecer(istek=istek)

    def test_kapanis_etiketli_secim_eski_istege_dondurmez(self):
        kayit = lambda yazi: {'type': 'user', 'message': {'content': yazi}}
        istek = kanit.son_istek([kayit('fatura geldi mi'),
                                 kayit('<ide_selection>a</ide_selection> b</ide_selection>\nbunu çevir')])[0]
        self.assertEqual(istek, 'bunu çevir')
        basla = time.perf_counter()
        kanit.yazilan('a' + ' ' * 60000 + 'b')
        kanit.yazilan('x' + '<ide_selection>' * 10000)
        self.assertLess(time.perf_counter() - basla, 2)

    def test_istekle_ayni_saniyede_kaydedilen_kanit_gecer(self):
        # Claude Code istek zamanını milisaniyeyle yazar; kanıt aynı saniyede ama istekten sonra yazılır.
        istek = self.istek_zamani = self.istek_zamani.replace(microsecond=600000)

        class Saat(datetime):
            @classmethod
            def now(cls, tz=None):
                return istek + timedelta(milliseconds=300)

        with mock.patch.object(kanit, 'datetime', Saat):
            kanit.kaydet(self.durum, 'posta-kontrol', ['Gmail=tamam'])
        self.gecer()
        self.assertEqual(self.sonuclar(), ['tamam'])

    def test_yarim_son_satirdan_sonraki_kanit_gecer(self):
        self.durum.mkdir()
        yol = self.durum / kanit.KANIT_DOSYASI
        yarim = b'{"zaman": "2026-01-01T00:00:00Z", "ad": "posta-'
        yol.write_bytes(yarim)
        kanit.kaydet(self.durum, 'posta-kontrol', [])
        self.gecer()
        self.assertTrue(yol.read_bytes().startswith(yarim + b'\n{'))
        kanit.kaydet(self.durum, 'posta-kontrol', [])
        self.assertNotIn(b'\n\n', yol.read_bytes())  # tam biten satırdan sonra boş satır eklenmez

    def test_hatali_parca_yanitta_anilmali(self):
        self.kanit_yaz(9, {'Gmail': 'tamam', 'Outlook': 'hata'})
        self.kanit_yaz(7, {'Gmail': 'tamam', 'Outlook': 'tamam'})  # en yeni zaman geçerlidir, son satır değil
        self.assertIn('Outlook', self.engeller(yanit='Yeni mail yok.'))
        self.assertEqual(self.sonuclar(), ['bildirilmedi'])
        self.gecer(yanit="Gmail boş; outlook'a ulaşılamadı.")

    def kuyruk(self, yazi, saniye, koken='human', **ek):
        """Ajan çalışırken yazılan mesaj: Claude Code bunu user satırı değil, queued_command eki olarak yazar."""
        return {'type': 'attachment', 'timestamp': iso(self.istek_zamani + timedelta(seconds=saniye)), **ek,
                'attachment': {'type': 'queued_command', 'prompt': yazi, 'origin': {'kind': koken}}}

    def test_ajan_calisirken_yazilan_istek_denetlenir(self):
        for yazi in (KUYRUK_ISTEGI, [{'type': 'text', 'text': KUYRUK_ISTEGI}]):
            olay = {'istek': 'README dosyasını düzelt', 'ek': [self.kuyruk(yazi, 20)]}
            self.engeller(**olay)
        self.kanit_yaz(10)  # kuyruktaki istekten önceki kanıt onu karşılamaz
        self.engeller(**olay)
        self.kanit_yaz(30)
        self.gecer(**olay)
        self.assertEqual(self.sonuclar(), ['eksik', 'eksik', 'eksik', 'tamam'])

    def test_kuyruktaki_istegin_onundeki_editor_blogu_atilir(self):
        ek, secim = '<ide_opened_file>a.md</ide_opened_file>', '<ide_selection>' + KUYRUK_ISTEGI + '</ide_selection>'
        for sonuc, yazilar in (
                (self.engeller, (ek + '\n' + KUYRUK_ISTEGI,
                                 [{'type': 'text', 'text': ek}, {'type': 'text', 'text': KUYRUK_ISTEGI}])),
                (self.gecer, (secim, secim + ' bunu çevir'))):
            for yazi in yazilar:
                with self.subTest(yazi=yazi):
                    sonuc(istek='README dosyasını düzelt', ek=[self.kuyruk(yazi, 20)])

    def test_araya_yazilan_baska_mesaj_ilk_istegi_dusurmez(self):
        ek = [self.kuyruk('hızlı ol', 20)]
        self.engeller(ek=ek)
        self.kanit_yaz(7)
        self.gecer(ek=ek)

    def test_kuyrukta_kullanicinin_yazmadigi_ve_onceki_turda_kalan_mesaj_sayilmaz(self):
        yazi = KUYRUK_ISTEGI
        for ek in (self.kuyruk(yazi, 20, 'task-notification'), self.kuyruk(yazi, 20, None),
                   self.kuyruk(yazi, 20, isMeta=True), self.kuyruk(yazi, -30),
                   self.kuyruk('<task-notification>' + yazi + '</task-notification>', 20),
                   dict(self.kuyruk(yazi, 20), attachment=yazi)):
            with self.subTest(ek=ek):
                self.gecer(istek='README dosyasını düzelt', ek=[ek])
        self.assertEqual(self.sonuclar(), [])

    def test_kayitlara_istek_ve_yanit_metni_girmez(self):
        self.engeller(yanit='gizli-yanit-456')
        ham = (self.durum / kanit.OLAY_DOSYASI).read_text(encoding='utf-8')
        self.assertNotIn('gizli-kelime-123', ham)
        self.assertNotIn('gizli-yanit-456', ham)

    def test_kaydet_dogrular_ve_yazar(self):
        kanit.kaydet(self.durum, 'posta-kontrol', ['Gmail=tamam', 'Outlook=hata'])
        kayit = kanit.satirlar(self.durum / kanit.KANIT_DOSYASI)[-1]
        self.assertEqual(kayit['parcalar'], {'Gmail': 'tamam', 'Outlook': 'hata'})
        with self.assertRaises(ValueError):
            kanit.kaydet(self.durum, 'posta-kontrol', ['Gmail=belki'])
        with self.assertRaises(ValueError):
            kanit.kaydet(self.durum, '../kacis', [])

    def test_buyuk_harfli_ya_da_ayrik_isaretli_turkce_istek_eslesir(self):
        self.yaz_kurallar(niyet=['geldi mi'])
        istek = 'E-POSTA GELDİ Mİ?'
        for yazi in (istek, unicodedata.normalize('NFD', istek)):
            self.engeller(istek=yazi)
        self.kanit_yaz(1, {'İş': 'hata'})
        self.gecer(istek=istek, yanit='iş kutusuna ulaşılamadı.')

    def test_ornek_kurallar_gecerli(self):
        kurallar = kanit.kurallari_oku(ROOT / 'extras/kanit-denetcisi/ornek-kurallar.json')
        kural = kurallar[0]
        self.assertTrue(kanit.eslesir(kural, 'gelen mail var mı kontrol et'))
        self.assertTrue(kanit.eslesir(kural, 'her şeyi kontrol et'))
        self.assertFalse(kanit.eslesir(kural, 'şu maile cevap yazıp gönder'))
        self.assertFalse(kanit.eslesir(kural, 'sadece gmaile bak'))

    def test_buyuk_dokumun_sonu_okunur(self):
        with mock.patch.object(kanit, 'OKUMA_SINIRI', 2048):
            self.gecer(ek=[{'type': 'assistant', 'message': {'content': 'x' * 100}}] * 50)
        # İstek satırı okunan pencerenin dışında kaldı: niyet yok sayılır, kayıt düşmez.
        self.assertEqual(self.sonuclar(), [])

    # --- komut olarak; kancanın arızası turu durdurmaz (çıkış 2 durdururdu) ---

    def komut(self, *args, girdi=b'', **ortam):
        return as_text(subprocess.run([sys.executable, str(KANIT), *args], input=girdi, cwd=self.root,
                                      capture_output=True, env=inherited_env(**ortam), timeout=30))

    def kanca(self, olay, **ortam):
        """Gerçek kanca süreci; olay baytsa olduğu gibi verilir. Kararı döndürür."""
        girdi = olay if isinstance(olay, bytes) else json.dumps(olay, ensure_ascii=False).encode('utf-8')
        self.sonuc = self.komut('stop', '--durum', str(self.durum), '--kurallar', str(self.kurallar),
                                girdi=girdi, **ortam)
        self.assertEqual(self.sonuc.returncode, 0, self.sonuc.stderr)
        self.assertNotIn('Traceback', self.sonuc.stderr)
        return json.loads(self.sonuc.stdout)

    def test_yerel_kod_sayfali_boruda_olay_okunur_ve_mesaj_yazilir(self):
        cp1252 = {'PYTHONIOENCODING': 'cp1252', 'PYTHONUTF8': '0'}
        klasor = self.root / 'Işık Günlüğü'
        klasor.mkdir()
        olay = self.dokum()
        olay['transcript_path'] = str(Path(olay['transcript_path']).rename(klasor / 'oturum.jsonl'))
        ilk = self.kanca(olay, **cp1252)
        self.assertEqual(ilk['decision'], 'block')
        self.assertIn('posta', ilk['reason'])
        # PowerShell olayın başına BOM koyar.
        self.assertEqual(self.kanca(b'\xef\xbb\xbf' + json.dumps(olay).encode()), ilk)
        self.assertEqual(self.sonuc.stderr, '')
        yardim = self.komut('--help', **cp1252)
        self.assertEqual(yardim.returncode, 0, yardim.stderr)
        self.assertIn('Kanıt denetçisi', yardim.stdout)

    def test_tilde_ile_verilen_klasor_ev_klasorunde_aranir(self):
        # Windows PowerShell 5.1 `--durum ~/...` yazımındaki `~` işaretini açmaz.
        ev = self.root / 'ev ığ'
        ortam = {'HOME': str(ev), 'USERPROFILE': str(ev)}
        self.assertEqual(self.komut('kaydet', '--durum', '~/kanit', '--ad', 'posta-kontrol', **ortam).returncode, 0)
        self.assertTrue((ev / 'kanit' / kanit.KANIT_DOSYASI).is_file())
        self.assertFalse((self.root / '~').exists())
        kanit.ekle(ev / 'kanit', kanit.OLAY_DOSYASI, {'kural': 'posta', 'sonuc': 'eksik'})
        self.assertEqual(json.loads(self.komut('rapor', '--durum', '~/kanit', **ortam).stdout)['posta']['eksik'], 1)
        # Açılamayan tilde kancayı çökertmez.
        self.durum = '~boyle-kullanici-yok/kanit'
        self.assertEqual(self.kanca({}), {})

    def test_bozuk_olay_ve_yanlis_kurulmus_kanca_turu_durdurmaz(self):
        olay = json.dumps(self.dokum()).encode()
        for girdi in (b'', b'bozuk', json.dumps({'transcript_path': str(self.root / 'yok.jsonl')}).encode()):
            with self.subTest(girdi=girdi):
                self.assertEqual(self.kanca(girdi), {})
        sonuc = self.komut('stop', '--durum', str(self.durum), girdi=olay)
        self.assertEqual((sonuc.returncode, json.loads(sonuc.stdout)), (0, {}))

    def test_bozuk_dosyanin_adi_nedeni_ve_sonraki_adim_yazilir(self):
        olay = self.dokum()
        for veri, neden in ((b'', 'boş.'), (b'{"kurallar": [\n"gizli-metin', 'geçerli JSON değil (satır 2)'),
                            ('{"a": "gizli-metin ş"}'.encode('cp1254'), 'UTF-8 değil'),
                            (b'["gizli-metin"]', "'kurallar' listesi yok"),
                            (b'{"kurallar": ["gizli-metin"]}', 'beklenen biçimde değil'),
                            (b'{"kurallar": [{"ad": "gizli metin"}]}', "'kanit' alanı eksik"),
                            (b'{"kurallar": [{"ad": "a", "kanit": "b", "niyet": [1]}]}', ''),
                            (b'{"kurallar": [{"ad": "a", "kanit": "b", "niyet": ["("]}]}', 'deseni'),
                            (b'{"a":' * 60000 + b'1' + b'}' * 60000, 'çok derin'), (None, 'klasör')):
            with self.subTest(neden):
                if veri is None:
                    self.kurallar.unlink()
                    self.kurallar.mkdir()
                else:
                    self.kurallar.write_bytes(veri)
                sonuc = as_text(run_here(KANIT, ['stop', '--durum', self.durum, '--kurallar', self.kurallar],
                                         self.root, inherited_env(), olay))
                self.assertEqual((sonuc.returncode, json.loads(sonuc.stdout)), (0, {}))
                self.assertIn(f'{self.kurallar} ', sonuc.stderr)
                self.assertIn(neden, sonuc.stderr)
                self.assertNotIn('gizli', sonuc.stderr.replace(str(self.kurallar), ''))
                self.assertNotIn('Traceback', sonuc.stderr)
        self.assertEqual(self.kanca(olay), {})  # aynı arıza gerçek kanca sürecinde
        self.assertIn('kanit-denetcisi', self.sonuc.stderr)

    def test_yazilamayan_kayit_iz_yigini_basmaz(self):
        (self.durum / kanit.KANIT_DOSYASI).mkdir(parents=True)
        sonuc = self.komut('kaydet', '--durum', str(self.durum), '--ad', 'posta-kontrol')
        self.assertEqual(sonuc.returncode, 1)
        self.assertNotIn('Traceback', sonuc.stderr)
        self.assertIn('kanitlar.jsonl bir dosya değil, klasör.', sonuc.stderr)

    def test_kapali_klasorde_olmayan_dosyanin_izni_suclanmaz(self):
        self.durum.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(kanit, 'open', side_effect=PermissionError(13, 'x'), create=True), \
                self.assertRaises(kanit.DosyaHatasi) as hata:
            kanit.ekle(self.durum, 'yeni.jsonl', {})
        self.assertIn(f'Klasörün iznini düzelt: {self.durum}', str(hata.exception))

    def test_bom_ile_kaydedilmis_ve_cok_derin_desenli_kurallar(self):
        beklenen = kanit.kurallari_oku(self.kurallar)
        self.kurallar.write_bytes(b'\xef\xbb\xbf' + self.kurallar.read_bytes())
        self.assertEqual(kanit.kurallari_oku(self.kurallar), beklenen)
        with mock.patch.object(kanit.re, 'compile', side_effect=RecursionError), \
                self.assertRaises(kanit.DosyaHatasi) as hata:
            kanit.kurallari_oku(self.kurallar)
        self.assertIn('deseni', str(hata.exception))
        self.assertNotIn('JSON', str(hata.exception))

    def test_readme_kanca_komutu_bosluklu_yolda_calisir(self):
        metin = KANIT.with_name('README.md').read_text(encoding='utf-8')
        kanca = json.loads(metin.split('```json\n')[1].split('```')[0])['hooks']['Stop'][0]['hooks'][0]
        taban = self.root / 'Ali Veli Şahin'
        hedef = taban / 'extras/kanit-denetcisi/kanit.py'
        hedef.parent.mkdir(parents=True)
        hedef.write_bytes(KANIT.read_bytes())
        (taban / 'kurallar.json').write_bytes(self.kurallar.read_bytes())
        komut = (kanca['command'].replace('python3', f'"{sys.executable}"', 1)
                 .replace('/tam/yol', taban.as_posix()).replace('/home/kullanici', taban.as_posix()))
        sonuc = subprocess.run(komut, shell=True, input=b'{}', capture_output=True, env=inherited_env(), timeout=30)
        # Stop kancasında çıkış 2 turu geri çevirir: dosya bulunamazsa her tur takılırdı.
        self.assertEqual((sonuc.returncode, sonuc.stderr), (0, b''))


if __name__ == '__main__':
    unittest.main()
