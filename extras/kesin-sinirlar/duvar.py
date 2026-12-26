#!/usr/bin/env python3
"""Kesin sınırlar: Kurallar.md'deki işaretli satırları Claude Code ve Codex PreToolUse engeline çevirir.

    - Force-push ve reset --hard yok. <!-- beyin-guard: git-destructive -->
    - Beyinde kod yazılmaz. <!-- beyin-guard: no-code-in-vault -->

Serbest metinden kural çıkarılmaz; yalnız aşağıdaki GUARDS adları tanınır. Engelde çıkış kodu 2 ve
stderr'de gerekçe. Kancanın kendi arızası çıkış 1'dir: araç çalışır, istemci hatayı gösterir.
Güvenlik sınırı değildir. Dosya yazmaz, ağ ve model çağrısı yapmaz.

    python3 duvar.py kanca --kurallar <Kurallar.md> --kasa <kasa>    (olay stdin'den)
    python3 duvar.py durum --kurallar <Kurallar.md>
"""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import sys
import unicodedata

GUARDS = {
    'git-destructive': 'zorla push, reset --hard, clean -f, filter-branch, filter-repo',
    'no-code-in-vault': 'kasaya kod dosyası yazma',
}
ISARET = re.compile(r'<!--[ \t]*beyin-guard:([^<>]*)-->')
# Satır başındaki ```kod``` satır içi koddur: backtick çitin devamında backtick bulunmaz (#1713).
# Çit liste işaretinin satırında açılabilir (1. ```bash), orada kapanmaz. ~~~eski~~~ üstü çizili yazıdır.
CIT = re.compile(r'([ \t]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)*)(?:\[[^\]]\][ \t]+)?(`{3,}(?=[^`]*$)|~{3,}(?!~|.*~~))(.*)')
KOD = frozenset('.py .pyw .js .mjs .cjs .ts .tsx .jsx .ps1 .psm1 .sh .bash .bat .cmd .go .rs .java .kt .c .cc .cpp '
                '.h .hpp .cs .rb .php .lua .swift .ipynb'.split())
# Sarmalayıcı ve değerini ayrı sözcükte alan seçenekleri (sudo -u kişi, timeout -k 5, env -u AD)
SARMAL = {'sudo': '-u -g -h -p -C -D -R -T -U', 'doas': '-u -C', 'env': '-u -C -S', 'timeout': '-k -s', 'nice': '-n',
          'ionice': '-c -n -p', 'stdbuf': '-i -o -e', 'xargs': '-I -n -P -L -s -d -E -a', 'exec': '-a',
          'runuser': '-u -g -G', 'flock': '-w -E', 'systemd-run': '-p -u -E -M -H --unit --property --setenv', 'busybox': '',
          **dict.fromkeys(('command', 'builtin', 'time', 'nohup', 'setsid', 'then', 'do', 'else', 'elif', 'if', 'while',
                           'until', '!', '{'), '')}
KABUK = {'bash', 'sh', 'zsh', 'dash', 'pwsh', 'powershell'}
ITEN, GERI = {'pushd', 'push-location'}, {'popd', 'pop-location'}
CD = {'cd', 'chdir', 'set-location', 'sl'} | ITEN
YAZAN = {'out-file', 'set-content', 'add-content', 'tee-object'}  # tee, PowerShell'de Tee-Object'tir
PS_YOL = {'-filepath', '-path', '-literalpath'}
PS_ANAHTAR = {'-append', '-asbytestream', '-confirm', '-force', '-noclobber', '-nonewline', '-passthru'}  # değer almaz
GIT_DEGERLI = {'-C', '-c', '--git-dir', '--work-tree', '--namespace', '--exec-path', '--config-env'}
# Sonlandırıcı her sözcük olabilir (<<\EOF, <<'SON-NOT'). Kapanış satırı ona eşittir; yalnız <<- baştaki sekmeleri atar.
HEREDOC = re.compile(r"""^(?P<bas>[^\n]*?)(?<!<)<<(?!<)(?P<sekme>-)?[ \t]*"""
                     r"""(?:(?P<tirnak>['"])(?P<son>[^\n]{1,80}?)(?P=tirnak)|\\?(?P<yalin>[^\s'"\\`;|&<>()]+))"""
                     r"""(?P<kalan>[^\n]*)\n.*?^(?(sekme)\t*)(?:(?P=son)|(?P=yalin))\r?$""", re.DOTALL | re.MULTILINE)
