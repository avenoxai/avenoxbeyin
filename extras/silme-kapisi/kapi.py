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
import base64
import itertools
import json
import os
import posixpath
import re
import shlex
import sys
import unicodedata

from kabuk import Ayristirici, Cozulemedi

EN_AZ = 4  # alıntının en az harf sayısı
EN_IC = 20  # iç içe kabuk metni (bash -c "ssh ev '...'") sınırı
GECICI = ('/tmp/', '/private/tmp/')
MKTEMP = '/tmp/mktemp.XXXXXXXXXX'  # $(mktemp) yerine geçen yol; uzak makinede de yeni yaratılmıştır
EV = os.path.expanduser('~').replace('\\', '/')
ARALIK = re.compile(r'\{\w+\.\.\w+\}')  # {1..5}
TARIH = re.compile(r'date(?: -u)? \+(?:%[sNYymdjHMSFT]|[\w-])+')  # boşluk ve / vermeyen biçimler
SIRA = re.compile(r'seq(?: (?:-?\d+|\$))+')
SOZ = re.compile(r"""^\s*KULLANICI_SOZU=(?:'((?:[^']|'\\'')*)'|"([^"$`\\]*)")\s+""")
ATAMA = re.compile(r'([A-Za-z_]\w*)(?:\[[^\]]*\])?(\+?)=')
SQL = re.compile(r'\b(?:DROP\s+(?:TABLE|DATABASE)|DELETE\s+FROM|TRUNCATE\s+TABLE)\b', re.IGNORECASE)
BITISIK_SQL = re.compile(r'^-[A-Za-z\d]*?[ce](?=\s*(?:DROP|DELETE|TRUNCATE)\b)', re.IGNORECASE)  # mysql -e"DROP TABLE x"
# DROP SCHEMA ve TABLE sözcüğü yazılmamış TRUNCATE yalnız veritabanı istemcisinde, ifadenin başında aranır; GRANT ... TRUNCATE ON,
# BEFORE TRUNCATE OR DELETE ve TRUNCATE(3.14, 2) silmez.
ISTEMCI_SQL = re.compile(r'(?:^(?:--\w+=|-\w*[ce])?|;)[ \t]*(?:DROP\s+SCHEMA\b|TRUNCATE\s+(?!O[NR]\b|\()\S)', re.IGNORECASE | re.MULTILINE)
# Ayrıştırmaya değer metin; hiçbiri yoksa yazının içinde komut aranmaz
IPUCU = re.compile(r'\b(?:rm|shred|dd|git|find|fd|fdfind|systemctl|crontab|(?i:remove-item))\b|[$`]')
PS_SILME_ANAHTAR = {'-recurse', '-force', '-r', '-fo', '-confirm'}  # değer almaz
PS_SILME_YOL = {'-path', '-literalpath'}
KABA = re.compile(r"""(?:^|[\s;&|('"`/])(?:rm|shred)\s|\s-delete\b|\breset\s+--hard|\bpush\s[^\n]*(?:--force|\s-f)""")

# Başka bir komutu çalıştıran programlar ve değerini ayrı sözcükte alan seçenekleri
SARMAL = {ad: set(secenekler.split()) for ad, secenekler in {
    'sudo': '-u -g -h -p -C -D -R -T -U --user --group --host --prompt --chdir', 'doas': '-u -C', 'env': '-u -C -P --unset --chdir',
    'timeout': '-k -s --signal --kill-after', 'nice': '-n --adjustment', 'ionice': '-c -n -p', 'stdbuf': '-i -o -e', 'exec': '-a',
    'xargs': '-I -n -P -L -s -d -E -a --max-args --max-procs --replace --delimiter --arg-file', 'parallel': '-j --jobs -a --colsep',
    'watch': '-n --interval', 'flock': '-w -E', 'systemd-run': '-p -u -E -M -H --unit --property --setenv', 'chroot': '', 'command': '',
    'builtin': '', 'sshpass': '-p -f -d', 'runuser': '-u -g -G', 'time': '-f -o', 'nohup': '', 'setsid': '', 'busybox': '', 'winpty': ''}.items()}
ONCE_ARGUMAN = {'timeout', 'flock', 'chroot'}  # komuttan önce bir argüman alır
SSH_DEGERLI = {'-' + h for h in 'BbcDEeFIiJLlmOoPpQRSWw'}
KAP_DEGERLI = {'-u', '-w', '-e', '-n', '-c', '-H', '--user', '--workdir', '--env', '--env-file', '--index', '--namespace', '--container', '--context'}
KABUKLAR = {'bash', 'sh', 'zsh', 'dash', 'ksh', 'fish'}
SUNUCU = {'psql', 'mysql', 'mariadb', 'duckdb'}
SQLITE_DEGERLI = {'-cmd', '-separator', '-init'}
# Yazı argümanları izin listesidir: burada olmayan programın boşluklu argümanı komut sayılır.
SUZGEC = {'echo', 'printf', 'sed', 'jq', 'cat', 'head', 'tail', 'grep', 'egrep', 'fgrep', 'rg', 'wc', 'sort', 'uniq', 'cut', 'tr', 'column', 'fold'}
YAZAN = {'echo', 'printf', 'sed', 'jq'}  # argümanı çıktıya geçer; çıktı çalıştırılabilecek yere gidiyorsa komut sayılır
METIN_PROGRAM = {'notify-send', 'gh', 'test', '[', '[[', 'pytest', 'beyin.py', 'codex', 'claude', 'gemini', 'opencode'}
METIN_SECENEK = re.compile(r'--(?:not|notes?|neden|body|title|message|msg|metin|mesaj|aciklama|description|desc|subject|konu|baslik'
                           r'|ders|kanit|text|yorum|ozet|summary|reason|comment|karar|cevap|soru|dene)$')
GIT_DEGERLI = {'-C', '-c', '--git-dir', '--work-tree', '--namespace', '--exec-path', '--config-env'}
YEREL_KAYNAK = re.compile(r'HEAD\b|@(?:$|[~^])')
GIT_METIN = {'commit', 'tag', 'notes', 'log', 'grep', 'merge', 'show'}


class Durdu(Exception):
    """Kapıya takılan işlem; metni kullanıcıya gösterilen adıdır."""


class Durum:
    """Komut ilerledikçe bilinenler: çalışma klasörü, değişkenler, bu komutta yaratılan dosyalar."""

    def __init__(self, taban):
        self.taban, self.degisken, self.akis, self.yaratilan = taban, {}, {}, set()
        self.kok = taban  # komutun başladığı klasör
        self.uzak, self.derinlik = False, 0
        self.kosullu = False  # && || if döngü işlev: bu bölüm hiç çalışmayabilir

    def kopya(self, uzak=False):
        yeni = Durum(bilinmeyen_klasor() if uzak else self.taban)
        yeni.degisken, yeni.akis = dict(self.degisken), dict(self.akis)
        yeni.yaratilan = set() if uzak else self.yaratilan  # dosya alt kabuktan sonra da durur
        yeni.uzak, yeni.derinlik, yeni.kosullu, yeni.kok = self.uzak or uzak, self.derinlik, self.kosullu, self.kok
        return yeni


