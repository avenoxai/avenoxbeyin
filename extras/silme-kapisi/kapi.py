#!/usr/bin/env python3
"""Silme kapısı: Claude Code PreToolUse kancası (Bash).

Geri alınması zor bir komuttan (rm, find -delete, git reset --hard, DROP TABLE ...) önce ajandan
kullanıcının o işi isteyen cümlesini aynen alıntılamasını ister ve alıntıyı oturum dökümünde arar:

    KULLANICI_SOZU='eski kopyaları sil' rm -r ~/yedek-kopya

Alıntı kullanıcının mesajında ya da soru kartına verdiği cevapta geçmiyorsa komut çalışmaz (çıkış 2).
Güvenlik sınırı değildir; dikkatsizliği yakalar. Dosya yazmaz, ağ ve model çağrısı yapmaz.

    python3 kapi.py                     (PreToolUse JSON'u stdin'den)
    python3 kapi.py --dene "<komut>"    (komutu çalıştırmadan kararı yazar)
"""
import json
import os
import posixpath
import re
import shlex
import sys

EN_AZ = 4  # alıntının en az harf sayısı
GECICI = ('/tmp/', '/private/tmp/')
EV = os.path.expanduser('~').replace('\\', '/')
SOZ = re.compile(r"""^\s*KULLANICI_SOZU=(?:'([^']*)'|"([^"]*)")\s+""")
# Komutun önüne gelebilenler: değişken ataması ve sudo, env, timeout, xargs gibi sarmalayıcılar.
SECENEK = r"(?:\s+(?:-\S+(?:\s+(?!rm\b|shred\b)[\w.{}%@:/,$][\w.{}%@:/,$-]*)?|\w+=\S*|\d+[smhd]?|\$\{?\w+\}?)){0,12}"
ON_EK = (r"(?:(?:\w+=(?:'[^']*'|\"[^\"]*\"|\$\([^)]*\)|(?:\\.|[^\s;&|\\])*)"
         r"|(?:command|env|nice|ionice|time|timeout|exec|busybox|nohup|setsid|stdbuf|sudo|doas|xargs|parallel)" + SECENEK + r")\s+){0,6}")
KOMUT_BASI = (r"(?:^|[;&|()`{\n\"']|\b(?=(?:sudo|doas|xargs|parallel)\s)"
              r"|\b(?:ssh|(?:docker|podman|kubectl|docker\s+compose)\s+exec)\s[^;&|\n'\"]{0,200}?\s(?=(?:/usr)?(?:/bin/)?(?:rm|shred)\s)|\b(?:if|elif|while|until|then|do|else)\s|!\s)[ \t]*" + ON_EK +
              r"\\?(?:/usr)?(?:/local)?(?:/bin/)?")
GIT = (r"\bgit(?:\s+(?:-[Cc]|--(?:git-dir|work-tree|namespace))\s+(?:\"[^\"]*\"|'[^']*'|\S+)"
       r"|\s+--[\w-]+(?:=\S+)?){0,8}\s+")