PS_METIN = re.compile(r"@(['\"])[ \t]*\n.*?\n\1@", re.DOTALL)
# Codex yaması: içerik '+', '-' ya da boşlukla başlar, başlık satırıyla karışmaz. Silme kod yazmak değildir;
# taşınan dosyanın eski yolu da silinir, o yüzden yalnız 'Move to' yolu sayılır.
YAMA_YOLU = re.compile(r'^\*\*\* (?:Add File|Update File|Move to):(?!.*\n\*\*\* Move to:)(.+)$', re.MULTILINE)


def isaretler(metin):
    """(satır no, ad) listesi. Kod bloğundaki örnekler sayılmaz; kapanmamış blok hiçbir işareti gizlemez."""
    sonuc, blok, girinti, bekleyen = [], '', 0, []
    for no, satir in enumerate(metin.splitlines(), 1):
        cit = CIT.match(satir)
        adlar = [(no, ad.strip()) for ad in ISARET.findall(satir)]
        if blok and satir.lstrip().startswith(blok) and not satir.strip().strip(blok[0]):  # en az açılış kadar uzun
            blok, bekleyen = '', []
            continue
        dolu = satir.expandtabs(4)
        if blok and dolu.strip() and len(dolu) - len(dolu.lstrip()) < girinti:  # liste maddesi bitti, blok da
            sonuc += bekleyen
            blok, bekleyen = '', []
        if blok:
            bekleyen += adlar
        elif cit:
            blok = cit.group(2)
            girinti = len(cit.group(1).expandtabs(4)) if cit.group(1).strip() else 0
        else:
            sonuc += adlar
    return sonuc + bekleyen


def kural_metni(yol):
    """Kural dosyasının metni. İşaretler ASCII'dir; ANSI ya da UTF-16 kayıt engeli kapatmasın."""
    veri = yol.read_bytes()
    kodlama = 'utf-16' if veri.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
    # BOM'suz UTF-16'da her ASCII harfin yanında bir NUL durur; atılınca işaretler yine okunur.
    return veri.decode(kodlama, errors='replace').replace('\0', '')


def parcala(komut, powershell=False):
    """Kabuk metnini olaylara böler: ('komut', sözcükler), ('yaz', hedef), ('(',), (')',).

    Tırnak içi tek sözcüktür, işleç sayılmaz. Tam bir kabuk çözümleyicisi değildir."""
    kacis = '`' if powershell else '\\'
    blok = powershell and powershell != 'cmd'  # cmd'de süslü parantez sözcüğün parçasıdır: HEAD@{1}
    olaylar, sozcukler, sozcuk, tirnak, yaz = [], [], None, None, False
    dis, desen = [], 0  # açık parantezlerin kapanışı ve dıştaki komutun durumu; açık case sayısı
    i, n = 0, len(komut)

    def bitir_sozcuk():
        nonlocal sozcuk, yaz
        if sozcuk is not None:
            if yaz:
                olaylar.append(('yaz', sozcuk))
                yaz = False
            else:
                sozcukler.append(sozcuk)
        sozcuk = None

    def bitir_komut():
        nonlocal sozcukler, yaz, desen
        bitir_sozcuk()
        yaz = False
        if sozcukler:
            olaylar.append(('komut', sozcukler))
            ilk = soy(sozcukler)[:1]
            desen = max(0, desen + (ilk == ['case']) - (ilk == ['esac']))
        sozcukler = []

    def disa_don():
        nonlocal sozcukler, sozcuk, yaz, desen
        olaylar.append((')',))
        _, sozcukler, sozcuk, yaz, desen = dis.pop()

    while i < n:
        h = komut[i]
        if tirnak:
            if h == tirnak:
                tirnak = None
            elif h == kacis and tirnak == '"' and i + 1 < n and komut[i + 1] in '"\\$`':
                i += 1
                sozcuk += komut[i]
            else:
                sozcuk += h
        elif h in '"\'':
            tirnak, sozcuk = h, sozcuk or ''
        elif h == kacis and i + 1 < n:
            i += 1
            if komut[i] not in '\r\n':
                sozcuk = (sozcuk or '') + komut[i]
        elif h == '#' and sozcuk is None:
            while i + 1 < n and komut[i + 1] != '\n':
                i += 1
        elif h in ' \t\r':
            bitir_sozcuk()
        elif h == '>':
            if sozcuk is not None and (sozcuk.isdigit() or sozcuk == '*'):
                sozcuk = None  # 2> gibi akış numarası
            bitir_sozcuk()
            while i + 1 < n and komut[i + 1] in '>|':
                i += 1
            if i + 1 < n and komut[i + 1] == '&':  # 2>&1
                i += 1
                while i + 1 < n and (komut[i + 1].isdigit() or komut[i + 1] == '-'):
                    i += 1
            else:
                yaz = True
        elif h == '&' and i + 1 < n and komut[i + 1] == '>':  # &> dosya
            bitir_sozcuk()
        elif h == '(' or (h == '`' and not powershell and not (dis and dis[-1][0] == h)):
            # $(...) ve `...` dıştaki komutun sözcüğüdür, komut kapanıştan sonra sürer: git push origin $(...) --force.
            # PowerShell'de argüman $ olmadan da yazılır: git push origin (git branch --show-current) --force
            if h == '`' or (sozcuk or '').endswith('$') or powershell and 'git' in map(program, soy(sozcukler[:9], powershell)[:1]):
                sozcuk = (sozcuk or '').removesuffix('$') + '$'
            else:
                bitir_komut()
            olaylar.append(('(',))
            dis.append((')' if h == '(' else h, sozcukler, sozcuk, yaz, desen))
            sozcukler, sozcuk, yaz, desen = [], None, False, 0
        elif h == ')' or (h == '`' and not powershell):
            bitir_komut()
            if dis and dis[-1][0] == h and not (desen and h == ')'):  # case içindeki 'desen)' bir şey kapatmaz
                disa_don()
        elif blok and h == '{' and (sozcuk or '').endswith('$') and '}' in komut[i:]:  # ${ad} değişkendir
            son = komut.index('}', i)
            sozcuk += komut[i:son + 1]
            i = son
        elif h in ';|&\n' or (blok and h in '{}'):  # try {git push -f}
            bitir_komut()
        else:
            sozcuk = (sozcuk or '') + h
        i += 1
    bitir_komut()
    while dis:  # kapanmayan $( dıştaki komutu yutmasın
        disa_don()
        bitir_komut()
    return olaylar