class Akis:
    """Bir komutun çıktısı ya da girdisi olan yazı. yazilar: echo argümanları; govdeler: heredoc."""

    def __init__(self, yazilar=(), govdeler=()):
        self.yazilar, self.govdeler = list(yazilar), list(govdeler)

    def __add__(self, diger):
        return Akis(self.yazilar + diger.yazilar, self.govdeler + diger.govdeler) if diger else self

    def __bool__(self):
        return bool(self.yazilar or self.govdeler)

    def calissin(self, d, govde=True):
        for yazi in self.yazilar + (self.govdeler if govde else []):
            yaziyi_denetle(yazi, d)


class Soz:
    """Değerlendirilmiş sözcük. Değeri bilinmeyen parça metinde '$' ile durur."""

    def __init__(self, yazi, akis=None, atama='', bolundu=''):
        self.yazi, self.akis, self.atama, self.bolundu = yazi, akis or Akis(), atama, bolundu


BILINMEZ = Soz('$')
SAYAC = itertools.count()
BILINMEYEN_KLASOR = '/?bilinmeyen'


def bilinmeyen_klasor():
    """Nereye gidildiği bilinmeyen cd. Kendi adını taşır; orada yaratılan dosya yine tanınır."""
    return f'{BILINMEYEN_KLASOR}{next(SAYAC)}'


DUZ_TIRNAK = str.maketrans('‘’“”', '\'\'""')  # telefon ve macOS kesme işaretini kendiliğinden kıvrık yazar


def norm(yazi):
    """Büyük-küçük harf, boşluk ve kıvrık tırnak farkını yok sayar; I, İ, ı ve i aynı harf sayılır."""
    return ' '.join(unicodedata.normalize('NFC', str(yazi)).translate(DUZ_TIRNAK).casefold().replace('\u0307', '').replace('ı', 'i').split())


# --- yollar ---

def tam_yol(yol, taban):
    yol = re.sub(r'^~(?=/|$)', lambda _: EV, yol)
    if not re.match(r'/|[A-Za-z]:[\\/]', yol):  # C:/... Windows'ta mutlaktır
        if taban.startswith(BILINMEYEN_KLASOR) and '..' in yol:
            return None
        yol = posixpath.join(taban, yol)
    yol = posixpath.normpath(yol)
    if os.name == 'nt':  # Git Bash'te /c/x, C:/x demektir; Python /c/x'i C:/c/x diye arar
        yol = re.sub(r'^(?:/([A-Za-z])(?=/|$)|([A-Za-z]):)', lambda m: (m[1] or m[2]).upper() + ':', yol)
    return yol


def gecici_mi(yol):
    """/tmp altında belirli bir yol mu; /tmp'nin kendisi ve tamamı (/tmp/*) geçici sayılmaz."""
    return any(yol.startswith(kok) and yol[len(kok):].strip('*?./') for kok in GECICI)


def silinebilir(yazi, d):
    """Hedef geçici mi ya da bu komutta mı yaratıldı. Bilinmeyen değişken ve uzak makine geçici sayılmaz."""
    yazi = ARALIK.sub('0', yazi)
    if '$' in yazi or '{' in yazi and ('..' in yazi or yazi.startswith('{') and '/' in yazi):
        return False
    yol = tam_yol(yazi, d.taban)
    return yol is not None and (yol.startswith(MKTEMP) or not d.uzak and (gecici_mi(yol) or yol in d.yaratilan))


def yaratildi(yazi, d, vardi=True):
    """Dosyayı bu komutun yarattığını kaydeder; vardi=False ise önceden duran dosya sayılmaz."""
    yol = tam_yol(yazi, d.taban) if '$' not in yazi and '?dongu' not in yazi and not d.uzak else None
    if yol and (vardi or not yol.startswith(BILINMEYEN_KLASOR) and not os.path.lexists(yol)):
        d.yaratilan.add(yol)


# --- sözcükler ---

def tek_komut(liste):
    """$(...) içindeki tek komutun sözcükleri; birden çok komut varsa boş liste."""
    if len(liste) != 1 or len(liste[0][0]) != 1:
        return []
    return [''.join(p[1] if p[0] == 'duz' else '/tmp' for p in w.parcalar) if all(p[0] == 'duz' or p[1] == 'TMPDIR' for p in w.parcalar) else '$'
            for w in getattr(liste[0][0][0], 'sozcukler', None) or ()]


def mktemp_mi(s):
    """mktemp ... geçici klasörde mi yaratıyor."""
    if s[:1] != ['mktemp'] or any(a.startswith(('-p', '--tmpdir')) or '$' in a for a in s):
        return False
    kalip = [a for a in s[1:] if not a.startswith('-')]
    return not kalip or gecici_mi(posixpath.normpath(kalip[0])) or '/' not in kalip[0] and any(re.match(r'-[a-z]*t', a) for a in s)


def degerlendir(sozcuk, d):
    """Sözcüğü Soz listesine çevirir; içindeki $(...) burada denetlenir."""
    yazi, akis, bol = '', Akis(), False
    ilk = sozcuk.parcalar[0] if sozcuk.parcalar else ('duz', '', True)
    atama = ATAMA.match(ilk[1]) if ilk[0] == 'duz' and not ilk[2] else None
    for sira, (tur, deger, tirnakli) in enumerate(sozcuk.parcalar, 1):
        if tur == 'duz':
            yazi += deger
        elif tur == 'ic':
            komut = tek_komut(deger)
            if mktemp_mi(komut):
                yazi += MKTEMP
            elif TARIH.fullmatch(' '.join(komut)):
                yazi += '?dongu'
            elif SIRA.fullmatch(' '.join(komut)):
                yazi += '?dongu ?dongu'  # tırnaksızsa ayrı sözcüklerdir
                bol |= not tirnakli and not atama
            else:
                akis += listeyi_denetle(deger, d.kopya(), Akis())
                yazi += '$'
        else:
            # Claude Code korumalı alanda (sandbox) geçici dosya için /tmp yerine $TMPDIR kullandırır. Tek başına geçmez:
            # tanımlı değilse `cd "$TMPDIR"` olduğu yerde kalır.
            altinda = str([*sozcuk.parcalar[sira:], ('duz', '')][0][1]).startswith('/')
            bilinen = d.degisken.get(deger, {'HOME': EV, 'PWD': d.taban, 'TMPDIR': '/tmp' if altinda else None, '$': '?dongu', 'RANDOM': '?dongu'}.get(deger))
            yazi += '$' + deger if bilinen is None else bilinen
            akis += d.akis.get(deger)
            bol |= bilinen is not None and not tirnakli and not atama
    if bol and re.search(r'\s', yazi):
        return [Soz(p, akis, bolundu=yazi) for p in yazi.split()]
    return [Soz(yazi, akis, atama.group(1) if atama else '')]


def ata(soz, d):
    ad, deger = soz.atama, soz.yazi.split('=', 1)[1]
    if ATAMA.match(soz.yazi).group(2):
        deger = d.degisken.get(ad, '$') + deger
    d.degisken[ad], d.akis[ad] = deger, soz.akis