KURALLAR = [(re.compile(kalip, bayrak), ad) for kalip, ad, bayrak in (
    (r"\bfind\b(?!\s+/tmp/(?!\S*\.\.)\w\S*\s+-)[^;&|\n]*\s-(?:delete\b|exec(?:dir)?\s+(?:\S*/)?rm\b)", 'find ile silme', 0),
    (r"\bfd(?:find)?\b[^;&|\n]*\s(?:-[xX]|--exec(?:-batch)?)\s+(?:\S*/)?rm\b", 'fd ile silme', 0),
    (GIT + r"reset\b[^;&|\n]*--hard", 'git reset --hard', 0),
    (GIT + r"clean\b[^;&|\n]*\s(?:-[a-zA-Z]*f|--force\b)", 'git clean -f', 0),
    (GIT + r"push\b[^;&|\n]*(?:--force(?![\w-])|--force-with-lease\b|\s-[a-zA-Z]*f[a-zA-Z]*\b|\s\+\S)", 'git push --force', 0),
    (GIT + r"push\b[^;&|\n]*\s(?:--delete\b|-d\b|:[\w/])", 'uzak dalı silme', 0),
    (GIT + r"branch\b[^;&|\n]*(?:\s-[a-zA-Z]*D\b|--delete\b[^;&|\n]*--force\b)", 'git branch -D', 0),
    (GIT + r"(?:checkout\s+(?:-\S+\s+){0,6}?(?:HEAD[~^\d]*\s+)?(?:--\s|-f\b|--force\b|\.(?:\s|$))|stash\s+(?:drop|clear)\b"
     r"|restore\s(?:(?![^;&|\n]*(?:--staged|-S\b))|(?=[^;&|\n]*(?:--worktree|-W\b))))",
     'git değişiklik atma', 0),
    (GIT + r"rm\b(?![^;&|\n]*--cached)", 'git rm', 0),
    (r"\bsystemctl(?:\s+-[-\w=]+)*\s+(?:stop|disable|mask)\b", 'systemctl stop/disable/mask', 0),
    (r"\bcrontab\b[^;&|\n]*\s-r\b", 'crontab -r', 0),
    (KOMUT_BASI + r"shred\b", 'kalıcı silme', 0),
    (r"\b(?:DROP\s+(?:TABLE|DATABASE)|DELETE\s+FROM|TRUNCATE\s+TABLE)\b", 'veritabanı silme', re.IGNORECASE),
)]
RM = re.compile(KOMUT_BASI + r"(?<!command -[vV] )rm\b(?!\s+--(?:help|version)\s*(?:[;&|\n)]|$))\s*([^;&|\n)`]*)")
CD = re.compile(r"""\bcd(?:[ \t]+("[^"]*"|'[^']*'|[^\s;&|)]+)|(?=\s*(?:[;&|\n)]|$)))""")
ATAMA = re.compile(r"""(?:^|[\s;&|(])(\w+)=("[^"]*"|'[^']*'|\$\([^)]*\)|[^\s;&|]*)""")
MKTEMP = re.compile(r'\$\(mktemp(?:\s+-[a-z]+)*(?:\s+/tmp/\S*|(?<=t)\s+[\w.-]+)?\s*\)')
HEREDOC = re.compile(r"^(?P<bas>[^\n]*?)<<-?\s*(['\"]?)(?P<etiket>\w+)\2(?P<kuyruk>[^\n]*)\n(?P<govde>.*?)\n[ \t]*(?P=etiket)\s*(?=\n|$)",
                     re.DOTALL | re.MULTILINE)
# Heredoc'u çalıştıran programlar; geçici veritabanına giden SQL sayılmaz
KABUK = re.compile(r"""(?:(?:^|[;&|(\s])(?:(?:/usr)?(?:/local)?/bin/)?(?:(?:bash|sh|zsh|ssh|su|psql|mysql|mariadb|duckdb)(?=[\s"');|&]|$)"""
                   r"""|sqlite3\b(?!\s+(?:-\w+\s+)*["']?/tmp/(?!\S*\.\.))|sudo\s+-[si]\b)|^\s*["']?\$\{?\w+\}?["']?\s*$)""")
DONGU = re.compile(r'\b(?:for|read)\s+(?:-\S+\s+)*(\w+)')
# Kullanıcı mesajının içine istemcinin eklediği metin
EKLENTI = re.compile(r'<(system-reminder|pasted_content)\b.*?(?:</\1\b[^>]*>|$)|\[Request interrupted by user[^\]]*\]',
                     re.DOTALL)


def norm(yazi):
    """Büyük-küçük harf ve boşluk farkını yok sayar (İ ve I dahil)."""
    return ' '.join(str(yazi).casefold().replace('\u0307', '').split())


