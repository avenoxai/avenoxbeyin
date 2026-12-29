"""Kanıt denetçisi (extras/kanit-denetcisi): Stop kancası niyeti kanıta bağlar."""
from datetime import datetime, timedelta, timezone
import importlib.util, json
from pathlib import Path
import subprocess, sys, tempfile, unicodedata, unittest
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_package_helpers import inherited_env  # noqa: E402
ROOT = Path(__file__).resolve().parents[1]
KANIT = ROOT / 'extras/kanit-denetcisi/kanit.py'
spec = importlib.util.spec_from_file_location('kanit_denetcisi', KANIT)
kanit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kanit)
GIZLI_ISTEK = 'gelen mail var mı kontrol et lütfen gizli-kelime-123'

def iso(dt):
    return dt.isoformat().replace('+00:00', 'Z')

class KanitDenetcisiTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='kanit-')))
        self.durum, self.kurallar = self.root / 'durum', self.root / 'kurallar.json'
        self.yaz_kurallar('rapor')
        self.istek_zamani = datetime.now(timezone.utc) - timedelta(minutes=1)
    def yaz_kurallar(self, mod, **ek):
        kural = {'ad': 'posta', 'niyet': [r'mail.{0,30}(var m[ıi]|kontrol)'], 'haric': ['gönder'],
                 'kanit': 'posta-kontrol', 'mod': mod}
        kural.update(ek)
        self.kurallar.write_text(json.dumps({'kurallar': [kural]}, ensure_ascii=False), encoding='utf-8')

    def test_a_rule_file_saved_with_a_bom_is_read(self):
        beklenen = kanit.kurallari_oku(self.kurallar)
        self.kurallar.write_bytes(b'\xef\xbb\xbf' + self.kurallar.read_bytes())
        self.assertEqual(kanit.kurallari_oku(self.kurallar), beklenen)

    def dokum(self, istek=GIZLI_ISTEK, yanit='Gmail boş.', ek=()):
        yol = self.root / 'oturum.jsonl'
        kayitlar = [{'type': 'user', 'timestamp': iso(self.istek_zamani - timedelta(hours=1)),
             'message': {'role': 'user', 'content': 'eski istek: mail var mı kontrol et'}},
            {'type': 'user', 'timestamp': iso(self.istek_zamani), 'message': {'role': 'user', 'content': istek}},
            {'type': 'user', 'timestamp': iso(self.istek_zamani + timedelta(seconds=5)),
             'message': {'role': 'user', 'content': [{'type': 'tool_result', 'content': 'x'}]}},
            {'type': 'user', 'timestamp': iso(self.istek_zamani + timedelta(seconds=6)),
             'message': {'role': 'user', 'content': '<system-reminder>kanca</system-reminder>'}},
            {'type': 'assistant', 'timestamp': iso(self.istek_zamani + timedelta(seconds=9)),
             'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': yanit}]}}, *ek]
        yol.write_text('\n'.join(json.dumps(k, ensure_ascii=False) for k in kayitlar) + '\nbozuk satır\n',
                       encoding='utf-8')
        return {'session_id': 'oturum-1', 'transcript_path': str(yol), 'stop_hook_active': False}
    def kanit_yaz(self, ne_zaman, parcalar=None):
        self.durum.mkdir(parents=True, exist_ok=True)
        with open(self.durum / kanit.KANIT_DOSYASI, 'a', encoding='utf-8') as cikti:
            cikti.write(json.dumps({'zaman': iso(ne_zaman), 'ad': 'posta-kontrol', 'parcalar': parcalar or {}}) + '\n')
    def calistir(self, olay):
        return kanit.stop(olay, self.kurallar, self.durum)
    def olaylar(self):
        return kanit.satirlar(self.durum / kanit.OLAY_DOSYASI)

    def test_niyet_yoksa_sessiz_ve_kayitsiz(self):
        self.yaz_kurallar('engelle')
        for istek in ['bugün ne yapıyoruz', 'şu mail var mı diye bakıp cevabı gönder']:
            self.assertEqual(self.calistir(self.dokum(istek=istek)), {})
        self.assertEqual(self.olaylar(), [])
    def test_engelle_modu_eksik_kanitta_geri_cevirir(self):
        self.yaz_kurallar('engelle', mesaj='posta-kontrol çalışmadı')
        cikti = self.calistir(self.dokum())
        self.assertEqual(cikti['decision'], 'block')
        self.assertIn('posta-kontrol çalışmadı', cikti['reason'])
    def test_unicode_satir_ayirici_istegi_gizlemez(self):
        self.yaz_kurallar('engelle', niyet=['fatura geldi mi'])
        for ayirici in ('\u2028', '\u2029', '\x85'):
            with self.subTest(ayirici=hex(ord(ayirici))):
                cikti = self.calistir(self.dokum(istek='şunu yapıştırdım' + ayirici + 'fatura geldi mi'))
                self.assertEqual(cikti.get('decision'), 'block')

    def ozet(self, metin):
        return {'type': 'user', 'timestamp': iso(self.istek_zamani + timedelta(seconds=20)), 'isCompactSummary': True,
                'message': {'role': 'user', 'content': metin}}

    def test_sikistirma_ozeti_kanit_durumunu_degistirmez(self):
        self.yaz_kurallar('engelle')
        self.assertEqual(self.calistir(self.dokum(ek=[self.ozet('Önceki konuşmanın devamı.')]))['decision'], 'block')
        self.kanit_yaz(self.istek_zamani + timedelta(seconds=7))
        self.assertEqual(self.calistir(self.dokum(ek=[self.ozet(GIZLI_ISTEK)])), {})
        self.assertEqual([o['sonuc'] for o in self.olaylar()], ['eksik', 'tamam'])

    def test_alt_ajan_istegi_kullanicinin_istegini_gizlemez(self):
        self.yaz_kurallar('engelle', niyet=['geldi mi'])
        ek = {'type': 'user', 'isSidechain': True, 'timestamp': iso(self.istek_zamani + timedelta(seconds=5)),
              'message': {'content': 'Dosyaları özetle'}}
        olay = self.dokum(istek='Mail geldi mi kontrol et', ek=[ek])
        self.assertEqual(self.calistir(olay).get('decision'), 'block')

    def test_ikinci_stopta_engellemez(self):
        self.yaz_kurallar('engelle')
        self.assertEqual(self.calistir(self.dokum())['decision'], 'block')
        self.assertEqual(self.calistir(dict(self.dokum(), stop_hook_active=True)), {})
        self.assertEqual(kanit.rapor(self.durum)['posta']['istek'], 1)  # geri çevrilen tur ikinci kez sayılmaz
    def test_istemcinin_ondeki_blogu_istegi_gizlemez(self):
        self.yaz_kurallar('engelle', niyet=['fatura geldi mi'])
        ek = '<ide_opened_file>Kullanıcı a.md dosyasını açtı.</ide_opened_file>'
        secim = '<ide_selection>seçili\nsatır</ide_selection>'
        ses = ('<system-reminder>The first line of text after this note that is not a system reminder came from '
               'a voice call that the user started from this session.</system-reminder>\n')
        durum = '<system-reminder>Linked sessions now: deneme idle</system-reminder>\n'
        for istek in ([{'type': 'text', 'text': ek}, {'type': 'text', 'text': 'fatura geldi mi'}],
                      ek + secim + '\nfatura geldi mi', ek + 'fatura geldi mi ' + secim, ses + durum + 'fatura geldi mi'):
            with self.subTest(istek=istek):
                self.assertEqual(self.calistir(self.dokum(istek=istek)).get('decision'), 'block')
        for istek in ('<ide_selection>fatura geldi mi</ide_selection>',
                      '<ide_selection>fatura geldi mi</ide_selection> bunu çevir',
                      '<system-reminder>not</system-reminder> fatura geldi mi',
                      '<ide_selection>a</ide_selection> fatura geldi mi</ide_selection>\nbunu çevir',
                      '<system-reminder>That line came from a voice call earlier.</system-reminder> fatura geldi mi'):
            with self.subTest(istek=istek):
                self.assertEqual(self.calistir(self.dokum(istek=istek)), {})
    def test_istekle_ayni_saniyede_kaydedilen_kanit_gecer(self):
        istek = self.istek_zamani.replace(microsecond=600000)
        self.istek_zamani = istek

        class Saat(datetime):
            @classmethod
            def now(cls, tz=None):
                return istek + timedelta(milliseconds=300)
        self.yaz_kurallar('engelle')
        with mock.patch.object(kanit, 'datetime', Saat):
            kanit.kaydet(self.durum, 'posta-kontrol', ['Gmail=tamam'])
        self.assertEqual((self.calistir(self.dokum()), [o['sonuc'] for o in self.olaylar()]), ({}, ['tamam']))
    def test_yarim_son_satirdan_sonraki_kanit_gecer(self):
        self.yaz_kurallar('engelle')
        olay = self.dokum()
        self.durum.mkdir()
        yol = self.durum / kanit.KANIT_DOSYASI
        yarim = b'{"zaman": "2026-01-01T00:00:00Z", "ad": "posta-'
        yol.write_bytes(yarim)
        kanit.kaydet(self.durum, 'posta-kontrol', [])
        self.assertEqual(self.calistir(olay), {})
        self.assertTrue(yol.read_bytes().startswith(yarim + b'\n{'))
        kanit.kaydet(self.durum, 'posta-kontrol', [])
        self.assertNotIn(b'\n\n', yol.read_bytes())  # tam biten satırdan sonra boş satır eklenmez
    def test_kanit_istekten_sonra_gelmeli(self):
        self.yaz_kurallar('engelle')
        for saniye, karar in [(-10, 'block'), (7, None)]:
            self.kanit_yaz(self.istek_zamani + timedelta(seconds=saniye))
            self.assertEqual(self.calistir(self.dokum()).get('decision'), karar)
    def test_hatali_parca_yanitta_anilmazsa_engeller(self):
        self.yaz_kurallar('engelle')
        self.kanit_yaz(self.istek_zamani + timedelta(seconds=7), {'Gmail': 'tamam', 'Outlook': 'hata'})
        # Dosyadaki son kayıt daha eski olabilir. Yanıtta en yeni sonucun hatası bildirilmeli.
        self.kanit_yaz(self.istek_zamani + timedelta(seconds=3), {'Outlook': 'tamam'})
        cikti = self.calistir(self.dokum(yanit='Yeni mail yok.'))
        self.assertEqual(cikti['decision'], 'block')
        self.assertIn('Outlook', cikti['reason'])
        self.assertEqual(self.olaylar()[-1]['sonuc'], 'bildirilmedi')
        self.assertEqual(self.calistir(self.dokum(yanit="Gmail boş; outlook'a ulaşılamadı.")), {})
        # Son yanıt döküme henüz yazılmamış
        self.assertEqual(self.calistir({**self.dokum(yanit='Bakıyorum.'), 'last_assistant_message': "Outlook'a ulaşılamadı."}), {})

    def test_ayri_kaydedilen_parca_oncekinin_hatasini_gizlemez(self):
        self.yaz_kurallar('engelle')
        hata, gmail, duzeldi = {'Outlook': 'hata'}, {'Gmail': 'tamam'}, {'Outlook': 'tamam'}
        for ad, kayitlar, sonuc in [
                ('hata önce', [(5, hata), (7, gmail)], 'bildirilmedi'),
                ('hata sonra', [(5, gmail), (7, hata)], 'bildirilmedi'),
                ('dosyada ters sıra', [(7, gmail), (5, hata)], 'bildirilmedi'),
                ('yeniden denendi', [(5, hata), (6, gmail), (7, duzeldi)], 'tamam'),
                ('parçasız kayıt bütünü anlatır', [(5, hata), (7, {})], 'tamam'),
                ('hata istekten önce', [(-5, hata), (7, gmail)], 'tamam')]:
            with self.subTest(ad):
                (self.durum / kanit.KANIT_DOSYASI).unlink(missing_ok=True)
                for saniye, parcalar in kayitlar:
                    self.kanit_yaz(self.istek_zamani + timedelta(seconds=saniye), parcalar)
                cikti = self.calistir(self.dokum(yanit='Yeni mail yok.'))
                self.assertEqual(self.olaylar()[-1]['sonuc'], sonuc)
                self.assertEqual('Outlook' in cikti.get('reason', ''), sonuc == 'bildirilmedi')

    def kuyruk(self, yazi, saniye, koken='human', **ek):
        return {'type': 'attachment', 'timestamp': iso(self.istek_zamani + timedelta(seconds=saniye)), **ek,
                'attachment': {'type': 'queued_command', 'prompt': yazi, 'origin': {'kind': koken}}}

    def test_ajan_calisirken_yazilan_istek_denetlenir(self):
        self.yaz_kurallar('engelle')
        for yazi in ('yeni mail var mı kontrol et', [{'type': 'text', 'text': 'yeni mail var mı kontrol et'}]):
            olay = self.dokum(istek='README dosyasını düzelt', ek=[self.kuyruk(yazi, 20)])
            self.assertEqual(self.calistir(olay).get('decision'), 'block')
        self.kanit_yaz(self.istek_zamani + timedelta(seconds=10))  # kuyruktaki istekten önceki kanıt onu karşılamaz
        self.assertEqual(self.calistir(olay).get('decision'), 'block')
        self.kanit_yaz(self.istek_zamani + timedelta(seconds=30))
        self.assertEqual(self.calistir(olay), {})
        self.assertEqual([o['sonuc'] for o in self.olaylar()], ['eksik', 'eksik', 'eksik', 'tamam'])
    def test_kuyruktaki_istegin_onundeki_editor_blogu_atilir(self):
        self.yaz_kurallar('engelle')
        ek, yazi = '<ide_opened_file>a.md</ide_opened_file>', 'yeni mail var mı kontrol et'
        for prompt in (ek + '\n' + yazi, [{'type': 'text', 'text': ek}, {'type': 'text', 'text': yazi}]):
            self.assertEqual(self.calistir(self.dokum(istek='README dosyasını düzelt', ek=[self.kuyruk(prompt, 20)])).get('decision'), 'block')
        for prompt in ('<ide_selection>' + yazi + '</ide_selection>', '<ide_selection>' + yazi + '</ide_selection> bunu çevir'):
            self.assertEqual(self.calistir(self.dokum(istek='README dosyasını düzelt', ek=[self.kuyruk(prompt, 20)])), {})
    def test_araya_yazilan_baska_mesaj_ilk_istegi_dusurmez(self):
        self.yaz_kurallar('engelle')
        olay = self.dokum(ek=[self.kuyruk('hızlı ol', 20)])
        self.assertEqual(self.calistir(olay)['decision'], 'block')
        self.kanit_yaz(self.istek_zamani + timedelta(seconds=7))
        self.assertEqual(self.calistir(olay), {})
    def test_kuyrukta_kullanicinin_yazmadigi_ve_onceki_turda_kalan_mesaj_sayilmaz(self):
        self.yaz_kurallar('engelle')
        yazi = 'yeni mail var mı kontrol et'
        for ek in (self.kuyruk(yazi, 20, 'task-notification'), self.kuyruk(yazi, 20, None), self.kuyruk(yazi, 20, isMeta=True),
                   self.kuyruk('<task-notification>' + yazi + '</task-notification>', 20), self.kuyruk(yazi, -30),
                   {'type': 'attachment', 'timestamp': iso(self.istek_zamani + timedelta(seconds=20)), 'attachment': yazi}):
            with self.subTest(ek=ek):
                self.assertEqual(self.calistir(self.dokum(istek='README dosyasını düzelt', ek=[ek])), {})
        self.assertEqual(self.olaylar(), [])
    def test_rapor_sayimi_ve_gizlilik(self):
        self.assertEqual(self.calistir(self.dokum(yanit='gizli-yanit-456')), {})
        ham = (self.durum / kanit.OLAY_DOSYASI).read_text(encoding='utf-8')
        self.assertNotIn('gizli-kelime-123', ham)
        self.assertNotIn('gizli-yanit-456', ham)
        self.kanit_yaz(self.istek_zamani + timedelta(seconds=7))
        self.calistir(self.dokum())
        self.assertEqual(kanit.rapor(self.durum)['posta'], {'istek': 2, 'tamam': 1, 'eksik': 1, 'bildirilmedi': 0})
    def test_tilde_ile_verilen_klasor_ev_klasorunde_aranir(self):
        # Windows PowerShell 5.1 `--durum ~/...` yazımındaki `~` işaretini açmaz.
        ev, calisma = self.root / 'ev ığ', self.root / 'calisma'
        calisma.mkdir()
        env = inherited_env(HOME=str(ev), USERPROFILE=str(ev))

        def kos(*args):
            return subprocess.run([sys.executable, str(KANIT), *args], cwd=calisma, env=env,
                                  capture_output=True, encoding='utf-8', timeout=30, check=True).stdout
        kos('kaydet', '--durum', '~/kanit', '--ad', 'posta-kontrol')
        self.assertTrue((ev / 'kanit' / kanit.KANIT_DOSYASI).is_file())
        self.assertFalse((calisma / '~').exists())
        kanit.ekle(ev / 'kanit', kanit.OLAY_DOSYASI, {'kural': 'posta', 'sonuc': 'eksik'})
        self.assertEqual(json.loads(kos('rapor', '--durum', '~/kanit'))['posta']['eksik'], 1)

    def komut(self, *args, girdi='', durum=None):
        return subprocess.run([sys.executable, str(KANIT), *args, '--durum', str(durum or self.durum)], input=girdi,
                              capture_output=True, encoding='utf-8', env=inherited_env(), cwd=self.root, timeout=30)
    def sessiz_stop(self, girdi, *args, **ek):
        sonuc = self.komut('stop', *args, girdi=girdi, **ek)
        self.assertEqual((sonuc.returncode, json.loads(sonuc.stdout)), (0, {}), sonuc.stderr)
        self.assertNotIn('Traceback', sonuc.stderr)
        return sonuc.stderr

    def test_acilamayan_tilde_kancayi_cokertmez(self):
        self.sessiz_stop('{}', '--kurallar', str(self.kurallar), durum='~boyle-kullanici-yok/kanit')

    def test_kaydet_dogrular_ve_yazar(self):
        kanit.kaydet(self.durum, 'posta-kontrol', ['Gmail=tamam', 'Outlook=hata'])
        kayit = kanit.satirlar(self.durum / kanit.KANIT_DOSYASI)[-1]
        self.assertEqual(kayit['parcalar'], {'Gmail': 'tamam', 'Outlook': 'hata'})
        with self.assertRaises(ValueError):
            kanit.kaydet(self.durum, 'posta-kontrol', ['Gmail=belki'])
        with self.assertRaises(ValueError):
            kanit.kaydet(self.durum, '../kacis', [])

    def test_stop_olayi_bom_ile_okunur(self):
        self.yaz_kurallar('engelle')
        olay = json.dumps(self.dokum(), ensure_ascii=False)
        sonuc = self.komut('stop', '--kurallar', str(self.kurallar), girdi='\ufeff' + olay)
        self.assertEqual((sonuc.returncode, sonuc.stderr), (0, ''))
        self.assertEqual(json.loads(sonuc.stdout)['decision'], 'block')

    def kanca_cp1252(self, *args, girdi=b''):
        return subprocess.run([sys.executable, str(KANIT), *args], input=girdi, capture_output=True, timeout=30,
                              env=inherited_env(PYTHONIOENCODING='cp1252', PYTHONUTF8='0'))

    def test_yerel_kod_sayfasinda_turkce_yol_ve_mesaj(self):
        self.yaz_kurallar('engelle')
        olay, klasor = self.dokum(), self.root / 'Işık Günlüğü'
        klasor.mkdir()
        yol = Path(olay['transcript_path']).rename(klasor / 'oturum.jsonl')
        olay['transcript_path'] = str(yol)
        sonuc = self.kanca_cp1252('stop', '--durum', str(self.durum), '--kurallar', str(self.kurallar),
                                  girdi=json.dumps(olay, ensure_ascii=False).encode())
        self.assertEqual(sonuc.returncode, 0, sonuc.stderr)
        self.assertEqual(json.loads(sonuc.stdout)['decision'], 'block')
    def test_yerel_kod_sayfasinda_yardim_yazilir(self):
        sonuc = self.kanca_cp1252('--help')
        self.assertEqual(sonuc.returncode, 0, sonuc.stderr)
        self.assertIn('Kanıt denetçisi', sonuc.stdout.decode())
    def test_bozuk_stdin_ve_eksik_dokum_sessiz(self):
        for girdi in ('', 'bozuk', json.dumps({'transcript_path': str(self.root / 'yok.jsonl')})):
            self.sessiz_stop(girdi, '--kurallar', str(self.kurallar))
    def test_yanlis_kurulmus_kanca_ve_bozuk_kural_turu_durdurmaz(self):
        olay = json.dumps(self.dokum())
        self.sessiz_stop(olay)  # --kurallar eksik
        for kurallar in ('{bozuk', '{"kurallar": ["metin"]}', '{"kurallar": [{"ad": "a", "kanit": "b", "niyet": [1]}]}'):
            self.kurallar.write_text(kurallar, encoding='utf-8')
            self.assertIn('kanit-denetcisi', self.sessiz_stop(olay, '--kurallar', str(self.kurallar)))

    def test_bozuk_dosyanin_adi_nedeni_ve_sonraki_adim_yazilir(self):
        olay = json.dumps(self.dokum())
        for veri, neden in ((b'', 'boş.'), (b'{"kurallar": [\n"gizli-metin', 'geçerli JSON değil (satır 2)'),
                            ('{"a": "gizli-metin ş"}'.encode('cp1254'), 'UTF-8 değil'), (b'["gizli-metin"]', "'kurallar' listesi yok"),
                            (b'{"kurallar": ["gizli-metin"]}', 'beklenen biçimde değil'),
                            (b'{"kurallar": [{"ad": "gizli metin"}]}', "'kanit' alanı eksik"),
                            (b'{"kurallar": [{"ad": "a", "kanit": "b", "niyet": ["("]}]}', 'deseni'),
                            (b'{"kurallar": [{"ad": "a", "kanit": "b", "niyet": "gizli"}]}', "a: 'niyet' ve 'haric' desen listesi"),
                            (b'{"kurallar": [{"ad": "a", "kanit": "b", "niyet": ["x"], "haric": "gizli"}]}', "a: 'niyet' ve 'haric' desen listesi"),
                            (b'{"a":' * 200000 + b'1' + b'}' * 200000, 'çok derin'), (None, 'klasör')):
            with self.subTest(neden):
                if veri is None:
                    self.kurallar.unlink()
                    self.kurallar.mkdir()
                else:
                    self.kurallar.write_bytes(veri)
                hata = self.sessiz_stop(olay, '--kurallar', str(self.kurallar))
                self.assertIn(f'{self.kurallar} ', hata)
                self.assertIn(neden, hata)
                self.assertNotIn('gizli', hata.replace(str(self.kurallar), ''))
    def test_yazilamayan_kayit_iz_yigini_basmaz(self):
        (self.durum / kanit.KANIT_DOSYASI).mkdir(parents=True)
        sonuc = self.komut('kaydet', '--ad', 'posta-kontrol')
        self.assertEqual(sonuc.returncode, 1)
        self.assertNotIn('Traceback', sonuc.stderr)
        self.assertIn('kanitlar.jsonl bir dosya değil, klasör.', sonuc.stderr)
    def test_kapali_klasorde_olmayan_dosyanin_izni_suclanmaz(self):
        self.durum.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(kanit, 'open', side_effect=PermissionError(13, 'x'), create=True), \
                self.assertRaises(kanit.DosyaHatasi) as hata:
            kanit.ekle(self.durum, 'yeni.jsonl', {})
        self.assertIn(f'Klasörün iznini düzelt: {self.durum}', str(hata.exception))
    def test_cok_derin_desen_json_hatasi_sayilmaz(self):
        self.kurallar.write_text('{"kurallar": [{"ad": "a", "kanit": "b", "niyet": ["x"]}]}', encoding='utf-8')
        with mock.patch.object(kanit.re, 'compile', side_effect=RecursionError), \
                self.assertRaises(kanit.DosyaHatasi) as hata:
            kanit.kurallari_oku(self.kurallar)
        self.assertIn('deseni', str(hata.exception))
        self.assertNotIn('JSON', str(hata.exception))
    def test_buyuk_harfli_turkce_istek_ve_parca_adi_eslesir(self):
        self.yaz_kurallar('engelle', niyet=['geldi mi'])
        for istek in ('E-POSTA GELDİ Mİ?', unicodedata.normalize('NFD', 'MAİL GELDİ Mİ')):
            self.assertEqual(self.calistir(self.dokum(istek=istek))['decision'], 'block')
        self.kanit_yaz(self.istek_zamani + timedelta(seconds=1), {'İş': 'hata'})
        self.assertEqual(self.calistir(self.dokum(istek='E-POSTA GELDİ Mİ?', yanit='iş kutusuna ulaşılamadı.')), {})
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
        self.assertEqual((sonuc.returncode, sonuc.stderr), (0, b''))
    def test_ornek_kurallar_gecerli(self):
        kurallar = kanit.kurallari_oku(ROOT / 'extras/kanit-denetcisi/ornek-kurallar.json')
        kural = kurallar[0]
        self.assertTrue(kanit.eslesir(kural, 'gelen mail var mı kontrol et'))
        self.assertTrue(kanit.eslesir(kural, 'her şeyi kontrol et'))
        self.assertFalse(kanit.eslesir(kural, 'şu maile cevap yazıp gönder'))
        self.assertFalse(kanit.eslesir(kural, 'sadece gmaile bak'))
    def test_buyuk_dokumun_sonu_okunur(self):
        with mock.patch.object(kanit, 'OKUMA_SINIRI', 2048):
            olay = self.dokum(ek=[{'type': 'assistant', 'message': {'content': 'x' * 100}}] * 50)
            self.assertEqual(self.calistir(olay), {})
            self.assertEqual(self.olaylar(), [])
