"""Eksik bilgi (extras/eksik-bilgi): ajanın bulamadığı soru birikir, listelenir ve kapanır; iş hiç durmaz.

Betik gerçek süreç olarak çalışır; kayıt klasörü geçicidir, istemci ya da ağ gerekmez.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_package_helpers import inherited_env  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BETIK = ROOT / 'extras/eksik-bilgi/eksik_bilgi.py'
ARAMA = 'python3 beyin.py context "fatura adresi" --compact-json'


class EksikBilgiTest(unittest.TestCase):
    def setUp(self):
        gecici = tempfile.TemporaryDirectory(prefix='eksik bilgi ğ ')
        self.addCleanup(gecici.cleanup)
        self.root = Path(gecici.name)
        self.kayit = self.root / 'kayit'

    def kos(self, *arg, girdi=b''):
        komut, *ek = arg
        if not isinstance(girdi, bytes):
            girdi = json.dumps(girdi).encode('utf-8')
        s = subprocess.run([sys.executable, str(BETIK), komut, '--kayit', str(self.kayit), *map(str, ek)], input=girdi,
                           capture_output=True, env=inherited_env(), timeout=60)
        return s.returncode, s.stdout.decode('utf-8'), s.stderr.decode('utf-8')

    def tamam(self, *arg, **k):
        kod, cikti, hata = self.kos(*arg, **k)
        self.assertEqual((kod, hata), (0, ''))
        return cikti

    def ret(self, neden, *arg, **k):
        kod, cikti, hata = self.kos(*arg, **k)
        self.assertEqual((kod, cikti), (1, ''))
        self.assertIn(neden, hata)

    def olay(self, oturum='s1', arac='Bash', **girdi):
        return {'session_id': oturum, 'hook_event_name': 'PostToolUse', 'tool_name': arac, 'cwd': str(self.root),
                'tool_input': girdi or {'command': ARAMA}, 'tool_response': {'stdout': 'GIZLI-CIKTI'}}

    def hatirlatma(self, olay, *ek):
        cikti = self.tamam('kanca', *ek, girdi=olay)
        return json.loads(cikti)['hookSpecificOutput']['additionalContext'] if cikti else ''

    def dosyalar(self):
        return sorted(p.name for p in self.kayit.iterdir()) if self.kayit.exists() else []

    def test_reminds_once_per_session(self):
        self.assertIn('[Eksik bilgi]', self.hatirlatma(self.olay()))
        self.assertEqual(self.hatirlatma(self.olay()), '')
        self.assertIn('[Eksik bilgi]', self.hatirlatma(self.olay('s2')))

    def test_only_a_vault_search_triggers(self):
        for komut in ('ls', 'python3 beyin.py doctor', 'python3 beyin.py contextual', 'cat context beyin.py', 'sahte_beyin.py context x', 'x.beyin.py context x'):
            self.assertEqual(self.hatirlatma(self.olay(command=komut)), '', komut)
        self.assertEqual(self.hatirlatma(self.olay(arac='Write', file_path='a.md', command=ARAMA)), '')
        self.assertEqual(self.dosyalar(), [])
        for i, komut in enumerate((ARAMA, '& "C:\\py.exe" "C:\\Kasa ğ\\beyin.py" context "x"', "python3 '/k/beyin.py' context x")):
            self.assertTrue(self.hatirlatma(self.olay(f'o{i}', command=komut)), komut)

    def test_reading_a_named_folder_counts_only_when_configured(self):
        profil = self.root / 'Profil İ'
        profil.mkdir()
        (self.root / 'Profil İ2').mkdir()
        oku = self.olay(arac='Read', file_path=str(profil / 'a.md'))
        self.assertEqual(self.hatirlatma(oku), '')
        ek = ('--klasor', profil)
        self.assertEqual(self.hatirlatma(self.olay(arac='Read', file_path=str(self.root / 'Profil İ2/a.md')), *ek), '')
        self.assertEqual(self.hatirlatma(self.olay(arac='Write', file_path=str(profil / 'a.md')), *ek), '')
        self.assertTrue(self.hatirlatma(self.olay(arac='Grep', path='Profil İ', pattern='x'), *ek))
        yolsuz = {**self.olay('s2', 'Glob', pattern='*.md'), 'cwd': str(profil)}
        self.assertTrue(self.hatirlatma(yolsuz, *ek))
        self.assertEqual(self.hatirlatma({**yolsuz, 'session_id': 's3', 'cwd': str(self.root)}, *ek), '')
        ev = os.path.expanduser('~')  # yalnız metin olarak karşılaştırılır, klasör okunmaz
        self.assertTrue(self.hatirlatma(self.olay('s4', 'Read', file_path='~/eksik-bilgi-yok/a.md'), '--klasor', f'{ev}/eksik-bilgi-yok'))

    def test_hook_stores_neither_the_search_nor_the_session_id(self):
        self.hatirlatma(self.olay('oturum-kimligi'))
        ad, = self.dosyalar()
        self.assertRegex(ad, r'^oturum-[0-9a-f]{32}$')
        self.assertEqual((self.kayit / ad).read_bytes(), b'')

    def test_suggested_command_really_records(self):
        metin = self.hatirlatma(self.olay())
        yollar = re.findall(r'"([^"<]+)"', metin)
        self.assertEqual([Path(y) for y in yollar], [BETIK.resolve(), self.kayit])
        s = subprocess.run([sys.executable, yollar[0], 'yaz', '--kayit', yollar[1], '--sonuc', 'yok', 'Fatura adresi ne?'],
                           capture_output=True, env=inherited_env(), timeout=60)
        self.assertEqual(s.returncode, 0, s.stderr)
        self.assertIn('Fatura adresi ne?', self.tamam('liste'))

    def test_same_question_is_one_row_and_most_wanted_comes_first(self):
        self.tamam('yaz', 'Sunum boyutu?', '--sonuc', 'kismen')
        for soru in ('IBAN hangi İSİMDE?', 'ıban  hangi isimde', 'iban hangi isimde!'):
            self.tamam('yaz', soru)
        satirlar = self.tamam('liste').splitlines()
        self.assertEqual(len(satirlar), 3)
        self.assertIn('2 soru', satirlar[0])
        self.assertRegex(satirlar[1], r'(?i)iban.*\[yok, 3 kez, son \d{4}-\d\d-\d\d\]$')
        self.assertRegex(satirlar[2], r'Sunum boyutu\?  \[yarım, 1 kez')

    def test_close_removes_only_that_question_and_it_can_return(self):
        self.tamam('yaz', 'Bir?')
        self.tamam('yaz', 'bir')
        self.tamam('yaz', 'İki?')
        kim = re.search(r'- (\w{8})  \S*[Bb]ir', self.tamam('liste'))[1]
        self.assertIn('2 kayıt', self.tamam('kapat', kim))
        self.assertNotRegex(self.tamam('liste'), '(?i)bir')
        self.assertIn('İki?', self.tamam('liste'))
        self.ret('kayıt yok', 'kapat', kim)
        self.tamam('yaz', 'Bir?')
        self.assertIn(kim, self.tamam('liste'))

    def test_foreign_files_are_never_touched(self):
        self.kayit.mkdir()
        for ad in ('notlarim.json', '00000000-x.json', 'oturum-x'):
            (self.kayit / ad).write_text('benim', encoding='utf-8')
            os.utime(self.kayit / ad, (1, 1))
        self.hatirlatma(self.olay())
        self.ret('kayıt yok', 'kapat', '00000000')
        self.assertIn('eksik bilgi yok', self.tamam('liste'))
        self.assertLessEqual({'notlarim.json', '00000000-x.json', 'oturum-x'}, set(self.dosyalar()))

    def test_stale_session_marks_are_cleaned_but_questions_stay(self):
        self.tamam('yaz', 'Eski soru')
        self.hatirlatma(self.olay('eski'))
        dun = time.time() - 25 * 3600
        for p in self.kayit.iterdir():
            os.utime(p, (dun, dun))
        self.hatirlatma(self.olay('yeni'))
        self.assertEqual(sum(ad.startswith('oturum-') for ad in self.dosyalar()), 1)
        self.assertIn('Eski soru', self.tamam('liste'))
        self.assertTrue(self.hatirlatma(self.olay('eski')))

    def test_a_session_longer_than_a_day_is_not_reminded_again(self):
        self.hatirlatma(self.olay())
        isaret, = self.kayit.iterdir()
        os.utime(isaret, (time.time() - 25 * 3600,) * 2)
        self.assertEqual(self.hatirlatma(self.olay()), '')

    def test_bad_questions_are_refused_and_leave_nothing(self):
        for soru in ('', ' \n ', '?!', '<ne arıyordun, kısa bir soru>'):
            self.ret('boş ya da şablon', 'yaz', soru)
        self.ret('200', 'yaz', 'a ' * 101)
        for soru in ('parola: abc', 'API key=xyz nerede', 'sk-' + 'a1' * 10 + ' kimin', 'ghp_' + 'Ab1' * 8, 'eyJ' + 'hbGciOi' * 3,
                     'şu ne ' + 'a1b2' * 10):
            self.ret('gizli değere', 'yaz', soru)
        self.assertEqual(self.dosyalar(), [])

    def test_ordinary_questions_are_not_mistaken_for_secrets_or_templates(self):
        for soru in ('Wi-Fi parolası hangi notta?', 'docs/v3/2026-musteri-sozlesme-taslagi notu nerede?',
                     '2026-sonbahar-pazarlama-kampanyasi-butcesi nerede?', '2026_musteri_sozlesme_taslagi_son_v2.md nerede?', 'Fiyat > 100 ve süre < 5 gün sınırı hangi notta?',
                     'List<String> yerine ne kullanılıyor?', 'a<b'):
            self.tamam('yaz', soru)
            self.assertIn(soru, self.tamam('liste'))

    def test_question_is_one_printable_line(self):
        self.tamam('yaz', 'bir\niki\x1b[31m\tüç')
        self.assertIn('bir iki [31m üç', self.tamam('liste'))

    def test_full_store_refuses_and_says_so(self):
        self.kayit.mkdir()
        for i in range(500):
            (self.kayit / f'{i:08x}-{i:016x}.json').write_text('{}', encoding='utf-8')
        self.ret('500 kayıt birikti', 'yaz', 'Sığar mı?')
        self.assertEqual(len(self.dosyalar()), 500)

    def test_broken_record_does_not_hide_the_others(self):
        self.tamam('yaz', 'Sağlam')
        for i, veri in enumerate(('{', '[]', '{"soru": "x"}',
                                  '{"soru": "x", "sonuc": "yok", "an": 1e30}')):
            (self.kayit / f'{i:08x}-{i:016x}.json').write_text(veri, encoding='utf-8')
        cikti = self.tamam('liste')
        self.assertIn('Sağlam', cikti)
        self.assertIn('4 kayıt okunamadı', cikti)

    def test_parallel_writers_lose_nothing(self):
        surecler = [subprocess.Popen([sys.executable, str(BETIK), 'yaz', '--kayit', str(self.kayit), 'Aynı soru'],
                                     stdout=subprocess.DEVNULL, env=inherited_env()) for _ in range(6)]
        self.assertEqual([p.wait(60) for p in surecler], [0] * 6)
        self.assertIn('6 kez', self.tamam('liste'))

    def test_parallel_hooks_of_one_session_remind_once(self):
        olay = json.dumps(self.olay()).encode('utf-8')
        surecler = [subprocess.Popen([sys.executable, str(BETIK), 'kanca', '--kayit', str(self.kayit)], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=inherited_env()) for _ in range(6)]
        for p in surecler:
            p.stdin.write(olay)
            p.stdin.close()
            p.stdin = None
        sonuc = [p.communicate(timeout=60) for p in surecler]
        self.assertEqual([(p.returncode, hata) for p, (_, hata) in zip(surecler, sonuc)], [(0, b'')] * 6)
        self.assertEqual(sum(bool(cikti) for cikti, _ in sonuc), 1)

    def test_hook_failures_never_block(self):
        """Çıkış 2 istemcide engel demektir; hiçbir arıza onu döndürmez."""
        self.ret('eksik-bilgi', 'kanca', girdi=b'{bozuk')
        self.ret('eksik-bilgi', 'kanca', girdi=b'[]')
        self.ret('session_id', 'kanca', girdi={**self.olay(), 'session_id': None})
        self.ret('tam yol', 'kanca', '--klasor', 'goreli', girdi=self.olay())
        self.ret('usage', 'kanca', '--yok', girdi=self.olay())
        self.assertEqual(self.tamam('kanca', girdi={**self.olay(), 'tool_input': None}), '')
        self.kayit.write_text('klasör değil', encoding='utf-8')
        self.ret('eksik-bilgi', 'kanca', girdi=self.olay())
        self.kayit = Path('goreli')
        self.ret('tam yol', 'liste')

    def test_hook_output_is_ascii_json(self):
        self.tamam('kanca', girdi=self.olay()).encode('ascii')


if __name__ == '__main__':
    unittest.main()