def program(sozcuk):
    return re.split(r'[\\/]', sozcuk)[-1].lower().removesuffix('.exe')


def _env_split(metin):
    """env -S / --split-string metnini sözcüklere böler (kapi.py ile aynı)."""
    try:
        return shlex.split(metin)
    except ValueError:
        return metin.split()


def soy(sozcukler, powershell=False):
    """Baştaki değişken atamalarını, sudo, env, then gibi sarmalayıcıları ve env $(cat .env) git ... içindeki $(...)'ı atar."""
    if powershell and sozcukler and sozcukler[0][:1] in ('$', '['):  # $x = git push, [string[]]$x+=git push, $a, $b = git push
        k = next((k for k, s in enumerate(sozcukler) if '=' in s), None)
        if k is not None:
            deger = sozcukler[k].split('=', 1)[1]
            sozcukler = ([deger] if deger else []) + sozcukler[k + 1:]
    i, sarmal = 0, None
    while i < len(sozcukler):
        sozcuk = sozcukler[i]
        if sarmal == 'env' and sozcuk.startswith('-'):
            m = re.match(r'(?:-[^-uC]*S|--split-string(?:=|$))', sozcuk)
            if m:
                metin = sozcuk[m.end():]
                kalan = sozcukler[i + 1:]
                if not metin and kalan:
                    metin, kalan = kalan[0], kalan[1:]
                sozcukler = [*_env_split(metin), *kalan]
                i, sarmal = 0, 'env'
                continue
        if program(sozcuk) in SARMAL:
            sarmal = program(sozcuk)
        elif sarmal and sozcuk.startswith('-'):
            i += sozcuk in SARMAL[sarmal].split()
        elif not (re.match(r'\w+=', sozcuk) or not sozcuk.strip('$') or sarmal == 'timeout' and re.fullmatch(r'[\d.]+[smhd]?', sozcuk)):
            if sarmal == 'flock':
                sarmal = None
                i += 1
                continue
            break
        i += 1
    return sozcukler[i:]


