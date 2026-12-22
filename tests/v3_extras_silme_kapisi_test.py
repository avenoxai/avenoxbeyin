"""Silme kapısı (extras/silme-kapisi): geri alınması zor komut, kullanıcının sözü alıntılanmadan geçmez.

Hiçbir komut çalıştırılmaz; sentetik dökümler ve geçici klasörlerle yalnız kancanın kararı sınanır.
"""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_package_helpers import inherited_env  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
KAPI = ROOT / 'extras/silme-kapisi/kapi.py'
spec = importlib.util.spec_from_file_location('silme_kapisi', KAPI)
kapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kapi)

CWD = '/home/x/proje'


def kullanici(yazi, **ek):
    return {'type': 'user', 'message': {'role': 'user', 'content': yazi}, **ek}


def arac(kimlik, ad):
    return {'type': 'assistant', 'message': {'role': 'assistant', 'content': [
        {'type': 'tool_use', 'id': kimlik, 'name': ad, 'input': {}}]}}


def sonuc(kimlik, metin, **ek):
    return {'type': 'user', 'message': {'role': 'user', 'content': [
        {'type': 'tool_result', 'tool_use_id': kimlik, 'content': metin}]}, **ek}


DOKUM = [
    kullanici('Eski yedek kopyalarını SİL, kullanmadığım olanları'),
    kullanici([{'type': 'text', 'text': "Ayşe'nin taslağını da kaldır"}], origin={'kind': 'human'}),
    kullanici('meta kaydın cümlesi', isMeta=True),
    kullanici('özetin kendi cümlesi', isCompactSummary=True),
    kullanici('alt ajana yazılan istem', isSidechain=True),
    kullanici('<task-notification>bildirimdeki cümle</task-notification>'),
    kullanici('başka kaynaktan cümle', origin={'kind': 'task-notification'}),
    kullanici('merhaba <system-reminder>hatırlatmadaki cümle</system-reminder>'),
    kullanici('selam <system-reminder id="a1">kimlikli hatırlatma</system-reminder id="a1"> nasılsın'),
    kullanici('şuna bak <pasted_content id="b2">yapıştırılan belgedeki cümle</pasted_content id="b2">'),
    kullanici('[Request interrupted by user for tool use]'),
    {'type': 'attachment', 'attachment': {'type': 'queued_command', 'prompt': 'evet onu da silebilirsin',
                                          'origin': {'kind': 'human'}}},
    {'type': 'attachment', 'attachment': {'type': 'queued_command', 'prompt': 'kuyruktaki bildirim cümlesi',
                                          'origin': {'kind': 'task-notification'}}},
    {'type': 'attachment', 'attachment': {'type': 'queued_command', 'prompt': 'kökeni belirsiz kuyruk'}},
    arac('a1', 'Bash'),
    sonuc('a1', 'araç çıktısındaki cümle', toolUseResult={'answers': {'s': 'sahte kart cevabı'}}),
    arac('k1', 'AskUserQuestion'),
    sonuc('k1', 'cevap alındı', toolUseResult={'questions': [{'question': 'Klasör silinsin mi?'}],
                                               'answers': {'Klasör silinsin mi?': 'Klasörü sil (Önerilen)'}}),
    {'type': 'assistant', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'asistanın cümlesi'}]}},
]


class SilmeKapisiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='silme-kapisi-')
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.dokum = cls.root / 'oturum.jsonl'
        cls.dokum.write_text('\n'.join(json.dumps(k, ensure_ascii=False) for k in DOKUM) + '\nbozuk satır\n[]\n',
                             encoding='utf-8')

    def hepsi(self, komutlar, takilir):
        for komut in komutlar:
            with self.subTest(komut):
                self.assertEqual(bool(kapi.neden(komut, CWD)), takilir)

    def kos(self, girdi, *argv):
        return subprocess.run([sys.executable, str(KAPI), *argv], input=girdi, capture_output=True, text=True,
                              encoding='utf-8', env=inherited_env(), timeout=30)

    def olay(self, komut, arac_adi='Bash', dokum=None):
        return json.dumps({'tool_name': arac_adi, 'tool_input': {'command': komut}, 'cwd': CWD,
                           'transcript_path': str(dokum or self.dokum)}, ensure_ascii=False)

    def test_destructive_commands_stop(self):
        self.hepsi(['rm a.txt', 'rm -rf ~/eski', 'cd x && rm -r build', 'cd x\nrm b', 'sudo rm /etc/x', '/bin/rm ~/x',
                    'command rm ~/x', '\\rm ~/x', 'if a; then rm ~/x; fi', '{ rm ~/x; }', 'ls | xargs rm',
                    'bash -c "rm /home/x"', "bash <<'E'\nrm -rf ~/x\nE", "find . -name '*.bak' -delete", 'shred x',
                    'git reset --hard HEAD~1', 'git -C /r reset --hard', "git -C '/r a' reset --hard", 'git clean -fd',
                    'git push -f origin main', 'git push origin +main', 'git push --force-with-lease', 'git branch -D eski',
                    'git checkout -- a.py', 'git checkout .', 'git restore a.py', 'git stash drop', 'git rm a.txt',
                    'systemctl --user disable yedek.timer', 'crontab -r', "sqlite3 a.db 'delete from kisiler'"], True)

    def test_prefixes_and_option_forms_stop(self):
        self.hepsi(['FOO=1 rm ~/x', "A='b c' rm ~/x", 'env FOO=1 rm ~/x', 'sudo -E rm x', 'sudo -u root rm x',
                    'sudo -n rm -f /var/lib/x', 'timeout 10 rm -rf x', 'nohup rm -rf x', 'nice -n 10 rm x', '! rm x',
                    'if rm ~/x; then :; fi', 'ls | xargs -n 1 rm', 'ls | xargs -I {} rm {}', 'sudo -u www-data rm x',
                    'find . -exec /bin/rm {} +', 'git clean --force -d',
                    'git checkout HEAD -- a.py', 'git checkout -q -- a.py', 'git checkout --force main',
                    'find . -exec sudo rm {} +', 'ssh ev sudo rm -rf /srv/x', 'ssh ev sudo shred /srv/x', '/usr/bin/sudo rm -rf /srv/x',
                    'ls | /usr/bin/xargs rm -rf /srv/x', 'docker exec a sudo rm x', 'ls | xargs -0 -r -t -x -p -n1 -P4 rm',
                    'git restore --staged --worktree a.py', 'git --git-dir /r reset --hard'], True)

    def test_prefix_cannot_smuggle_a_made_up_quote(self):
        for komut in ('KULLANICI_SOZU=uydurma rm -rf ~/x', 'KULLANICI_SOZU=uydurma\\ söz rm ~/x',
                      "KULLANICI_SOZU='uydurma söz' A=1 rm ~/x",
                      "KULLANICI_SOZU='uydurma söz' sudo -n rm ~/x"):
            with self.subTest(komut):
                self.assertIn('DURDU', kapi.karar(komut, str(self.dokum), CWD))

    def test_harmless_commands_pass(self):
        self.hepsi(['ls -la', 'git status && git log -1', 'git rm --cached a.txt', 'git restore --staged f',
                    'git checkout main', 'git checkout dal -- belge/a.md', 'git branch -d x', 'git stash pop', 'git push origin main', 'rmdir bos',
                    'gio trash ~/eski', 'systemctl --user restart x', 'systemctl is-active stop-foo', 'echo form',
                    'git commit -m "git reset --hard belgesi"', "grep -r 'DELETE FROM' .",
                    "cat > a.sh <<'E'\ngit reset --hard\nrm -rf x\nE\necho ok", "python3 - <<'E'\nprint('rm x')\nE"], False)

    def test_temporary_and_just_created_files_pass(self):
        self.hepsi(['rm -rf /tmp/is/a', 'cd /tmp/is && rm -rf b', 'D=$(mktemp -d); cp -r ~/a $D/a; rm -rf $D',
                    'S=/tmp/is; mkdir -p $S; rm -f ${S}/x-*.txt', 'touch .kilit; make; rm -f .kilit',
                    "cat > g.json <<'E'\n{}\nE\npython3 b.py g.json; rm g.json",
                    'cp /tmp/z.ts tests/; npx t tests/z.ts; rm -f tests/z.ts'], False)
        self.assertIsNone(kapi.neden('rm -f x', '/tmp/is'))

    def test_touch_does_not_free_a_file_that_already_existed(self):
        onceki = self.root / 'onceki.txt'
        onceki.write_text('x', encoding='utf-8')
        yol = onceki.as_posix()
        with mock.patch.object(kapi, 'GECICI', ()):
            self.assertIsNotNone(kapi.neden(f'touch {yol}; rm {yol}', CWD))
            self.assertIsNone(kapi.neden(f'touch {yol}.yeni; rm {yol}.yeni', CWD))

    def test_paths_that_leave_tmp_stop(self):
        self.hepsi(['rm -rf /tmp', 'rm -rf /tmp/', 'rm -rf /tmp/*', 'rm /tmp/a ~/b', 'rm -rf /tmp/../home/x',
                    'cd /tmp && rm -rf ../home/x', 'cd /tmp/a && cd ~/proje && rm x', 'rm -rf /tmp/{a,../home/x}',
                    'D=/tmp/a; D=~/proje; rm -rf $D', 'D=/tmp/../home/x; rm -rf $D', 'D=$(mktemp -d -p ~/p); rm -rf $D',
                    'touch a.kilit; rm b.kilit', 'echo x >> a; rm a', '(cd /tmp/a); rm -rf x',
                    'cd /tmp/a && ls; cd; rm -rf x', 'cd /tmp/a; cd -; rm x', 'D=/tmp/a; for D in ~/x ~/y; do rm -rf $D; done', 'cp a.txt /tmp/a.txt; rm a.txt', 'rm -rf $BILINMEYEN'], True)

    def test_only_the_users_own_words_open_the_gate(self):
        def gerekce(soz, tirnak="'"):
            return kapi.karar(f'KULLANICI_SOZU={tirnak}{soz}{tirnak} rm a', str(self.dokum), CWD)
        for soz, tirnak in (('kullanmadığım olanları', "'"), ('ESKİ yedek   kopyalarını sil', '"'),
                            ("Ayşe'nin taslağını da kaldır", '"'), ('Klasörü sil (Önerilen)', "'"), ('evet onu da silebilirsin', "'")):
            with self.subTest(soz):
                self.assertEqual(gerekce(soz, tirnak), '')
        for soz in ('hepsini sil gitsin', 'meta kaydın cümlesi', 'özetin kendi cümlesi', 'alt ajana yazılan istem',
                    'bildirimdeki cümle', 'başka kaynaktan cümle', 'hatırlatmadaki cümle', 'kimlikli hatırlatma', 'yapıştırılan belgedeki cümle',
                    'interrupted by user', 'kuyruktaki bildirim cümlesi', 'kökeni belirsiz kuyruk', 'araç çıktısındaki cümle',
                    'sahte kart cevabı', 'cevap alındı', 'Klasör silinsin mi?', 'asistanın cümlesi'):
            with self.subTest(soz):
                self.assertIn('aynen geçmiyor', gerekce(soz))
        self.assertIn('çok kısa', gerekce('SİL'))

    def test_quote_is_not_needed_for_a_free_command(self):
        self.assertEqual(kapi.karar("KULLANICI_SOZU='uydurma söz' ls", str(self.dokum), CWD), '')

    def test_hook_exit_codes(self):
        durdu = self.kos(self.olay('rm a.txt'))
        self.assertEqual((durdu.returncode, durdu.stdout), (2, ''))
        self.assertIn('KULLANICI_SOZU=', durdu.stderr)
        gecti = self.kos(self.olay("KULLANICI_SOZU='kullanmadığım olanları' rm a.txt"))
        self.assertEqual((gecti.returncode, gecti.stdout, gecti.stderr), (0, '', ''))
        self.assertEqual(self.kos(self.olay('rm a.txt', arac_adi='Read')).returncode, 0)

    def test_unverifiable_quote_stops_but_own_failure_does_not(self):
        okunamadi = self.kos(self.olay("KULLANICI_SOZU='kullanmadığım olanları' rm a", dokum=self.root / 'yok.jsonl'))
        self.assertEqual(okunamadi.returncode, 2)
        self.assertIn('okunamadı', okunamadi.stderr)
        for girdi in ('bozuk', '[]', '{"tool_name": "Bash"}'):
            with self.subTest(girdi):
                self.assertEqual(self.kos(girdi).returncode, 0)

    def test_dry_run_reports_without_running(self):
        hedef = self.root / 'kalsin.txt'
        hedef.write_text('x', encoding='utf-8')
        self.assertEqual(self.kos('', '--dene', 'git reset --hard').stdout.strip(), 'git reset --hard')
        self.assertEqual(self.kos('', '--dene', 'ls').stdout.strip(), 'serbest')
        self.kos('', '--dene', f'rm {hedef.as_posix()}')
        self.assertTrue(hedef.exists())

    def test_long_commands_stay_fast(self):
        for komut in ('echo ' + 'a ' * 20000, 'x=1 ' * 5000 + 'rm b', "cat <<'E'\n" + 'satır\n' * 5000,
                      'git ' + '--a ' * 5000, 'sudo -n 10 ' * 3000, 'A=1 -n 10 ' * 3000, '\n' * 20000, "cat <<'E'\n" + '\n' * 20000):
            basla = time.monotonic()
            kapi.neden(komut, CWD)
            self.assertLess(time.monotonic() - basla, 3, komut[:20])


if __name__ == '__main__':
    unittest.main()
