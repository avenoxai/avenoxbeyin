"""Silme kapısı (extras/silme-kapisi): geri alınması zor komut, kullanıcının sözü alıntılanmadan geçmez.

Hiçbir komut çalıştırılmaz; sentetik dökümler ve geçici klasörlerle yalnız kancanın kararı sınanır.
"""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_extras_video_motoru_test import load_module
from v3_package_helpers import ROOT, inherited_env
from v3_in_process import as_text, run_here

KAPI = ROOT / 'extras/silme-kapisi/kapi.py'
sys.path.insert(0, str(KAPI.parent))  # kabuk.py
kapi = load_module('silme_kapisi', KAPI)

CWD = '/home/x/proje'

INSAN = {'origin': {'kind': 'human'}}

def kullanici(yazi, rol='user', **ek):
    return {'type': 'user', 'message': {'role': rol, 'content': yazi}, **{**INSAN, **ek}}

def kuyruk(yazi, koken='human', **ek):
    return {'type': 'attachment', 'attachment': {'type': 'queued_command', 'prompt': yazi, 'origin': {'kind': koken}}, **ek}

def arac(kimlik, ad):
    return {'type': 'assistant', 'message': {'role': 'assistant', 'content': [
        {'type': 'tool_use', 'id': kimlik, 'name': ad, 'input': {}}]}}

def sonuc(kimlik, metin, **ek):
    return {'type': 'user', 'message': {'role': 'user', 'content': [
        {'type': 'tool_result', 'tool_use_id': kimlik, 'content': metin}]}, **ek}