def unut(ad, d):
    d.degisken[ad] = '$' + ad
    d.akis.pop(ad, None)


def ayir(sozler, degerli=()):
    """(seçenekler, kalan): baştaki seçenekler ve ayrı sözcükteki değerleri. '--' sonrası kalandır."""
    i = 0
    while i < len(sozler):
        a = sozler[i].yazi
        if a == '--':
            return sozler[:i], sozler[i + 1:]
        if not a.startswith('-') or a == '-':
            break
        i += 1
        if a in degerli:
            i += 1
        elif a[1] != '-':  # -nu root: kümenin son harfi değer alıyorsa
            sira = next((j for j, h in enumerate(a) if j and '-' + h in degerli), None)
            i += sira == len(a) - 1
    return sozler[:i], sozler[i:]


def harfler(sozler, degerli=''):
    """Kısa seçenek harfleri (-fq -> fq); değer alan harften sonrası sayılmaz."""
    return ''.join(re.split(f'[{degerli}]', s.yazi[1:])[0] if degerli else s.yazi[1:]
                   for s in sozler if re.match(r'-[a-zA-Z]', s.yazi))


# --- denetim ---

def metni_calistir(yazi, d, giris=None):
    """Kabuk metnini d içinde çalışacakmış gibi denetler."""
    if d.derinlik >= EN_IC:
        raise Cozulemedi
    d.derinlik += 1
    listeyi_denetle(Ayristirici(yazi).liste(), d, giris or Akis())
    d.derinlik -= 1


def yaziyi_denetle(yazi, d):
    """Çalıştırılabilecek bir yazı: içinde SQL ya da silen bir kabuk komutu var mı."""
    if SQL.search(yazi):
        raise Durdu('veritabanı silme')
    if IPUCU.search(yazi):
        alt = d.kopya()
        alt.yaratilan = set(d.yaratilan)  # yazının içindeki '>' dosya yaratmaz
        try:
            metni_calistir(yazi, alt)
        except (Cozulemedi, RecursionError):
            if KABA.search(yazi):
                raise Durdu('çözülemeyen komut') from None


def listeyi_denetle(liste, d, giris):
    """Komutları sırayla denetler; toplam çıktısını döndürür."""
    cikti, onceki, once, dis_kosul = Akis(), ';', None, d.kosullu
    for sira, (boru, ayrac) in enumerate(liste):
        if onceki not in ('&&', '||'):
            d.kosullu = dis_kosul
        elif not (onceki == '&&' and yalniz_cd(liste[sira - 1][0])):  # cd başarılı sayılır
            d.kosullu = True
        if onceki == '||':  # soldaki başarısızsa çalışır: cd olmamış sayılır, etkisi sonrası için belirsizdir
            dal = once.kopya()
            dal.kosullu = True
            cikti += boruyu_denetle(boru, dal, giris)
            if dal.taban != once.taban:
                d.taban = bilinmeyen_klasor()
            for ad in dal.degisken:
                if dal.degisken[ad] != once.degisken.get(ad):
                    unut(ad, d)
        else:
            if ayrac == '||':
                once = d.kopya()
            degisken = dict(d.degisken) if onceki == '&&' else None
            cikti += boruyu_denetle(boru, d.kopya() if ayrac == '&' else d, giris)
            if degisken is not None:
                belirsizlestir(degisken, d)
        onceki = ayrac
    d.kosullu = dis_kosul
    return cikti


def yalniz_cd(boru):
    sozcukler = getattr(boru[0], 'sozcukler', None)
    return len(boru) == 1 and bool(sozcukler) and sozcukler[0].parcalar[:1] == [('duz', 'cd', False)]


def belirsizlestir(once, d):
    """Koşullu çalışan bölüm bilinen bir değişkeni değiştirdiyse hangi değerin kaldığı bilinmez."""
    for ad in once:
        yeni = d.degisken.get(ad, '')
        ikisi_gecici = all(gecici_mi(posixpath.normpath(v)) and not re.search(r'[$\s]', v) for v in (yeni, once[ad]))
        if yeni != once[ad] and not ikisi_gecici:
            unut(ad, d)


def boruyu_denetle(boru, d, giris):
    akis = giris
    for asama in boru:
        akis = asamayi_denetle(asama, d.kopya() if len(boru) > 1 else d, akis)
    return akis


def asamayi_denetle(asama, d, giris):
    dosyalar = []
    for yon in asama.yonler:
        if yon.govde is not None:
            giris = Akis(govdeler=[s.yazi for s in degerlendir(yon.govde, d)])
        elif yon.tur in ('<<<', '<'):
            sozler = degerlendir(yon.hedef, d)
            giris = Akis([s.yazi for s in sozler] if yon.tur == '<<<' else [])
            for soz in sozler:  # < <(komut)
                giris += soz.akis
        elif '>' in yon.tur:
            hedef = ' '.join(s.yazi for s in degerlendir(yon.hedef, d))
            if not (yon.tur == '>&' and re.fullmatch(r'[\d-]*', hedef)):
                dosyalar.append((yon.tur, hedef))
    if asama.liste is not None:
        degisken, taban = dict(d.degisken), d.taban
        ic = d.kopya() if asama.alt_kabuk else d
        dis_kosul, ic.kosullu = d.kosullu, d.kosullu or asama.kosullu
        cikti = listeyi_denetle(asama.liste, ic, giris)
        d.kosullu = dis_kosul
        if asama.kosullu:
            belirsizlestir(degisken, d)
            d.taban = d.taban if d.taban == taban else bilinmeyen_klasor()
    else:
        cikti = komutu_denetle([s for w in asama.sozcukler for s in degerlendir(w, d)], d, giris)
    for tur, hedef in dosyalar:
        yaratildi(hedef, d, vardi='>>' not in tur and not d.kosullu)
        if not re.search(r'\.(?:md|log)$|^/dev/', hedef):
            cikti.calissin(d, govde=False)
        cikti = Akis()
    return cikti


