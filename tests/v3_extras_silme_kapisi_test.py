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

# Aynı komut iki dizide denenir: gerçekten çalıştığı biçimlerin hepsi durmalı, yalnız yazı olarak geçtiği biçimlerin hepsi geçmeli.
SILMELER = ['rm -rf ~/x', 'rm b.txt', 'sudo rm -f /srv/x', 'git reset --hard HEAD~1', 'git clean -fd', 'git push --force', 'git branch -D a',
            'git checkout -- a.py', 'git stash drop', 'systemctl --user stop x.timer', 'crontab -r', 'shred -u a', 'find . -name a -delete',
            'sqlite3 a.db "DELETE FROM k"', 'git -C "/home/x/a b" reset --hard']
CALISAN = ['@', 'cd /tmp && cd "/home/x/a b" && @', 'ls\n@', 'ls || @', 'ls & @', 'if a; then @; fi', 'for f in a b; do @; done', '( @ )', '{ @; }',
           'X=$(@)', 'echo "$(@)"', 'echo a # not\n@', 'echo "it\'s"; @', "echo 'a \"b'; @", 'python3 a.py --note "yazı" ; @',
           'gh pr create --body "yazı" && @', 'git commit -m "yazı" && @', 'timeout 30 @', 'nohup @ &', '@ 2>&1 | tail -3', 'A=1 @', '@ # temizlik',
           'case a in a) @;; esac', 'f() { @; }; f', "cat > a.txt <<'E'\nmetin\nE\n@", "python3 - <<'E'\nprint(1)\nE\n@", "bash <<'E'\n@\nE",
           "ssh ev bash -s <<'E'\n@\nE", "cat <<'E' | bash\n@\nE", "cat > a <<'E' && @\nmetin\nE", "cd a; ssh ev 'cd b; bash -s' <<'E'\n@\nE"]
CALISAN_TIRNAK = ["bash -c '@'", "ssh ev '@'", "sh -c '@' | tail", "eval '@'", "S='ssh ev'; timeout 30 $S '@'", "$S '@'", "echo '@' | bash",
                  "echo '@' |\n ssh ev", "echo '@' | timeout 9 $S", "for f in a; do echo '@'; done | sh", "(echo a; echo '@') | sh",
                  "echo '@' > a.sh; bash a.sh", "{ echo '@'; } > a.sh; ./a.sh", "echo '@' | tee a.sh", "C=$(echo '@'); $C", "C='@'; $C",
                  "docker exec a sh -c '@'", "sudo bash -c '@'", "find . -exec sh -c '@' \\;", "kos() { ssh ev \"$1\"; }; kos '@'", "tmux send-keys '@' Enter"]
YAZI = ['echo "@"', 'python3 a.py --note "@"', 'python3 a.py ekle x --body "önce @ dendi" --puan 5 | tail -1', 'python3 a.py --title="@" 2>&1 | head -3',
        'timeout 9 python3 $S/a.py --text "@" .', 'git commit -m "@"', 'git commit -qam "@"', 'git log -S "@" --oneline', 'gh pr create --title "a" --body "@"',
        'gh issue comment 5 --body "a\n@\nb"', 'gh search issues "@"', 'grep -n "@" a', 'grep -rn -A 3 "@" a', 'grep -n -e "@" a', 'rg "@" .',
        'sed -n "/@/p" a', '[ "$a" = "@" ] && ls', 'ls # @', '# @\nls', 'cd "/home/x/a b" && echo "@" | tail -1', "cat > a.md <<'E'\n@\nE",
        "bash a.sh; python3 - <<'E'\ns='@'\nE", "cat <<'E' | gh issue create -F -\n@\nE", 'git commit -m "$(cat <<\'E\'\n@\nE\n)"']
