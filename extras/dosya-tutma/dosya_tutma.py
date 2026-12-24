#!/usr/bin/env python3
"""Dosya tutma: iki oturum kasadaki aynı notu düzenlerse ajana haber veren Claude Code ve Codex kancası.

Oturum düzenlediği her not için kayıt klasöründe küçük bir dosya bırakır:

    <not yolunun özeti>-<oturum kimliğinin özeti>    içeriği istemcinin adı, zamanı son düzenleme

Ortak defter ve kilit yoktur; her oturum yalnız kendi dosyasına yazar. Önce kendi kaydını bırakıp sonra
ötekilere baktığı için aynı anda düzenleyen iki oturumdan en az biri uyarılır.
Yalnız uyarır, hiçbir düzenlemeyi durdurmaz: kancanın kendi arızası da çıkış 1'dir, engel (2) değildir.
Kasaya yazmaz, not içeriğini okumaz, ağ ve model çağrısı yapmaz.

    python3 dosya_tutma.py --kasa <kasa> [--dakika 45] [--kayit <klasör>]    (olay stdin'den)
"""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import unicodedata

ARACLAR = {'Write', 'Edit', 'MultiEdit', 'NotebookEdit'}
ISTEMCILER = {'Claude Code', 'Codex'}
KAYIT_ADI = re.compile(r'([0-9a-f]{32})-([0-9a-f]{32})')
# Codex yaması: içerik satırı '+', '-' ya da boşlukla başlar, başlıkla karışmaz.
YAMA_YOLU = re.compile(r'^\*\*\* (?:Add File|Update File|Delete File|Move to):(.+)$', re.MULTILINE)
GUN = 24 * 60  # dakika; bundan eski kayıt silinir
SAAT_PAYI = 60  # saniye; bundan ileri tarihli kayıt saat geri alınmış demektir, sayılmaz


def ozet(metin):
    return hashlib.sha256(metin.encode('utf-8', 'surrogatepass')).hexdigest()[:32]


def anahtar(yol):
    """Aynı dosyanın farklı yazımları (bağlantı, büyük-küçük harf, NFC/NFD) tek metin olur."""
    yol = os.path.normcase(unicodedata.normalize('NFC', os.path.realpath(yol)))
    return yol.casefold() if sys.platform == 'darwin' else yol


def icinde(yol, klasor):
    return yol == klasor or yol.startswith(os.path.join(klasor, ''))


def kasadaki_notlar(olay, kasa):
    """Olayın düzenlediği kasa dosyaları: {anahtar: araca verilen yol}."""
    arac, girdi = olay.get('tool_name'), olay.get('tool_input') or {}
    if arac == 'apply_patch':  # Codex: yamanın metni command alanındadır
        yollar = [y.strip() for y in YAMA_YOLU.findall(str(girdi.get('command') or ''))]
    elif arac in ARACLAR:
        yollar = [str(girdi.get('file_path') or girdi.get('notebook_path') or '')]
    else:
        return {}
    cwd = olay.get('cwd') or os.getcwd()
    notlar = {anahtar(os.path.join(cwd, yol)): yol for yol in yollar if yol}
    return {a: yol for a, yol in notlar.items() if icinde(a, kasa)}


def zaman(dosya):
    try:
        return os.stat(dosya).st_mtime
    except OSError:  # yok ya da sahibi olan oturum o anda kapandı
        return None


def kayitlar(klasor):
    """(dosya, not özeti, oturum özeti). Yalnız bu kancanın adlandırdığı dosyalar; başkasına dokunulmaz."""
    for ad in os.listdir(klasor):
        eslesme = KAYIT_ADI.fullmatch(ad)
        if eslesme:
            yield klasor / ad, *eslesme.groups()


def sil(dosya):
    with contextlib.suppress(OSError):  # başka bir kanca o anda okuyor ya da silmiş olabilir
        os.unlink(dosya)


def istemci(dosya):
    try:
        ad = dosya.read_text(encoding='utf-8')
    except (OSError, ValueError):
        ad = ''
    return ad if ad in ISTEMCILER else 'istemcisi bilinmiyor'