def metni_ayikla(komut):
    """Dosyaya ya da başka bir programa giden heredoc, commit mesajı ve grep deseni komut değildir."""
    def heredoc(m):
        # Metni alan, satırdaki son basit komuttur (cd a; psql <<E) ya da boru hattının devamıdır (cat <<E | bash).
        bas = re.sub(r"""'[^']*'|"(?:[^"\\]|\\.)*\"""", lambda t: re.sub(r'[;&|]', ' ', t.group(0)), m.group('bas'))
        alan = re.split(r'&&|\|\||[;&]', bas)[-1]
        if re.match(r'\s*(?:done|fi|esac|\}|\))', alan):  # döngü ya da grup: metni içindeki komutlar okur
            alan = m.string[:m.end('bas')]
        boru = re.split(r'&&|\|\||;|(?<!>)&(?!>)', m.group('kuyruk'))[0]
        return m.group(0) if KABUK.search(alan) or KABUK.search(boru) else m.group('bas') + m.group('kuyruk')
    komut = HEREDOC.sub(heredoc, komut)
    komut = re.sub(r"""\btrap\s+(?:'([^']*)'|"([^"\\]*)")\s+[A-Z0-9]+\b""", lambda m: '; ' + (m.group(1) or m.group(2) or '') + ' ;', komut)
    komut = re.sub(r"""(\s-[mF]\s*)(?:"(?:[^"\\]|\\.)*"|'[^']*')""", r"\1''", komut)
    return re.sub(r"""(\b(?:grep|rg|egrep)\b(?:\s+-\S+)*\s+)(?:"(?:[^"\\]|\\.)*"|'[^']*')""", r"\1''", komut)


# Yanlış alarm ayıklaması izin listesiyle çalışır: yalnız yazı olduğu bilinen tırnaklar boşaltılır, tanınmayan her şey komut sayılır.
METIN_SECENEK = re.compile(r"--(?:not|notes?|neden|body|title|message|msg|metin|mesaj|aciklama|description|desc|subject|konu|baslik"
                           r"|ders|kanit|text|yorum|ozet|summary|reason|comment|karar|cevap|soru|dene)$")
METIN_PROGRAM = {'echo', 'printf', 'notify-send', 'gh', 'grep', 'egrep', 'fgrep', 'rg', 'sed', 'jq', 'test', '[', '[[', 'pytest',
                 'beyin.py'}
GIT_METIN = {'commit', 'tag', 'notes', 'log'}
GIT_SECENEK = re.compile(r'-[a-zA-Z]*m$|-[SG]$|--grep$')
CALISTIRAN = {'bash', 'sh', 'zsh', 'dash', 'ssh', 'eval', 'source', 'xargs', 'parallel', 'tee', 'at', 'batch', 'su', 'sudo',
              'doas', 'env', 'exec', 'command', 'docker', 'podman', 'find', 'watch', 'systemd-run', 'tmux', 'screen', 'script',
              'alias', 'codespace', 'crontab', 'trap'}
ZARARSIZ = {'echo', 'printf', 'cat', 'head', 'tail', 'grep', 'wc', 'sort', 'uniq', 'cut', 'tr', 'jq', 'column', 'fold', 'sed'}  # echo bunlara akabilir
CIKTI = {'echo', 'printf', 'sed', 'jq'}  # yazıyı çıktıya basar; çıktı çalıştırılabilecek bir yere gidiyorsa komut sayılır
SARMALAYICI = {'timeout', 'nohup', 'nice', 'ionice', 'time', 'stdbuf', 'setsid'}
ANAHTAR = {'if', 'then', 'do', 'else', 'elif', 'while', 'until', '!', '{'}


