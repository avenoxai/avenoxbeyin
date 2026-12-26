#!/usr/bin/env python3
"""Kanıt denetçisi: "unutma" türü kurallar için Stop kancası.

Bir kural bir istek türünü (niyet) bir kanıt kaydına bağlar. Bileşik araç işini bitirince
`kaydet` ile kanıt bırakır; Stop kancası tur biterken son kullanıcı isteği ya da ajan çalışırken
yazılan bir mesaj bir niyete uyuyorsa o istekten sonra yazılmış kanıtı arar. Varsayılan mod `rapor`:
yalnız sayar, turu durdurmaz.
`engelle` modunda eksik kanıt turu bir kez geri çevirir.

    python3 kanit.py kaydet --durum DIR --ad posta-kontrol [--parca Gmail=tamam --parca Outlook=hata]
    python3 kanit.py stop --durum DIR --kurallar kurallar.json   (Stop JSON'u stdin'den)
    python3 kanit.py rapor --durum DIR

Yalnız Python standart kütüphanesi. Kayıtlara istek ya da yanıt metni yazılmaz.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import unicodedata

KANIT_DOSYASI = 'kanitlar.jsonl'
OLAY_DOSYASI = 'olaylar.jsonl'
MODLAR = ('rapor', 'engelle')
PARCA_DURUMLARI = ('tamam', 'hata')
AD = re.compile(r'[a-z0-9][a-z0-9-]{0,63}')
OKUMA_SINIRI = 8 * 1024 * 1024  # baytlar: daha uzun dökümün yalnız sonu okunur
# İstemcinin yazılan mesajın önüne eklediği bloklar: editör eki ve sesle söylenen cümlenin notu (#1202).
EDITOR_EKI = re.compile(r'\s*<(ide_opened_file|ide_selection)>.*?</\1>', re.S)
SES_NOTU = re.compile(r'\s*<system-reminder>\s*The first line of text after this note that is not a system reminder'
                      r'\s+came from a voice call[^<]*</system-reminder>', re.I)
HATIRLATMA = re.compile(r'\s*<system-reminder>.*?</system-reminder>', re.S)


def simdi():
    # Saniyeye kesilirse istekle aynı saniyede yazılan kanıt istekten önce görünür (istek ms taşır).
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def zaman(deger):
    """ISO zamanı UTC datetime'a çevirir; okunamıyorsa None."""
    if not isinstance(deger, str):
        return None
    try:
        sonuc = datetime.fromisoformat(deger.replace('Z', '+00:00'))
    except ValueError:
        return None
    return sonuc if sonuc.tzinfo else sonuc.replace(tzinfo=timezone.utc)


class DosyaHatasi(Exception):
    """Hangi dosyanın nesi bozuk ve tek sonraki adım; dosyanın içeriği yazılmaz."""


def dosya_hatasi(yol, hata):
    if os.path.islink(yol) and not os.path.exists(yol):
        neden = 'olmayan bir dosyaya bağlantı. Bağlantıyı düzelt ya da kaldır.'
    elif os.path.isdir(yol):
        neden = 'bir dosya değil, klasör. Klasörü başka yere taşı.'
    elif isinstance(hata, FileNotFoundError):
        neden = 'bulunamadı. Yolu denetle.'
    elif isinstance(hata, PermissionError) and not os.path.exists(yol):
        neden = f'açılamadı, klasörüne izin yok. Klasörün iznini düzelt: {next(p for p in Path(yol).parents if os.path.exists(p))}'
    elif isinstance(hata, PermissionError):
        neden = 'için izin yok. Dosyanın iznini düzelt.'
    elif isinstance(hata, UnicodeError):
        neden = 'UTF-8 değil. Dosyayı UTF-8 olarak kaydet.'
    elif isinstance(hata, json.JSONDecodeError):
        neden = (f'geçerli JSON değil (satır {hata.lineno}). Dosyayı düzelt.' if hata.doc.strip()
                 else 'boş. ornek-kurallar.json dosyasından doldur.')
    elif isinstance(hata, RecursionError):
        neden = 'geçerli JSON değil (çok derin iç içe). Dosyayı düzelt.'
    elif isinstance(hata, (AttributeError, TypeError)):
        neden = 'beklenen biçimde değil. Alan türlerini düzelt.'
    else:
        neden = f'açılamadı ({type(hata).__name__}). Diski ve yolu denetle.'
    return DosyaHatasi(f'{yol} {neden}')