def komutu_denetle(sozler, d, giris):
    """Basit komut. Çıktıya geçen yazıyı döndürür, geri alınması zor bir işse Durdu yükseltir."""
    atamalar = list(itertools.takewhile(lambda s: s.atama, sozler))
    sozler, dis = sozler[len(atamalar):], d
    if atamalar and sozler:  # A=1 komut: yalnız komutun kendisi görür
        d = d.kopya()
    bildir(atamalar, d, giris)
    if not sozler:
        return Akis()
    if sozler[0].bolundu:  # C='rm x'; $C
        yaziyi_denetle(sozler[0].bolundu, d)
    sozler = sarmali_soy(sozler, d, giris)
    if not sozler:
        return Akis()
    program, args = sozler[0], sozler[1:]
    program.akis.calissin(d)
    if args and re.fullmatch(r'(?:\$\w*)?', program.yazi):  # $SUDO rm x: değişken boş ya da sarmal olabilir
        komutu_denetle(list(args), d.kopya(), giris)
    if re.search(r'\s', program.yazi):
        yaziyi_denetle(program.yazi, d)
    ad = posixpath.basename(program.yazi).removesuffix('.exe')
    if (kucuk := ad.lower().removesuffix('.exe')) in WINDOWS:
        ad = kucuk
    if re.fullmatch(r'python[\d.]*|py', ad):
        if ad == 'py' and args and re.match(r'-(?:\d|V:)', args[0].yazi):  # Windows: py -3.12 beyin.py
            args = args[1:]
        _, kalan = ayir(args, {'-W', '-X'})
        if args and args[0].yazi == '-m':
            ad, args = args[1].yazi if len(args) > 1 else '', args[2:]
        elif kalan and kalan[0].yazi.endswith('.py'):
            ad, args = posixpath.basename(kalan[0].yazi), kalan[1:]
    kural = KOMUTLAR.get(ad)
    if kural:
        if dis is not d and kural in (oku, cd, popd, bildir):  # IFS= read -r f
            kural(args, dis, giris)
        return kural(args, d, giris) or Akis()
    if ad in SUZGEC:
        if ad not in YAZAN:
            return giris
        cikti = Akis([' '.join(s.yazi for s in args)] if ad in ('echo', 'printf') else [s.yazi for s in args])
        for s in args:
            cikti += s.akis
        return cikti if ad in ('echo', 'printf') else cikti + giris
    if ad in METIN_PROGRAM:
        return Akis([b.yazi for a, b in zip(args, args[1:]) if a.yazi in ('--jq', '-q', '--template')]) if ad == 'gh' else Akis()
    if re.fullmatch(r'\$\w*', program.yazi):  # ne olduğu bilinmeyen program girdisini de çalıştırabilir
        giris.calissin(d)
    argumanlari_denetle(args, d)
    giris.calissin(d, govde=False)
    return Akis()


def argumanlari_denetle(args, d):
    """Tanınmayan programın boşluklu argümanı komut sayılır; --not, --body gibi yazı seçenekleri atlanır."""
    onceki = ''
    for soz in args:
        secenek, esit, deger = soz.yazi.partition('=')
        if not METIN_SECENEK.match(onceki) and not (esit and METIN_SECENEK.match(secenek)):
            soz.akis.calissin(d)
            if re.search(r'\s', soz.yazi):
                yaziyi_denetle(deger if esit and re.fullmatch(r'-*[\w-]+', secenek) else soz.yazi, d)
        onceki = soz.yazi


def bol(metin):
    """env -S metni böyle bölünür: tırnak birleştirir, ; ve && ayırmaz."""
    try:
        return shlex.split(metin)
    except ValueError:
        return metin.split()


def sarmali_soy(sozler, d, giris):
    """sudo, env, timeout, xargs gibi önekleri atar. Geriye çalıştırılacak komut kalmadıysa boş liste döner."""
    bolundu = False
    while sozler:
        ad = posixpath.basename(sozler[0].yazi)
        if ad not in SARMAL:
            break
        secenekler, kalan = ayir(sozler[1:], SARMAL[ad])
        if ad == 'command' and set(harfler(secenekler)) & set('vV'):
            return []
        if ad == 'env':
            # env -S'git push' --force: bölünen metin de sonrası da env'in argümanıdır; -uSSH_AUTH_SOCK içindeki S ise değildir
            yer = next((i for i, s in enumerate(secenekler, 1) if re.match(r'-[^-uCPS]*S|--split-string(?:=|$)', s.yazi)), None)
            if yer:
                bolunen, kalan = sozler[yer], sozler[yer + 1:]
                metin = re.sub(r'^(?:-[^-S]*S|--split-string=?)', '', bolunen.yazi)
                if not metin and kalan:
                    bolunen, kalan = kalan[0], kalan[1:]
                    metin = bolunen.yazi
                sozler, bolundu = [sozler[0], *(Soz(p, bolunen.akis) for p in bol(metin)), *kalan], True
                continue
        if ad in ('sudo', 'doas') and not kalan and set(harfler(secenekler, 'ugpCDRThU')) & set('si'):
            giris.calissin(d)
        kalan = kalan[ad in ONCE_ARGUMAN:]
        while kalan and ad in ('env', 'sudo') and (
                ATAMA.match(kalan[0].yazi) or kalan[0].yazi == '-'  # env "PATH=$PATH" rm x
                or bolundu and kalan[1:] and kalan[1].yazi != '-' and re.fullmatch(r'\$(?:\w+|\{\w+\})', kalan[0].yazi)):  # env -S '${X} rm x': X boşsa komut rm'dir
            kalan = kalan[1:]
        if ad == 'flock' and kalan and kalan[0].yazi == '-c':
            kalan = kalan[1:]
        if ad in ('xargs', 'parallel') and kalan:
            giris.calissin(d, govde=False)
            kalan = [*kalan, BILINMEZ]  # argümanı stdin'den gelir
        if kalan and ad in ('parallel', 'watch', 'flock') and re.search(r'\s', kalan[0].yazi):
            metni_calistir(' '.join(s.yazi for s in kalan), d.kopya())
            return []
        sozler = kalan
    return sozler


def kabuk_metni(sozler, d, giris, uzak=False, ayni_kabuk=False):
    """Sözcükleri birleştirip kabuk olarak denetler (bash -c, ssh, eval, trap)."""
    yazi = ' '.join(s.yazi for s in sozler)
    for soz in sozler:
        soz.akis.calissin(d)
    if '$' in yazi:  # while read c; do ssh ev "$c"; done <<E
        giris.calissin(d)
    metni_calistir(yazi, d if ayni_kabuk else d.kopya(uzak), giris)


def kabuk(args, d, giris):
    secenekler, kalan = ayir(args, {'-o', '-O', '+o', '--rcfile', '--init-file'})
    if kalan[:1] and kalan[0].yazi == '-':
        kalan = kalan[1:]  # tek '-' de '--' gibi seçenekleri bitirir
    if 'c' in harfler(secenekler, 'oO') and kalan:
        kabuk_metni(kalan[:1], d, giris)
    elif kalan and 's' not in harfler(secenekler, 'oO'):
        argumanlari_denetle(kalan, d)  # betik dosyası; içi görülmez
    else:
        giris.calissin(d)


def su(args, d, giris):
    if not any(re.match(r'-c$|--command', s.yazi) for s in args):
        giris.calissin(d)
    argumanlari_denetle(args, d)


def degerlendirici(args, d, giris):
    kabuk_metni(args, d, giris, ayni_kabuk=True)  # eval'in atamaları ve cd'si kalır


def trap(args, d, giris):
    if len(args) > 1:
        kabuk_metni(args[:1], d, giris)


def ssh(args, d, giris):
    kalan = ayir(ayir(args, SSH_DEGERLI)[1][1:], SSH_DEGERLI)[1]  # sunucu adından sonra da seçenek gelebilir
    if kalan:
        kabuk_metni(kalan, d, giris, uzak=True)
    else:
        giris.calissin(d)