def _tirnak_sonu(k, i):
    """k[i]'de başlayan tırnağın bittiği yer ve içinde komut yerleştirme ($(...) ya da `...`) olup olmadığı."""
    if k[i] == "'":
        if i and k[i - 1] == '$':  # $'...' içinde ters bölü kaçışı geçerlidir
            j = i + 1
            while k[j] != "'":
                j += 2 if k[j] == '\\' else 1
            return j + 1, False
        return k.index("'", i + 1) + 1, False
    j, kod = i + 1, False
    while k[j] != '"':
        if k[j] == '\\':
            j += 2
        elif k[j] == '`':
            j, kod = k.index('`', j + 1) + 1, True
        elif k.startswith('$(', j):
            kod, derinlik, j = True, 1, j + 2
            while derinlik:
                if k[j] in '"\'':
                    j = _tirnak_sonu(k, j)[0]
                    continue
                derinlik += (k[j] == '(') - (k[j] == ')')
                j += 2 if k[j] == '\\' else 1
        else:
            j += 1
    return j + 1, kod


def _program(sozcukler):
    """Basit komutun programı (python3 a/b.py için b.py); değişken, tırnaklı ad ya da satır içi kod ise boş."""
    kalan = [s for s in sozcukler if s not in ANAHTAR]
    while kalan and (re.match(r'\w+=', kalan[0]) or kalan[0] in SARMALAYICI):
        sar = kalan.pop(0) in SARMALAYICI
        while sar and kalan and re.match(r'-|\d+[smhd]?$', kalan[0]):
            kalan.pop(0)
    if kalan and re.fullmatch(r'(?:\S*/)?python[\d.]*', kalan[0]):
        if kalan[1:2] == ['-m']:
            return kalan[2] if len(kalan) > 2 else ''
        kalan = [s for s in kalan[1:] if s in ('-c', '-') or not s.startswith('-')]
        if not kalan or not kalan[0].endswith('.py'):
            return ''
    ad = kalan[0] if kalan else ''
    return posixpath.basename(ad) if re.match(r'[\w./~[-]|\$\w+/', ad) and '"' not in ad else ''


def duz_yaziyi_ayikla(k):
    """Bilinen yazı argümanlarını (betik --not "...", echo "...", gh --body "...") ve kabuk yorumunu boşaltır; gerisine dokunmaz."""
    bosalt, hatlar = [], [[]]  # hat: boru hattındaki basit komutlar (sözcükler, tırnaklar, dosyaya yazıyor mu, $(...) içinde mi)
    sozcukler, tirnaklar, sozcuk, yazar, ic, onceki = [], [], '', False, False, ''

    def kapat(hat_bitti):
        nonlocal sozcukler, tirnaklar, yazar
        if sozcukler:
            hatlar[-1].append((sozcukler, tirnaklar, yazar, ic))
            sozcukler, tirnaklar, yazar = [], [], False
            if hat_bitti:
                hatlar.append([])

    i, n = 0, len(k)
    try:
        while i < n:
            c = k[i]
            onceki = k[i - 1] if i and k[i - 1] not in ' \t' else onceki
            if c == '\\':
                sozcuk += '' if k[i + 1:i + 2] == '\n' else k[i:i + 2]
                i += 2
            elif c in '"\'':
                son, kod = _tirnak_sonu(k, i)
                hedef = not sozcuk and onceki == '>'  # > "dosya"
                if not kod and not hedef and (sozcuk in ('', '*', '-S', '-G') or sozcuk.startswith('--') and sozcuk.endswith('=')):
                    tirnaklar.append((i + 1, son - 1, sozcuk.rstrip('=*') or (sozcukler[-1] if sozcukler else '')))
                sozcuk += '"'
                i = son
            elif c == '#' and not sozcuk and (i == 0 or k[i - 1] in ' \t\n;'):
                son = k.find('\n', i)
                son = n if son < 0 else son
                bosalt.append((i, son))
                i = son
            elif c in ' \t\n;&|()`<>':
                if sozcuk:
                    sozcukler.append(sozcuk)
                sozcuk = ''
                if c == '>' and not re.match(r'>>?\s*(?:&\d|/dev/null|[^\s;&|]+\.(?:md|log)\b)', k[i:i + 200]) and k[i - 1:i] != '>':
                    yazar = True
                if c == '&' and (k[i - 1:i] == '>' or k[i + 1:i + 2] == '>'):
                    pass  # 2>&1, &>
                elif c == '|' and k[i:i + 2] != '||':
                    kapat(False)
                elif c in '\n;&|()`':
                    kapat(True)
                    ic = c in '(`'
                    i += k[i:i + 2] in ('&&', '||')
                i += 1
            else:
                sozcuk += c
                i += 1
    except (IndexError, ValueError, RecursionError):
        return k
    if sozcuk:
        sozcukler.append(sozcuk)
    kapat(True)
    hepsi = {posixpath.basename(s) for hat in hatlar for komut in hat for s in komut[0]}
    grup_akar = re.search(r'(?:\)|\}|\b(?:done|fi|esac))\s*(?:\|(?!\|)|\d?>(?!\s*(?:&|/dev/null)))', k)  # done | bash, ) > a.sh
    for hat in hatlar:
        if any(posixpath.basename(s) in CALISTIRAN for komut in hat for s in komut[0]):
            continue
        for sozler, tirnak, dosyaya, yerlestirme in hat:
            ad = _program(sozler)
            if not ad:
                continue
            serbest = ad in METIN_PROGRAM
            akar = (grup_akar or any(komut[2] or _program(komut[0]) not in ZARARSIZ | {ad} for komut in hat)
                    or ad != 'gh' and yerlestirme or ad in ('echo', 'printf') and hepsi & CALISTIRAN)
            if ad in CIKTI:
                serbest = not akar
            elif ad == 'git' and not GIT_METIN & set(sozler):
                continue
            for bas, son, once in tirnak:
                if ad == 'gh' and once in ('--jq', '-q', '--template') and akar:
                    continue
                if serbest or METIN_SECENEK.match(once) or ad == 'git' and GIT_SECENEK.match(once):
                    bosalt.append((bas, son))
    for bas, son in sorted(bosalt, reverse=True):
        k = k[:bas] + k[son:]
    return k


