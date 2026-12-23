#!/usr/bin/env python3
"""Kesin sınırlar: Kurallar.md'deki işaretli satırları Claude Code PreToolUse engeline çevirir.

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
import sys

GUARDS = {
    'git-destructive': 'zorla push, reset --hard, clean -f, filter-branch, filter-repo',
    'no-code-in-vault': 'kasaya kod dosyası yazma',
}
ISARET = re.compile(r'<!--[ \t]*beyin-guard:([^<>]*)-->')
CIT = re.compile(r'[ \t]*(`{3,}|~{3,})(.*)')
KOD = frozenset('.py .pyw .js .mjs .cjs .ts .tsx .jsx .ps1 .psm1 .sh .bash .bat .cmd .go .rs .java .kt .c .cc .cpp '
                '.h .hpp .cs .rb .php .lua .swift .ipynb'.split())
SARMAL = {'sudo', 'doas', 'command', 'time', 'nohup', 'exec', 'env', 'then', 'do', 'else', 'if', 'while', 'until',
          '!', '{'}
KABUK = {'bash', 'sh', 'zsh', 'dash', 'pwsh', 'powershell'}
CD = {'cd', 'pushd', 'chdir', 'set-location', 'sl'}
YAZAN = {'out-file', 'set-content', 'add-content'}
GIT_DEGERLI = {'-C', '-c', '--git-dir', '--work-tree', '--namespace', '--exec-path', '--config-env'}
HEREDOC = re.compile(r"^(?P<bas>[^\n]*?)<<-?[ \t]*(['\"]?)(?P<son>\w+)\2(?P<kalan>[^\n]*)\n.*?^[ \t]*(?P=son)[ \t]*$",
                     re.DOTALL | re.MULTILINE)
PS_METIN = re.compile(r"@(['\"])[ \t]*\n.*?\n\1@", re.DOTALL)


def isaretler(metin):
    """(satır no, ad) listesi. Kod bloğundaki örnekler sayılmaz."""
    sonuc, blok = [], ''
    for no, satir in enumerate(metin.splitlines(), 1):
        cit = CIT.match(satir)
        if cit and not blok:
            blok = cit.group(1)
        elif cit and cit.group(1).startswith(blok) and not cit.group(2).strip():  # en az açılış kadar uzun
            blok = ''
        elif not blok:
            sonuc += [(no, ad.strip()) for ad in ISARET.findall(satir)]
    return sonuc


def parcala(komut, powershell=False):
    """Kabuk metnini olaylara böler: ('komut', sözcükler), ('yaz', hedef), ('(',), (')',).

    Tırnak içi tek sözcüktür, işleç sayılmaz. Tam bir kabuk çözümleyicisi değildir."""
    kacis = '`' if powershell else '\\'
    olaylar, sozcukler, sozcuk, tirnak, yaz = [], [], None, None, False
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
        nonlocal sozcukler, yaz
        bitir_sozcuk()
        yaz = False
        if sozcukler:
            olaylar.append(('komut', sozcukler))
        sozcukler = []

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
        elif h in '()':
            if h == '(' and sozcuk == '$':
                sozcuk = None
            bitir_komut()
            olaylar.append((h,))
        elif h in ';|&\n' or (h == '`' and not powershell):
            bitir_komut()
        else:
            sozcuk = (sozcuk or '') + h
        i += 1
    bitir_komut()
    return olaylar


def program(sozcuk):
    return re.split(r'[\\/]', sozcuk)[-1].lower().removesuffix('.exe')


def soy(sozcukler):
    """Baştaki değişken atamalarını ve sudo, env, then gibi sarmalayıcıları atar."""
    i = 0
    while i < len(sozcukler) and (program(sozcukler[i]) in SARMAL or re.match(r'\w+=', sozcukler[i])
                                  or (i and sozcukler[i].startswith('-'))):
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
    kisa = ''.join(a[1:] for a in kalan if re.fullmatch(r'-[a-zA-Z]+', a))
    if alt == 'push' and ('f' in kisa or any(a.startswith('--force') or a == '--mirror' or re.match(r'\+.', a)
                                              for a in kalan)):
        return 'zorla push'
    if alt == 'reset' and '--hard' in kalan:
        return 'git reset --hard'
    if (alt == 'clean' and ('f' in kisa or '--force' in kalan)
            and 'n' not in kisa and '--dry-run' not in kalan):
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
        goreli = os.path.relpath(os.path.normcase(yol), os.path.normcase(os.path.realpath(kasa)))
    except ValueError:  # Windows'ta başka sürücü
        return False
    parcalar = goreli.replace('\\', '/').split('/')
    if parcalar[0].startswith('.'):  # kasa dışı (..) ya da .claude, .agents gibi yönetilen klasör
        return False
    if len(parcalar) == 1 and (parcalar[0] == 'beyin.py' or parcalar[0].endswith('.cmd')):
        return False
    klasorler = [os.path.normcase(s).replace('\\', '/').strip('/').split('/') for s in serbest]
    return not any(parcalar[:len(k)] == k for k in klasorler)


def yazma_hedefleri(ad, argumanlar):
    if ad == 'tee':
        return [a for a in argumanlar if not a.startswith('-')]
    if ad in YAZAN:
        for i, a in enumerate(argumanlar[:-1]):
            if a.lower() in ('-filepath', '-path', '-literalpath'):
                return [argumanlar[i + 1]]
        return argumanlar[:1] if argumanlar and not argumanlar[0].startswith('-') else []
    return []


def kabuk_nedeni(komut, cwd, acik, kasa, serbest=(), powershell=False, derinlik=0):
    """Komut bir sınıra takılıyorsa (guard adı, ne olduğu), yoksa None."""
    if powershell:
        komut = PS_METIN.sub("''", komut)
    else:
        # Kabuğa verilmeyen heredoc gövdesi komut değil metindir.
        komut = HEREDOC.sub(lambda m: m.group(0) if any(program(s) in KABUK for s in m.group('bas').split())
                            else m.group('bas') + m.group('kalan'), komut)
    yigin = []
    for olay in parcala(komut, powershell):
        if olay[0] == '(':
            yigin.append(cwd)
            continue
        if olay[0] == ')':
            cwd = yigin.pop() if yigin else cwd
            continue
        if olay[0] == 'yaz':
            hedefler = [olay[1]]
        else:
            sozcukler = soy(olay[1])
            if not sozcukler:
                continue
            ad, argumanlar = program(sozcukler[0]), sozcukler[1:]
            if ad in CD:
                yer = [a for a in argumanlar if a == '-' or not a.startswith('-')]
                cwd = coz(yer[0], cwd) if yer and yer[0] != '-' else None
                continue
            if ad == 'git' and 'git-destructive' in acik:
                neden = git_nedeni(argumanlar)
                if neden:
                    return 'git-destructive', neden
            if ad in KABUK and derinlik < 3:
                for i, a in enumerate(argumanlar[:-1]):
                    if re.fullmatch(r'-[a-z]*c|-command', a, re.IGNORECASE):
                        neden = kabuk_nedeni(argumanlar[i + 1], cwd, acik, kasa, serbest,
                                             ad in ('pwsh', 'powershell'), derinlik + 1)
                        if neden:
                            return neden
                        break
            hedefler = yazma_hedefleri(ad, argumanlar)
        if 'no-code-in-vault' in acik:
            for hedef in hedefler:
                if kasada_kod(coz(hedef, cwd), kasa, serbest):
                    return 'no-code-in-vault', hedef
    return None


def karar(olay, acik, kasa, serbest=()):
    """PreToolUse olayı bir sınıra takılıyorsa (guard adı, ne olduğu), yoksa None."""
    arac, girdi = olay.get('tool_name'), olay.get('tool_input') or {}
    cwd = olay.get('cwd') or os.getcwd()
    if arac in ('Bash', 'PowerShell'):
        return kabuk_nedeni(str(girdi.get('command') or ''), cwd, acik, kasa, serbest, arac == 'PowerShell')
    if arac in ('Write', 'Edit', 'MultiEdit', 'NotebookEdit') and 'no-code-in-vault' in acik:
        yol = girdi.get('file_path') or girdi.get('notebook_path') or ''
        if yol and kasada_kod(os.path.realpath(os.path.join(cwd, yol)), kasa, serbest):
            return 'no-code-in-vault', yol
    return None


def kanca(args):
    acik = {ad for _, ad in isaretler(args.kurallar.read_text(encoding='utf-8-sig'))} & GUARDS.keys()
    if 'no-code-in-vault' in acik and not args.kasa:
        raise ValueError('no-code-in-vault için --kasa gerekli')
    neden = karar(json.loads(sys.stdin.buffer.read().decode('utf-8')), acik, args.kasa, args.serbest)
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
    bulunan = isaretler(args.kurallar.read_text(encoding='utf-8-sig'))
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
    try:
        args = parser.parse_args(argv)
        return args.islev(args)
    except SystemExit as cikis:  # argparse hatası 2 döner; Claude Code bunu engel sayardı
        return 1 if cikis.code else 0
    except Exception as hata:
        print(f'kesin-sinirlar: denetlenemedi ({type(hata).__name__}: {hata})', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