def duzenlendi(notlar, oturum, ad, klasor, dakika):
    """Kayıtları bırakır; başka oturumun bu oturumdan sonra düzenlediği notları (yol, istemci, dakika) döndürür."""
    klasor.mkdir(parents=True, exist_ok=True)
    onceki = {}
    for a in notlar:
        benim = klasor / f'{ozet(a)}-{oturum}'
        onceki[ozet(a)] = zaman(benim)
        benim.write_text(ad, encoding='utf-8')
    simdi, son = time.time(), {}
    for dosya, not_ozeti, sahibi in kayitlar(klasor):
        an = zaman(dosya)
        if an is None:
            continue
        if simdi - an > GUN * 60:
            sil(dosya)
        elif (not_ozeti in onceki and sahibi != oturum and -SAAT_PAYI <= simdi - an <= dakika * 60
              # Bu oturum nota o düzenlemeden sonra dokunduysa uyarıyı zaten aldı.
              and (onceki[not_ozeti] is None or an >= onceki[not_ozeti])
              and (not_ozeti not in son or an > son[not_ozeti][0])):
            son[not_ozeti] = an, dosya
    return [(yol, istemci(son[ozet(a)][1]), max(0, int((simdi - son[ozet(a)][0]) // 60)))
            for a, yol in notlar.items() if ozet(a) in son]


def uyari(bulunan):
    satirlar = [f'"{yol}" ({ad}, {dk} dk önce)' for yol, ad, dk in bulunan[:5]]
    if len(bulunan) > 5:
        satirlar.append(f've {len(bulunan) - 5} dosya daha')
    return ('[Dosya tutma] Başka bir oturum da az önce düzenledi: ' + ', '.join(satirlar) +
            '. Devam etmeden dosyayı diskten yeniden oku ve öteki oturumun yazdıklarını koru; '
            'çelişki varsa kullanıcıya söyle. Yalnız uyarıdır, düzenleme durdurulmadı.')


def kanca(args):
    if not 1 <= args.dakika <= GUN:
        raise ValueError(f'--dakika 1 ile {GUN} arasında olmalı')
    kasa, klasor = os.path.expanduser(args.kasa), args.kayit.expanduser()
    if not os.path.isdir(kasa):
        raise ValueError(f'kasa bulunamadı: {kasa}')
    if not klasor.is_absolute():  # göreli yol her oturumda başka klasör olurdu, oturumlar birbirini görmezdi
        raise ValueError('--kayit tam yol olmalı')
    kasa = anahtar(kasa)
    if icinde(anahtar(klasor), kasa):
        raise ValueError('kayıt klasörü kasanın içinde olamaz')
    olay = json.loads(sys.stdin.buffer.read().decode('utf-8-sig'))
    oturum = olay.get('session_id')
    if not isinstance(oturum, str) or not oturum:
        raise ValueError('olayda session_id yok')
    oturum = ozet(oturum)
    if olay.get('hook_event_name') == 'SessionEnd':
        if klasor.is_dir():
            for dosya, _, sahibi in kayitlar(klasor):
                if sahibi == oturum:
                    sil(dosya)
        return
    notlar = kasadaki_notlar(olay, kasa)
    if not notlar:
        return
    ad = 'Codex' if olay['tool_name'] == 'apply_patch' else 'Claude Code'
    bulunan = duzenlendi(notlar, oturum, ad, klasor, args.dakika)
    if bulunan:  # ASCII kaçışlı JSON: Windows konsol kodlaması Türkçe harfi bozamaz
        print(json.dumps({'hookSpecificOutput': {'hookEventName': olay.get('hook_event_name') or 'PostToolUse',
                                                 'additionalContext': uyari(bulunan)}}))


def main(argv=None):
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(description='Aynı notu düzenleyen iki oturumu uyarır')
    parser.add_argument('--kasa', required=True, help='kasanın tam yolu')
    parser.add_argument('--dakika', type=int, default=45, help='bu kadar eski düzenleme uyarı sebebidir (varsayılan 45)')
    parser.add_argument('--kayit', type=Path, default=Path('~/.beyin-dosya-tutma'),
                        help='kayıt klasörü, kasanın dışında (varsayılan %(default)s)')
    try:
        kanca(parser.parse_args(argv))
    except SystemExit as cikis:  # argparse hatası 2 döner; istemci bunu engel sayardı
        return 1 if cikis.code else 0
    except Exception as hata:
        print(f'dosya-tutma: denetlenemedi ({type(hata).__name__}: {hata})', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
