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
SECENEK = r"(?:\s+(?:-\S+(?:\s+(?!rm\b|shred\b)[\w.{}%@:/,][\w.{}%@:/,-]*)?|\w+=\S*|\d+[smhd]?)){0,12}"
ON_EK = (r"(?:(?:\w+=(?:'[^']*'|\"[^\"]*\"|\$\([^)]*\)|(?:\\.|[^\s;&|\\])*)"
         r"|(?:command|env|nice|ionice|time|timeout|exec|busybox|nohup|setsid|stdbuf|sudo|doas|xargs)" + SECENEK + r")\s+){0,6}")
KOMUT_BASI = (r"(?:^|[;&|(`{\n\"']|\b(?=(?:sudo|doas|xargs)\s)|\b(?:if|elif|while|until|then|do|else)\s|!\s)[ \t]*" + ON_EK +
              r"\\?(?:/usr)?(?:/bin/)?")
GIT = (r"\bgit(?:\s+(?:-[Cc]|--(?:git-dir|work-tree|namespace))\s+(?:\"[^\"]*\"|'[^']*'|\S+)"
       r"|\s+--[\w-]+(?:=\S+)?){0,8}\s+")
KURALLAR = [(re.compile(kalip, bayrak), ad) for kalip, ad, bayrak in (
    (r"\bfind\b[^;&|\n]*\s-(?:delete\b|exec(?:dir)?\s+(?:\S*/)?rm\b)", 'find ile silme', 0),
    (GIT + r"reset\b[^;&|\n]*--hard", 'git reset --hard', 0),
    (GIT + r"clean\b[^;&|\n]*\s(?:-[a-zA-Z]*f|--force\b)", 'git clean -f', 0),
    (GIT + r"push\b[^;&|\n]*(?:--force\b|--force-with-lease\b|\s-[a-zA-Z]*f[a-zA-Z]*\b|\s\+\S)", 'git push --force', 0),
    (GIT + r"branch\b[^;&|\n]*(?:\s-[a-zA-Z]*D\b|--delete\b[^;&|\n]*--force\b)", 'git branch -D', 0),
    (GIT + r"(?:checkout\s+(?:-\S+\s+){0,6}?(?:HEAD\s+)?(?:--\s|-f\b|--force\b|\.(?:\s|$))|stash\s+(?:drop|clear)\b"
     r"|restore\s(?:(?![^;&|\n]*(?:--staged|-S\b))|(?=[^;&|\n]*(?:--worktree|-W\b))))",
     'git değişiklik atma', 0),
    (GIT + r"rm\b(?![^;&|\n]*--cached)", 'git rm', 0),
    (r"\bsystemctl(?:\s+-[-\w=]+)*\s+(?:stop|disable|mask)\b", 'systemctl stop/disable/mask', 0),
    (r"\bcrontab\b[^;&|\n]*\s-r\b", 'crontab -r', 0),
    (KOMUT_BASI + r"shred\b", 'kalıcı silme', 0),
    (r"\b(?:DROP\s+(?:TABLE|DATABASE)|DELETE\s+FROM|TRUNCATE\s+TABLE)\b", 'veritabanı silme', re.IGNORECASE),
)]
RM = re.compile(KOMUT_BASI + r"rm\b\s*([^;&|\n)`]*)")
CD = re.compile(r"""\bcd(?:[ \t]+("[^"]*"|'[^']*'|[^\s;&|)]+)|(?=\s*(?:[;&|\n)]|$)))""")
ATAMA = re.compile(r"""(?:^|[\s;&|(])(\w+)=("[^"]*"|'[^']*'|\$\([^)]*\)|[^\s;&|]*)""")
MKTEMP = re.compile(r'\$\(mktemp(?:\s+-[a-z]+)*(?:\s+/tmp/\S*)?\s*\)')
HEREDOC = re.compile(r"^(?P<bas>[^\n]*?)<<-?\s*(['\"]?)(?P<etiket>\w+)\2[^\n]*\n(?P<govde>.*?)\n[ \t]*(?P=etiket)\s*(?=\n|$)",
                     re.DOTALL | re.MULTILINE)
KABUK = re.compile(r'(?:^|[;&|(\s])(?:bash|sh|zsh|ssh)\b')
DONGU = re.compile(r'\b(?:for|read)\s+(?:-\S+\s+)*(\w+)')
# Kullanıcı mesajının içine istemcinin eklediği metin
EKLENTI = re.compile(r'<(system-reminder|pasted_content)\b.*?(?:</\1\b[^>]*>|$)|\[Request interrupted by user[^\]]*\]',
                     re.DOTALL)


def norm(yazi):
    """Büyük-küçük harf ve boşluk farkını yok sayar (İ ve I dahil)."""
    return ' '.join(str(yazi).casefold().replace('\u0307', '').split())


def metni_ayikla(komut):
    """Dosyaya ya da başka bir programa giden heredoc, commit mesajı ve grep deseni komut değildir."""
    komut = HEREDOC.sub(lambda m: m.group(0) if KABUK.search(m.group('bas')) else m.group('bas'), komut)
    komut = re.sub(r"""(\s-[mF]\s*)(?:"(?:[^"\\]|\\.)*"|'[^']*')""", r"\1''", komut)
    return re.sub(r"""(\b(?:grep|rg|egrep)\b(?:\s+-\S+)*\s+)(?:"(?:[^"\\]|\\.)*"|'[^']*')""", r"\1''", komut)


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
        try:
            hedefler = [p for p in shlex.split(m.group(1)) if not p.startswith('-')]
        except ValueError:
            return True
        if not hedefler or any(('{' in ac(p) and '..' in p)
                               or not (gecici_mi(tam_yol(ac(p), taban)) or burada_yaratildi(p, once, tam_yol(ac(p), taban)))
                               for p in hedefler):
            return True
    return False


def neden(komut, cwd=None):
    """Kapıya takılan işlemin adı; komut serbestse None."""
    komut = metni_ayikla(komut)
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
