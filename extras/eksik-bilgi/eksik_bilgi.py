#!/usr/bin/env python3
"""Eksik bilgi: ajanın kasada arayıp bulamadığı soruları bu bilgisayarda biriktirir.

Kanca, ajan kasada arama yaptığında oturum başına bir kez "bulamadıysan yaz" der. Ajan soruyu `yaz` ile bırakır,
kullanıcı `liste` ile görür, notu ekleyince `kapat` ile siler. Kanca arama metnini ve sonucunu saklamaz; hiçbir
aracı durdurmaz, kendi arızası da çıkış 1'dir. Kasaya yazmaz, ağ ve model çağrısı yapmaz.

    python3 eksik_bilgi.py kanca [--klasor <klasör>]...    (PostToolUse olayı stdin'den)
    python3 eksik_bilgi.py yaz "<soru>" [--sonuc yok|kismen]
    python3 eksik_bilgi.py liste
    python3 eksik_bilgi.py kapat <kimlik>
"""
import argparse
import contextlib
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time
import unicodedata

ARAMA = re.compile(r'(?<![\w.-])beyin\.py["\']?\s+context(?=\s|$)')
KABUK_ARACLARI = {'Bash', 'PowerShell'}  # Codex de kabuğu Bash adıyla bildirir
OKUMA_ARACLARI = {'Read', 'Grep', 'Glob'}
KAYIT_ADI = re.compile(r'([0-9a-f]{8})-[0-9a-f]{16}\.json')
OTURUM_ADI = re.compile(r'oturum-[0-9a-f]{32}')
EN_UZUN = 200  # karakter
EN_COK = 500  # kayıt; dolunca eskisi silinmez, yenisi reddedilir
GUN = 24 * 60 * 60
# Son savunma; asıl kural ajana verilen "gizli bilgi yazma" cümlesidir.
GIZLI = re.compile(r'(?i)\b(?:sk|pk|ghp|gho|github_pat|glpat|xox[a-z])[-_][\w-]{10,}|\bAKIA[0-9A-Z]{12,}|\beyJ[\w-]{10,}'
                   r'|-----BEGIN|(?:parola|şifre|sifre|password|passwd|token|secret|api[ _-]?key)\w*\s*[:=]\s*\S'
                   r'|\b(?=[a-z+=]*\d)(?=[\d+=]*[a-z])[a-z0-9+=]{32,}')


def anahtar(yol):
    """Aynı yolun farklı yazımları (bağlantı, büyük-küçük harf, NFC/NFD) tek metin olur."""
    yol = os.path.normcase(unicodedata.normalize('NFC', os.path.realpath(os.path.expanduser(yol))))
    return yol.casefold() if sys.platform == 'darwin' else yol


def icinde(yol, klasor):
    return yol == klasor or yol.startswith(os.path.join(klasor, ''))


def kimlik(soru):
    """Harf büyüklüğü, noktalama ve boşluk farkı aynı soruyu ikiye bölmez."""
    sade = unicodedata.normalize('NFKD', soru.casefold().replace('ı', 'i'))
    sade = ' '.join(re.findall(r'\w+', ''.join(h for h in sade if not unicodedata.combining(h))))
    return hashlib.sha256((sade or soru).encode('utf-8', 'surrogatepass')).hexdigest()[:8]


def kasada_arama(olay, klasorler):
    arac, girdi = olay.get('tool_name'), olay.get('tool_input')
    if not isinstance(girdi, dict):
        return False
    if arac in KABUK_ARACLARI:
        return bool(ARAMA.search(str(girdi.get('command') or '')))
    if arac not in OKUMA_ARACLARI:
        return False
    yol = str(girdi.get('file_path') or girdi.get('path') or '')  # Grep ve Glob yol verilmezse cwd'yi tarar
    yol = anahtar(os.path.join(olay.get('cwd') or os.getcwd(), os.path.expanduser(yol)))
    return any(icinde(yol, anahtar(k)) for k in klasorler)


def ilk_kez(oturum, klasor):
    """Bu oturuma daha önce söylenmediyse True. Öteki oturumların günü geçen işaretlerini de siler."""
    klasor.mkdir(parents=True, exist_ok=True)
    benim = 'oturum-' + hashlib.sha256(oturum.encode('utf-8', 'surrogatepass')).hexdigest()[:32]
    for ad in os.listdir(klasor):
        if OTURUM_ADI.fullmatch(ad) and ad != benim:
            with contextlib.suppress(OSError):  # başka bir kanca o anda silmiş olabilir
                if time.time() - os.stat(klasor / ad).st_mtime > GUN:
                    os.unlink(klasor / ad)
    try:
        (klasor / benim).touch(exist_ok=False)
    except FileExistsError:
        return False
    return True


def kanca(args):
    if not all(os.path.isabs(os.path.expanduser(k)) for k in args.klasor):
        raise ValueError('--klasor tam yol olmalı')
    olay = json.loads(sys.stdin.buffer.read().decode('utf-8-sig'))
    if not kasada_arama(olay, args.klasor):
        return
    oturum = olay.get('session_id')
    if not isinstance(oturum, str) or not oturum:
        raise ValueError('olayda session_id yok')
    if not ilk_kez(oturum, args.kayit):
        return
    python = 'py -3' if os.name == 'nt' else 'python3'
    komut = f'{python} "{Path(__file__).resolve().as_posix()}" yaz'
    if args.kayit != VARSAYILAN:
        komut += f' --kayit "{args.kayit.as_posix()}"'
    metin = ('[Eksik bilgi] Kasada arama yaptın. Bu oturumda aradığın bir bilgi kasada çıkmazsa ya da yarım çıkarsa, '
             f'işin sonunda her biri için bir kez çalıştır: {komut} --sonuc yok "<ne arıyordun, kısa bir soru>" '
             '(yarımsa --sonuc kismen). Bulduysan hiçbir şey yazma. Soruya gizli ya da kişisel değer koyma. '
             'Kullanıcıya bunun için soru sorma.')
    # ASCII kaçışlı JSON: Windows konsol kodlaması Türkçe harfi bozamaz
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': metin}}))