def kap(args, d, giris):
    """docker, podman, kubectl exec: kapsayıcının içinde komut."""
    yer = next((i for i, s in enumerate(args[:12]) if s.yazi == 'exec'), None)
    if yer is None:
        return argumanlari_denetle(args, d)
    kalan = ayir(args[yer + 1:], KAP_DEGERLI)[1][1:]
    ayrac = next((i for i, s in enumerate(kalan) if s.yazi == '--'), None)
    kalan = kalan[ayrac + 1:] if ayrac is not None else kalan
    # Çıktısı da geçer: docker exec web echo "rm x" | bash
    return komutu_denetle(list(kalan), d.kopya(uzak=True), giris) if kalan else None


def compose(args, d, giris):
    """docker-compose, podman-compose: exec docker'daki gibidir; exec yoksa girdisi yine denetlenir."""
    if not any(s.yazi == 'exec' for s in args[:12]):
        giris.calissin(d, govde=False)
    return kap(args, d, giris)


def rm(args, d, giris):
    """-- sonrasındaki her sözcük hedeftir."""
    son = next((i for i, s in enumerate(args) if s.yazi == '--'), len(args))
    if any(s.yazi in ('--help', '--version') for s in args[:son]):
        return
    hedefler = [s.yazi for s in args[:son] if not s.yazi.startswith('-') or s.yazi == '-'] + [s.yazi for s in args[son + 1:]]
    if not hedefler or not all(silinebilir(h, d) for h in hedefler):
        raise Durdu('rm (/tmp dışı)')


def shred(args, d, giris):
    raise Durdu('kalıcı silme')


def gio(args, d, giris):
    if [s.yazi for s in args[:2]] == ['trash', '--empty']:  # çöpe taşımak geri alınır, çöpü boşaltmak alınmaz
        raise Durdu('kalıcı silme')


def dd(args, d, giris):
    """Diske ya da başka bir cihaza yazan dd; imaj dosyası yaratmak ve /dev/null serbesttir."""
    if any(re.match(r'of=/dev/(?!(?:null|zero|full|stdout|stderr|tty)$|(?:fd|shm|pts)/)', s.yazi) for s in args):
        raise Durdu('dd ile disk/cihaz yazma')


def ps_silme(args, d, giris=None):
    """Remove-Item ve kısa adlarının argümanları: -WhatIf denemedir, geçici klasör ve Env: serbesttir."""
    yazilar = [s if isinstance(s, str) else s.yazi for s in args]
    if any(y.lower() == '-whatif' for y in yazilar):
        return
    hedefler, kalan = [], iter(yazilar)
    for yazi in kalan:
        k = yazi.lower()
        if k.startswith(('-path:', '-literalpath:')):
            hedefler.append(yazi.split(':', 1)[1])
        elif k in PS_SILME_YOL:
            hedefler += itertools.islice(kalan, 1)
        elif not k.startswith('-'):
            hedefler.append(yazi)
        elif k not in PS_SILME_ANAHTAR and not k.startswith('-whatif'):
            next(kalan, None)  # -Filter *.log, -ErrorAction Stop
    # Virgül birden çok hedef yazar, ters tırnak kaçıştır; C: ile başlayan yol bu klasöre göre okunmaz
    if not hedefler or not all(re.match(r'(?:env|alias):', h, re.IGNORECASE)
                               or not re.search(r'^[A-Za-z]:|[,`]', h) and silinebilir(h, d) for h in hedefler):
        raise Durdu('Windows komutuyla silme')


def find(args, d, giris):
    i, kokler = 0, []
    while i < len(args) and re.fullmatch(r'-[EHLPXdsx]+|-O\d*|-D|-f|--', args[i].yazi):  # find -O3 klasör, find -D tree klasör; -E, -f macOS'ta
        if args[i].yazi == '-f':
            kokler += [s.yazi for s in args[i + 1:i + 2]]
        i += 1 + (args[i].yazi in ('-D', '-f'))
    while i < len(args) and not args[i].yazi.startswith('-') and args[i].yazi not in ('(', '!'):
        kokler.append(args[i].yazi)
        i += 1
    gecici = all(silinebilir(k, d) for k in kokler or ['.'])
    bulunan = posixpath.join(tam_yol(kokler[0] if kokler else '.', d.taban), 'x') if gecici else '$'
    while i < len(args):
        a = args[i].yazi
        i += 1
        if a == '-delete' and not gecici:
            raise Durdu('find ile silme')
        if a in ('-exec', '-execdir', '-ok', '-okdir'):
            komut = []
            while i < len(args) and args[i].yazi != ';' and not (args[i].yazi == '+' and komut and komut[-1].yazi == bulunan):
                komut.append(Soz(args[i].yazi.replace('{}', bulunan), args[i].akis))
                i += 1
            alt = d.kopya()
            alt.taban = bilinmeyen_klasor() if 'dir' in a else alt.taban
            komutu_denetle(komut, alt, giris)


def fd(args, d, giris):
    yer = next((i for i, s in enumerate(args) if re.fullmatch(r'-[a-zA-Z]*[xX]|--exec(?:-batch)?', s.yazi)), None)
    if yer is not None:
        komutu_denetle([*args[yer + 1:], BILINMEZ], d.kopya(), giris)


def systemctl(args, d, giris):
    kalan = ayir(args, {'-H', '-M', '-t', '-p', '-n', '-o', '-s', '--host', '--machine', '--type', '--property'})[1]
    if kalan and kalan[0].yazi in ('stop', 'disable', 'mask'):
        raise Durdu('systemctl stop/disable/mask')


def crontab(args, d, giris):
    if 'r' in harfler(args, 'u'):
        raise Durdu('crontab -r')