def ekle(dizin, dosya, kayit):
    yol = dizin / dosya
    try:
        _ekle(yol, kayit)
    except OSError as hata:
        raise dosya_hatasi(yol, hata) from None


def _ekle(yol, kayit):
    yol.parent.mkdir(parents=True, exist_ok=True)
    satir = (json.dumps(kayit, ensure_ascii=False) + '\n').encode('utf-8')
    with open(yol, 'a+b') as cikti:
        if cikti.seek(0, os.SEEK_END):
            cikti.seek(-1, os.SEEK_END)
            if cikti.read(1) != b'\n':
                satir = b'\n' + satir  # yarım kalmış son satır yeni kaydı yutmasın
        cikti.write(satir)
    if os.name != 'nt':
        os.chmod(yol, 0o600)


def satirlar(yol):
    try:
        with open(yol, 'rb') as girdi:
            girdi.seek(0, os.SEEK_END)
            boy = girdi.tell()
            girdi.seek(max(0, boy - OKUMA_SINIRI))
            veri = girdi.read()
    except OSError:
        return []
    if boy > OKUMA_SINIRI:
        veri = veri.split(b'\n', 1)[-1]  # yarım kalan ilk satır atılır
    sonuc = []
    # splitlines() JSON metnindeki U+2028 ve U+0085'te de böler; kaydı yalnız \n bitirir.
    for satir in veri.decode('utf-8', 'replace').split('\n'):
        try:
            nesne = json.loads(satir)
        except ValueError:
            continue
        except RecursionError as hata:
            raise dosya_hatasi(yol, hata) from None
        if isinstance(nesne, dict):
            sonuc.append(nesne)
    return sonuc


def metin(icerik):
    """Bir mesajın düz metni; araç sonucu ve görsel blokları sayılmaz."""
    if isinstance(icerik, str):
        return icerik
    if isinstance(icerik, list):
        return ' '.join(b.get('text', '') for b in icerik
                        if isinstance(b, dict) and b.get('type') == 'text' and isinstance(b.get('text'), str))
    return ''


def yazilan(yazi):
    """Mesajın, baştaki istemci blokları atılmış hali. Ses notundan sonraki durum notları da istemcinindir.

    Seçili metin kapanış etiketi taşıyorsa blok, yeniden açılmadan gelen son kapanışa kadar sürer."""
    sesli = False
    while True:
        not_ = SES_NOTU.match(yazi)
        sesli = sesli or bool(not_)
        blok = not_ or EDITOR_EKI.match(yazi) or (sesli and HATIRLATMA.match(yazi))
        if not blok:
            return yazi.strip()
        yazi = yazi[blok.end():]
        if blok.re is EDITOR_EKI:
            ad = blok.group(1)
            once, kapanis, sonra = yazi.rpartition(f'</{ad}>')
            if kapanis and f'<{ad}>' not in once:
                yazi = sonra


def son_istek(dokum):
    """(metin, zaman, sonraki asistan metni): son gerçek kullanıcı isteği.

    Kanca ve sistem bildirimleri (`<` ile başlayan) ve araç sonuçları istek sayılmaz.
    Bağlam sıkıştırma özeti de kullanıcı kaydı olarak yazılır ama kullanıcının isteği değildir."""
    indeks = None
    for i in range(len(dokum) - 1, -1, -1):
        kayit = dokum[i]
        if kayit.get('type') != 'user' or kayit.get('isMeta') or kayit.get('isCompactSummary') or kayit.get('isSidechain') is True:
            continue
        yazi = yazilan(metin((kayit.get('message') or {}).get('content')))
        if yazi and not yazi.startswith('<'):
            indeks = i
            break
    if indeks is None:
        return None, None, ''
    kayit = dokum[indeks]
    yazi = yazilan(metin((kayit.get('message') or {}).get('content')))
    yanit = ' '.join(metin((k.get('message') or {}).get('content'))
                     for k in dokum[indeks + 1:] if k.get('type') == 'assistant')
    return yazi, zaman(kayit.get('timestamp')), yanit


