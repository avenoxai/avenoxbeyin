"""Repo nabzı (extras/repo-nabzi): gerçek Git depoları geçici klasörde kurulur, betik ayrı süreçte çalışır."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_package_helpers import inherited_env  # noqa: E402

NABIZ = Path(__file__).resolve().parents[1] / 'extras/repo-nabzi/nabiz.py'


def icerik(kok):
    return {str(p.relative_to(kok)): (p.stat().st_mtime_ns, p.read_bytes()) for p in sorted(kok.rglob('*')) if p.is_file()}


@unittest.skipUnless(shutil.which('git'), 'git yok')
class RepoNabzi(unittest.TestCase):
    def setUp(self):
        gecici = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(gecici.cleanup)
        self.ust = Path(gecici.name).resolve()
        self.kok = self.ust / 'projeler'
        self.kok.mkdir()
        self.env = {k: v for k, v in inherited_env().items() if not k.startswith('GIT_')}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', HOME=str(self.ust), USERPROFILE=str(self.ust))

    def git(self, yol, *arg):
        return subprocess.run(['git', '-c', 'user.name=Deneme', '-c', 'user.email=deneme@example.com', '-C', str(yol), *arg],
                              check=True, capture_output=True, text=True, encoding='utf-8', env=self.env, timeout=60).stdout.strip()

    def depo(self, ad, uzak=True):
        yol = self.kok / ad
        yol.mkdir(parents=True)
        self.git(yol, 'init', '-q', '-b', 'main')
        self.commit(yol, 'ilk')
        if uzak:
            sunucu = self.ust / 'uzak' / f'{ad.replace("/", "-")}.git'
            sunucu.mkdir(parents=True)
            self.git(sunucu, 'init', '-q', '--bare', '-b', 'main')
            self.git(yol, 'remote', 'add', 'origin', str(sunucu))
            self.git(yol, 'push', '-q', '-u', 'origin', 'main')
        return yol

    def commit(self, yol, ad):
        (yol / f'{ad}.txt').write_text(ad, encoding='utf-8')
        self.git(yol, 'add', '-A')
        self.git(yol, 'commit', '-q', '-m', f'GIZLI-MESAJ {ad}')

    def calistir(self, *arg, kod=0, env=None):
        s = subprocess.run([sys.executable, str(NABIZ), *map(str, arg)], capture_output=True, text=True, encoding='utf-8',
                           env={**self.env, **(env or {})}, timeout=120)
        self.assertEqual(s.returncode, kod, s.stderr)
        return s

    def oku(self, *arg, **k):
        return {r['depo']: r for r in json.loads(self.calistir(*(arg or [self.kok]), '--json', **k).stdout)['depolar']}

    def test_clean_pushed_repo_has_no_open_work(self):
        self.depo('temiz')
        metin = self.calistir(self.kok).stdout
        self.assertIn('1 depo tarandı, 0 tanesinde açık iş var', metin)
        self.assertNotIn('## Açık iş', metin)
        self.assertIn('**temiz**: 1 commit', metin)

    def test_each_kind_of_unfinished_work_is_counted(self):
        yol = self.depo('site')
        self.git(yol, 'switch', '-q', '-c', 'deneme/yerel')
        self.commit(yol, 'yerel')
        self.git(yol, 'switch', '-q', 'main')
        self.commit(yol, 'ikinci')
        (yol / 'ilk.txt').write_text('saklanan', encoding='utf-8')
        self.git(yol, 'stash')
        (yol / 'ilk.txt').write_text('değişti', encoding='utf-8')
        (yol / 'yeni.txt').write_text('yeni', encoding='utf-8')
        r = self.oku()['site']
        self.assertEqual((r['dal'], r['degisen'], r['izlenmeyen'], r['stash']), ('main', 1, 1, 1))
        self.assertEqual(r['itilmemis'], {'main': 1})
        self.assertEqual(r['uzaksiz_dallar'], ['deneme/yerel'])
        metin = self.calistir(self.kok).stdout
        self.assertIn('itilmemiş commit: `main` 1', metin)
        self.assertIn('yalnız bu bilgisayardaki dal: `deneme/yerel`', metin)

    def test_branch_whose_commits_are_already_pushed_is_not_reported(self):
        yol = self.depo('dal')
        self.git(yol, 'branch', 'ayni-commit')
        self.assertEqual(self.oku()['dal']['uzaksiz_dallar'], [])

    def test_branch_whose_remote_was_deleted_is_checked_by_its_commits(self):
        yol = self.depo('silinen')
        self.git(yol, 'switch', '-q', '-c', 'is')
        self.commit(yol, 'is')
        self.git(yol, 'push', '-q', '-u', 'origin', 'is')
        self.assertEqual(self.oku()['silinen']['uzaksiz_dallar'], [])
        self.git(yol, 'push', '-q', 'origin', '--delete', 'is')
        self.assertEqual(self.oku()['silinen']['uzaksiz_dallar'], ['is'])

    def test_repo_without_remote_or_commits(self):
        self.depo('yerel', uzak=False)
        bos = self.kok / 'bos'
        bos.mkdir()
        self.git(bos, 'init', '-q', '-b', 'main')
        r = self.oku()
        self.assertTrue(r['yerel']['uzak_yok'])
        self.assertEqual((r['bos']['hata'], r['bos']['son_commit']), (None, None))

    def test_unfinished_merge_is_named(self):
        yol = self.depo('birlesen')
        self.git(yol, 'switch', '-q', '-c', 'yan')
        (yol / 'ilk.txt').write_text('yan', encoding='utf-8')
        self.git(yol, 'commit', '-qam', 'yan')
        self.git(yol, 'switch', '-q', 'main')
        (yol / 'ilk.txt').write_text('ana', encoding='utf-8')
        self.git(yol, 'commit', '-qam', 'ana')
        with self.assertRaises(subprocess.CalledProcessError):
            self.git(yol, 'merge', 'yan')
        self.assertEqual(self.oku()['birlesen']['yarim'], 'birleştirme')

    def test_worktree_shares_branches_with_its_main_repo(self):
        yol = self.depo('ana')
        self.commit(yol, 'ikinci')
        ek = self.kok / 'ana-ek'
        self.git(yol, 'worktree', 'add', '-q', '-b', 'ek', str(ek))
        (ek / 'ilk.txt').write_text('ek', encoding='utf-8')
        r = self.oku()
        self.assertEqual(r['ana']['itilmemis'], {'main': 1})
        self.assertEqual((r['ana-ek']['itilmemis'], r['ana-ek']['uzaksiz_dallar'], r['ana-ek']['degisen']), ({}, [], 1))
        yalniz = self.oku(ek)['ana-ek']  # ana depo taranmadıysa bilgi kaybolmaz
        self.assertEqual(yalniz['itilmemis'], {'main': 1})

    def test_scan_writes_nothing_and_shows_no_content(self):
        yol = self.depo('sessiz')
        self.git(yol, 'remote', 'set-url', 'origin', 'https://kullanici:GIZLI-ANAHTAR@example.com/x.git')
        (yol / 'GIZLI-DOSYA.txt').write_text('x', encoding='utf-8')
        os.utime(yol / 'ilk.txt', (1, 1))  # index'teki zaman eskidi: `git status` normalde index'i yeniler
        once = icerik(self.kok)
        ciktilar = self.calistir(self.kok).stdout + self.calistir(self.kok, '--json').stdout
        self.assertEqual(icerik(self.kok), once)
        self.assertNotIn('GIZLI', ciktilar)

    def test_configured_fsmonitor_program_is_not_run(self):
        yol = self.depo('izleyen')
        iz = self.ust / 'calisti'
        betik = self.ust / 'izle.sh'
        betik.write_text(f'#!/bin/sh\necho x > "{iz.as_posix()}"\n', encoding='utf-8', newline='\n')
        betik.chmod(0o755)
        self.git(yol, 'config', 'core.fsmonitor', betik.as_posix())
        self.git(yol, 'status')
        self.assertTrue(iz.exists(), 'örnek depo fsmonitor programını hiç çalıştırmıyor')
        iz.unlink()
        self.oku()
        self.assertFalse(iz.exists())

    def test_inherited_git_dir_does_not_redirect_the_scan(self):
        self.depo('hedef')
        yabanci = self.depo('yabanci')
        self.commit(yabanci, 'fazla')
        r = self.oku(self.kok / 'hedef', env={'GIT_DIR': str(yabanci / '.git'), 'GIT_WORK_TREE': str(yabanci)})
        self.assertEqual(r['hedef']['itilmemis'], {})

    def test_depth_links_and_nested_repos(self):
        dis = self.depo('dis')
        self.git(dis, 'init', '-q', str(dis / 'ic'))
        self.depo('grup/alt')
        self.depo('grup/daha/derin')
        self.assertEqual(set(self.oku()), {'dis', 'alt'})
        self.assertEqual(set(self.oku(self.kok, '--derinlik', 3)), {'dis', 'alt', 'derin'})
        self.assertEqual(set(self.oku(self.kok, dis)), {'dis', 'alt'})
        try:
            (self.ust / 'baglar').mkdir()
            (self.ust / 'baglar/kopya').symlink_to(dis, target_is_directory=True)
        except OSError:
            return  # Windows'ta sembolik bağlantı izni olmayabilir
        self.assertEqual(self.oku(self.ust / 'baglar'), {})

    def test_missing_folder_is_reported_but_others_are_scanned(self):
        self.depo('var')
        s = self.calistir(self.kok, self.ust / 'yok', '--json', kod=1)
        self.assertEqual([r['depo'] for r in json.loads(s.stdout)['depolar']], ['var'])
        self.assertIn('klasör yok', s.stderr)

    def test_unreadable_repo_is_named(self):
        self.depo('saglam')
        (self.kok / 'bozuk').mkdir()
        (self.kok / 'bozuk/.git').write_text('gitdir: /olmayan/yer\n', encoding='utf-8')
        metin = self.calistir(self.kok).stdout
        self.assertIn('**bozuk**: okunamadı', metin)
        self.assertIn('2 depo tarandı', metin)

    @unittest.skipIf(os.name == 'nt', 'Windows bu adı kabul etmez')
    def test_folder_name_cannot_add_a_line(self):
        self.depo('kotu\n## Sahte başlık', uzak=False)
        self.assertNotIn('\n## Sahte', self.calistir(self.kok).stdout)


if __name__ == '__main__':
    unittest.main()
