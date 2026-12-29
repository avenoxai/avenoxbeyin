#!/usr/bin/env python3
"""Uzun çıktı: Claude Code PostToolUse kancası (Bash).

12.000 karakteri aşan çıktının tamamını özel bir yerel dosyaya yazar; ajana ilk 4.000 ve son 2.000 karakteri,
aradaki hata satırlarını ve dosyanın yolunu verir. Bir şey ters giderse çıktı olduğu gibi kalır.

    python3 kisalt.py kur       (kancayı Claude Code kullanıcı ayarlarına ekler)
    python3 kisalt.py kaldir    (kancayı çıkarır, kaydedilen çıktıları siler)
    python3 kisalt.py           (kancanın kendisi; olay stdin'den)
"""
import contextlib
import json
import os
import re
import shlex
import stat
import sys
import time
import unicodedata

ESIK, BAS, SON = 12_000, 4_000, 2_000  # karakter
HATA_PAYI = 4_000  # aradaki hata satırları bundan uzunsa çıktı hiç kısaltılmaz
GUN, TOPLAM = 3, 50_000_000  # saklama süresi; bayt
AD = 'beyin-uzun-cikti'
HATA = re.compile(r'error|err!|fail|fatal|traceback|exception|panic|abort|denied|refused|not found|no such|cannot|unable'
                  r'|killed|segmentation|undefined|unresolved|timed out|no space|could not|not permitted|unreachable'
                  r'|(?:\b|\dm)(?:hata|invalid)|başarısız|bulunamadı|geçersiz'
                  # Türkçe sistemde libc: No such file, Permission denied, Connection refused, Operation not permitted
                  r'|dizin yok|engellendi|reddedildi|izin verilmedi|zaman aşımı|boş yer yok', re.IGNORECASE)


def klasor_yolu():
    ev = os.path.expanduser('~')
    if sys.platform == 'win32':
        taban = os.environ.get('LOCALAPPDATA') or os.path.join(ev, 'AppData', 'Local')
    elif sys.platform == 'darwin':
        taban = os.path.join(ev, 'Library', 'Caches')
    else:
        taban = os.environ.get('XDG_CACHE_HOME') or os.path.join(ev, '.cache')
    return os.path.join(taban, AD)


def _baglanti_mi(yol):
    try:
        bilgi = os.lstat(yol)
    except OSError:
        return False
    return (stat.S_ISLNK(bilgi.st_mode)
            or bool(getattr(bilgi, 'st_reparse_tag', 0)))


def temizle(klasor, yer=0, hepsi=False):
    """Süresi dolanı, sonra yeni dosyaya yer açılana kadar en eskiyi siler. Kalan toplamı döndürür."""
    if _baglanti_mi(klasor) or not os.path.isdir(klasor):
        return 0
    dosyalar = []
    for ad in os.listdir(klasor):
        if re.fullmatch(r'cikti-\d+\.txt', ad):
            with contextlib.suppress(FileNotFoundError):  # paralel çalışan kanca silmiş olabilir
                bilgi = os.lstat(os.path.join(klasor, ad))
                dosyalar.append((bilgi.st_mtime, bilgi.st_size, os.path.join(klasor, ad)))
    toplam = sum(boyut for _, boyut, _ in dosyalar)
    for zaman, boyut, yol in sorted(dosyalar):
        if hepsi or zaman < time.time() - GUN * 86400 or toplam + yer > TOPLAM:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(yol)
            toplam -= boyut
    return toplam


def kaydet(klasor, veri):
    if _baglanti_mi(klasor):
        raise OSError('klasör bir bağlantı')
    gercek = os.path.realpath(klasor)
    while True:
        if os.path.exists(os.path.join(gercek, '.beyin-runtime.json')):
            raise OSError('klasör bir kasanın içinde')
        ust = os.path.dirname(gercek)
        if ust == gercek:
            break
        gercek = ust
    os.makedirs(klasor, mode=0o700, exist_ok=True)
    if _baglanti_mi(klasor):
        raise OSError('klasör bir bağlantı')
    os.chmod(klasor, 0o700)
    if temizle(klasor, len(veri)) + len(veri) > TOPLAM:
        raise OSError('yer yok')
    yol = os.path.join(klasor, f'cikti-{time.time_ns()}{os.getpid()}.txt')
    try:
        with open(os.open(yol, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600), 'wb') as dosya:
            dosya.write(veri)
    except OSError:  # yarım dosya kalmasın
        with contextlib.suppress(OSError):
            os.unlink(yol)
        raise
    return yol.replace('\\', '/')


