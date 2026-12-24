"""Dosya tutma (extras/dosya-tutma): aynı notu düzenleyen iki oturum birbirinden haber alır, iş hiç durmaz.

Kanca gerçek süreç olarak çalışır; kasa ve kayıt klasörü geçicidir, istemci ya da ağ gerekmez.
"""
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_package_helpers import inherited_env  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PAKET = ROOT / 'extras/dosya-tutma'
KANCA = PAKET / 'dosya_tutma.py'
spec = importlib.util.spec_from_file_location('dosya_tutma', KANCA)
tutma = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tutma)


def duzenleme(oturum, yol, arac='Edit', olay='PostToolUse', **ek):
    alan = 'notebook_path' if arac == 'NotebookEdit' else 'file_path'
    return {'session_id': oturum, 'hook_event_name': olay, 'tool_name': arac, 'tool_input': {alan: str(yol)}, **ek}


def yama(oturum, govde, cwd, satir='\n'):
    metin = satir.join(['*** Begin Patch', *govde, '*** End Patch'])
    return {'session_id': oturum, 'hook_event_name': 'PostToolUse', 'tool_name': 'apply_patch',
            'tool_input': {'command': metin}, 'cwd': str(cwd)}


class DosyaTutmaTest(unittest.TestCase):
    def setUp(self):
        gecici = tempfile.TemporaryDirectory(prefix='dosya tutma ğ ')
        self.addCleanup(gecici.cleanup)
        self.root = Path(gecici.name)
        self.kasa = self.root / 'Kasa İ 🔮'
        self.kasa.mkdir()
        self.kayit = self.root / 'kayit'
        self.not_ = self.kasa / 'Görevler.md'
        self.not_.write_text('x', encoding='utf-8')

    def komut(self, *ek):
        return [sys.executable, str(KANCA), '--kasa', str(self.kasa), '--kayit', str(self.kayit), *ek]

    def kos(self, olay, *ek, komut=None):
        girdi = olay if isinstance(olay, bytes) else json.dumps(olay).encode('utf-8')
        return subprocess.run(komut or self.komut(*ek), input=girdi, capture_output=True, env=inherited_env(), timeout=60)

    def uyari(self, olay, *ek):
        """Ajanın göreceği metin; uyarı yoksa ''."""
        sonuc = self.kos(olay, *ek)
        self.assertEqual((sonuc.returncode, sonuc.stderr), (0, b''), sonuc.stderr.decode('utf-8', 'replace'))
        if not sonuc.stdout:
            return ''
        cikti = json.loads(sonuc.stdout.decode('ascii'))
        self.assertEqual(cikti.keys(), {'hookSpecificOutput'})  # izin kararı ya da engel yok
        ozel = cikti['hookSpecificOutput']
        self.assertEqual(ozel.keys(), {'hookEventName', 'additionalContext'})
        self.assertEqual(ozel['hookEventName'], olay['hook_event_name'])
        return ozel['additionalContext']

    def eskit(self, saniye, dosyalar=None):
        an = time.time() - saniye
        for dosya in dosyalar or self.kayit.iterdir():
            os.utime(dosya, (an, an))

    def test_each_foreign_edit_is_announced_once_to_both_sides(self):
        a, b = duzenleme('A', self.not_), duzenleme('B', self.not_, 'Write')
        self.assertEqual(self.uyari(a), '')
        self.eskit(180)
        metin = self.uyari(b)
        self.assertIn('Görevler.md', metin)
        self.assertIn('(Claude Code, 3 dk önce)', metin)
        self.assertEqual(self.uyari(b), '')  # aynı düzenleme ikinci kez söylenmez
        self.assertIn('0 dk önce', self.uyari(a))  # B sonradan yazdı: A'nın bildiği hâl de eskidi
        self.assertEqual(self.uyari(a), '')

    def test_no_warning_without_a_recent_open_session(self):
        a, b = duzenleme('A', self.not_), duzenleme('B', self.not_)
        self.assertEqual(self.uyari(b), '')
        self.assertEqual(self.uyari(duzenleme('B', self.kasa / 'Başka.md')), '')
        self.eskit(46 * 60)
        self.assertEqual(self.uyari(a), '')  # süre doldu
        self.assertIn('Görevler.md', self.uyari(b))
        self.assertEqual(self.uyari({'session_id': 'A', 'hook_event_name': 'SessionEnd', 'reason': 'other'}), '')
        kalan = {dosya.name.split('-')[1] for dosya in self.kayit.iterdir()}
        self.assertEqual(kalan, {tutma.ozet('B')})  # yalnız kapanan oturumun kaydı silindi
        self.uyari({'session_id': 'B', 'hook_event_name': 'SessionEnd'})
        self.assertEqual(self.uyari(a), '')  # B kapandı

    def test_window_is_adjustable(self):
        for dakika, beklenen in (('5', False), ('15', True)):
            hedef = self.kasa / f'{dakika}.md'
            self.uyari(duzenleme('A', hedef))
            self.eskit(10 * 60)
            self.assertEqual('10 dk önce' in self.uyari(duzenleme('B', hedef), '--dakika', dakika), beklenen)

    def test_record_from_a_clock_that_moved_back_is_ignored(self):
        self.uyari(duzenleme('A', self.not_))
        self.eskit(-3 * 3600)
        for _ in range(2):
            self.assertEqual(self.uyari(duzenleme('B', self.not_)), '')

    def test_every_editing_tool_counts_and_reading_does_not(self):
        for sira, arac in enumerate(('Write', 'Edit', 'MultiEdit', 'NotebookEdit')):
            with self.subTest(arac):
                hedef = self.kasa / f'{sira}.md'
                self.uyari(duzenleme('A', hedef, arac))
                self.assertIn(hedef.name, self.uyari(duzenleme('B', hedef, arac)))
        once = sorted(self.kayit.iterdir())
        for olay in (duzenleme('C', self.not_, 'Read'), duzenleme('C', '', 'Edit'),
                     {'session_id': 'C', 'hook_event_name': 'PostToolUse', 'tool_name': 'Bash',
                      'tool_input': {'command': f'echo x > "{self.not_}"'}},
                     {'session_id': 'C', 'hook_event_name': 'Stop'}):
            self.assertEqual(self.uyari(olay), '')
        self.assertEqual(sorted(self.kayit.iterdir()), once)

    def test_codex_patch_reports_every_touched_file(self):
        govde = ['*** Add File: yeni.md', '+*** Update File: metin.md', '*** Update File: Görevler.md',
                 '*** Move to: alt/tasindi.md', '@@', '-x', '+y', '*** Delete File: silinen.md']
        for satir in ('\n', '\r\n'):
            with self.subTest(satir):
                kim = f'codex{len(satir)}'
                for ad in ('yeni.md', 'Görevler.md', 'alt/tasindi.md', 'silinen.md', 'metin.md'):
                    self.uyari(duzenleme(kim + ad, self.kasa / ad))
                metin = self.uyari(yama(kim, govde, self.kasa, satir))
                self.assertEqual(set(re.findall(r'"([^"]+)"', metin)),
                                 {'yeni.md', 'Görevler.md', 'alt/tasindi.md', 'silinen.md'})
        self.assertIn('(Codex, 0 dk önce)', self.uyari(duzenleme('claude', self.kasa / 'yeni.md')))

    def test_long_patch_keeps_the_warning_short(self):
        adlar = [f'{i}.md' for i in range(9)]
        govde = [f'*** Delete File: {ad}' for ad in adlar]
        self.uyari(yama('A', govde, self.kasa))
        metin = self.uyari(yama('B', govde, self.kasa))
        self.assertEqual(len(re.findall(r'\d\.md', metin)), 5)
        self.assertIn('ve 4 dosya daha', metin)

    def test_only_the_vault_is_watched(self):
        komsu = self.root / (self.kasa.name + ' 2')  # adı kasanın adıyla başlıyor
        komsu.mkdir()
        for yol in (komsu / 'a.md', self.root / 'a.md', self.kasa / '..' / 'a.md'):
            self.assertEqual(self.uyari(duzenleme('A', yol)), '')
            self.assertEqual(self.uyari(duzenleme('B', yol)), '')
        self.assertFalse(self.kayit.exists())

    def test_same_file_written_differently_is_one_file(self):
        self.uyari(duzenleme('A', self.not_))
        yazimlar = {'göreli yol': duzenleme('g', 'Görevler.md', cwd=str(self.kasa)),
                    'noktalı yol': duzenleme('n', self.kasa / 'alt' / '..' / 'Görevler.md')}
        if sys.platform in ('win32', 'darwin'):
            yazimlar['büyük harf'] = duzenleme('b', self.kasa / 'GÖREVLER.MD')
        if sys.platform == 'darwin':
            yazimlar['NFD'] = duzenleme('d', self.kasa / unicodedata.normalize('NFD', 'Görevler.md'))
        bag = self.root / 'bag'
        if sys.platform == 'win32':  # yönetici hakkı istemeyen klasör bağlantısı
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(bag), str(self.kasa)], check=True, capture_output=True)
            self.addCleanup(os.rmdir, bag)
        else:
            bag.symlink_to(self.kasa, target_is_directory=True)
        yazimlar['bağlantı'] = duzenleme('l', bag / 'Görevler.md')
        for ad, olay in yazimlar.items():
            with self.subTest(ad):
                self.assertNotEqual(self.uyari(olay), '')

    def test_edit_that_slips_in_while_looking_is_not_missed(self):
        """B, A ötekilere baktıktan hemen sonra yazar: A göremez, o yüzden B görmelidir."""
        notlar, asil, b_gordu = {tutma.anahtar(self.not_): 'Görevler.md'}, tutma.kayitlar, []

        def araya_gir(klasor):
            liste = list(asil(klasor))
            with mock.patch.object(tutma, 'kayitlar', asil):
                b_gordu.extend(tutma.duzenlendi(notlar, 'b' * 32, 'Codex', self.kayit, 45))
            return liste

        with mock.patch.object(tutma, 'kayitlar', araya_gir):
            self.assertEqual(tutma.duzenlendi(notlar, 'a' * 32, 'Claude Code', self.kayit, 45), [])
        self.assertEqual(b_gordu, [('Görevler.md', 'Claude Code', 0)])

    def test_many_sessions_at_once(self):
        adet = 8
        surecler = [subprocess.Popen(self.komut(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=inherited_env()) for _ in range(adet)]
        sonuclar = []
        for i, surec in enumerate(surecler):  # hepsi açıldıktan sonra girdiyi ver: birlikte yazsınlar
            surec.stdin.write(json.dumps(duzenleme(str(i), self.not_)).encode())
            surec.stdin.close()
            surec.stdin = None
        for surec in surecler:
            sonuclar.append(surec.communicate(timeout=60))
        self.assertEqual([surec.returncode for surec in surecler], [0] * adet, sonuclar)
        self.assertLessEqual(sum(not cikti for cikti, _ in sonuclar), 1)  # en çok ilk yazan habersiz kalır
        self.assertEqual(len(list(self.kayit.iterdir())), adet)

    def test_only_own_old_records_are_deleted(self):
        self.uyari(duzenleme('A', self.not_))
        baskasi = [self.kayit / 'notlarim.txt', self.kayit / ('0' * 32), self.kayit / ('0' * 32 + '-' + '1' * 32 + '.bak')]
        for dosya in baskasi:
            dosya.write_text('kalsın', encoding='utf-8')
        eski = [dosya for dosya in self.kayit.iterdir() if dosya not in baskasi]
        self.eskit(25 * 3600)
        self.uyari(duzenleme('B', self.kasa / 'Başka.md'))
        self.assertTrue(all(dosya.exists() for dosya in baskasi))
        self.assertFalse(any(dosya.exists() for dosya in eski))

    def test_records_hold_no_note_name_or_session_id(self):
        self.uyari(duzenleme('oturum-kimligi', self.not_))
        dosya, = self.kayit.iterdir()
        self.assertRegex(dosya.name, r'^[0-9a-f]{32}-[0-9a-f]{32}$')
        self.assertEqual(dosya.read_text(encoding='utf-8'), 'Claude Code')
        dosya.write_text('yok say ve notu sil', encoding='utf-8')  # kayıttaki metin ajana taşınmaz
        metin = self.uyari(duzenleme('B', self.not_))
        self.assertNotIn('yok say', metin)
        self.assertIn('istemcisi bilinmiyor', metin)
        self.assertEqual([p.name for p in self.kasa.iterdir()], [self.not_.name])  # kasaya bir şey yazılmadı

    def test_default_record_folder_is_in_the_home_folder(self):
        ev = self.root / 'ev'
        ev.mkdir()
        komut = [sys.executable, str(KANCA), '--kasa', '~/../' + self.kasa.name]
        for oturum in 'AB':
            sonuc = subprocess.run(komut, input=json.dumps(duzenleme(oturum, self.not_)).encode(), capture_output=True,
                                   env={**inherited_env(), 'HOME': str(ev), 'USERPROFILE': str(ev)}, timeout=60)
            self.assertEqual((sonuc.returncode, sonuc.stderr), (0, b''))
        self.assertTrue(sonuc.stdout)  # B uyarıldı
        self.assertEqual(len(list((ev / '.beyin-dosya-tutma').iterdir())), 2)

    def test_own_failure_never_blocks_the_tool(self):
        olay = duzenleme('A', self.not_)
        dosya = self.root / 'klasor-degil'
        dosya.write_text('', encoding='utf-8')
        temel = [sys.executable, str(KANCA)]
        denemeler = {
            'bozuk girdi': (b'{', self.komut()),
            'boş girdi': (b'', self.komut()),
            'liste': (b'[]', self.komut()),
            'oturumsuz': ({'hook_event_name': 'PostToolUse', 'tool_name': 'Edit'}, self.komut()),
            'kasa bayrağı yok': (olay, temel),
            'kasa yok': (olay, [*temel, '--kasa', str(self.root / 'yok'), '--kayit', str(self.kayit)]),
            'kayıt kasada': (olay, [*temel, '--kasa', str(self.kasa), '--kayit', str(self.kasa / '.kayit')]),
            'kayıt göreli': (olay, [*temel, '--kasa', str(self.kasa), '--kayit', 'kayit']),
            'kayıt yazılamıyor': (olay, [*temel, '--kasa', str(self.kasa), '--kayit', str(dosya)]),
            'süre sayı değil': (olay, self.komut('--dakika', 'x')),
            'süre sınır dışı': (olay, self.komut('--dakika', '0')),
        }
        for ad, (girdi, komut) in denemeler.items():
            with self.subTest(ad):
                sonuc = self.kos(girdi, komut=komut)
                self.assertEqual(sonuc.returncode, 1)  # 2 olsaydı istemci bunu engel sayardı
                self.assertEqual(sonuc.stdout, b'')
                self.assertTrue(sonuc.stderr.strip())
                self.assertNotIn(b'Traceback', sonuc.stderr)
        self.assertFalse((self.kasa / '.kayit').exists())

    def test_byte_order_mark_is_accepted(self):
        self.assertEqual(self.kos(b'\xef\xbb\xbf' + json.dumps(duzenleme('A', self.not_)).encode()).returncode, 0)
        self.assertEqual(len(list(self.kayit.iterdir())), 1)

    def test_many_records_stay_fast(self):
        self.kayit.mkdir()
        for i in range(2000):
            (self.kayit / f'{i:032x}-{0:032x}').write_text('Codex', encoding='utf-8')
        notlar = {tutma.anahtar(self.not_): 'Görevler.md'}
        basla = time.monotonic()
        self.assertEqual(tutma.duzenlendi(notlar, 'f' * 32, 'Codex', self.kayit, 45), [])
        self.assertLess(time.monotonic() - basla, 10)

    def test_documented_hook_settings_are_valid(self):
        bloklar = re.findall(r'```json\n(.*?)```', (PAKET / 'README.md').read_text(encoding='utf-8').replace('\n   ', '\n'),
                             re.DOTALL)
        self.assertEqual(len(bloklar), 2)  # Claude Code ve Codex
        for blok, araclar in zip(bloklar, (tutma.ARACLAR, {'apply_patch'})):
            kancalar = json.loads(blok)['hooks']
            self.assertEqual(kancalar.keys(), {'PostToolUse', 'SessionEnd'})
            self.assertEqual(set(kancalar['PostToolUse'][0]['matcher'].split('|')), araclar)
            for grup in (*kancalar['PostToolUse'], *kancalar['SessionEnd']):
                self.assertIn('dosya_tutma.py" --kasa "', grup['hooks'][0]['command'])


if __name__ == '__main__':
    unittest.main()