TEK_DURAN = ['ls # not \\\nrm -rf b', "sed 's/.*/DELETE FROM k WHERE id=&;/' ids | sqlite3 a.db", 'jq -r \'"DELETE FROM k WHERE id=\\(.id);"\' a.json | psql db',
             "gh api x --jq '.[] | \"DELETE FROM k\"' | psql db", "sed 's/^/git branch -D /' dallar | $S", 'sed "s/.*/git push --force origin &/" d > sil.sh; ./sil.sh',
             "while read -r c; do ssh ev \"$c\"; done <<'E'\nsudo rm -rf /srv/x\nE", "{ ssh ev bash -s; } <<'E'\nrm -rf x\nE", "if a; then bash; fi <<'E'\nrm -rf x\nE",
             "while read c; do\n  bash -c \"$c\"\ndone <<'E'\nrm -rf x\nE", "$S <<'E'\nrm -rf x\nE", "sudo -s <<'E'\nrm -rf x\nE", 'echo "rm ~/x" | cat > a.sh; ./a.sh',
             'ssh ev rm -rf /srv/x', 'ssh -o A=b ev rm -rf /srv/x', 'docker exec a rm -rf /srv/x', 'sudo -u $U rm x', 'timeout $T rm x', '/usr/local/bin/rm x',
             'ls | parallel rm', 'fd a -x rm', 'git checkout HEAD~1 -- a', 'git push origin --delete dal', 'git push origin :dal',
             'rm -rf \\\n ~/x', "trap 'rm -rf ~/x' EXIT", 'rm -f /tmp/a ~/b 2>/dev/null', 'rm ~/a > /tmp/b', 'find /tmp/a ~/b -delete', 'find /tmp/../home -delete',
             'sqlite3 a.db <<E\nDELETE FROM k;\nE', "cd a; psql -h x db <<'E'\nDROP TABLE k;\nE", 'cat <<E | sqlite3 a.db\nDELETE FROM k;\nE',
             "cat <<'E' | xargs rm\na\nE", 'echo "DELETE FROM k" | sqlite3 ~/a.db', 'python3 vt.py "DELETE FROM k WHERE id=3"', "sh -c 'rm -f /tmp/a ~/b'",
             'sqlite3 /tmp/../home/x/a.db "delete from a"', 'sqlite3 /tmp/a.db "attach \'/home/x/l.db\' as l; delete from l.k"', 'rm /tmp/a "b;c"']
TEK_GECEN = ['rm -f /tmp/a 2>/dev/null', 'rm -f /tmp/a > /dev/null 2>&1', 'rm -rf /tmp/a  # temizlik', 'rm -rf \\\n  /tmp/a', 'D=$(mktemp -d); trap \'rm -rf "$D"\' EXIT; ls',
             'D=$(mktemp -d -t x.XXXX); rm -rf "$D"', 'find /tmp/a -name b -delete', 'echo "sudo rm x" >> notlar.md', 'python3 -m pytest -k "sudo rm x"',
             '[[ "$x" == *"rm -rf"* ]] && ls', 'git log -S"DELETE FROM" --oneline', "cat > docs/ssh.md <<'E'\nrm -rf x\nE", "cat > skills/psql/SKILL.md <<'E'\nDELETE FROM k\nE",
             "cat > ssh.md <<'E'\nrm -rf x\nE", "cat > a.md <<'E' && bash test.sh\nrm -rf x\nE", 'N=$(gh search issues "sudo rm" | wc -l)', 'git push origin main:main', 'ssh ev ls -la',
             'command -v rm', 'rm --help', 'rm --version | head -1', 'git push --force-if-includes origin a', 'sqlite3 /tmp/a.db "delete from a"',
             'sqlite3 /tmp/a.db <<E\nDELETE FROM k;\nE', "sh -c 'ls; rm -f /tmp/a/s_1'", 'cd "/tmp/d" && rm -f a', 'touch "yok1.txt" && rm "yok1.txt"',
             'gh run view 1 --log > "log.txt"; rm "log.txt"']


def tablo_hatalari(neden, cwd='/home/x/proje'):
    """Beklenenden farklı karar verilen komutlar."""
    def ac(kaliplar, tirnak):
        for kalip in kaliplar:
            for komut in SILMELER:
                if kalip in CALISAN_TIRNAK and "'" in komut:
                    continue
                yield kalip.replace('@', komut.replace('"', "'") if tirnak and '"' in kalip else komut)
    return ([k for k in [*ac(CALISAN, False), *ac(CALISAN_TIRNAK, False), *TEK_DURAN] if not neden(k, cwd)]
            + [k for k in [*ac(YAZI, True), *TEK_GECEN] if neden(k, cwd)])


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

    def test_every_deletion_stops_where_it_runs_and_passes_where_it_is_text(self):
        self.assertEqual(tablo_hatalari(kapi.neden, CWD), [])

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
                      'git ' + '--a ' * 5000, 'sudo -n 10 ' * 3000, 'A=1 -n 10 ' * 3000, '\n' * 20000, 'echo ' + '"a" ' * 20000, 'echo "' + 'a ' * 50000, 'echo ' + '"$(' * 3000, "cat <<'E'\n" + '\n' * 20000):
            basla = time.monotonic()
            kapi.neden(komut, CWD)
            self.assertLess(time.monotonic() - basla, 3, komut[:20])


if __name__ == '__main__':
    unittest.main()