def kayitlar(klasor):
    """(dosya, kimlik). Yalnız bu paketin adlandırdığı dosyalar; başkasına dokunulmaz."""
    if klasor.is_dir():
        for ad in sorted(os.listdir(klasor)):
            eslesme = KAYIT_ADI.fullmatch(ad)
            if eslesme:
                yield klasor / ad, eslesme[1]


def yaz(args):
    soru = ' '.join(''.join(h if h.isprintable() else ' ' for h in args.soru).split())
    if not re.search(r'\w', soru) or soru[0] == '<' and soru[-1] == '>':
        raise ValueError('soru boş ya da şablon metni')
    if len(soru) > EN_UZUN:
        raise ValueError(f'soru en çok {EN_UZUN} karakter olabilir')
    if GIZLI.search(soru):
        raise ValueError('soruda gizli değere benzeyen bir metin var, kaydedilmedi')
    if sum(1 for _ in kayitlar(args.kayit)) >= EN_COK:
        raise ValueError(f'{EN_COK} kayıt birikti; önce liste ve kapat ile azaltın')
    args.kayit.mkdir(parents=True, exist_ok=True)
    ad = f'{kimlik(soru)}-{secrets.token_hex(8)}.json'
    veri = {'soru': soru, 'sonuc': args.sonuc, 'an': int(time.time())}
    with open(args.kayit / ad, 'x', encoding='utf-8') as f:
        json.dump(veri, f, ensure_ascii=False)
    print(f'Kaydedildi ({ad[:8]}).')


def liste(args):
    sorular = {}
    okunamayan = 0
    for dosya, kim in kayitlar(args.kayit):
        try:
            veri = json.loads(dosya.read_text(encoding='utf-8'))
            an = int(veri['an'])
            kayit = an, f'{datetime.fromtimestamp(an):%Y-%m-%d}', str(veri['soru']), str(veri['sonuc'])
        except (OSError, OverflowError, ValueError, KeyError, TypeError):
            okunamayan += 1
            continue
        sorular.setdefault(kim, []).append(kayit)
    if sorular:
        print(f'Kasada eksik kalan {len(sorular)} soru (en çok aranan üstte):')
    else:
        print('Kayıtlı eksik bilgi yok.')
    for kim, k in sorted(sorular.items(), key=lambda s: (-len(s[1]), -max(s[1])[0])):
        _, gun, soru, sonuc = max(k)
        durum = 'yarım' if sonuc == 'kismen' else 'yok'
        print(f'- {kim}  {soru}  [{durum}, {len(k)} kez, son {gun}]')
    if okunamayan:
        print(f'{okunamayan} kayıt okunamadı.')


def kapat(args):
    silinen = [os.unlink(dosya) for dosya, kim in list(kayitlar(args.kayit)) if kim == args.kimlik]
    if not silinen:
        raise ValueError(f'bu kimlikte kayıt yok: {args.kimlik}')
    print(f'Kapatıldı ({len(silinen)} kayıt silindi). Yeniden aranıp bulunamazsa listeye geri gelir.')


VARSAYILAN = Path('~/.beyin-eksik-bilgi').expanduser()


def main(argv=None):
    for akis in (sys.stdout, sys.stderr):
        if hasattr(akis, 'reconfigure'):
            akis.reconfigure(encoding='utf-8', errors='replace')
    ortak = argparse.ArgumentParser(add_help=False)
    ortak.add_argument('--kayit', type=Path, default=VARSAYILAN, help='kayıt klasörü, tam yol (varsayılan %(default)s)')
    parser = argparse.ArgumentParser(description='Kasada arayıp bulunamayan soruları biriktirir')
    alt = parser.add_subparsers(dest='komut', required=True)
    p = alt.add_parser('kanca', parents=[ortak], help='PostToolUse kancası; olayı stdin\'den okur')
    p.add_argument('--klasor', action='append', default=[], help='okunması da arama sayılan klasör (tekrarlanabilir)')
    p.set_defaults(is_=kanca)
    p = alt.add_parser('yaz', parents=[ortak], help='bulunamayan soruyu kaydeder')
    p.add_argument('soru')
    p.add_argument('--sonuc', choices=('yok', 'kismen'), default='yok')
    p.set_defaults(is_=yaz)
    alt.add_parser('liste', parents=[ortak], help='eksikleri gösterir').set_defaults(is_=liste)
    p = alt.add_parser('kapat', parents=[ortak], help='tamamlanan eksiği siler')
    p.add_argument('kimlik')
    p.set_defaults(is_=kapat)
    try:
        args = parser.parse_args(argv)
        args.kayit = args.kayit.expanduser()
        if not args.kayit.is_absolute():
            raise ValueError('--kayit tam yol olmalı')
        args.is_(args)
    except SystemExit as cikis:  # argparse hatası 2 döner; istemci bunu engel sayardı
        return 1 if cikis.code else 0
    except Exception as hata:
        print(f'eksik-bilgi: {hata}' if isinstance(hata, ValueError) else f'eksik-bilgi: {type(hata).__name__}: {hata}',
              file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