def hatalar(orta):
    """Hata satırları, bir önceki ve iki sonraki satırla."""
    satirlar = orta.splitlines()
    sira = sorted({n + k for n, s in enumerate(satirlar)
                   for norm in (unicodedata.normalize('NFC', s),)
                   if HATA.search(norm.replace('İ', 'i').replace('I', 'ı') + ' ' + norm)
                   for k in (-1, 0, 1, 2) if 0 <= n + k < len(satirlar)})
    return ''.join(satirlar[n] + '\n' for n in sira)


def kisalt(metin, klasor):
    """Ajana gidecek kısa metin; kısaltmak hata satırı gizleyecekse None."""
    bas, son = metin.rfind('\n', BAS // 2, BAS) + 1 or BAS, len(metin) - SON
    son = metin.find('\n', son, son + SON // 2) + 1 or son
    pay = [0 if metin[k - 1] == '\n' else 20 for k in (bas, son)]  # satır ortasından kesilirse sözcük bölünmesin
    satirlar = hatalar(metin[bas - pay[0]:son + pay[1]])
    if len(satirlar) > HATA_PAYI:
        return None
    yol = kaydet(klasor, metin.encode('utf-8'))
    ara = f'\n[... {son - bas} karakter çıkarıldı' + (f'; aradaki hata satırları:\n{satirlar}...]\n' if satirlar else ' ...]\n')
    return (f'[{AD}: çıktı KISALTILDI, aslı {len(metin)} karakter. Tamamı {GUN} gün şurada: {yol} '
            f'Gerekirse dosyada ara ya da ilgili bölümünü oku.]\n{metin[:bas]}{ara}{metin[son:]}')


def kanca():
    olay = json.loads(sys.stdin.buffer.read().decode('utf-8-sig'))
    klasor, yanit = klasor_yolu(), olay.get('tool_response')
    temizle(klasor)
    if (olay.get('tool_name') != 'Bash' or not isinstance(yanit, dict) or not isinstance(yanit.get('stdout'), str)
            or len(yanit['stdout']) <= ESIK or yanit.get('interrupted') or yanit.get('isImage')
            or yanit.get('persistedOutputPath')  # istemci kendisi kaydetti; buradaki stdout yalnız baş tarafı
            or AD in str((olay.get('tool_input') or {}).get('command'))):  # ajan kayıtlı dosyayı açıyor
        return
    kisa = kisalt(yanit['stdout'], klasor)
    if kisa:
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'updatedToolOutput': {**yanit, 'stdout': kisa}}}))


# beyin_v3_files.py ile aynı kalır (tests/v3_file_writes_test.py denetler): bu dosya tek başına da çalışır.
WAITS = (0.015, 0.03, 0.06, 0.12, 0.24, 0.48)