def git(args, d, giris):
    secenekler, args = ayir(args, GIT_DEGERLI)
    if not args:
        return
    # cd "$DEPO" && git checkout a.py: nereye gidildiği bilinmiyorsa yol, komutun başladığı klasörde aranır
    taban = re.sub(re.escape(BILINMEYEN_KLASOR) + r'\d+', lambda _: d.kok, d.taban)
    for a, b in zip(secenekler, secenekler[1:]):
        if a.yazi == '-C' and '$' not in b.yazi:  # git -C depo checkout a.py: yol depoya göredir
            taban = tam_yol(b.yazi, taban) or taban
    alt, kalan = args[0].yazi, args[1:]
    if alt in GIT_METIN:
        return
    if alt == 'submodule' and any(s.yazi == 'foreach' for s in kalan):
        yer = next(i for i, s in enumerate(kalan) if s.yazi == 'foreach')
        return kabuk_metni(ayir(kalan[yer + 1:])[1], d, giris)
    son = next((i for i, s in enumerate(kalan) if s.yazi == '--'), None)
    sonrasi = [] if son is None else [s.yazi for s in kalan[son + 1:]]
    once = kalan if son is None else kalan[:son]
    uzun = {s.yazi.split('=')[0] for s in once if s.yazi.startswith('--')}
    kisa = harfler(once, {'clean': 'e', 'push': 'o', 'checkout': 'bB', 'switch': 'cC', 'restore': 's'}.get(alt, ''))
    adlar = [s.yazi for s in once if not s.yazi.startswith('-')]
    deneme = ('--dry-run' in uzun or 'n' in kisa) and '--no-dry-run' not in uzun  # --no-dry-run denemeyi kapatır
    zorla = '--force' in uzun or 'f' in kisa
    if alt == 'reset' and '--hard' in uzun:
        raise Durdu('git reset --hard')
    elif alt == 'clean' and zorla and not deneme:
        raise Durdu('git clean -f')
    elif alt == 'push' and not deneme:
        adlar += sonrasi
        if zorla or uzun & {'--force-with-lease', '--mirror'} or any(a.startswith('+') and a[1:] for a in adlar):
            raise Durdu('git push --force')
        if '--delete' in uzun or 'd' in kisa or any(a.startswith(':') and a[1:] for a in adlar):
            raise Durdu('uzak dalı silme')
    elif alt == 'branch' and ('D' in kisa or zorla and ('d' in kisa or '--delete' in uzun)):
        raise Durdu('git branch -D')
    elif alt == 'worktree' and adlar[:1] == ['remove'] and zorla:
        # Göreli adı git başka yerdeki bir çalışma ağacıyla da eşleştirebilir; yalnız tam yol geçici sayılır
        agaclar = adlar[1:] + sonrasi
        if not agaclar or not all(a.startswith('/') and silinebilir(a, d) for a in agaclar):
            raise Durdu('git worktree remove --force')
    elif alt == 'checkout':
        # git checkout dal -- yol başka bir daldan dosya alır; HEAD ya da dalsız biçim yerel değişikliği atar
        kaynak_yerel = not adlar or YEREL_KAYNAK.match(adlar[0])
        # git checkout a.py de dalsız biçimdir. Klasör adı dal adı olabilir; yalnız / ile bitiyorsa yol sayılır. --ours çakışma çözer
        # Dal adında * ? [ olamaz (?dongu, for değişkenidir). İlk ad yolsa kalanlar da yoldur
        # for f in a.py b.py: değerler akıştadır. $(echo x | sed 's/[^a-z]//g') akışında ise sed deseni de durur, ona bakılmaz
        ilk = adlar[:1] + [y for s in once if s.yazi in adlar[:1] and re.fullmatch(r'\$\w+|\?dongu', s.yazi) for y in s.akis.yazilar]
        dosya = not d.uzak and not uzun & {'--ours', '--theirs'} and any(
            re.search(r'[*[]|\?(?!dongu)', y) or (os.path.isdir if y.endswith('/') else os.path.isfile)(tam_yol(y, taban) or '') for y in ilk)
        if zorla or dosya or adlar and posixpath.normpath(adlar[0]) in ('.', ':/', ':') or kaynak_yerel and (son is not None or len(adlar) > 1):
            raise Durdu('git değişiklik atma')
    elif alt == 'switch' and (zorla or '--discard-changes' in uzun):
        raise Durdu('git değişiklik atma')
    elif alt == 'restore' and (not (uzun & {'--staged'} or 'S' in kisa) or uzun & {'--worktree'} or 'W' in kisa):
        raise Durdu('git değişiklik atma')
    elif alt == 'stash':
        if adlar[:1] in (['drop'], ['clear']):
            raise Durdu('git değişiklik atma')
        return  # stash push -m "yazı"
    elif alt == 'rm' and '--cached' not in uzun and not deneme:
        raise Durdu('git rm')
    argumanlari_denetle(kalan, d)  # git submodule foreach 'rm x'


def sql_argumani(yazilar):
    """Argümanlarda silen SQL var mı; seçeneğe bitişik yazılan ifade (psql -c"...") seçeneksiz okunur."""
    return SQL.search(' '.join(BITISIK_SQL.sub('', y) for y in yazilar))


def veritabani(args, d, giris):
    """Geçici sqlite dosyasında SQL serbesttir; başka veritabanı açan ya da kabuğa çıkan ifade değildir."""
    yazilar = [s.yazi for s in args]
    ifade = '\n'.join(yazilar + giris.yazilar + giris.govdeler)
    dosyalar = [s.yazi for s in ayir(args, SQLITE_DEGERLI)[1]]
    if dosyalar and silinebilir(dosyalar[0], d) and not re.search(r'attach|\.(?:sh|sys|open)', ifade, re.IGNORECASE):
        return
    if sql_argumani(yazilar):
        raise Durdu('veritabanı silme')
    argumanlari_denetle(args, d)
    giris.calissin(d)


def sqlite(args, d, giris):
    # sqlite3 tek tireli uzun seçenek kullanır (-header -column); değer alan seçenekleri atlama.
    temiz, kalan = [], iter(args)
    for soz in kalan:
        if soz.yazi in SQLITE_DEGERLI:
            temiz += [soz, *itertools.islice(kalan, 1)]
        elif not re.fullmatch(r'-[a-z]+', soz.yazi):
            temiz.append(soz)
    veritabani(temiz, d, giris)


def sunucu_veritabani(args, d, giris):
    yazilar = [s.yazi for s in args]
    gelen = [y for akis in (giris, *(s.akis for s in args)) for y in akis.yazilar + akis.govdeler]
    if sql_argumani(yazilar) or any(ISTEMCI_SQL.search(y) for y in yazilar + gelen):
        raise Durdu('veritabanı silme')
    argumanlari_denetle(args, d)
    giris.calissin(d)


def tee(args, d, giris):
    if any(not re.search(r'\.(?:md|log)$|^/dev/|^-', s.yazi) for s in args):
        giris.calissin(d, govde=False)
    return giris


def cd(args, d, giris):
    args = [s for s in args if not re.fullmatch(r'-[LPe@]+|--', s.yazi)]
    hedef = args[0].yazi if args else '~'
    yol = None if '$' in hedef or hedef == '-' else tam_yol(hedef, d.taban)
    d.taban = yol or bilinmeyen_klasor()


def popd(args, d, giris):
    d.taban = bilinmeyen_klasor()


def bildir(args, d, giris):
    for soz in args:
        if soz.atama:
            ata(soz, d)


def oku(args, d, giris):
    for soz in args:
        unut(soz.yazi, d)


def dongu(args, d, giris):
    """for W in a b: değerlerin hepsi geçici yolsa ya da düz adsa yolun bir parçası olarak bilinir sayılır."""
    if not args:
        return
    unut(args[0].yazi, d)
    degerler = [s.yazi for s in args[2:]]
    d.akis[args[0].yazi] = Akis(degerler)  # for k in "rm a" "rm b"; do $k; done
    if degerler and not any('$' in a for a in degerler):
        if all(gecici_mi(posixpath.normpath(a)) for a in degerler):
            d.degisken[args[0].yazi] = degerler[0]
        elif all(re.fullmatch(r'(?:[\w-]|\?dongu)[\w.-]*', ARALIK.sub('0', a)) for a in degerler):
            d.degisken[args[0].yazi] = '?dongu'  # /tmp/$W/x


def touch(args, d, giris):
    for soz in args:
        if not soz.yazi.startswith('-'):
            yaratildi(soz.yazi, d, vardi=False)