def git_nedeni(argumanlar):
    """git'ten sonraki sözcükler geri alınamaz bir işse adı, değilse None."""
    i = 0
    while i < len(argumanlar) and argumanlar[i].startswith('-'):
        i += 2 if argumanlar[i] in GIT_DEGERLI else 1
    if i >= len(argumanlar):
        return None
    alt, kalan = argumanlar[i], argumanlar[i + 1:]
    if '--' in kalan and alt != 'push':  # sonrası dosya adıdır; push'ta '+dal' yine zorlar
        kalan = kalan[:kalan.index('--')]
    # clean -e<desen> ve push -o<değer> kümesinin kalanı seçenek harfi değildir
    kisa = ''.join(re.split('e' if alt == 'clean' else 'o', a[1:])[0] for a in kalan if re.match(r'-[a-zA-Z]', a))
    if 'n' in kisa and alt in ('push', 'clean') or '--dry-run' in kalan:
        return None
    if alt == 'push' and ('f' in kisa or any(re.match(r'--force(?:-with-lease(?:=|$)|$)|--mirror$|\+.', a) for a in kalan)):
        return 'zorla push'
    if alt == 'reset' and '--hard' in kalan:
        return 'git reset --hard'
    if alt == 'clean' and ('f' in kisa or '--force' in kalan):
        return 'git clean -f'
    if alt in ('filter-branch', 'filter-repo'):
        return f'git {alt}'
    return None


def coz(yol, cwd):
    """Mutlak yol; değişken içeren ya da tabanı bilinmeyen yol için None."""
    yol = re.sub(r'^(?:~|\$HOME|\$\{HOME\}|\$env:USERPROFILE)(?=[\\/]|$)',
                 lambda _: os.path.expanduser('~'), yol, flags=re.IGNORECASE)
    if os.name == 'nt':
        yol = re.sub(r'^/([a-zA-Z])(?=/|$)', r'\1:/', yol)  # Git Bash: /c/Users
    if not yol or '$' in yol or '%' in yol:
        return None
    if not os.path.isabs(yol):
        if cwd is None:
            return None
        yol = os.path.join(cwd, yol)
    return os.path.realpath(yol)


def kasada_kod(yol, kasa, serbest=()):
    """Yol kasada ve Beyin'in yönetmediği bir kod dosyasıysa True."""
    if yol is None or os.path.splitext(yol)[1].lower() not in KOD:
        return False
    try:
        goreli = os.path.relpath(*(os.path.normcase(unicodedata.normalize('NFC', y)) for y in (yol, os.path.realpath(os.path.expanduser(kasa)))))
    except ValueError:  # Windows'ta başka sürücü
        return False
    parcalar = goreli.replace('\\', '/').split('/')
    if any(p.startswith('.') for p in parcalar[:-1]):  # kasa dışı (..) ya da .claude, .agents gibi klasör
        return False
    if len(parcalar) == 1 and (parcalar[0] == 'beyin.py' or parcalar[0].endswith('.cmd')):
        return False
    klasorler = [os.path.normcase(unicodedata.normalize('NFC', s)).replace('\\', '/').strip('/').split('/') for s in serbest]
    return not any(parcalar[:len(k)] == k for k in klasorler)


def yazma_hedefleri(ad, argumanlar):
    if ad in ('tee', 'touch'):
        return [a for a in argumanlar if not a.startswith('-')]
    if ad == 'dd':
        return [a[3:] for a in argumanlar if a.startswith('of=') and a[3:]]
    if ad == 'sed':
        yerinde, ifadeler, hedefler, i = False, 0, [], 0
        while i < len(argumanlar):
            a = argumanlar[i]
            if a == '--':
                hedefler.extend(argumanlar[i + 1:])
                break
            if a == '--in-place' or a.startswith('--in-place=') or re.match(r'-[a-zA-Z]*i', a):
                yerinde = True
            elif a in ('-e', '-f', '--expression', '--file'):
                ifadeler += 1
                i += 1
            elif a and not a.startswith('-'):  # macOS'ta sed -i '' ifade dosya
                hedefler.append(a)
            i += 1
        if not yerinde:
            return []
        return hedefler if ifadeler else hedefler[1:]
    if ad == 'curl':
        hedefler, i = [], 0
        while i < len(argumanlar):
            a = argumanlar[i]
            if a in ('-o', '--output') and i + 1 < len(argumanlar):
                hedefler.append(argumanlar[i + 1])
                i += 1
            elif a.startswith('--output='):
                hedefler.append(a.split('=', 1)[1])
            elif re.fullmatch(r'-[A-Za-z]*o', a) and i + 1 < len(argumanlar):
                hedefler.append(argumanlar[i + 1])
                i += 1
            i += 1
        return hedefler
    if ad == 'wget':
        hedefler, i = [], 0
        while i < len(argumanlar):
            a = argumanlar[i]
            if (a == '--output-document' or re.fullmatch(r'-[A-Za-z]*O', a)) and i + 1 < len(argumanlar):
                hedefler.append(argumanlar[i + 1])
                i += 1
            elif a.startswith('--output-document='):
                hedefler.append(a.split('=', 1)[1])
            i += 1
        return hedefler
    if ad in YAZAN:
        kucuk = [a.lower() for a in argumanlar]
        if '-whatif' in kucuk:
            return []
        i, hedef = 0, None
        while i < len(argumanlar):
            if kucuk[i] in PS_YOL:
                hedef = ''.join(argumanlar[i + 1:i + 2])
                break
            if kucuk[i].startswith('-'):
                i += kucuk[i] not in PS_ANAHTAR
            elif hedef is None:
                hedef = argumanlar[i]
            i += 1
        return (hedef or '').split(',')
    return []