def gecici_db_ayikla(k):
    """sqlite3 /tmp/deneme.db "DELETE ..." geçici veritabanıdır; kabuk ya da başka veritabanı açan ifade ayıklanmaz."""
    def bosalt(m):
        riskli = re.search(r'\$\(|`|attach|\.(?:sh|sys)', m.group(3), re.IGNORECASE)
        return m.group(0) if riskli or not gecici_mi(posixpath.normpath(m.group(2))) else m.group(1) + "''"
    return re.sub(r"""(\bsqlite3\s+(?:-\w+\s+)*["']?(/tmp/[^\s"'$]+)["']?\s+)("(?:[^"\\]|\\.)*"|'[^']*')""", bosalt, k)


def gecici_mi(yol):
    """/tmp altında belirli bir yol mu; /tmp'nin kendisi ve tamamı (/tmp/*) geçici sayılmaz."""
    return any(yol.startswith(kok) and yol[len(kok):].strip('*/') for kok in GECICI)


def tam_yol(yol, taban):
    yol = re.sub(r'^(?:~|\$HOME|\$\{HOME\})(?=/|$)', lambda _: EV, yol.strip('"\''))
    return posixpath.normpath(posixpath.join(taban or '/bilinmiyor', yol))


def gecici_degiskenler(once):
    """Aynı komutta /tmp yoluna ya da mktemp'e atanan değişkenler; son atama geçerlidir."""
    sonuc = {}
    for ad, deger in ATAMA.findall(once):
        deger = deger.strip('"\'')
        if gecici_mi(deger):
            sonuc[ad] = deger
        elif MKTEMP.fullmatch(deger):
            sonuc[ad] = '/tmp/mktemp'
        else:
            sonuc.pop(ad, None)
    for ad in DONGU.findall(once):
        sonuc.pop(ad, None)
    return sonuc