def cp(args, d, giris):
    """Hedef önceden yoksa yaratılmış sayılır; var olan klasöre kopyalanan yalnız içindeki dosyadır."""
    adlar = [s.yazi for s in args if not s.yazi.startswith('-')]
    if len(adlar) < 2 or any(re.match(r'-\w*[tS]|--(?:target|suffix)', s.yazi) for s in args):
        return
    hedef = tam_yol(adlar[-1], d.taban)
    if adlar[-1].endswith('/') or hedef and os.path.isdir(hedef):
        for ad in adlar[:-1]:
            yaratildi(posixpath.join(adlar[-1], posixpath.basename(ad.rstrip('/'))), d, vardi=False)
    else:
        yaratildi(adlar[-1], d, vardi=False)


KOMUTLAR = {'rm': rm, 'shred': shred, 'trash-empty': shred, 'gio': gio, 'dd': dd, 'find': find, 'fd': fd, 'fdfind': fd, 'git': git, 'systemctl': systemctl, 'crontab': crontab,
            'ssh': ssh, 'su': su, 'eval': degerlendirici, 'trap': trap, 'tee': tee, 'cd': cd, 'pushd': cd, 'popd': popd,
            'touch': touch, 'cp': cp, 'for': dongu, 'select': dongu, 'case': lambda *_: None, 'read': oku, 'mapfile': oku, 'unset': oku,
            'sqlite3': sqlite, 'at': kabuk, 'batch': kabuk,
            **dict.fromkeys(('export', 'declare', 'local', 'readonly', 'typeset'), bildir), **dict.fromkeys(KABUKLAR, kabuk),
            **dict.fromkeys(('docker', 'podman', 'kubectl'), kap), **dict.fromkeys(('docker-compose', 'podman-compose'), compose), **dict.fromkeys(SUNUCU, sunucu_veritabani)}


# İfadenin başındaki silme komutu ve ifadenin kalanı
_PS_SILME = re.compile(
    r'(?:^|[;\n|&{])[^\S\n]*(?:remove-item|ri|del|erase|rd|rmdir|clear-content|clc)(?![\w-])([^;\n|&}]*)', re.IGNORECASE)
_PS_ENC_FLAG = re.compile(r'^-(?:e|ec|en|enc|enco|encod|encode|encoded|encodedc|encodedco|encodedcom|encodedcomm|encodedcomma|encodedcomman|encodedcommand)$', re.IGNORECASE)
_PS_CMD_FLAG = re.compile(r'^-(?:c|co|com|comm|comma|comman|command)$', re.IGNORECASE)


def _ps_metni_denetle(metin, d):
    for kalan in _PS_SILME.findall(metin):
        ps_silme(bol(kalan.replace('\\', '/')), d)
    yaziyi_denetle(metin, d)


def powershell(args, d, giris):
    """-Command ve -EncodedCommand metni; kod verilmediyse ya da '-' ise boru, <<< ve heredoc çalışır."""
    girdiden = True
    for i, soz in enumerate(args):
        deger = args[i + 1].yazi if i + 1 < len(args) else ''
        if _PS_ENC_FLAG.match(soz.yazi):
            girdiden = False
            try:
                _ps_metni_denetle(base64.b64decode(deger, validate=True).decode('utf-16le'), d)
            except ValueError:  # base64 ya da UTF-16 değil; PowerShell de çalıştırmaz
                pass
        elif _PS_CMD_FLAG.match(soz.yazi):
            girdiden = deger == '-'
            _ps_metni_denetle(' '.join(s.yazi for s in args[i + 1:]), d)
            break
        elif re.search(r'^-f(?:ile)?$|\.ps1$', soz.yazi, re.IGNORECASE):
            girdiden = deger == '-'
            break
    if girdiden:
        for yazi in giris.yazilar + giris.govdeler:
            _ps_metni_denetle(yazi, d)
    argumanlari_denetle(args, d)
    giris.calissin(d, govde=False)


# cmd'nin komut önüne koyduğu koşul ve döngü: if exist build rd ..., for /d %i in (*) do rd ...
_CMD_ON = re.compile(r'''(^|[&|(])\s*@?(?:(?:if\s+(?:/i\s+)?(?:not\s+)?exist\s+(?:"[^"]*"|\S+)|for\s[^&|]*?\sdo)\s+)+\(?''',
                     re.IGNORECASE)


def cmd(args, d, giris):
    """cmd /c ve /k ardındaki komut; Git Bash'te //c yazılır."""
    ic = ''
    for i, s in enumerate(args):
        m = re.match(r'(?:/(?:[a-z](?::\w+)?|))*/[ck]', s.yazi, re.IGNORECASE)
        if m:
            kalan = ([s.yazi[m.end():]] if s.yazi[m.end():] else []) + [a.yazi for a in args[i + 1:]]
            ic = ' '.join(kalan)
            break
    _ps_metni_denetle(_CMD_ON.sub(r'\1', ic), d)
    argumanlari_denetle(args, d)
    giris.calissin(d, govde=False)


WINDOWS = {'powershell': powershell, 'pwsh': powershell, 'cmd': cmd, 'remove-item': ps_silme}  # büyük-küçük harf fark etmez
KOMUTLAR.update(WINDOWS)


def neden(komut, cwd=None):
    """Kapıya takılan işlemin adı; komut serbestse None."""
    taban = str(cwd).replace('\\', '/') if cwd else '/bilinmiyor'
    try:
        metni_calistir(komut, Durum(taban))
    except Durdu as durdu:
        return str(durdu)
    except (Cozulemedi, RecursionError):
        return 'çözülemeyen komut' if KABA.search(komut) or SQL.search(komut) else None
    return None


# --- kullanıcının sözü ---

# İstemcinin mesaja eklediği bloklar: adında tire ya da alt çizgi olan etiketler (system-reminder, ide_selection ...)
ETIKET = re.compile(r'<(/?)([a-z]+(?:[-_][a-z]+)+|wake|event)\b([^<>]*)>')
YAZILMADI = ('isMeta', 'isSynthetic', 'isCompactSummary', 'isSidechain', 'hostSaysNotTyped')
KESINTI = re.compile(r'\[Request interrupted by user[^\]]*\]')


def yazilmadi(kayit):
    """İstemcinin 'kullanıcı yazmadı' dediği kayıt. Telefondan (Remote Control) yazılan mesajda textNotTyped ile
    mayNotBeTyped birlikte true gelir; biri tek başına, düğmenin ya da ajanın gönderdiği metinde de vardır."""
    ikili = kayit.get('textNotTyped'), kayit.get('mayNotBeTyped')
    telefon = all(deger is True for deger in ikili)
    return any(kayit.get(a) for a in YAZILMADI) or any(ikili) and not telefon