def _find_exec_komutlari(argumanlar):
    """find -exec / -execdir / -ok / -okdir alt komutları (her biri shlex.join metni)."""
    komutlar, i = [], 0
    while i < len(argumanlar):
        if argumanlar[i] in ('-exec', '-execdir', '-ok', '-okdir'):
            i += 1
            kalan = []
            while i < len(argumanlar) and argumanlar[i] not in (';', '+'):
                kalan.append(argumanlar[i])
                i += 1
            if kalan:
                komutlar.append(shlex.join(kalan))
        i += 1
    return komutlar


def ic_komut(ad, argumanlar):
    """Başka bir komutu çalıştıran eval, git submodule foreach ve cmd /c için (iç komut, powershell değeri), yoksa None."""
    if ad == 'eval':
        return ' '.join(argumanlar), False
    if ad == 'git':
        i = 0
        while i < len(argumanlar) and argumanlar[i].startswith('-'):
            i += 2 if argumanlar[i] in GIT_DEGERLI else 1
        kalan = [a for a in argumanlar[i:i + 3] if a not in ('-q', '--quiet')]
        if kalan[:2] != ['submodule', 'foreach']:
            return None
        ic = argumanlar[argumanlar.index('foreach', i) + 1:]
        while ic and ic[0].startswith('-'):  # --recursive, -q
            ic = ic[1:]
        # Tek sözcüğü kabuk yeniden okur, birden çok sözcük olduğu gibi çalışır
        return (ic[0] if len(ic) == 1 else shlex.join(ic)), False
    if ad == 'cmd':
        for i, a in enumerate(argumanlar):
            m = re.match(r'(?:/[^/ck]*)*/[ck]', a, re.IGNORECASE)  # Git Bash'te //c; /s/c ve /c"komut" da geçerlidir
            if m:
                kalan = ([a[m.end():]] if a[m.end():] else []) + argumanlar[i + 1:]
                if len(kalan) > 1:  # Windows boşluklu sözcüğü tırnağıyla iletir: git -C "a b" reset --hard
                    kalan = [f'"{s}"' if not s or re.search(r'\s', s) else s for s in kalan]
                # cmd'de komutu & ve | böler; echo'daki parantez ve noktalı virgül metindir
                ic = re.sub(r'((?:^|[&|(])\s*)@?(?:echo|rem)\b(?:"[^"]*"|[^"&|>])*', r'\1', ' '.join(kalan), flags=re.IGNORECASE)
                return ic, 'cmd'  # ters bölü kaçış değil, yol ayırıcıdır
    return None


def kabuga_gider(m):
    """Heredoc'u okuyan komut (cd a; bash <<E) ya da boru hattının devamı (cat <<E | bash) bir kabuk mu."""
    okuyan = re.split(r'[;&|]', m.group('bas'))[-1] + ' ' + re.split(r'&&|\|\||;', m.group('kalan'))[0]
    return any(program(s) in KABUK for s in okuyan.replace('|', ' ').split())