def _read_only(path):
    """True only for a file that carries the Windows read-only attribute.

    Read from the file's own attributes: os.access also answers False for a target it cannot
    query at all, such as one pending deletion, and that one is worth a retry.
    """
    try:
        return bool(os.stat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
    except (OSError, AttributeError):
        return False


def _patiently(operation, *paths, waits=WAITS, recheck=None):
    """Run a rename or a removal; wait only while Windows says that another program holds the file.

    A POSIX PermissionError is a real refusal and is raised at once, as is any other error and
    WinError 5 for a read-only target, which no wait will lift (#230). A caller that looked at the file
    before it asked passes `recheck`: it looks again after each wait and raises when somebody saved meanwhile.
    """
    for attempt, wait in enumerate((*waits, None)):
        looking = attempt > 0 and recheck is not None
        try:
            if looking:
                recheck()
                looking = False
            return operation(*paths)
        except PermissionError as exc:  # while looking: the file cannot even be read yet
            if os.name != 'nt' or not looking and getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            read_only = _read_only(paths[-1])
            if read_only or wait is None:
                exc.strerror = ('Dosya salt okunur; bu işareti kaldırıp yeniden deneyin' if read_only else
                                'Dosyayı başka bir program kullanıyor olabilir (virüs tarayıcı, OneDrive, açık '
                                'bir düzenleyici); biraz sonra yeniden deneyin')
                raise
        time.sleep(wait)


class DosyaHatasi(Exception):
    pass


def ayar_hatasi(yol, hata):
    """Hangi dosyanın nesi bozuk ve tek sonraki adım; dosyanın içeriği yazılmaz."""
    if os.path.isdir(yol):
        neden = 'bir dosya değil, klasör. Klasörü başka yere taşıyın.'
    elif isinstance(hata, PermissionError):
        neden = 'için izin yok. Dosyanın iznini düzeltin.'
    elif isinstance(hata, UnicodeError):
        neden = 'UTF-8 değil. Dosyayı UTF-8 olarak kaydedin.'
    elif isinstance(hata, json.JSONDecodeError):
        neden = (f'geçerli JSON değil (satır {hata.lineno}). Dosyayı düzeltin.' if hata.doc.strip()
                 else 'boş. İçine {} yazın ya da dosyayı silin.')
    elif isinstance(hata, RecursionError):
        neden = 'geçerli JSON değil (çok derin iç içe). Dosyayı düzeltin.'
    elif isinstance(hata, OSError):
        neden = f'açılamadı ({type(hata).__name__}). Diski ve yolu denetleyin.'
    else:
        neden = "beklenen biçimde değil. 'hooks' alanını Claude Code belgesindeki biçime getirin."
    return DosyaHatasi(f'{yol} {neden} Dosyaya dokunulmadı.')


def ayarla(kur):
    """Kancayı kullanıcı ayarlarına ekler ya da çıkarır; başka hiçbir girdiye dokunmaz."""
    yol = os.path.realpath(os.path.join(os.environ.get('CLAUDE_CONFIG_DIR') or os.path.expanduser('~/.claude'), 'settings.json'))
    ayar, onceki = {}, None
    if os.path.exists(yol):
        try:
            with open(yol, 'rb') as dosya:
                onceki = dosya.read()
            ayar = json.loads(onceki.decode('utf-8-sig'))
        except (OSError, ValueError, RecursionError) as hata:
            raise ayar_hatasi(yol, hata) from None
        if not kur and 'uzun-cikti/kisalt.py' not in json.dumps(ayar):
            return
    elif not kur:
        return
    try:
        kancalari_yaz(ayar, kur)
    except (AttributeError, KeyError, TypeError) as hata:
        raise ayar_hatasi(yol, hata) from None
    os.makedirs(os.path.dirname(yol), exist_ok=True)
    gecici = f'{yol}.{os.getpid()}.tmp'

    def degismedi():  # istemci ayarı beklerken kaydettiyse onunki kalır
        simdiki = None
        if os.path.exists(yol):
            with open(yol, 'rb') as dosya:
                simdiki = dosya.read()
        if simdiki != onceki:
            raise OSError('settings.json bu sırada değişti; yeniden deneyin')
    tanitici = os.open(gecici, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with open(tanitici, 'w', encoding='utf-8') as dosya:
            dosya.write(json.dumps(ayar, ensure_ascii=False, indent=2) + '\n')
            dosya.flush()
            os.fsync(dosya.fileno())
        if os.name != 'nt' and os.path.exists(yol):
            os.chmod(gecici, stat.S_IMODE(os.stat(yol).st_mode))
        _patiently(os.replace, gecici, yol, recheck=degismedi)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(gecici)
        raise


def kancalari_yaz(ayar, kur):
    kancalar = ayar.setdefault('hooks', {})
    gruplar = []
    for grup in kancalar.get('PostToolUse', []):
        kalan = [k for k in grup['hooks'] if 'uzun-cikti/kisalt.py' not in str(k.get('command'))]
        if kalan or not grup['hooks']:
            gruplar.append({**grup, 'hooks': kalan})
    if kur:
        betik = os.path.abspath(__file__).replace('\\', '/')
        komut = f'py -3 "{betik}"' if os.name == 'nt' else shlex.join([sys.executable, betik])
        gruplar.append({'matcher': 'Bash', 'hooks': [{'type': 'command', 'timeout': 5, 'command': komut}]})
    kancalar['PostToolUse'] = gruplar
    if not gruplar:
        del kancalar['PostToolUse']
    if not kancalar:
        del ayar['hooks']


def main(argv):
    for akis in (sys.stdout, sys.stderr):
        akis.reconfigure(encoding='utf-8', errors='replace')
    try:
        if not argv:
            kanca()
        elif argv in (['kur'], ['kaldir']):
            klasor, silindi = klasor_yolu(), 'kaydedilen çıktılar silindi.'
            if _baglanti_mi(klasor):
                silindi = f'ama {klasor} bir bağlantı: gösterdiği yerdeki çıktılar silinmedi, kendiniz silin.'
            elif argv == ['kaldir']:
                temizle(klasor, hepsi=True)
            ayarla(argv == ['kur'])
            print('Kuruldu. Yeni oturumlarda çalışır.' if argv == ['kur'] else f'Kaldırıldı, {silindi}')
        else:
            print(__doc__)
    except DosyaHatasi as hata:
        print(f'uzun-cikti: yapılamadı. {hata}', file=sys.stderr)
        return 1
    except Exception as hata:  # çıkış 1: çıktı olduğu gibi kalır, istemci uyarıyı gösterir
        print(f'uzun-cikti: yapılamadı ({type(hata).__name__}: {hata})', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