def burada_yaratildi(yol, once, tam):
    """Aynı komutta daha önce '>', cp ya da (önceden yoksa) touch ile yaratılan dosya."""
    y, ad, klasor = (re.escape(p) for p in (yol, posixpath.basename(yol), posixpath.dirname(yol)))
    return bool(re.search(r"(?<!>)>\s*['\"]?" + y + r"['\"]?(?:\s|$)", once)
                or re.search(r"\btouch\s+(?:[^;&|\n]*\s)?['\"]?" + y + r"['\"]?(?:[\s;&|]|$)", once)
                and not os.path.lexists(tam)
                or re.search(r"\bcp\s+(?:[^;&|\n]*\s)?(?:['\"]?\S*/" + ad + r"['\"]?\s+['\"]?" + klasor + r"/?['\"]?"
                             r"|[^;&|\n]*\s['\"]?" + y + r"['\"]?)\s*(?:[;&|\n]|$)", once))


def rm_tehlikeli(komut, cwd):
    """rm hedeflerinden biri /tmp dışındaysa ve bu komutta yaratılmadıysa True."""
    for m in RM.finditer(komut):
        once = komut[:m.start()]
        degiskenler = gecici_degiskenler(once)

        def ac(yol):
            return re.sub(r'\$\{?(\w+)\}?', lambda x: degiskenler.get(x.group(1), x.group(0)), yol)
        taban = cwd
        for c in CD.finditer(once):
            sonra = once[c.end():]
            if sonra.count(')') > sonra.count('('):
                continue  # alt kabuktaki cd dışarıyı etkilemez
            taban = tam_yol(ac(c.group(1) or '~'), taban) if c.group(1) != '-' else None
        hedef = re.sub(r'(?:^|(?<=\s))[\d&]?>>?\s*(?:[^\s\'">]+|$)', ' ', m.group(1))  # 2>/dev/null hedef değildir
        # rm tırnaklı bir metnin sonundaysa (sh -c '... rm -f /tmp/a') kapanan dış tırnak hedefin parçası değildir
        dis = re.fullmatch(r"""([^'"]*[^'"\s])['"]\s*(?:\d?>>?\s*[^\s'"]+\s*)*""", hedef)
        try:
            hedefler = [p for p in shlex.split(dis.group(1) if dis else hedef) if not p.startswith('-')]
        except ValueError:
            return True
        if not hedefler or any(('{' in ac(p) and '..' in p)
                               or not (gecici_mi(tam_yol(ac(p), taban)) or burada_yaratildi(p, once, tam_yol(ac(p), taban)))
                               for p in hedefler):
            return True
    return False


def neden(komut, cwd=None):
    """Kapıya takılan işlemin adı; komut serbestse None."""
    komut = gecici_db_ayikla(duz_yaziyi_ayikla(metni_ayikla(komut)).replace('\\\n', ' '))
    for kalip, ad in KURALLAR:
        if kalip.search(komut):
            return ad
    return 'rm (/tmp dışı)' if rm_tehlikeli(komut, cwd) else None


def temiz(icerik):
    """Mesajın metin blokları; istemcinin araya eklediği hatırlatma ve yapıştırılmış içerik çıkarılır."""
    if isinstance(icerik, list):
        icerik = ' '.join(str(b.get('text') or '') for b in icerik if isinstance(b, dict))
    return EKLENTI.sub(' ', icerik if isinstance(icerik, str) else '').strip()