def kabuk_nedeni(komut, cwd, acik, kasa, serbest=(), powershell=False, derinlik=0):
    """Komut bir sınıra takılıyorsa (guard adı, ne olduğu), yoksa None."""
    if powershell:
        komut = PS_METIN.sub("''", komut)
    elif '\n' in komut:  # tek satırda heredoc olmaz; uzun satırda aramak iç komutla birlikte kancanın süresini aşar
        # Kabuğa verilmeyen heredoc gövdesi komut değil metindir.
        komut = HEREDOC.sub(lambda m: m.group(0) if kabuga_gider(m) else m.group('bas') + m.group('kalan'), komut)
    yigin, onceki, itilen = [], None, None  # itilen: pushd yığını, (klasör, altındaki yığın)
    for olay in parcala(komut, powershell):
        if olay[0] == '(':
            yigin.append((cwd, onceki, itilen))
            continue
        if olay[0] == ')':
            cwd, onceki, itilen = yigin.pop() if yigin else (cwd, onceki, itilen)
            continue
        if olay[0] == 'yaz':
            hedefler = [olay[1]]
        else:
            sozcukler = soy(olay[1], powershell)
            if not sozcukler:
                continue
            ad, argumanlar = program(sozcukler[0]), sozcukler[1:]
            if ad in GERI:
                if itilen:  # boşsa popd hata verir, klasör değişmez
                    (cwd, itilen), onceki = itilen, cwd
                continue
            if ad in CD:
                # Klasörsüz Push-Location yalnız bulunulan yeri iter, cd ise eve gider
                yer = [a for a in argumanlar if a == '-' or not a.startswith('-')] or ['.' if ad in ITEN else '~']
                if ad in ITEN:
                    itilen = (cwd, itilen)
                cwd, onceki = onceki if yer[0] == '-' else coz(yer[0], cwd), cwd
                continue
            if ad == 'git' and 'git-destructive' in acik:
                neden = git_nedeni(argumanlar)
                if neden:
                    return 'git-destructive', neden
            ic = ic_komut(ad, argumanlar) if derinlik < 3 else None
            if ic:
                # foreach her alt modülün kendi klasöründe çalışır; hangisi olduğu bilinmez
                neden = kabuk_nedeni(ic[0], cwd if ad in ('cmd', 'eval') else None, acik, kasa, serbest, ic[1], derinlik + 1)
                if neden:
                    return neden
            if ad == 'find' and derinlik < 3:
                for alt_komut in _find_exec_komutlari(argumanlar):
                    neden = kabuk_nedeni(alt_komut, cwd, acik, kasa, serbest, False, derinlik + 1)
                    if neden:
                        return neden
            if ad in KABUK and derinlik < 3:
                ps = ad in ('pwsh', 'powershell')  # -Command kalan bütün sözcükleri alır
                for i, a in enumerate(argumanlar[:-1]):
                    if ps and re.fullmatch(r'-f(?:ile)?|.*\.ps1', a, re.IGNORECASE):
                        break  # kalanı betiğin kendi argümanıdır
                    # -exec bypass ve -ec <base64> komut metni değildir
                    if (len(a) > 1 and '-command'.startswith(a.lower())) if ps else re.fullmatch(r'-[a-z]*c', a, re.IGNORECASE):
                        ic = ' '.join(argumanlar[i + 1:]) if ps else argumanlar[i + 1]
                        neden = kabuk_nedeni(ic, cwd, acik, kasa, serbest, ps, derinlik + 1)
                        if neden:
                            return neden
                        break
            hedefler = yazma_hedefleri(ad, argumanlar)
        if 'no-code-in-vault' in acik:
            for hedef in hedefler:
                if kasada_kod(coz(hedef, cwd), kasa, serbest):
                    return 'no-code-in-vault', hedef
    return None


def karar(olay, acik, kasa, serbest=(), powershell=False):
    """PreToolUse olayı bir sınıra takılıyorsa (guard adı, ne olduğu), yoksa None."""
    arac, girdi = olay.get('tool_name'), olay.get('tool_input') or {}
    cwd = olay.get('cwd') or os.getcwd()
    if arac in ('Bash', 'PowerShell'):
        return kabuk_nedeni(str(girdi.get('command') or ''), cwd, acik, kasa, serbest, powershell or arac == 'PowerShell')
    if 'no-code-in-vault' not in acik:
        return None
    if arac == 'apply_patch':  # Codex: yamanın metni command alanındadır
        yollar = [y.strip() for y in YAMA_YOLU.findall(str(girdi.get('command') or ''))]
        yollar += ['./' + y for y in yollar if y.startswith('~')]  # yama ~ işaretini açmayabilir: kasada ~ adlı klasör
    elif arac in ('Write', 'Edit', 'MultiEdit', 'NotebookEdit'):
        yollar = [girdi.get('file_path') or girdi.get('notebook_path') or '']
    else:
        return None
    for yol in yollar:
        if yol and kasada_kod(os.path.realpath(os.path.join(cwd, os.path.expanduser(yol))), kasa, serbest):
            return 'no-code-in-vault', yol
    return None