def kuyruktakiler(dokum):
    """[(metin, zaman)]: ajan çalışırken yazılan mesajlar.

    Claude Code bunları user satırı değil, queued_command eki olarak yazar; kökeni insan olmayan ek
    (görev bildirimi, başka ajanın mesajı) istek sayılmaz."""
    sonuc = []
    for kayit in dokum:
        ek = kayit.get('attachment')
        if kayit.get('type') != 'attachment' or not isinstance(ek, dict) or ek.get('type') != 'queued_command':
            continue
        koken = ek.get('origin')
        if (koken.get('kind') if isinstance(koken, dict) else koken) != 'human' or kayit.get('isMeta') or ek.get('isMeta'):
            continue
        yazi = yazilan(metin(ek.get('prompt')))
        if yazi and not yazi.startswith('<'):
            sonuc.append((yazi, zaman(kayit.get('timestamp'))))
    return sonuc


def kurallari_oku(yol):
    try:
        with open(yol, encoding='utf-8-sig') as girdi:  # Not Defteri ve PowerShell 5.1 başa BOM koyar
            veri = json.load(girdi)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as hata:
        raise dosya_hatasi(yol, hata) from None
    except ValueError as hata:
        raise DosyaHatasi(f'{yol} kullanılamıyor: {hata}. ornek-kurallar.json dosyasına bakıp düzelt.') from None
    try:
        return _kurallar(veri)
    except (re.error, RecursionError, OverflowError):  # çok derin ya da çok büyük tekrarlı desen
        raise DosyaHatasi(f'{yol} içinde geçersiz bir niyet ya da haric deseni var. Düzenli ifadeyi düzelt.') from None
    except (AttributeError, TypeError) as hata:
        raise dosya_hatasi(yol, hata) from None
    except ValueError as hata:
        raise DosyaHatasi(f'{yol} kullanılamıyor: {hata}. ornek-kurallar.json dosyasına bakıp düzelt.') from None


def _kurallar(veri):
    kurallar = veri.get('kurallar') if isinstance(veri, dict) else None
    if not isinstance(kurallar, list):
        raise ValueError("içinde 'kurallar' listesi yok")
    sonuc = []
    for kural in kurallar:
        ad, kanit = kural.get('ad'), kural.get('kanit')
        mod = kural.get('mod', 'rapor')
        if not (isinstance(ad, str) and AD.fullmatch(ad) and isinstance(kanit, str) and AD.fullmatch(kanit)):
            raise ValueError("bir kuralın 'ad' ya da 'kanit' alanı eksik ya da geçersiz")
        if mod not in MODLAR:
            raise ValueError(f'{ad}: mod rapor ya da engelle olmalı')
        ham_niyet = kural.get('niyet', [])
        if not isinstance(ham_niyet, list) or not all(isinstance(d, str) for d in ham_niyet):
            raise ValueError(f"{ad}: 'niyet' bir metin listesi olmalı")
        niyet = [re.compile(d, re.I) for d in ham_niyet]
        if not niyet:
            raise ValueError(f'{ad}: en az bir niyet deseni gerekli')
        ham_haric = kural.get('haric', [])
        if not isinstance(ham_haric, list) or not all(isinstance(d, str) for d in ham_haric):
            raise ValueError(f"{ad}: 'haric' bir metin listesi olmalı")
        haric = [re.compile(d, re.I) for d in ham_haric]
        sonuc.append({'ad': ad, 'kanit': kanit, 'mod': mod, 'niyet': niyet, 'haric': haric,
                      'mesaj': kural.get('mesaj') if isinstance(kural.get('mesaj'), str) else ''})
    return sonuc