def kullanici_sozleri(yol):
    """Kullanıcının yazdığı mesajlar ve AskUserQuestion kartına verdiği cevaplar.

    Aynı 'user' türüyle yazılan ama kullanıcının sözü olmayan kayıtlar atlanır: araç sonuçları, meta
    kayıtlar, sıkıştırma özeti, alt ajana yazılan istem ve '<' ile başlayan bildirimler."""
    kartlar = set()
    with open(yol, encoding='utf-8', errors='replace') as dokum:
        for satir in dokum:
            try:
                kayit = json.loads(satir)
            except ValueError:
                continue
            if not isinstance(kayit, dict):
                continue
            ek = kayit.get('attachment')
            if kayit.get('type') == 'attachment' and isinstance(ek, dict) and not kayit.get('isSidechain'):
                # ajan çalışırken yazılan mesaj; kökeni açıkça insan olmalı
                koken = ek.get('origin')
                if (ek.get('type') == 'queued_command' and isinstance(koken, dict) and koken.get('kind') == 'human'
                        and not ek.get('isMeta')):
                    yield temiz(ek.get('prompt'))
                continue
            mesaj = kayit.get('message')
            icerik = mesaj.get('content') if isinstance(mesaj, dict) else None
            bloklar = [b for b in icerik if isinstance(b, dict)] if isinstance(icerik, list) else []
            if kayit.get('type') == 'assistant':
                kartlar.update(b.get('id') for b in bloklar
                               if b.get('type') == 'tool_use' and b.get('name') == 'AskUserQuestion')
                continue
            if kayit.get('type') != 'user' or any(kayit.get(a) for a in ('isMeta', 'isCompactSummary', 'isSidechain')):
                continue
            sonuclar = [b for b in bloklar if b.get('type') == 'tool_result']
            if sonuclar:
                sonuc = kayit.get('toolUseResult')
                cevaplar = sonuc.get('answers') if isinstance(sonuc, dict) else None
                if isinstance(cevaplar, dict) and all(b.get('tool_use_id') in kartlar for b in sonuclar):
                    yield from (c for c in cevaplar.values() if isinstance(c, str))
                continue
            koken = kayit.get('origin')
            koken = koken.get('kind') if isinstance(koken, dict) else koken
            yazi = temiz(icerik)
            if koken in (None, 'human') and not yazi.startswith('<'):
                yield yazi


def karar(komut, dokum, cwd=None):
    """Komut durdurulacaksa ajana gösterilecek gerekçe, yoksa boş metin."""
    m = SOZ.match(komut)
    islem = neden(komut[m.end():] if m else komut, cwd)
    if not islem:
        return ''
    if not m:
        return (f"DURDU ({islem}): silme kapısı. Kullanıcının bu işi isteyen cümlesini bul ve yeniden oku; 'eski', "
                "'gereksiz', 'kullanmadığım' gibi sözcükler kapsamı daraltır, hedefler o kapsama uyuyor mu bak. "
                "Uyuyorsa komutun başına KULLANICI_SOZU='<kullanıcının mesajından aynen parça>' ekleyip yeniden dene. "
                "Kullanıcı bunu istemediyse çalıştırma, sor. Geçici dosyaları /tmp altında tutarsan rm serbest.")
    soz = norm(m.group(1) if m.group(1) is not None else m.group(2))
    if len(soz) < EN_AZ:
        return f'DURDU ({islem}): KULLANICI_SOZU çok kısa (en az {EN_AZ} harf).'
    try:
        if any(soz in norm(yazi) for yazi in kullanici_sozleri(dokum)):
            return ''
    except (OSError, TypeError, ValueError):
        return f'DURDU ({islem}): oturum dökümü okunamadı, alıntı doğrulanamıyor. Komutu kullanıcı kendisi çalıştırabilir.'
    return (f'DURDU ({islem}): KULLANICI_SOZU bu oturumda kullanıcının mesajlarında ve kart cevaplarında aynen geçmiyor. '
            'Cümleyi kopyala, kendin yazma; yoksa kullanıcıya sor.')


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    for akis in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(akis, 'reconfigure'):
            akis.reconfigure(encoding='utf-8', errors='replace')
    if len(argv) == 2 and argv[0] == '--dene':
        print(neden(SOZ.sub('', argv[1]), os.getcwd()) or 'serbest')
        return 0
    try:
        olay = json.load(sys.stdin)
        if olay.get('tool_name') != 'Bash':
            return 0
        komut = olay['tool_input']['command']
        gerekce = karar(komut, olay.get('transcript_path'), olay.get('cwd'))
    except Exception as hata:  # kancanın kendi arızası işi durdurmaz
        print(f'silme-kapisi: denetlenemedi ({type(hata).__name__})', file=sys.stderr)
        return 0
    if gerekce:
        print(gerekce, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