class DosyaHatasi(Exception):
    pass


def kurallari_oku(yol):
    try:
        return kural_metni(yol)
    except OSError as hata:
        if os.path.islink(yol) and not os.path.exists(yol):
            neden = 'olmayan bir dosyaya bağlantı. Bağlantıyı düzelt.'
        elif os.path.isdir(yol):
            neden = 'bir dosya değil, klasör. --kurallar ile Kurallar.md dosyasının yolunu ver.'
        elif isinstance(hata, FileNotFoundError):
            neden = 'bulunamadı. --kurallar yolunu düzelt.'
        elif isinstance(hata, PermissionError):
            neden = 'için okuma izni yok. Dosyanın iznini düzelt.'
        else:
            neden = f'okunamadı ({type(hata).__name__}). Diski ve yolu denetle.'
        raise DosyaHatasi(f'{yol} {neden}') from None


def kanca(args):
    acik = {ad for _, ad in isaretler(kurallari_oku(args.kurallar))} & GUARDS.keys()
    if 'no-code-in-vault' in acik and not args.kasa:
        raise ValueError('no-code-in-vault için --kasa gerekli')
    neden = karar(json.loads(sys.stdin.buffer.read().decode('utf-8-sig')), acik, args.kasa, args.serbest,
                  args.powershell)
    if not neden:
        return 0
    guard, ne = neden
    yol = ('Kodu kasanın dışındaki proje klasörüne yaz, kasada notunu ve bağlantısını tut.' if guard == 'no-code-in-vault'
           else 'Geri alınabilir yolu kullan: yeni commit, git revert ya da git stash.')
    print(f'DUVAR ({guard}): {ne} engellendi. Bu, kullanıcının Kurallar.md dosyasındaki kesin sınırıdır; '
          f'başka bir komutla dolaşma. {yol} Gerçekten gerekiyorsa kullanıcıya söyle, kendisi çalıştırsın.',
          file=sys.stderr)
    return 2


def durum(args):
    bulunan = isaretler(kurallari_oku(args.kurallar))
    for ad, aciklama in GUARDS.items():
        satirlar = ', '.join(str(no) for no, a in bulunan if a == ad)
        print(f'{ad}: ' + (f'işaretli (satır {satirlar})' if satirlar else 'işaret yok, yalnız metin') + f' - {aciklama}')
    bilinmeyen = [(no, ad) for no, ad in bulunan if ad not in GUARDS]
    for no, ad in bilinmeyen:
        print(f'satır {no}: "{ad}" tanınmıyor, engel kurulmadı')
    return 1 if bilinmeyen else 0


def main(argv=None):
    for akis in (sys.stdout, sys.stderr):
        if hasattr(akis, 'reconfigure'):
            akis.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(description='Kurallar.md içindeki işaretli kesin sınırlar')
    alt = parser.add_subparsers(dest='islem', required=True)
    for ad, islev in (('kanca', kanca), ('durum', durum)):
        p = alt.add_parser(ad)
        p.add_argument('--kurallar', type=Path, required=True)
        p.set_defaults(islev=islev)
        if ad == 'kanca':
            p.add_argument('--kasa')
            p.add_argument('--serbest', action='append', default=[], help='kasada kod yazılabilen klasör')
            p.add_argument('--powershell', action='store_true', help='Bash adıyla gelen komut PowerShell (Windows Codex)')
    try:
        args = parser.parse_args(argv)
        args.kurallar = args.kurallar.expanduser()
        if getattr(args, 'kasa', None):
            args.kasa = os.path.expanduser(args.kasa)
        return args.islev(args)
    except SystemExit as cikis:  # argparse hatası 2 döner; Claude Code bunu engel sayardı
        return 1 if cikis.code else 0
    except DosyaHatasi as hata:
        print(f'kesin-sinirlar: denetlenemedi. {hata}', file=sys.stderr)
        return 1
    except Exception as hata:
        print(f'kesin-sinirlar: denetlenemedi ({type(hata).__name__}: {hata})', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