def eslesir(kural, istek):
    # casefold() kullanılmaz: 'İ' iki karaktere ('i' + birleşik nokta) döner ve 'GELDİ Mİ' gibi büyük
    # harfli Türkçe istek 'geldi mi' desenini kaçırır. Desenler zaten re.I ile derlenir.
    # NFC ile ayrışık (NFD) 'İ' ('I' + birleşik nokta) tek karaktere toplanır.
    yazi = unicodedata.normalize('NFC', ' '.join(istek.split()))
    return any(d.search(yazi) for d in kural['niyet']) and not any(d.search(yazi) for d in kural['haric'])


def kanit_bul(durum, ad, baslangic):
    """Başlangıçtan sonra yazılmış en yeni `ad` kanıtı."""
    bulunan, bulunan_zamani = None, None
    for kayit in satirlar(durum / KANIT_DOSYASI):
        ne_zaman = zaman(kayit.get('zaman'))
        if (kayit.get('ad') == ad and ne_zaman and baslangic and ne_zaman >= baslangic
                and (bulunan_zamani is None or ne_zaman >= bulunan_zamani)):
            bulunan, bulunan_zamani = kayit, ne_zaman
    return bulunan


def denetle(kural, istek_zamani, yanit, durum):
    """'tamam', 'eksik' (kanıt yok) ya da 'bildirilmedi' (hatalı parça yanıtta anılmadı)."""
    kanit = kanit_bul(durum, kural['kanit'], istek_zamani)
    if not kanit:
        return 'eksik', []
    hatali = [p for p, d in (kanit.get('parcalar') or {}).items() if d != 'tamam']
    anilmayan = [p for p in hatali if not re.search(re.escape(p), yanit, re.I)]
    return ('bildirilmedi', anilmayan) if anilmayan else ('tamam', [])


def stop(olay, kurallar_yolu, durum):
    if not isinstance(olay, dict):
        return {}
    dokum_yolu = olay.get('transcript_path')
    if not isinstance(dokum_yolu, str) or not dokum_yolu:
        return {}
    dokum = satirlar(Path(dokum_yolu))
    try:
        istek, istek_zamani, yanit = son_istek(dokum)
    except (AttributeError, TypeError):
        raise DosyaHatasi(f'{dokum_yolu} (oturum dökümü) beklenen biçimde değil. Yeni bir oturum aç.') from None
    if not istek or not istek_zamani:
        return {}
    # Araya yazılan "hızlı ol" turu başlatan isteği düşürmesin: kural turun bütün isteklerine sorulur.
    istekler = [(istek, istek_zamani)] + [(y, z) for y, z in kuyruktakiler(dokum) if z and z >= istek_zamani]
    kurallar = kurallari_oku(kurallar_yolu)
    engel = []
    for kural in kurallar:
        uyan = [z for y, z in istekler if eslesir(kural, y)]
        if not uyan:
            continue
        sonuc, anilmayan = denetle(kural, max(uyan), yanit, durum)
        ekle(durum, OLAY_DOSYASI, {'zaman': simdi(), 'oturum': str(olay.get('session_id', ''))[:64],
                                   'kural': kural['ad'], 'sonuc': sonuc, 'mod': kural['mod']})
        if sonuc == 'tamam' or kural['mod'] != 'engelle':
            continue
        if sonuc == 'eksik':
            engel.append(kural['mesaj'] or f"{kural['ad']}: bu istek için `{kural['kanit']}` kanıtı yok. "
                         'Aracı çalıştır ya da neden çalışmadığını kullanıcıya söyle.')
        else:
            engel.append(f"{kural['ad']}: şu parçalar sonuç vermedi ama yanıtta anılmadı: "
                         + ', '.join(anilmayan) + '. Eksikten yokluk çıkarma; kullanıcıya söyle.')
    # Claude Code, kancanın geri çevirdiği turda stop_hook_active verir: ikinci kez engellenmez.
    if engel and not olay.get('stop_hook_active'):
        return {'decision': 'block', 'reason': ' '.join(engel)}
    return {}


