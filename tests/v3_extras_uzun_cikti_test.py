"""Uzun çıktı (extras/uzun-cikti): uzun Bash çıktısı dosyaya yazılır, ajana başı, sonu ve hata satırları gider.

Kanca gerçek bir süreç olarak, sentetik olaylarla ve geçici klasörde çalıştırılır.
"""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_package_helpers import inherited_env  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
KISALT = ROOT / 'extras/uzun-cikti/kisalt.py'
UZUN = ''.join(f'satır {n} derleniyor\n' for n in range(1000))  # 12.000 karakterin üstünde, hatasız


def yanit(stdout, **ek):
    return {'stdout': stdout, 'stderr': '', 'interrupted': False, 'isImage': False, 'noOutputExpected': False, **ek}


class UzunCikti(unittest.TestCase):
    def setUp(self):
        gecici = tempfile.TemporaryDirectory()
        self.addCleanup(gecici.cleanup)
        self.ev = Path(gecici.name).resolve()
        self.env = inherited_env()
        self.env.update(HOME=str(self.ev), USERPROFILE=str(self.ev), LOCALAPPDATA=str(self.ev / 'onbellek'),
                        XDG_CACHE_HOME=str(self.ev / 'onbellek'), CLAUDE_CONFIG_DIR=str(self.ev / 'claude'))
        taban = self.ev / ('Library/Caches' if sys.platform == 'darwin' else 'onbellek')
        self.klasor = taban / 'beyin-uzun-cikti'
        self.ayar = self.ev / 'claude/settings.json'

    def calistir(self, *arg, girdi=b''):
        return subprocess.run([sys.executable, str(KISALT), *arg], input=girdi, capture_output=True, env=self.env, timeout=60)

    def kanca(self, tool_response, komut='make', arac='Bash'):
        """Ajanın göreceği stdout; kanca çıktıya dokunmadıysa None."""
        olay = {'hook_event_name': 'PostToolUse', 'tool_name': arac, 'tool_input': {'command': komut}, 'tool_response': tool_response}
        s = self.calistir(girdi=json.dumps(olay, ensure_ascii=False).encode())
        self.sonuc = s
        self.assertIn(s.returncode, (0, 1), s.stderr)  # 2, ajana hata olarak gösterilirdi
        if not s.stdout.strip():
            return None
        ozel = json.loads(s.stdout)['hookSpecificOutput']
        self.assertEqual(ozel['hookEventName'], 'PostToolUse')
        self.yeni = ozel['updatedToolOutput']
        return self.yeni['stdout']

    def dosyalar(self):
        return sorted(self.klasor.iterdir()) if self.klasor.exists() else []

    def test_long_output_is_saved_whole_and_shortened_visibly(self):
        gorunen = self.kanca(yanit(UZUN, stderr='uyarı', bashEditDiff={'files': []}))
        dosya, = self.dosyalar()
        self.assertEqual(dosya.read_bytes(), UZUN.encode())
        self.assertLess(len(gorunen), 7000)
        self.assertIn(dosya.as_posix(), gorunen.splitlines()[0])
        self.assertIn('KISALTILDI', gorunen.splitlines()[0])
        self.assertIn('satır 0 derleniyor\n', gorunen)
        self.assertTrue(gorunen.endswith('satır 999 derleniyor\n'))
        govde = gorunen.split('\n', 1)[1]
        cikan = int(re.search(r'\[\.\.\. (\d+) karakter çıkarıldı', govde).group(1))
        kalan = ''.join(s for s in govde.splitlines(True) if s.startswith('satır'))
        self.assertEqual(cikan + len(kalan), len(UZUN))  # söylenen sayı doğru
        self.assertEqual({k: v for k, v in self.yeni.items() if k != 'stdout'},
                         {k: v for k, v in yanit('', stderr='uyarı', bashEditDiff={'files': []}).items() if k != 'stdout'})

    def test_everything_else_passes_unchanged(self):
        for ad, durum in {
            'kısa': (yanit('a' * 12000),),
            'istemci zaten kaydetti': (yanit(UZUN, persistedOutputPath='/x', persistedOutputSize=99999),),
            'yarıda kesildi': (yanit(UZUN, interrupted=True),),
            'görsel': (yanit(UZUN, isImage=True),),
            'hata metni': ('Exit code 1\n' + UZUN,),
            'başka araç': (yanit(UZUN), 'make', 'Monitor'),
            'kayıtlı dosyayı açıyor': (yanit(UZUN), f'cat {self.klasor}/cikti-1.txt'),
        }.items():
            with self.subTest(ad):
                self.assertIsNone(self.kanca(*durum))
                self.assertEqual(self.sonuc.returncode, 0, self.sonuc.stderr)
                self.assertEqual(self.dosyalar(), [])

    def test_event_with_a_powershell_bom_is_read(self):
        olay = {'tool_name': 'Bash', 'tool_input': {'command': 'make'}, 'tool_response': yanit(UZUN)}
        s = self.calistir(girdi=b'\xef\xbb\xbf' + json.dumps(olay).encode())
        self.assertIn(b'KISALTILDI', s.stdout, s.stderr)

    def test_error_lines_in_the_middle_stay_visible(self):
        for hata in ('src/a.c:3: error: x', 'Traceback (most recent call last):', 'ValueError: x', '2 FAILED', 'npm ERR! x',
                     'npm \x1b[31mERR!\x1b[39m x', '\x1b[31mHata\x1b[0m: yazılamadı',
                     'bash: foo: command not found', 'HATA: yazılamadı', 'İŞLEM BAŞARISIZ', 'Killed', 'thread main panicked'):
            with self.subTest(hata):
                gorunen = self.kanca(yanit(UZUN[:9000] + '\n' + hata + '\nsonraki satır\n' + UZUN[9000:]))
                self.assertIn(hata, gorunen)
                self.assertIn('sonraki satır', gorunen)

    def test_too_many_error_lines_leave_the_output_alone(self):
        self.assertIsNone(self.kanca(yanit(''.join(f'error {n}: bozuk dosya\n' for n in range(1000)))))
        self.assertEqual(self.dosyalar(), [])

    def test_error_word_split_by_the_cut_of_one_long_line_is_found(self):
        for yer in (3997, 20000 - 2003):  # sözcük tam kesim yerine denk gelir
            satir = 'x' * yer + ' error ' + 'y' * (20000 - yer - 7)
            gorunen = self.kanca(yanit(satir))
            self.assertTrue(gorunen is None or ' error ' in gorunen)
        self.assertLess(len(self.kanca(yanit('x' * 20000))), 7000)

    @unittest.skipIf(os.name == 'nt', 'POSIX izinleri')
    def test_saved_files_are_private(self):
        self.klasor.mkdir(parents=True, mode=0o755)
        self.klasor.chmod(0o755)
        self.kanca(yanit(UZUN))
        self.assertEqual(stat.S_IMODE(self.klasor.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.dosyalar()[0].stat().st_mode), 0o600)

    def test_old_files_go_after_three_days_even_on_a_short_command(self):
        self.klasor.mkdir(parents=True)
        eski, yeni, baska = (self.klasor / ad for ad in ('cikti-1.txt', 'cikti-2.txt', 'benim.txt'))
        for dosya, gun in ((eski, 3.1), (yeni, 2.9), (baska, 30)):
            dosya.write_text('x')
            os.utime(dosya, (time.time() - gun * 86400,) * 2)
        self.assertIsNone(self.kanca(yanit('kısa')))
        self.assertEqual(self.dosyalar(), [baska, yeni])

    def test_total_size_is_limited_oldest_first(self):
        self.klasor.mkdir(parents=True)
        for n in range(3):
            dosya = self.klasor / f'cikti-{n}.txt'
            with dosya.open('wb') as f:
                f.truncate(20_000_000)
            os.utime(dosya, (time.time() - 1000 + n,) * 2)
        self.assertIsNotNone(self.kanca(yanit(UZUN)))
        self.assertLessEqual(sum(d.stat().st_size for d in self.dosyalar()), 50_000_000)
        self.assertNotIn('cikti-0.txt', [d.name for d in self.dosyalar()])
        self.assertIn('cikti-2.txt', [d.name for d in self.dosyalar()])

    def test_failed_save_passes_the_output_through(self):
        self.klasor.parent.mkdir(parents=True)
        self.klasor.write_text('klasör değil', encoding='utf-8')
        self.assertIsNone(self.kanca(yanit(UZUN)))
        self.assertEqual(self.sonuc.returncode, 1)
        self.assertIn('uzun-cikti', self.sonuc.stderr.decode())
        self.assertEqual(self.calistir(girdi=b'{bozuk').returncode, 1)

    def test_linked_folder_and_vault_are_refused(self):
        self.klasor.parent.mkdir(parents=True)
        (self.ev / '.beyin-runtime.json').write_text('{}')
        self.assertIsNone(self.kanca(yanit(UZUN)))
        self.assertEqual(self.sonuc.returncode, 1)
        (self.ev / '.beyin-runtime.json').unlink()
        hedef = self.ev / 'baska'
        hedef.mkdir()
        try:
            self.klasor.symlink_to(hedef, target_is_directory=True)
        except OSError:
            self.skipTest('sembolik bağlantı kurulamıyor')
        self.assertIsNone(self.kanca(yanit(UZUN)))
        self.assertEqual(list(hedef.iterdir()), [])

    def test_vault_root_folder_itself_is_refused(self):
        self.klasor.mkdir(parents=True)
        (self.klasor / '.beyin-runtime.json').write_text('{}', encoding='utf-8')
        self.assertIsNone(self.kanca(yanit(UZUN)))
        self.assertEqual(self.sonuc.returncode, 1)
        self.assertEqual([d.name for d in self.dosyalar()], ['.beyin-runtime.json'])

    @unittest.skipUnless(os.name == 'nt', 'Windows junction')
    def test_windows_junction_folder_is_refused_for_cleanup_and_save(self):
        self.klasor.parent.mkdir(parents=True)
        hedef = self.ev / 'hedef'
        hedef.mkdir()
        eski = hedef / 'cikti-1.txt'
        eski.write_text('eski', encoding='utf-8')
        os.utime(eski, (time.time() - 4 * 86400,) * 2)
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(self.klasor), str(hedef)], check=True, capture_output=True)
        self.assertIsNone(self.kanca(yanit(UZUN)))
        self.assertEqual(self.sonuc.returncode, 1)
        self.assertTrue(eski.exists())
        self.assertEqual([p.name for p in hedef.iterdir()], ['cikti-1.txt'])
        self.assertEqual(self.calistir('kaldir').returncode, 0)
        self.assertTrue(eski.exists())

    def test_remove_does_not_claim_to_have_emptied_a_linked_folder(self):
        self.klasor.parent.mkdir(parents=True)
        hedef = self.ev / 'hedef'
        hedef.mkdir()
        (hedef / 'cikti-1.txt').write_text('eski', encoding='utf-8')
        if os.name == 'nt':
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(self.klasor), str(hedef)], check=True, capture_output=True)
        else:
            self.klasor.symlink_to(hedef, target_is_directory=True)
        self.calistir('kur')
        s = self.calistir('kaldir')
        self.assertEqual(s.returncode, 0)
        self.assertEqual(json.loads(self.ayar.read_text(encoding='utf-8')), {})
        self.assertTrue((hedef / 'cikti-1.txt').exists())
        self.assertIn('silinmedi', s.stdout.decode('utf-8'))
        self.assertNotIn('çıktılar silindi', s.stdout.decode('utf-8'))

    def test_install_and_remove_keep_the_users_settings(self):
        self.ayar.parent.mkdir()
        once = {'model': 'x', 'hooks': {'PostToolUse': [{'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'benim'}]}]}}
        self.ayar.write_text(json.dumps(once), encoding='utf-8-sig')
        for _ in range(2):  # ikinci kurulum ikinci bir kanca eklemez
            self.assertEqual(self.calistir('kur').returncode, 0)
        gruplar = json.loads(self.ayar.read_text(encoding='utf-8'))['hooks']['PostToolUse']
        self.assertEqual(gruplar[0], once['hooks']['PostToolUse'][0])
        self.assertEqual(len(gruplar), 2)
        self.assertEqual(gruplar[1]['matcher'], 'Bash')
        komut = gruplar[1]['hooks'][0]['command']
        olay = json.dumps({'tool_name': 'Bash', 'tool_input': {}, 'tool_response': yanit(UZUN)}).encode()
        s = subprocess.run(komut, shell=True, input=olay, capture_output=True, env=self.env, timeout=60)
        self.assertIn(b'updatedToolOutput', s.stdout, s.stderr)
        (self.klasor / 'benim.txt').write_text('x')
        ayar = json.loads(self.ayar.read_text(encoding='utf-8'))
        ayar['hooks']['PostToolUse'][0]['hooks'].append(ayar['hooks']['PostToolUse'].pop()['hooks'][0])  # aynı gruba taşınmış
        self.ayar.write_text(json.dumps(ayar), encoding='utf-8')
        self.assertEqual(self.calistir('kaldir').returncode, 0)
        self.assertEqual(json.loads(self.ayar.read_text(encoding='utf-8')), once)
        bicim = self.ayar.read_bytes() + b'  \n'
        self.ayar.write_bytes(bicim)
        self.assertEqual(self.calistir('kaldir').returncode, 0)  # kurulu değilse dosyaya dokunmaz
        self.assertEqual(self.ayar.read_bytes(), bicim)
        self.assertEqual([d.name for d in self.dosyalar()], ['benim.txt'])

    def test_install_creates_and_remove_empties_a_missing_settings_file(self):
        self.assertEqual(self.calistir('kaldir').returncode, 0)
        self.assertFalse(self.ayar.exists())
        self.calistir('kur')
        self.calistir('kaldir')
        self.assertEqual(json.loads(self.ayar.read_text(encoding='utf-8')), {})

    def test_unreadable_settings_are_left_alone(self):
        self.ayar.parent.mkdir()
        for bozuk in (b'{"a": 1,}', b'[]', b'{"hooks": []}', b'{"a": "g\xfcn"}', '{}'.encode('utf-16')):
            self.ayar.write_bytes(bozuk)
            s = self.calistir('kur')
            self.assertEqual(s.returncode, 1)
            self.assertIn(os.path.realpath(self.ayar), s.stderr.decode('utf-8'))  # hangi dosya olduğu yazar
            self.assertEqual(self.ayar.read_bytes(), bozuk)

    def test_unreadable_settings_name_the_file_and_the_next_step(self):
        self.ayar.parent.mkdir()
        for veri, neden in ((b'', 'boş.'), (b'{"a": 1,\n"gizli-metin', 'geçerli JSON değil (satır 2).'),
                            ('{"a": "gizli-metin ş"}'.encode('cp1254'), 'UTF-8 değil.'),
                            (b'["gizli-metin"]', 'beklenen biçimde değil.'),
                            (b'{"hooks": {"PostToolUse": [{"a": "gizli-metin"}]}}', 'beklenen biçimde değil.'),
                            (b'{"a":' * 60000 + b'1' + b'}' * 60000, 'çok derin'), (None, 'klasör.')):
            with self.subTest(neden):
                if veri is None:
                    self.ayar.unlink()
                    self.ayar.mkdir()
                else:
                    self.ayar.write_bytes(veri)
                sonuc = self.calistir('kur')
                hata = sonuc.stderr.decode('utf-8')
                self.assertEqual(sonuc.returncode, 1)
                self.assertIn(f'{self.ayar} ', hata)
                self.assertIn(neden, hata)
                self.assertNotIn('gizli-metin', hata)
                if veri is not None:
                    self.assertEqual(self.ayar.read_bytes(), veri)


if __name__ == '__main__':
    unittest.main()