DOKUM = [
    kullanici('Eski yedek kopyalarını SİL, kullanmadığım olanları'),
    kullanici([{'type': 'text', 'text': "Ayşe'nin taslağını da kaldır"}]),
    kullanici('Bu yedekleri silme, ama ???? ne'),
    kullanici('Zeynep’in “eski” taslağını at', textNotTyped=True, mayNotBeTyped=True),  # telefon klavyesi
    kullanici('meta kaydın cümlesi', isMeta=True),
    kullanici('özetin kendi cümlesi', isCompactSummary=True),
    kullanici('alt ajana yazılan istem', isSidechain=True),
    kullanici('<task-notification>bildirimdeki cümle</task-notification>'),
    kullanici('başka kaynaktan cümle', origin={'kind': 'task-notification'}),
    kullanici('YAPILANLARI KALDIR artık'),
    kullanici('<my-icon /> simgeden sonraki söz'),
    kullanici('kökeni yazmayan cümle', origin=None),
    kullanici('sistem rolündeki cümle', rol='system'),
    kullanici('yapay mesajın cümlesi', isSynthetic=True),
    kullanici('istemcinin doldurduğu cümle', hostSaysNotTyped=True, textNotTyped=True, mayNotBeTyped=True),
    kullanici('telefondan yazılan cümle', textNotTyped=True, mayNotBeTyped=True),
    kullanici('düğmenin gönderdiği cümle', textNotTyped=True),
    kullanici('yalnız öbür işareti taşıyan cümle', mayNotBeTyped=True),
    kullanici('işareti metin olan cümle', textNotTyped=True, mayNotBeTyped='false'),
    kullanici('iki işareti de kapalı cümle', textNotTyped=False, mayNotBeTyped=False),
    kullanici([{'type': 'document', 'text': 'belge bloğundaki cümle'}]),
    kullanici('bak <ide_selection>editörde seçili cümle</ide_selection> <cross-session-message from="x">öbür oturumun cümlesi</cross-session-message>'),
    kullanici('dış <pasted_content>a <pasted_content>b</pasted_content> iç içe yapıştırılan</pasted_content> sonraki gerçek söz'),
    kullanici('ek <pasted_content id="c3">a</pasted_content> sahte kapanıştan sonrası</pasted_content id="c3"> tamam'),
    kullanici('son <pasted_content>a</pasted_content> fazladan kapanış arası</pasted_content>'),
    kullanici('yarım <pasted_content>kapanmayan blok cümlesi'),
    kullanici('merhaba <system-reminder>hatırlatmadaki cümle</system-reminder>'),
    kullanici('selam <system-reminder id="a1">kimlikli hatırlatma</system-reminder id="a1"> nasılsın'),
    kullanici('şuna bak <pasted_content id="b2">yapıştırılan belgedeki cümle</pasted_content id="b2">'),
    kullanici('[Request interrupted by user for tool use]'),
    kuyruk('evet onu da silebilirsin'),
    kuyruk('kuyruktaki bildirim cümlesi', 'task-notification'),
    kuyruk('kuyruktaki meta cümle', isMeta=True),
    {'type': 'attachment', 'attachment': {'type': 'queued_command', 'prompt': 'kuyruktaki düğme cümlesi', 'origin': {'kind': 'human'}, 'textNotTyped': True}},
    {'type': 'attachment', 'attachment': {'type': 'queued_command', 'prompt': 'kuyruğa telefondan yazılan', 'origin': {'kind': 'human'}, 'textNotTyped': True, 'mayNotBeTyped': True}},
    {'type': 'attachment', 'attachment': {'type': 'queued_command', 'prompt': 'kökeni belirsiz kuyruk'}},
    arac('a1', 'Bash'),
    sonuc('a1', 'araç çıktısındaki cümle', toolUseResult={'answers': {'s': 'sahte kart cevabı'}}),
    arac('k1', 'AskUserQuestion'),
    sonuc('k1', 'cevap alındı', toolUseResult={'questions': [{'question': 'Klasör silinsin mi?'}],
                                               'answers': {'Klasör silinsin mi?': 'Klasörü sil (Önerilen)'}}),
    sonuc('k1', 'x', toolUseResult={'answers': {'Hangileri yapılsın?': ['Günlüğü arşivle', 'Tabloyu boşalt', 7]}}),  # çoklu seçim
    sonuc('k1', 'x', toolUseResult={'answers': {'s': 'bildirimden gelen kart cevabı'}}, origin={'kind': 'task-notification'}),
    sonuc('k1', 'x', toolUseResult={'answers': {'s': ['bildirimden gelen çoklu cevap']}}, origin={'kind': 'task-notification'}),
    sonuc('k1', 'x', toolUseResult={'answers': {'s': 'tamam <system-reminder>karttaki hatırlatma</system-reminder>'}}),
    arac('', 'AskUserQuestion'),
    sonuc('', 'x', toolUseResult={'answers': {'s': 'kimliksiz kart cevabı'}}),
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

# #1707 incelemesinde bulunanlar ve aynı ailenin öbür biçimleri
INCELEME_DURAN = [
    'git commit -m "$(rm data)"', 'KULLANICI_SOZU="$(rm x)" git status', 'cat <<E\n$(rm data)\nE', 'cat > a.md <<E\n`rm data`\nE',
    'cd /tmp && rm -rf "$OLDPWD/build"', 'cd /tmp && ssh prod rm -rf data', 'ssh prod rm -rf /tmp/a', 'find /tmp/a -type f -exec rm /srv/x {} +',
    'rm -f -- /tmp/a -notlar', 'ssh -i "a b" ev rm x', 'git push --mirror', 'git push origin ":dal"', 'git checkout -fq main',
    'git checkout .; git status', 'git branch -Df x', 'git switch -f x', 'crontab -ir', 'for d in a b; do rm -rf ~/$d; done',
    'for d in ../x y; do rm -rf /tmp/$d; done', 'cd /tmp || rm -rf b', 'cd /tmp/a & rm -rf b', 'D=/tmp/a rm -rf $D', 'rm -rf {/tmp/a,/home/x/b}',
    'cd $X; rm ../tmp/a', 'cd $X; touch a; rm a', 'bash -c "$(cat <<\'E\'\nrm -rf x\nE\n)"', 'diff <(rm x) b', 'echo $(( $(rm x) + 1 ))',
    '${A:-$(rm x)}', 'A=(a $(rm x))', '[[ -n $(rm x) ]]', 'python3 -c \'import os; os.system("rm x")\'', 'git submodule foreach "rm x"',
    'env -S "rm x"', 'kubectl exec p -c a -- rm x', 'docker exec -i db psql <<E\nDROP TABLE k;\nE', 'ssh ev "rm -rf $(mktemp -d)/../x"',
    'function f { rm x; }', 'systemd-run --user bash -c "systemctl --user stop a"', 'find . -execdir sh -c "rm {}" \\;', 'sudo -nu root rm x',
    '$S rm.sh "rm -rf x"', 'git push -fu origin a', 'git restore -SW a', 'D=$(mktemp -d); ssh ev "rm -rf /tmp/a"',
    'git submodule foreach git reset --hard', 'git submodule foreach --recursive git clean -xfd', 'git checkout @ -- a.py', 'git checkout @ .',
    'for f in /tmp/a /tmp/b; do ls $f; done; while IFS= read -r f; do rm "$f"; done < liste', 'OUT=~/build; [ -n "$CI" ] && OUT=/tmp/a; rm -rf "$OUT"',
    'OUT=~/build; if [ -n "$CI" ]; then OUT=/tmp/a; fi; rm -rf "$OUT"', 'if a; then cd /tmp/a; fi; rm -rf b', 'D=/tmp/a; eval "D=~/x"; rm -rf $D',
    'bash < <(echo "rm a")', 'sqlite3 a.db < <(echo "DELETE FROM a")', "ssh ev 'bash -s' < <(echo 'rm x')", 'time { rm b; }', 'time -p rm b',
    '((x = 1<<2))\nrm b', 'echo "x > a"; rm a', 'sshpass -p x ssh ev rm a', 'runuser -u x -- rm y', 'git checkout ./', 'time -- rm b', 'for k in "rm a" "rm b"; do $k; done', 'for k in "rm a"; do ssh ev "$k"; done',
    'D=/tmp/$Y; [ x ] && D=/tmp/a; rm -rf $D', 'D="/tmp/a /home/y"; [ x ] && D=/tmp/b; rm -rf $D',
    '$SUDO rm -rf /opt/x', 'SUDO=; $SUDO rm -rf /opt/x', 'SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO=sudo; $SUDO rm -rf /opt/x', '$SUDO git reset --hard',
    'ssh ev "$SUDO rm -rf /srv/x"', 'for d in y1 y2; do cp -r s $d; done; for d in e1 e2; do rm -rf $d; done',
    'for f in a b; do echo x >> $f.md; done; for f in a b; do rm $f.md; done', 'echo "${x%"}"}"; rm x',
    "env -S '${SHELL} -' <<< 'rm x'", "env -S '${HOME}/bin/rm -rf x'", "env -S 'A=1 ${HOME}/bin/rm x'",
    "env -S '${X} rm x'", 'env -S "\\$X A=1 rm x"', "env -S 'A=1 $X rm x'", 'env -S rm -rf /srv/x', 'env -S"rm -rf" /srv/x', 'env -vS rm x', 'env --split-string="rm x"', 'env --split-string="A=1 rm" x', 'env -S "bash -c" "rm x"',
    "bash -c - 'rm x'", "env -S 'bash -c' - 'rm x'", 'echo "rm x" | bash -',
    'env -u A -S rm x', 'cd /tmp/a; find -O3 /srv -delete', 'cd /tmp/a; find -L -D tree /srv -delete', 'cd /tmp/a; find -O /srv -delete',
    'git clean -n --no-dry-run -f', 'git push -n --no-dry-run --force', 'git push --dry-run --no-dry-run --delete origin a',
    'env -uSSH_AUTH_SOCK rm -rf /srv/x', 'env -S"bash -c" "git reset --hard"', "env -S 'A=1' rm x", 'echo "rm x" | env -S"A=1" bash', 'env -S"echo" "rm x" | bash',
    'env -S"git push" --force', 'env -S "git push" --force', 'env --split-string="-i rm" x', 'sudo env "PATH=$PATH" rm -rf /opt/x', 'env - rm x', 'env -P /bin rm x',
    'cd /tmp/a; find -E /srv -delete', 'cd /tmp/a; find -f /srv -delete', 'cd /tmp/a; find -L -- /srv -delete',
    # $$, {1..3}, $(date +%s) ve $(seq 3) adı değiştirir, klasörden çıkarmaz; boşluk ya da .. verebilen biçim geçici sayılmaz
    'rm ~/x$$', 'rm x{1..3}', 'rm -rf /tmp/$$/../../home', 'rm /tmp/x$(seq 3)', 'rm -rf /tmp/$(date)', 'rm -rf "/tmp/$(date +../x)"',
    'rm -rf /tmp/$(date +%s && echo ../x)', 'rm -rf /tmp/{1..3,../x}', 'for i in {1..3} ../x; do rm -rf /tmp/$i; done',
    'for i in $(seq 3); do rm x$i; done', 'for i in $(seq -s ../ 3); do rm -rf /tmp/$i; done', 'ssh ev "rm -rf /tmp/x$$"',
    'echo a >> log-$(date +%F).md; rm log-$(date +%F).md',
    'rm -rf "$TMPDIR"', 'cd "$TMPDIR" && rm -rf a', 'D=$TMPDIR; cd "$D" && rm -rf a', 'rm -rf "${TMPDIR:-/tmp}"/*', 'rm -rf "$TMPDIR/../home/x"', 'TMPDIR=~/x; rm -rf "${TMPDIR:-/tmp}/a"', 'unset TMPDIR; rm -rf "$TMPDIR/a"',
    'rm -rf "${D:-/tmp}/a"', 'rm -rf "${TMPDIR:-$HOME}/a"', "ssh ev 'rm -rf \"$TMPDIR/a\"'"]
INCELEME_GECEN = [
    "git commit -m 'it'\\''s; rm -rf x'", 'echo "rm x"; command -v git', 'echo "DELETE FROM t" | sqlite3 /tmp/a.db', 'git clean -nfd',
    'git push --dry-run --force', 'codex exec "git reset --hard kullanma"', 'for w in a b-2; do rm -rf /tmp/$w/x; done',
    'for f in /tmp/a /tmp/b; do rm $f; done', 'cd $X && cat > a.py <<E\nx\nE\npython3 a.py; rm a.py', 'cd /tmp/is && find . -name a -delete',
    'S=/tmp/is; sqlite3 $S/k.db "DELETE FROM k"', 'L="/home/x/a b"; echo 1 > "$L/t.py"; rm "$L/t.py"', 'rm -rf "${D:=/tmp/a}" --help',
    'cd /tmp/a || exit 1; rm -rf b', 'git push -o ci.skip origin a', 'case $1 in rm) ls;; esac', 'git log --grep "rm x" | head',
    "awk '{print $1}' a", 'git restore -S a', 'echo "$((1<<2))"; ls', 'git stash list', 'git clean -n -d -f', 'D=$(mktemp -d); ssh ev "rm -rf $D"',
    'curl -s u | jq . > o.json; python3 a.py o.json; rm o.json', 'node s.js > s.log 2>&1 & P=$!; kill $P; rm -f s.log', '(ls > o.txt); rm o.txt',
    'git stash push -m "git reset --hard oncesi"', 'git stash save "rm x oncesi"', 'if a; then D=$(mktemp -d); rm -rf $D; fi',
    'mkdir -p /tmp/a && cd /tmp/a; rm -rf b', 'D=/tmp/a; ls && D=/tmp/b; rm -rf $D', 'git checkout @{u} -- a', 'for k in "rm a"; do echo "$k"; done', 'ls && echo a > yok.txt; rm yok.txt',
    'env -S ls -la', 'env -S"rm -rf" /tmp/a', 'env -S rm -rf /tmp/a', 'find -O3 /tmp/a -delete', 'find -D tree /tmp/a -name b -delete', 'cd /tmp/a; find -O2 . -delete',
    'git clean -nf', 'git push --no-dry-run origin a', 'env -S', 'env -uSSH_AUTH_SOCK ls', 'env -S "rm -rf" /tmp/a', 'env -S"git commit -m" "a; rm x"',
    'env "A=$B" ls', 'cd /tmp/a; find -E . -delete', 'cd /tmp/a; find -d -delete',
    'T=/tmp/x.$$; echo a > $T; sort $T; rm -f "$T"', 'D="/tmp/yedek-$(date +%Y%m%d-%H%M%S)"; mkdir $D; rm -rf "$D"', 'D=/tmp/x_$RANDOM; rm -rf $D',
    'rm -f /tmp/x{1..3} /tmp/y{1..3}.txt', 'for i in {1..3}; do rm -f /tmp/x$i.txt; done', 'for i in $(seq 1 $N); do rm -f /tmp/x$i; done',
    'find /tmp/x$$ -delete', 'cd /tmp/x$$ && rm -rf b',
    'rm -rf "$TMPDIR/a"', 'cd "$TMPDIR/a" && rm -rf b', 'D="${TMPDIR:-/tmp}/a"; mkdir -p "$D"; rm -rf "$D"', 'D=$(mktemp -d "${TMPDIR:-/tmp}/a.XXXX"); rm -rf "$D"']

def tablo_hatalari(neden, cwd='/home/x/proje'):
    def ac(kaliplar, tirnak):
        for kalip in kaliplar:
            for komut in SILMELER:
                if kalip in CALISAN_TIRNAK and "'" in komut:
                    continue
                yield kalip.replace('@', komut.replace('"', "'") if tirnak and '"' in kalip else komut)
    return ([k for k in [*ac(CALISAN, False), *ac(CALISAN_TIRNAK, False), *TEK_DURAN, *INCELEME_DURAN] if not neden(k, cwd)]
            + [k for k in [*ac(YAZI, True), *TEK_GECEN, *INCELEME_GECEN] if neden(k, cwd)])

class SilmeKapisiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        cls.dokum = cls.root / 'oturum.jsonl'
        cls.dokum.write_text('\n'.join(json.dumps(k, ensure_ascii=False) for k in DOKUM) + '\nbozuk satır\n[]\n',
                             encoding='utf-8')

    def hepsi(self, komutlar, takilir):
        for komut in komutlar:
            with self.subTest(komut):
                self.assertEqual(bool(kapi.neden(komut, CWD)), takilir)

    def kos(self, girdi, *argv):
        if isinstance(girdi, str) and girdi:
            return subprocess.run([sys.executable, KAPI, *argv], input=girdi, capture_output=True,
                                  encoding='utf-8', env=inherited_env(), timeout=30)
        return as_text(run_here(KAPI, argv, self.root, inherited_env(), payload=girdi or None))

    def olay(self, komut, arac_adi='Bash', dokum=None):
        return {'tool_name': arac_adi, 'tool_input': {'command': komut}, 'cwd': CWD,
                'transcript_path': str(dokum or self.dokum)}

    def test_commands_by_decision(self):
        self.hepsi([
            'rm a.txt', 'rm -rf ~/eski', 'cd x && rm -r build', 'cd x\nrm b', 'sudo rm /etc/x', '/bin/rm ~/x',
            'command rm ~/x', '\\rm ~/x', 'if a; then rm ~/x; fi', '{ rm ~/x; }', 'ls | xargs rm',
            'bash -c "rm /home/x"', "bash <<'E'\nrm -rf ~/x\nE", "find . -name '*.bak' -delete", 'shred x',
            'git reset --hard HEAD~1', 'git -C /r reset --hard', "git -C '/r a' reset --hard", 'git clean -fd',
            'git push -f origin main', 'git push origin +main', 'git push --force-with-lease', 'git branch -D eski',
            'git worktree remove --force ../eski', 'git worktree remove -f ../eski', 'git checkout -- a.py',
            'git checkout .', 'git restore a.py', 'git stash drop', 'git rm a.txt',
            'systemctl --user disable yedek.timer', 'crontab -r', "sqlite3 a.db 'delete from kisiler'",
            'mysql -e"DROP TABLE k" db', "psql -c'DELETE FROM k' db", 'psql -tAc"TRUNCATE TABLE k" db',
            'mariadb -uroot -e"drop database k"', "duckdb a.db -c'DROP TABLE k'",
            'sudo -u postgres psql -c"DROP TABLE k"', 'docker exec db psql -c"DELETE FROM k"',
            'psql -XAt1c"DROP TABLE k"', 'psql -c "DROP SCHEMA public CASCADE" db', 'FOO=1 rm ~/x', "A='b c' rm ~/x",
            'env FOO=1 rm ~/x', 'sudo -E rm x', 'sudo -u root rm x', 'sudo -n rm -f /var/lib/x', 'timeout 10 rm -rf x',
            'nohup rm -rf x', 'nice -n 10 rm x', '! rm x', 'if rm ~/x; then :; fi', 'ls | xargs -n 1 rm',
            'ls | xargs -I {} rm {}', 'sudo -u www-data rm x', 'find . -exec /bin/rm {} +', 'git clean --force -d',
            'git checkout HEAD -- a.py', 'git checkout -q -- a.py', 'git checkout --force main',
            'find . -exec sudo rm {} +', 'ssh ev sudo rm -rf /srv/x', 'ssh ev sudo shred /srv/x',
            '/usr/bin/sudo rm -rf /srv/x', 'ls | /usr/bin/xargs rm -rf /srv/x', 'docker exec a sudo rm x',
            'ls | xargs -0 -r -t -x -p -n1 -P4 rm', 'git restore --staged --worktree a.py',
            'git --git-dir /r reset --hard', 'docker-compose exec web rm -rf /data',
            'docker-compose -f a.yml exec -T web rm x', 'podman-compose exec web rm x',
            'docker-compose exec -T db psql -c "DROP TABLE k"', "echo 'rm x' | docker-compose exec -T web sh",
            "echo 'rm x' | docker-compose run -T web sh",
            'psql "$DATABASE_URL" -c "TRUNCATE kullanicilar, siparisler RESTART IDENTITY CASCADE;"',
            'mysql app -e "truncate kullanicilar"', 'psql app -c "TRUNCATE ONLY orders"',
            'psql app -c \'TRUNCATE "Orders"\'', 'psql app --command="TRUNCATE orders"', 'mysql app -e"TRUNCATE orders"',
            'mysql app -e "SET FOREIGN_KEY_CHECKS=0; TRUNCATE orders;"', 'echo "TRUNCATE orders" | psql app',
            'duckdb a.db "TRUNCATE orders"', 'mariadb app <<< "TRUNCATE orders"',
            'psql app -c BEGIN -c "TRUNCATE orders"', "psql app <<'E'\n-- temizlik\nBEGIN;\nTRUNCATE orders;\nE",
            'psql app -c "$(cat <<\'E\'\nTRUNCATE orders\nE\n)"',
            'docker compose exec -T db psql -U postgres -c "TRUNCATE orders"',
            'ssh ev \'psql app -c "TRUNCATE orders"\'', 'for t in a b; do psql app -c "TRUNCATE $t"; done',
            'psql app -c "TRUNCATE $T"', 'git worktree remove --force', 'git worktree remove --force /tmp',
            'git worktree remove --force /tmp/wt ~/wt', 'cd /tmp/a && git worktree remove --force wt',
            'git worktree remove --force /tmp/../home/x', 'git worktree remove --force "$D"',
            'echo "DROP SCHEMA public" | psql', "psql <<'E'\nDROP SCHEMA public;\nE",
            'ssh ev \'psql -c "DROP SCHEMA public"\'', 'docker exec db psql -c "DROP SCHEMA public CASCADE"',
            'psql -c "TRUNCATE users, orders"', 'psql -c "BEGIN; TRUNCATE users; COMMIT"', 'psql -c"TRUNCATE users"',
            "psql <<'E'\nselect 1;\n  drop schema x;\nE", "pwsh <<'E'\n\n\n  del x\nE", 'gio trash --empty',
            'gio trash --empty 2>&1 | head -2', 'trash-empty', 'trash-empty 30', 'ls && sudo trash-empty -f',
            'cmd /c rmdir /s /q klasor', 'cmd //c "rd /s /q data"', 'cmd.exe /c "del /f /q notlar.md"',
            'cmd /C erase notlar.md', 'cmd /k rd /s /q data', 'cmd /c "echo ok & del notlar.md"',
            'cmd.exe /c rmdir /s /q "C:\\my folder\\data"', 'cmd /c git reset --hard', 'cmd /c "git clean -fd"',
            'cmd /c powershell -Command "Remove-Item -Recurse data"', 'cmd /c "if exist build rd /s /q build"',
            'cmd /c "cd a & if not exist \\"b c\\" (del x.txt)"', 'cmd /c "for /d %i in (*) do if exist %i rd /s /q %i"',
            'rm -rf /tmp', 'rm -rf /tmp/', 'rm -rf /tmp/*', 'rm /tmp/a ~/b', 'rm -rf /tmp/../home/x',
            'cd /tmp && rm -rf ../home/x', 'cd /tmp/a && cd ~/proje && rm x', 'rm -rf /tmp/{a,../home/x}',
            'D=/tmp/a; D=~/proje; rm -rf $D', 'D=/tmp/../home/x; rm -rf $D', 'D=$(mktemp -d -p ~/p); rm -rf $D',
            'touch a.kilit; rm b.kilit', '(cd /tmp/a); rm -rf x', 'cd /tmp/a && ls; cd; rm -rf x',
            'cd /tmp/a; cd -; rm x', 'D=/tmp/a; for D in ~/x ~/y; do rm -rf $D; done', 'cp a.txt /tmp/a.txt; rm a.txt',
            'rm -rf $BILINMEYEN'], True)
        self.hepsi([
            'mysql -e"SELECT 1" db', "psql -c'select * from deleted_from' db", 'psql -h sunucu -d backdrop -c"select 1"',
            'sqlite3 /tmp/a.db -cmd ".mode csv" "delete from k"', 'docker-compose exec web ls -la',
            'docker-compose up -d', 'docker-compose down', 'docker-compose run --rm web npm test',
            'docker-compose exec web rm -rf /tmp/a --help', 'mysql app -e "SELECT TRUNCATE(3.14159, 2)"',
            'mysql app -e "SELECT\n TRUNCATE (fiyat, 2) FROM k"', 'psql app -c "GRANT TRUNCATE ON orders TO ali"',
            "psql app <<'E'\nGRANT SELECT,\n  TRUNCATE ON orders TO ali;\nE",
            "psql app <<'E'\nCREATE TRIGGER t BEFORE\nTRUNCATE OR DELETE ON orders EXECUTE FUNCTION f();\nE",
            'psql app -f truncate.sql', 'psql app -c "SELECT 1"', 'git commit -m "TRUNCATE orders kaldırıldı"',
            'echo "TRUNCATE orders"', 'python3 a.py "truncate uzun satırlar"', 'grep -rn "TRUNCATE orders" . | psql app',
            'git worktree remove --force /tmp/wt', 'git worktree remove -f -- /tmp/a/b',
            'D=$(mktemp -d); git worktree remove --force $D', 'grep -rn "DROP SCHEMA" .', 'ag "DROP SCHEMA public" src',
            "awk '/DROP SCHEMA/' a.sql", 'echo "DROP SCHEMA x" > a.sql', 'mysql -e "SELECT TRUNCATE(fiyat, 1) FROM k"',
            'echo "truncate long lines"', 'psql -c "GRANT SELECT, TRUNCATE ON orders TO app"',
            "psql <<'E'\nselect 1; -- truncate the value\nE", 'pwsh -Command "Remove-Item Env:FOO"',
            "pwsh <<'E'\n" + '\n' * 40000 + 'E', 'gio trash a.txt', 'gio trash --list', 'gio trash -- --empty',
            'gio list trash:///', 'gio help trash', 'trash-put a', 'trash-list', 'grep -rn "gio trash --empty" .',
            'cmd /c dir', 'cmd /c git status', 'cmd /c echo del notlar.md', 'cmd //c "mklink /J a b"',
            'cmd /c start index.html', 'cmd /c npm run build', 'cmd /c "type del.txt"', 'cmd',
            'cmd /c "if exist build echo rd"', 'cmd /c "for %i in (*.txt) do type %i"', 'ls -la',
            'git status && git log -1', 'git rm --cached a.txt', 'git restore --staged f', 'git checkout main',
            'git checkout dal -- belge/a.md', 'git branch -d x', 'git worktree remove ../x', 'git stash pop',
            'git push origin main', 'rmdir bos', 'gio trash ~/eski', 'systemctl --user restart x',
            'systemctl is-active stop-foo', 'echo form', 'git commit -m "git reset --hard belgesi"',
            "grep -r 'DELETE FROM' .", "cat > a.sh <<'E'\ngit reset --hard\nrm -rf x\nE\necho ok",
            "python3 - <<'E'\nprint('rm x')\nE", 'rm -rf /tmp/is/a', 'cd /tmp/is && rm -rf b',
            'D=$(mktemp -d); cp -r ~/a $D/a; rm -rf $D', 'S=/tmp/is; mkdir -p $S; rm -f ${S}/x-*.txt',
            'touch .kilit; make; rm -f .kilit', "cat > g.json <<'E'\n{}\nE\npython3 b.py g.json; rm g.json",
            'cp /tmp/z.ts tests/; npx t tests/z.ts; rm -f tests/z.ts'], False)

    def test_winpty_runs_the_command_after_it(self):
        self.hepsi(('winpty rm -r a', 'winpty git push -f', 'winpty -Xallow-non-tty rm a', "winpty bash -c 'rm a'"), True)
        self.hepsi(('winpty', 'winpty rm /tmp/a', 'winpty git push', 'winpty python3 a.py --note "rm a"'), False)

    def test_windows_program_names_ignore_case(self):
        self.hepsi(('CMD /C DEL a.txt', 'CMD.EXE /c rd /s /q data', '/c/Windows/System32/CMD.exe /c "if exist a rd /s /q a"',
                    'PowerShell -c "ri a"', 'POWERSHELL.EXE -Command "ri a"', 'Pwsh -c "ri a"', 'Remove-Item a'), True)
        self.hepsi(('CMD /C dir', 'PowerShell -c "ri a -WhatIf"', 'PowerShell -Command "Get-Content del.txt"'), False)

    def test_dd_only_stops_for_devices(self):
        self.hepsi([
            'dd if=/dev/zero of=/dev/sda bs=1M', 'dd if=/dev/zero of=/dev/nvme0n1',
            'dd if=/dev/urandom of=/dev/disk0', 'dd of=/dev/sdb if=/tmp/image.iso status=progress',
            'sudo dd if=/dev/zero of=/dev/sda', "bash -c 'dd if=/dev/zero of=/dev/sda'"], True)
        self.hepsi([
            'dd if=/dev/zero of=disk.img bs=1M count=10', 'dd if=/dev/zero of=/dev/shm/deneme bs=1M count=1',
            'dd if=/dev/zero of=/dev/null bs=1M count=1', 'dd if=/dev/urandom of=/dev/stdout bs=16 count=1',
            'dd if=/dev/zero of=/tmp/test.img bs=1M count=1', 'dd if=/tmp/in.bin bs=1024 count=2', 'dd --help'], False)

    def test_sqlite_options_are_not_the_database(self):
        for secenek in ('-init /tmp/init.sql', '-cmd /tmp/x', '-separator /tmp/sep', '-cmd ".mode csv" -init /tmp/x'):
            self.assertEqual(kapi.neden(f'sqlite3 {secenek} prod.db "DROP TABLE users;"', CWD), 'veritabanı silme')
        for komut in ('sqlite3 -header -init /tmp/init.sql prod.db "DELETE FROM users;"',
                      'sqlite3 -init /tmp/init.sql /home/user/app.db "TRUNCATE TABLE logs;"',
                      'sqlite3 -cmd "ATTACH \'prod.db\' AS p;" /tmp/a.db "DROP TABLE p.users;"'):
            self.assertEqual(kapi.neden(komut, CWD), 'veritabanı silme')
        self.hepsi([
            'sqlite3 -header /tmp/a.db "DROP TABLE users;"', 'sqlite3 -init /tmp/init.sql /tmp/a.db "DROP TABLE users;"',
            'sqlite3 -cmd "DROP TABLE users;" /tmp/a.db', 'sqlite3 /tmp/a.db -cmd "SELECT 1;"',
            'sqlite3 -init /tmp/init.sql prod.db "SELECT * FROM users;"'], False)

    def test_powershell_encoded_commands(self):
        def enc(text):
            return base64.b64encode(text.encode('utf-16le')).decode('ascii')

        self.hepsi([
            f'powershell -EncodedCommand {enc("Remove-Item -Recurse -Force C:/important")}',
            f'powershell.exe -NoProfile -enc {enc("rm -rf /important")}',
            f'pwsh -e {enc("Remove-Item ./data -Force")}', f'pwsh.exe -NonInteractive -ec {enc("ri -r -fo ./data")}',
            f'powershell -EncodedCommand {enc("del /s /q C:/data")}',
            f'powershell -EncodedCommand {enc("git reset --hard HEAD~1")}'], True)
        self.hepsi([f'powershell -EncodedCommand {enc("Get-ChildItem C:/safe")}', f'pwsh -enc {enc("Write-Host hello")}',
                    'powershell -EncodedCommand not-valid-base64!!!'], False)

    def test_powershell_stdin(self):
        self.hepsi([
            'echo "git reset --hard" | pwsh -Command -', 'echo "rm -rf ~/x" | pwsh', 'pwsh -Command - <<< "git clean -fd"',
            'echo "Remove-Item -Recurse ./data" | powershell -NoProfile -Command -',
            "pwsh -Command - <<'E'\nRemove-Item ./data\nE", 'echo "git reset --hard" | pwsh -File -'], True)
        self.hepsi(['echo "Get-Date" | pwsh -Command -', 'echo "del x" | pwsh -File say.ps1',
                    "pwsh -File say.ps1 <<'E'\nrd x\nE"], False)

    def test_powershell_deletions_and_dry_runs(self):
        sil = 'Remove-Item -Recurse -Force /home/user/kasa-ornek/klasor'
        self.hepsi([
            sil, f'powershell -NoProfile -Command "{sil}"', "powershell.exe -Command \"remove-item 'C:/Users/ornek/not.md'\"",
            'pwsh -Command "Remove-Item -Recurse -Force ./data"', 'powershell -c "del /s /q C:\\\\data"',
            'powershell -Command "rd /s /q C:\\\\data"', 'powershell -Command "rmdir -Recurse ./data"',
            'powershell -Command "ri -r ./data"', 'pwsh -Command "Clear-Content ./important.txt"',
            'pwsh -c "Get-ChildItem eski | Remove-Item"', 'powershell -Command "Clear-Content gunluk.txt"',
            'pwsh -c "Remove-Item /tmp/a,C:/b"', 'cd /tmp && pwsh -c "Remove-Item C:/Users/ornek/not.md"',
            r'cd /tmp && powershell -Command "del C:\Users\ornek\not.md"',
            'pwsh -c "Remove-Item -WhatIf eski; Remove-Item eski"', 'pwsh -c "Remove-Item -ErrorAction Stop eski"',
            'Remove-Item /home/user/kasa-ornek/not.md -WhatIf:$false'], True)
        self.hepsi([
            sil + ' -WhatIf', 'Remove-Item /tmp/gecici.txt', 'powershell -Command "Remove-Item -Recurse eski -WhatIf"',
            'pwsh -c "Remove-Item -Recurse -Force /tmp/deneme; Get-Date"', 'pwsh -c "if (Test-Path /tmp/x) { ri /tmp/x }"',
            'pwsh -c "Remove-Item Env:FOO"', 'echo "ri is not a delete here"', 'powershell -Command "Get-Date"',
            'pwsh -Command "Write-Host hello"', 'powershell -Command "Get-ChildItem | Select-Object Name"',
            'ri Array', 'kaydet "Git push --force kullanma"', 'kaydet "RM 500 odendi"', 'grep -rn Remove-Item .'], False)

    def test_cmd_attached_or_chained_c_and_powershell_leading_spaces_are_blocked(self):
        self.hepsi([
            'cmd /c"del important.txt"',
            'cmd /c"rd /s /q data"',
            'cmd /s/c "del important.txt"',
            'cmd /c"git reset --hard"',
            'cmd /cgit clean -fd',
            'pwsh -c "  del important.txt"',
            'powershell -Command "  rd /s /q data"',
        ], True)
        self.hepsi([
            'cmd /c"echo merhaba"',
            'pwsh -c "  Get-ChildItem"',
        ], False)

    def test_output_of_a_command_in_a_container_is_followed(self):
        for kap in ('docker-compose', 'docker compose', 'docker'):
            self.hepsi([kap + ' exec -T web echo "rm -rf /srv/x" | bash', kap + ' exec web echo "rm x" > a.sh',
                        'echo "DELETE FROM k" | ' + kap + ' exec -T web cat | mysql'], True)
            self.hepsi([kap + ' exec web echo "rm x"', kap + ' exec web cat /etc/hosts | sort',
                        kap + ' exec db pg_dump app > yedek.sql', kap + ' exec web echo tamam > a.sh'], False)

    def test_windows_py_launcher_is_read_like_python(self):
        # Beyin Windows'ta ajana `py -3 beyin.py` yazdırır (_local_cli)
        for ad in ('python3', 'py', 'py -3', 'py -3.12', 'py -V:3.12', 'C:/Windows/py.exe -3'):
            self.hepsi([f'{ad} beyin.py search "DROP TABLE kararı"', f'{ad} -X utf8 ./beyin.py context "git reset --hard neden yasak"',
                        f'{ad} -m pytest -k "rm x"'], False)
            self.hepsi([f'{ad} vt.py "DELETE FROM k WHERE id=3"', f'{ad} beyin.py search "a"; rm x'], True)

    def test_prefix_cannot_smuggle_a_made_up_quote(self):
        for komut in ('KULLANICI_SOZU=uydurma rm -rf ~/x', 'KULLANICI_SOZU=uydurma\\ söz rm ~/x',
                      "KULLANICI_SOZU='uydurma söz' A=1 rm ~/x",
                      "KULLANICI_SOZU='uydurma söz' sudo -n rm ~/x"):
            with self.subTest(komut):
                self.assertIn('DURDU', kapi.karar(komut, str(self.dokum), CWD))

    def test_every_deletion_stops_where_it_runs_and_passes_where_it_is_text(self):
        self.assertEqual(tablo_hatalari(kapi.neden, CWD), [])

    def test_checkout_of_a_file_without_dashes_stops(self):
        (self.root / 'depo/belge').mkdir(parents=True)
        for ad in ('a.py', 'belge/b.md'):
            (self.root / 'depo' / ad).write_text('x', encoding='utf-8')
        depo = (self.root / 'depo').as_posix()
        for komut, takilir in (('git checkout a.py', True), ('git checkout -q belge/b.md', True), ('git checkout a.py belge/b.md', True),
                               ('git checkout belge/', True), ('cd belge && git checkout b.md && ls', True), (f'cd {depo}; git checkout a.py', True),
                               ('git checkout *.py', True), ('git checkout "belge/*.md"', True), ('git checkout a.py silinmis.py', True),
                               (f'cd /; git -C "{depo}" checkout a.py', True), ('git -C belge checkout b.md', True), ('git -C .. -C depo checkout a.py', True),
                               ('git -C $DEPO checkout a.py', True), ('for b in main dev; do git checkout $b; done', False),
                               # gidilen klasör bilinmiyorsa yol başlanan klasörde aranır; döngü değişkeninin değerlerine bakılır
                               ('cd "$(git rev-parse --show-toplevel)" && git checkout a.py', True), ('cd $DEPO; git checkout belge/b.md', True),
                               ('cd "$DEPO" && cd belge && git checkout b.md', True), ('pushd belge && ls && popd && git checkout a.py', True),
                               ('for f in a.py belge/b.md; do git checkout $f; done', True), ('for f in *.py; do git checkout "$f"; done', True),
                               ('cd "$DEPO" && git checkout main', False), ('cd "$DEPO" && git checkout belge', False),
                               ('ssh ev \'cd "$DEPO" && git checkout a.py\'', False), ('for b in main belge; do git checkout $b; done', False),
                               # dal adını temizleyen sed deseni dosya adı değildir
                               ('git checkout -b "fix/$(echo "$B" | sed \'s/[^a-z]/-/g\')"', False),
                               ("D=$(git branch | sed 's/^[* ]*//' | head -1); git checkout $D", False),
                               ('git -C belge checkout a.py', False), ('git -C belge checkout main', False), ('git checkout main *.py', False),
                               # klasörle aynı adlı dal günlük iştir; git tek başına yazılan adı önce dal sayar
                               ('git checkout belge', False), ('git checkout main', False), ('git checkout main a.py', False),
                               ('git checkout -b yeni', False), ('git checkout --theirs a.py', False), ('git checkout silinmis.py', False), ('ssh ev "git checkout a.py"', False),
                               ('git commit -m "git checkout a.py"', False), ('cd /yok && git checkout a.py', False)):
            with self.subTest(komut):
                self.assertEqual(bool(kapi.neden(komut, depo)), takilir)

    def test_temporary_and_just_created_files_pass(self):
        self.assertIsNone(kapi.neden('rm -f x', '/tmp/is'))

    def test_conditional_write_does_not_free_a_file_that_already_existed(self):
        (self.root / 'var.env').write_text('x', encoding='utf-8')
        kok = self.root.as_posix()
        with mock.patch.object(kapi, 'GECICI', ()):
            self.assertIsNone(kapi.neden('touch C:/yok/x; rm C:/yok/x', CWD))
            for komut in ('touch @; rm @', 'echo x >> @; rm @', '[ -f @ ] || echo A > @; rm @', '[ ! -f @ ] && echo A > @; npm test; rm @', 'f() { echo a > @; }; rm @',
                          'if [ ! -f @ ]; then echo A > @; fi; rm @', 'case a in b) echo A > @;; esac; rm @', 'for f in a; do echo A > @; done; rm @',
                          'false && (echo A > @); rm @', 'false && { echo A > @; }; rm @', '[ -f @ ] || echo A | sort > @; rm @'):
                with self.subTest(komut):
                    self.assertIsNotNone(kapi.neden(komut.replace('@', 'var.env'), kok))
                    self.assertIsNone(kapi.neden(komut.replace('@', 'yok.env'), kok))

    def test_copy_into_an_existing_folder_does_not_free_the_folder(self):
        (self.root / 'arsiv').mkdir()
        (self.root / 'arsiv/eski.csv').write_text('x', encoding='utf-8')
        kok = self.root.as_posix()
        with mock.patch.object(kapi, 'GECICI', ()):
            for komut, takilir in (('cp rapor.csv arsiv && rm -rf arsiv', True), ('cp rapor.csv arsiv; rm arsiv/rapor.csv', False),
                                   ('cp eski.csv arsiv; rm arsiv/eski.csv', True), ('cp -r a yeni; rm -rf yeni', False)):
                with self.subTest(komut):
                    self.assertEqual(bool(kapi.neden(komut, kok)), takilir)

    def test_git_bash_drive_paths_are_the_same_windows_path(self):
        # C: diskinde duran klasör ve dosya; Python Windows'ta /c/proje'yi C:/c/proje diye arar ve bulamaz
        duran = {'C:/proje', 'C:/proje/notlar.txt'}
        with mock.patch.object(kapi.os, 'name', 'nt'), mock.patch.object(kapi.os.path, 'lexists', duran.__contains__), \
                mock.patch.object(kapi.os.path, 'isdir', {'C:/proje'}.__contains__):
            for kok in ('/c/proje', '/C/proje', 'C:/proje', 'c:/proje'):
                self.hepsi([f'cd {kok} && touch notlar.txt; rm notlar.txt', f'cd "{kok}" && echo ek >> notlar.txt; cat notlar.txt; rm notlar.txt',
                            f'cd {kok}; [ -f notlar.txt ] || echo A > notlar.txt; rm notlar.txt',
                            f'cp x.txt {kok}/notlar.txt && rm {kok}/notlar.txt', f'cp x.csv {kok} && rm -rf {kok}',
                            f'cp x.csv {kok}; find {kok} -delete', f'touch {kok}/yeni; rm {kok}/baska'], True)
                for silinen in ('/c/proje', '/C/proje', 'C:/proje', 'c:/proje'):
                    self.hepsi([f'touch {kok}/yeni; rm {silinen}/yeni', f'echo x > {kok}/yeni; rm {silinen}/yeni',
                                f'cp x.csv {kok}; rm {silinen}/x.csv', f'cp -r a {kok}/yeni; find {silinen}/yeni -delete',
                                f'cd {kok} && touch yeni; rm {silinen}/yeni'], False)
            self.hepsi(['rm /c/../tmp/a'], False)
            self.assertIsNone(kapi.neden('touch yeni; rm /c/proje/yeni', 'C:\\proje'))

    def test_single_letter_folder_is_an_ordinary_path_outside_windows(self):
        with mock.patch.object(kapi.os, 'name', 'posix'), mock.patch.object(kapi.os.path, 'isdir', {'/c/proje'}.__contains__), \
                mock.patch.object(kapi.os.path, 'lexists', {'/c/proje', '/c/proje/notlar.txt', 'C:/proje/b'}.__contains__):
            self.hepsi(['touch /c/proje/notlar.txt; rm /c/proje/notlar.txt', 'cp x.csv /c/proje && rm -rf /c/proje',
                        'touch /c/proje/a; rm C:/proje/a', 'touch /c/a; rm /C/a'], True)
            self.hepsi(['touch /c/proje/b; rm /c/proje/b', 'cp x.csv /c/proje; rm /c/proje/x.csv'], False)

    @unittest.skipUnless(os.name == 'nt', "gerçek C:/ ve /c/ yolu yalnız Windows'ta vardır")
    def test_git_bash_path_of_a_real_file_on_windows(self):
        klasor = self.root / 'git-bash'
        klasor.mkdir()
        (klasor / 'notlar.txt').write_text('x', encoding='utf-8')
        kok = klasor.resolve().as_posix()
        bash = f'/{kok[0].lower()}{kok[2:]}'
        for komut in (f'cd "{bash}" && touch notlar.txt; rm notlar.txt', f'cp x.txt "{bash}/notlar.txt" && rm "{bash}/notlar.txt"',
                      f'cp x.csv "{bash}" && rm -rf "{bash}"', f'touch "{bash}/notlar.txt"; rm "{kok}/notlar.txt"'):
            with self.subTest(komut):
                self.assertIsNotNone(kapi.neden(komut, str(klasor)))
        for yaratan, silen in ((bash, bash), (bash, kok), (kok, bash)):
            with self.subTest(yaratan=yaratan, silen=silen):
                self.assertIsNone(kapi.neden(f'touch "{yaratan}/yeni"; rm "{silen}/yeni"', str(klasor)))

    def test_only_the_users_own_words_open_the_gate(self):
        def gerekce(soz, tirnak="'"):
            return kapi.karar(f'KULLANICI_SOZU={tirnak}{soz}{tirnak} rm a', str(self.dokum), CWD)
        for soz, tirnak in (('kullanmadığım olanları', "'"), ('ESKİ yedek   kopyalarını sil', '"'),
                            ("Ayşe'nin taslağını da kaldır", '"'), ("Zeynep'in", '"'), ('"eski" taslağını at', "'"), ('Ayşe’nin taslağını', '"'), ('Klasörü sil (Önerilen)', "'"), ('telefondan yazılan cümle', "'"),
                            ('kuyruğa telefondan yazılan', "'"), ('iki işareti de kapalı cümle', "'"),
                            ('Günlüğü arşivle', "'"), ('Tabloyu boşalt', "'"), ('evet onu da silebilirsin', "'")):
            with self.subTest(soz):
                self.assertEqual(gerekce(soz, tirnak), '')
        for soz in ('hepsini sil gitsin', 'meta kaydın cümlesi', 'özetin kendi cümlesi', 'alt ajana yazılan istem',
                    'bildirimdeki cümle', 'başka kaynaktan cümle', 'hatırlatmadaki cümle', 'kimlikli hatırlatma', 'yapıştırılan belgedeki cümle',
                    'interrupted by user', 'kuyruktaki bildirim cümlesi', 'kökeni belirsiz kuyruk', 'araç çıktısındaki cümle',
                    'sahte kart cevabı', 'cevap alındı', 'Klasör silinsin mi?', 'asistanın cümlesi', 'kökeni yazmayan cümle',
                    'sistem rolündeki cümle', 'yapay mesajın cümlesi', 'istemcinin doldurduğu cümle', 'düğmenin gönderdiği cümle', 'kuyruktaki düğme cümlesi',
                    'yalnız öbür işareti taşıyan cümle', 'işareti metin olan cümle', 'belge bloğundaki cümle', 'editörde seçili cümle', 'öbür oturumun cümlesi',
                    'iç içe yapıştırılan', 'sahte kapanıştan sonrası', 'fazladan kapanış arası', 'kapanmayan blok cümlesi',
                    'kuyruktaki meta cümle', 'bildirimden gelen kart cevabı', 'bildirimden gelen çoklu cevap', 'Hangileri yapılsın?', 'karttaki hatırlatma', 'kimliksiz kart cevabı',
                    'Bu yedekleri sil', 'edekleri silme', 'Zeynep’i'):
            with self.subTest(soz):
                self.assertIn('aynen geçmiyor', gerekce(soz))
        for soz in ('SİL', '????', 'a b c ?'):
            self.assertIn('çok kısa', gerekce(soz))
        for soz in ('sonraki gerçek söz', 'yapılanları kaldır', 'simgeden sonraki söz', "Ayşe'\\''nin taslağını"):
            self.assertEqual(gerekce(soz), '', soz)

    def test_readme_hook_command_survives_a_path_with_spaces(self):
        metin = KAPI.with_name('README.md').read_text(encoding='utf-8')
        kanca = json.loads(metin.split('```json\n')[1].split('```')[0])['hooks']['PreToolUse'][0]['hooks'][0]
        with tempfile.TemporaryDirectory(prefix='Ali Veli Şahin ') as tmp:
            for ad in ('kapi.py', 'kabuk.py'):
                hedef = Path(tmp) / 'extras/silme-kapisi' / ad
                hedef.parent.mkdir(parents=True, exist_ok=True)
                hedef.write_bytes(KAPI.with_name(ad).read_bytes())
            komut = kanca['command'].replace('python3', f'"{sys.executable}"', 1).replace('/tam/yol', Path(tmp).as_posix())
            sonuc_ = subprocess.run(komut, shell=True, input=b'{"tool_name":"Bash","tool_input":{"command":"ls"}}',
                                    capture_output=True, env=inherited_env(), timeout=30)
        # Kanca çıkışı 2 "engelle" demektir: dosya bulunamazsa her komut dururdu.
        self.assertEqual(sonuc_.returncode, 0, sonuc_.stderr.decode('utf-8', 'replace'))

    def test_hook_exit_codes(self):
        bom = self.kos('\ufeff' + json.dumps(self.olay('rm "/srv/kasa-Şule/not.md"'), ensure_ascii=False))
        self.assertEqual(bom.returncode, 2)
        self.assertIn('DURDU', bom.stderr)
        durdu = self.kos(self.olay('rm a.txt'))
        self.assertEqual((durdu.returncode, durdu.stdout), (2, ''))
        self.assertIn('KULLANICI_SOZU=', durdu.stderr)
        gecti = self.kos(self.olay("KULLANICI_SOZU='kullanmadığım olanları' rm a.txt"))
        self.assertEqual((gecti.returncode, gecti.stdout, gecti.stderr), (0, '', ''))
        self.assertEqual(self.kos(self.olay('rm a.txt', arac_adi='Read')).returncode, 0)
        self.assertEqual(self.kos(self.olay("KULLANICI_SOZU='uydurma söz' ls")).returncode, 0)

    def test_unverifiable_quote_stops_but_own_failure_does_not(self):
        okunamadi = self.kos(self.olay("KULLANICI_SOZU='kullanmadığım olanları' rm a", dokum=self.root / 'yok.jsonl'))
        self.assertEqual(okunamadi.returncode, 2)
        self.assertIn('okunamadı', okunamadi.stderr)
        for satir in ('{"message": {}}', '{"a":' + '[' * 200000 + ']' * 200000 + '}'):  # tanınmayan kayıt kapıyı açmaz
            bozuk = self.root / 'bozuk.jsonl'
            bozuk.write_text(satir + '\n', encoding='utf-8')
            self.assertEqual(self.kos(self.olay("KULLANICI_SOZU='kullanmadığım olanları' rm a", dokum=bozuk)).returncode, 2)
        for girdi in ('bozuk', '[]', '{"tool_name": "Bash"}'):
            with self.subTest(girdi):
                sonuc = self.kos(girdi)
                self.assertEqual(sonuc.returncode, 1)  # komutu durdurmaz, uyarıyı gösterir
                self.assertIn('denetlenemedi', sonuc.stderr)

    def test_dry_run_reports_without_running(self):
        hedef = self.root / 'kalsin.txt'
        hedef.write_text('x', encoding='utf-8')
        self.assertEqual(self.kos('', '--dene', 'git reset --hard').stdout.strip(), 'git reset --hard')
        self.assertEqual(self.kos('', '--dene', 'ls').stdout.strip(), 'serbest')
        self.kos('', '--dene', f'rm {hedef.as_posix()}')
        self.assertTrue(hedef.exists())

    def test_long_commands_do_not_hide_a_deletion(self):
        self.assertIsNotNone(kapi.neden('x=1 ' * 5000 + 'rm b', CWD))
        self.assertIsNone(kapi.neden("cat <<'E'\n" + 'satır\n' * 5000, CWD))

if __name__ == '__main__':
    unittest.main()