def temiz(yazi):
    """İstemcinin araya eklediği ve kullanıcının yapıştırdığı bloklar çıkarılmış metin.

    İç içe blok dıştakiyle birlikte gider. Kapanışı olmayan blok mesajın sonuna kadar sürer."""
    etiketler, sonuc, yer, i = list(ETIKET.finditer(yazi)), '', 0, 0
    son_kapanis = {(e.group(2), e.group(3).strip()): e for e in etiketler if e.group(1)}  # aynı kimliğin sonuncusu
    while i < len(etiketler):
        ac = etiketler[i]
        ad, kimlik = ac.group(2), ac.group(3).strip()
        if ac.group(1) or kimlik.endswith('/'):
            i += 1
            continue
        kapanis = son_kapanis.get((ad, kimlik)) if kimlik else None  # kapanış açılışın kimliğini taşır
        son = kapanis.end() if kapanis and kapanis.start() > ac.start() else None
        if son is None:
            son, derinlik = len(yazi), 1
            for e in itertools.islice(etiketler, i + 1, None):
                if e.group(2) != ad:
                    continue
                derinlik += -1 if e.group(1) else 1
                if derinlik <= 0 and e.group(1):  # fazladan kapanış, yapıştırılan metnin içinden gelmiştir
                    son = e.end()
                elif derinlik == 1 and son < len(yazi):
                    break
                derinlik = max(derinlik, 0)
        sonuc += yazi[yer:ac.start()] + ' '
        yer = son
        while i < len(etiketler) and etiketler[i].start() < son:
            i += 1
    return KESINTI.sub(' ', sonuc + yazi[yer:]).strip()


def koken(kayit):
    deger = kayit.get('origin')
    return deger.get('kind') if isinstance(deger, dict) else deger


def kullanici_sozleri(yol):
    """Kullanıcının yazdığı mesajlar ve AskUserQuestion kartına verdiği cevaplar.

    İzin listesidir: mesajın rolü 'user', kökeni 'human', bloğu 'text' olmalı. Kart cevabı, sorulmuş bir
    kartın kimliğini taşımalı; o kayıtta köken yazmaz, yazıyorsa insan olmalıdır."""
    kartlar = set()
    with open(yol, encoding='utf-8', errors='replace') as dokum:
        for satir in dokum:
            try:
                kayit = json.loads(satir)
            except ValueError:
                continue
            if not isinstance(kayit, dict) or yazilmadi(kayit):
                continue
            ek, mesaj = kayit.get('attachment'), kayit.get('message')
            if kayit.get('type') == 'attachment' and isinstance(ek, dict):  # ajan çalışırken yazılan mesaj
                if ek.get('type') == 'queued_command' and koken(ek) == 'human' and not yazilmadi(ek):  # işaretler ekin içindedir
                    yield from metinler(ek.get('prompt'))
                continue
            if not isinstance(mesaj, dict) or mesaj.get('role') != kayit.get('type'):
                continue
            icerik = mesaj.get('content')
            bloklar = [b for b in icerik if isinstance(b, dict)] if isinstance(icerik, list) else []
            if kayit.get('type') == 'assistant':
                kartlar.update(b['id'] for b in bloklar if b.get('type') == 'tool_use' and b.get('name') == 'AskUserQuestion'
                               and isinstance(b.get('id'), str) and b['id'])
            elif kayit.get('type') == 'user':
                sonuclar = [b for b in bloklar if b.get('type') == 'tool_result']
                sonuc = kayit.get('toolUseResult')
                cevaplar = sonuc.get('answers') if isinstance(sonuc, dict) else None
                if sonuclar:
                    if (isinstance(cevaplar, dict) and koken(kayit) in (None, 'human')
                            and all(isinstance(b.get('tool_use_id'), str) and b['tool_use_id'] in kartlar for b in sonuclar)):
                        for cevap in cevaplar.values():  # çoklu seçimde cevap, işaretlenen seçeneklerin listesidir
                            yield from (temiz(c) for c in (cevap if isinstance(cevap, list) else [cevap]) if isinstance(c, str))
                elif koken(kayit) == 'human':
                    yield from metinler(icerik)


def metinler(icerik):
    if isinstance(icerik, str):
        yield temiz(icerik)
    elif isinstance(icerik, list):
        yield from (temiz(b['text']) for b in icerik if isinstance(b, dict) and b.get('type') == 'text' and isinstance(b.get('text'), str))


def soyledi_mi(soz, yazilar):
    """Alıntı tam sözcüklerle geçmeli: 'yedekleri sil', 'yedekleri silme' içinde sayılmaz."""
    kalip = re.compile((r'(?<!\w)' if re.match(r'\w', soz) else '') + re.escape(soz) + (r'(?!\w)' if re.search(r'\w$', soz) else ''))
    return any(kalip.search(norm(yazi)) for yazi in yazilar)


def karar(komut, dokum, cwd=None):
    """Komut durdurulacaksa ajana gösterilecek gerekçe, yoksa boş metin."""
    islem = neden(komut, cwd)
    if not islem:
        return ''
    m = SOZ.match(komut)
    if not m:
        return (f"DURDU ({islem}): silme kapısı. Kullanıcının bu işi isteyen cümlesini bul ve yeniden oku; 'eski', "
                "'gereksiz', 'kullanmadığım' gibi sözcükler kapsamı daraltır, hedefler o kapsama uyuyor mu bak. "
                "Uyuyorsa komutun başına KULLANICI_SOZU='<kullanıcının mesajından aynen parça>' ekleyip yeniden dene. "
                "Kullanıcı bunu istemediyse çalıştırma, sor. Geçici dosyaları /tmp ya da $TMPDIR altında tutarsan rm serbest.")
    soz = norm(m.group(2) if m.group(1) is None else m.group(1).replace("'\\''", "'"))
    if sum(h.isalpha() for h in soz) < EN_AZ:
        return f'DURDU ({islem}): KULLANICI_SOZU çok kısa (en az {EN_AZ} harf).'
    try:
        if soyledi_mi(soz, kullanici_sozleri(dokum)):
            return ''
    except Exception:  # alıntı doğrulanmadan komut geçmesin
        return f'DURDU ({islem}): oturum dökümü okunamadı, alıntı doğrulanamıyor. Komutu kullanıcı kendisi çalıştırabilir.'
    return (f'DURDU ({islem}): KULLANICI_SOZU bu oturumda kullanıcının mesajlarında ve kart cevaplarında aynen geçmiyor. '
            'Cümleyi kopyala, kendin yazma; yoksa kullanıcıya sor.')


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if hasattr(sys.stdin, 'reconfigure'):
        sys.stdin.reconfigure(encoding='utf-8-sig', errors='replace')
    for akis in (sys.stdout, sys.stderr):
        if hasattr(akis, 'reconfigure'):
            akis.reconfigure(encoding='utf-8', errors='replace')
    if len(argv) == 2 and argv[0] == '--dene':
        print(neden(argv[1], os.getcwd()) or 'serbest')
        return 0
    try:
        olay = json.load(sys.stdin)
        if olay.get('tool_name') != 'Bash':
            return 0
        komut = olay['tool_input']['command']
        gerekce = karar(komut, olay.get('transcript_path'), olay.get('cwd'))
    except Exception as hata:  # kancanın kendi arızası komutu durdurmaz; çıkış 1 olduğu için uyarı görünür
        print(f'silme-kapisi: denetlenemedi ({type(hata).__name__})', file=sys.stderr)
        return 1
    if gerekce:
        print(gerekce, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