def kaydet(durum, ad, parcalar):
    if not AD.fullmatch(ad):
        raise ValueError(f'geçersiz kanıt adı: {ad!r}')
    tablo = {}
    for parca in parcalar:
        isim, _, deger = parca.partition('=')
        if not isim or deger not in PARCA_DURUMLARI:
            raise ValueError(f'parça AD=tamam ya da AD=hata olmalı: {parca!r}')
        tablo[isim[:64]] = deger
    ekle(durum, KANIT_DOSYASI, {'zaman': simdi(), 'ad': ad, 'parcalar': tablo})


def rapor(durum):
    sayim = {}
    for olay in satirlar(durum / OLAY_DOSYASI):
        kural, sonuc = olay.get('kural'), olay.get('sonuc')
        if isinstance(kural, str) and isinstance(sonuc, str):
            satir = sayim.setdefault(kural, {'istek': 0, 'tamam': 0, 'eksik': 0, 'bildirilmedi': 0})
            satir['istek'] += 1
            if sonuc in satir:
                satir[sonuc] += 1
    return sayim


def ev_yolu(deger):
    # PowerShell `~` işaretini programa açmadan verir; açılmazsa çalışılan klasörde `~` adlı klasör aranır.
    # Path.expanduser() ev klasörünü bulamayınca hata verir; Stop kancası bu yüzden çökmesin.
    return Path(os.path.expanduser(deger))


def main(argv=None):
    # Kanca borusu Windows'ta yerel kod sayfasıyla açılır (ör. cp1252); Türkçe çıktı orada çöker.
    for akis in (sys.stdout, sys.stderr):
        if hasattr(akis, 'reconfigure'):
            akis.reconfigure(encoding='utf-8', errors='replace')
    ayr = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    alt = ayr.add_subparsers(dest='komut', required=True)
    for ad in ('kaydet', 'stop', 'rapor'):
        p = alt.add_parser(ad)
        p.add_argument('--durum', type=ev_yolu, required=True, help='kanıt ve olay kayıtlarının klasörü')
        if ad == 'kaydet':
            p.add_argument('--ad', required=True)
            p.add_argument('--parca', action='append', default=[])
        if ad == 'stop':
            p.add_argument('--kurallar', type=ev_yolu, required=True)
    try:
        args = ayr.parse_args(argv)
    except SystemExit as cikis:
        # Claude Code Stop kancasında çıkış 2'yi "turu durdur" sayar; yanlış kurulmuş bir kanca
        # (eksik ya da bilinmeyen bayrak) her turu geri çevirmesin.
        if cikis.code in (0, None) or list(sys.argv[1:] if argv is None else argv)[:1] != ['stop']:
            raise
        print('{}')
        return 0
    try:
        if args.komut == 'kaydet':
            kaydet(args.durum, args.ad, args.parca)
            return 0
        if args.komut == 'rapor':
            print(json.dumps(rapor(args.durum), ensure_ascii=False, indent=2))
            return 0
    except DosyaHatasi as hata:
        print(f'kanit-denetcisi: {hata}', file=sys.stderr)
        return 1
    # Stop: kancanın kendi arızası turu asla durdurmaz; yalnız stderr'e yazar.
    try:
        olay = json.loads(sys.stdin.buffer.read().decode('utf-8-sig') or '{}')
        cikti = stop(olay, args.kurallar, args.durum)
    except Exception as hata:  # bozuk kural (liste yerine metin, sayı desen) dahil: iz yığını basılmaz
        print(f'kanit-denetcisi: {hata}', file=sys.stderr)
        cikti = {}
    print(json.dumps(cikti, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
