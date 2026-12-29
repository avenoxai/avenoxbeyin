"""GECICI OLCUM, ana dala girmez: eski ve yeni beyin_v3_yakala.py gercek Windows'ta ayni seyi mi yapiyor?

Eski metin tests/fixtures/zz_yakala_eski.py.txt (commit 5a902a43b), yeni metin bu agactaki moduldur. Her olcum her
modulle KENDI alt surecinde kosar: ctypes'in argtypes'i DLL nesnesine yapisir, ayni surecte biri otekini duzeltir ya
da bozar. Sonuclar stderr'e, hepsi "ZZ" ile baslar (log'da `ZZ` ara):

  ZZ|<olcum>.<cagri>|<eski>|<yeni>|<durum>   durum: ayni, FARK, ayni (bos), OLCULEMEDI
      ayni (bos): iki taraf da esit ama beklenen olumlu sonuc gelmedi (hata, None); kanit SAYILMAZ
  ZZ-TEKRAR     bir turda farkli cikti, baska turda kanitli esitlendi (zamanlama); farkli turun degerleri
  ZZ-AYRINTI    FARK'in ilk ayrildigi yer, coken alt surecin izi
  ZZ-BILGI      makine, masaustu oturumu, sahneler
  ZZ-HATA       testin kendi hatasi (test yesil kalir)
  ZZ-KAPSAM / ZZ-KOSULMADI   hangi _PROTOTYPES girdisi ve hangi COM cagrisi hic calismadi
  ZZ-OZET       sayilar; bu satir yoksa olcum yarim kalmistir

Yalniz FARK kirmizi yapar. Okuyucu alt sureclerinin (_win-read) icindeki cagrilar kapsamda sayilmaz; bu yuzden ayni
islevler bir de dogrudan cagrilir.
"""
import ast
import base64
import contextlib
import ctypes as C
import faulthandler
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import py_compile
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import types
import unittest
import zlib

WINDOWS = sys.platform == 'win32'
BU_DOSYA = Path(__file__).resolve()
BETIKLER = BU_DOSYA.parents[1] / 'template/.claude/scripts'
ESKI_METIN = BU_DOSYA.with_name('fixtures') / 'zz_yakala_eski.py.txt'
MODUL = 'beyin_v3_yakala.py'
SURE = 60  # bir alt surecin kesin siniri; icerideki bekci IC_SURE'de yarim sonucu yazip cikar
IC_SURE = 52
TOPLAM_SURE = 25 * 60
TUR = 3
TUS = 'ctrl+alt+shift+f11'  # baska testler f8 ve f9 kullaniyor
TUS_KODLARI = (0x11, 0x12, 0x10, 0x7A)
SITE = 'zz-olcum.example.com'  # DNS'e gitmez: tarayicilar yerel sunucuyu vekil olarak kullanir
SAYFA_URL = 'http://' + SITE + '/sayfa'
SAYFA_BASLIK = 'ZZ sayfa ğüşİ'
PENCERE_BASLIK = 'ZZ Ölçüm Penceresi ğüşİı — çizgi'
METIN = 'Şifreli değil: ığüşöç İ € 📋\r\nikinci satır'
SAYFA = '''<!doctype html><html lang="tr"><head><meta charset="utf-8"><title>%s</title><style>
body{margin:0}#sol{position:fixed;left:0;top:0;width:50vw;height:100vh;display:block;background:#2355aa;color:#fff}
article{position:fixed;left:50vw;top:0;width:50vw;height:100vh;background:#eee}article p{height:80vh;margin:0}
</style></head><body><a id="sol" href="http://%s/hedef">Hedef bağlantı ı</a>
<article role="article" aria-label="@zzolcum 3 sa gövde metni"><a href="https://x.com/zzolcum/status/111">3 sa</a>
<p>gövde metni</p><a href="https://x.com/baska/status/222">alıntı</a></article></body></html>''' % (SAYFA_BASLIK, SITE)


# ---------------------------------------------------------------- testin kendi Windows cagrilari

# Olculen tablodan bagimsiz: P isaretci/tutamac, i/I 32 bit, n/N isaretci boyu, w metin, B bayt, v bos.
BILDIRIM = {
    'user32': {
        'AreDpiAwarenessContextsEqual': 'iPP', 'AttachThreadInput': 'iIIi', 'BringWindowToTop': 'iP',
        'CloseClipboard': 'i', 'CloseDesktop': 'iP', 'CreateWindowExW': 'PIwwIiiiiPPPP', 'DestroyWindow': 'iP',
        'EmptyClipboard': 'i', 'EnumChildWindows': 'iPPn', 'EnumWindows': 'iPn',
        'GetAwarenessFromDpiAwarenessContext': 'iP', 'GetClassNameW': 'iPwi', 'GetClipboardSequenceNumber': 'I',
        'GetForegroundWindow': 'P', 'GetKeyboardLayoutNameW': 'iw',
        'GetProcessWindowStation': 'P', 'GetSystemMetrics': 'ii', 'GetThreadDpiAwarenessContext': 'P',
        'GetUserObjectInformationW': 'iPiPIP', 'GetWindowLongPtrW': 'nPi', 'GetWindowRect': 'iPP',
        'GetWindowTextW': 'iPwi', 'GetWindowThreadProcessId': 'IPP', 'IsIconic': 'iP',
        'IsWindowVisible': 'iP', 'keybd_event': 'vBBIN', 'LoadKeyboardLayoutW': 'PwI', 'mouse_event': 'vIIIIN',
        'OpenClipboard': 'iP', 'OpenInputDesktop': 'PIiI', 'PostThreadMessageW': 'iIINn', 'RegisterClipboardFormatW': 'Iw',
        'RegisterHotKey': 'iPiII', 'SendInput': 'IIPi', 'SetClipboardData': 'PIP', 'SetCursorPos': 'iii',
        'SetForegroundWindow': 'iP', 'SetKeyboardState': 'iP', 'SetThreadDpiAwarenessContext': 'PP',
        'ShowWindow': 'iPi', 'SystemParametersInfoW': 'iIIPI', 'UnregisterHotKey': 'iPi'},
    'kernel32': {
        'AssignProcessToJobObject': 'iPP', 'CloseHandle': 'iP', 'CreateJobObjectW': 'PPw', 'CreateMutexW': 'PPiw',
        'GetCurrentThreadId': 'I', 'GlobalAlloc': 'PIN', 'GlobalLock': 'PP', 'GlobalUnlock': 'iP', 'LocalFree': 'PP',
        'OpenMutexW': 'PIiw', 'OpenProcess': 'PIiI', 'ProcessIdToSessionId': 'iIP',
        'QueryFullProcessImageNameW': 'iPIwP', 'ReleaseMutex': 'iP', 'SetInformationJobObject': 'iPiPI',
        'TerminateProcess': 'iPI', 'WaitForSingleObject': 'IPI'},
    'dwmapi': {'DwmGetWindowAttribute': 'iPIPI'},
    'crypt32': {'CryptProtectData': 'iPwPPPIP'},
}
HARF = {'P': C.c_void_p, 'i': C.c_int, 'I': C.c_uint, 'n': C.c_ssize_t, 'N': C.c_size_t, 'w': C.c_wchar_p,
        'B': C.c_ubyte, 'v': None}


class Kutuphane:
    """Testin kendi WinDLL nesnesi: buradaki argtypes olculen module, onunkiler buraya gecmez."""

    def __init__(self, ad):
        self._dll, self._tablo = C.WinDLL(ad, use_last_error=True), BILDIRIM[ad]

    def __getattr__(self, ad):
        islev = getattr(self._dll, ad)
        sonuc, *girdiler = self._tablo[ad]
        islev.restype, islev.argtypes = HARF[sonuc], [HARF[harf] for harf in girdiler]
        setattr(self, ad, islev)
        return islev


class Nokta(C.Structure):
    _fields_ = [('x', C.c_int32), ('y', C.c_int32)]


class Kutu(C.Structure):
    _fields_ = [('sol', C.c_int32), ('ust', C.c_int32), ('sag', C.c_int32), ('alt', C.c_int32)]


class Win:
    def __init__(self):
        self.user32, self.kernel32 = Kutuphane('user32'), Kutuphane('kernel32')
        self.dwmapi, self.crypt32 = Kutuphane('dwmapi'), Kutuphane('crypt32')

    def hata(self, ne):
        return OSError('%s: Windows hata %d' % (ne, C.get_last_error()))

    # pencereler
    def pencere(self, hwnd):
        u, pid = self.user32, C.c_uint32()
        baslik, sinif = C.create_unicode_buffer(512), C.create_unicode_buffer(256)
        u.GetWindowTextW(hwnd, baslik, 512)
        u.GetClassNameW(hwnd, sinif, 256)
        u.GetWindowThreadProcessId(hwnd, C.byref(pid))
        return {'hwnd': int(hwnd or 0), 'pid': pid.value, 'sinif': sinif.value, 'baslik': baslik.value,
                'gorunur': bool(u.IsWindowVisible(hwnd))}

    def _say(self, cagri):
        bulunan = []

        def gez(hwnd, _):
            bulunan.append(int(hwnd or 0))
            return 1
        geri = C.WINFUNCTYPE(C.c_int, C.c_void_p, C.c_ssize_t)(gez)
        cagri(C.cast(geri, C.c_void_p))
        return [self.pencere(hwnd) for hwnd in bulunan]

    def pencereler(self):
        return self._say(lambda geri: self.user32.EnumWindows(geri, 0))

    def cocuklar(self, hwnd):
        return self._say(lambda geri: self.user32.EnumChildWindows(hwnd, geri, 0))

    def dikdortgen(self, hwnd):
        kutu = Kutu()
        self.user32.GetWindowRect(hwnd, C.byref(kutu))
        return [kutu.sol, kutu.ust, kutu.sag, kutu.alt]

    def stil(self, hwnd):
        return ['0x%08x' % (self.user32.GetWindowLongPtrW(hwnd, sira) & 0xffffffff) for sira in (-16, -20)]

    def surec_yolu(self, pid):
        tutamac = self.kernel32.OpenProcess(0x1000, 0, pid)
        if not tutamac:
            return ''
        try:
            yol, boy = C.create_unicode_buffer(32768), C.c_uint32(32768)
            self.kernel32.QueryFullProcessImageNameW(tutamac, 0, yol, C.byref(boy))
            return yol.value
        finally:
            self.kernel32.CloseHandle(tutamac)

    def yasiyor(self, pid):
        tutamac = self.kernel32.OpenProcess(0x100000, 0, pid)  # SYNCHRONIZE
        if not tutamac:
            return False
        try:
            return self.kernel32.WaitForSingleObject(tutamac, 0) == 258
        finally:
            self.kernel32.CloseHandle(tutamac)

    def oldur(self, pid):
        tutamac = self.kernel32.OpenProcess(1, 0, pid)
        if tutamac:
            self.kernel32.TerminateProcess(tutamac, 1)
            self.kernel32.CloseHandle(tutamac)

    def one(self, hwnd, sure=8.0):
        """Pencereyi on plana getir. Windows bunu her surece vermez; bilinen yollar sirayla denenir."""
        u, son, adim = self.user32, time.monotonic() + sure, 0
        while time.monotonic() < son:
            if u.GetForegroundWindow() == hwnd:
                time.sleep(0.15)
                if u.GetForegroundWindow() == hwnd:
                    return True
            if u.IsIconic(hwnd):
                u.ShowWindow(hwnd, 9)
            yol = adim % 5
            if yol == 1:  # bos bir fare girdisi: son girdiyi veren surec on plana gecirebilir
                girdi = (C.c_ubyte * (40 if C.sizeof(C.c_void_p) == 8 else 28))()
                u.SendInput(1, girdi, len(girdi))
            elif yol == 2:
                on = u.GetForegroundWindow()
                baska, ben = u.GetWindowThreadProcessId(on, None) if on else 0, self.kernel32.GetCurrentThreadId()
                if baska and baska != ben:
                    u.AttachThreadInput(ben, baska, 1)
                    u.BringWindowToTop(hwnd)
                    u.SetForegroundWindow(hwnd)
                    u.AttachThreadInput(ben, baska, 0)
            elif yol == 3:
                u.ShowWindow(hwnd, 6)
                u.ShowWindow(hwnd, 9)
            elif yol == 4:  # baslik cubuguna gercek tiklama
                sol, ust, _sag, _alt = self.dikdortgen(hwnd)
                self.tikla([sol + 90, ust + 12])
            u.SetForegroundWindow(hwnd)
            time.sleep(0.2)
            adim += 1
        return u.GetForegroundWindow() == hwnd

    # girdi
    def imlec(self, nokta):
        self.user32.SetCursorPos(int(nokta[0]), int(nokta[1]))
        time.sleep(0.05)

    def tikla(self, nokta):
        self.imlec(nokta)
        self.user32.mouse_event(2, 0, 0, 0, 0)
        self.user32.mouse_event(4, 0, 0, 0, 0)

    def tus(self, *kodlar):
        """Gercek tus basisi, ayri is parcaciginda: kancayi kuran parcacik bu sirada ileti pompalar."""
        def bas():
            for kod in kodlar:
                self.user32.keybd_event(kod, 0, 0, 0)
                time.sleep(0.03)
            for kod in reversed(kodlar):
                self.user32.keybd_event(kod, 0, 2, 0)
                time.sleep(0.03)
        threading.Thread(target=bas, daemon=True).start()

    def tus_dene(self, degisken, kod, kimlik=77):
        """(alindi mi, hata); alinan hemen birakilir."""
        C.set_last_error(0)
        if not self.user32.RegisterHotKey(None, kimlik, degisken, kod):
            return [False, C.get_last_error()]
        self.user32.UnregisterHotKey(None, kimlik)
        return [True, 0]

    # pano
    def pano_yaz(self, bicimler):
        u, k = self.user32, self.kernel32
        sahip = u.CreateWindowExW(0, 'STATIC', None, 0, 0, 0, 0, 0, None, None, None, None)
        if not sahip:
            raise self.hata('pano sahibi pencere')
        try:
            for _ in range(60):
                if u.OpenClipboard(sahip):
                    break
                time.sleep(0.1)
            else:
                raise self.hata('OpenClipboard')
            try:
                if not u.EmptyClipboard():
                    raise self.hata('EmptyClipboard')
                for bicim, veri in bicimler:
                    kod = bicim if isinstance(bicim, int) else u.RegisterClipboardFormatW(bicim)
                    bellek = k.GlobalAlloc(0x42, len(veri))  # MOVEABLE | ZEROINIT
                    C.memmove(k.GlobalLock(bellek), veri, len(veri))
                    k.GlobalUnlock(bellek)
                    if not u.SetClipboardData(kod, bellek):
                        raise self.hata('SetClipboardData %s' % bicim)
            finally:
                u.CloseClipboard()
        finally:
            u.DestroyWindow(sahip)

    # adli kilit; sahiplik is parcacigina bagli oldugu icin hep ayri parcacikta
    def kilit(self, ad):
        sonuc = []

        def bak():
            k = self.kernel32
            tutamac = k.OpenMutexW(0x100000 | 1, 0, ad)
            if not tutamac:
                return sonuc.append('yok')
            kod = k.WaitForSingleObject(tutamac, 0)
            if kod in (0, 0x80):
                k.ReleaseMutex(tutamac)
            k.CloseHandle(tutamac)
            sonuc.append({0: 'bos', 0x80: 'terk', 258: 'dolu'}.get(kod, kod))
        parcacik = threading.Thread(target=bak)
        parcacik.start()
        parcacik.join(10)
        return sonuc[0] if sonuc else 'yanit yok'

    @contextlib.contextmanager
    def kilit_tut(self, ad, terk=False):
        """Kilidi baska bir is parcacigi tutar; terk=True ise birakmadan biter (WAIT_ABANDONED)."""
        k, hazir, birak, tutamac = self.kernel32, threading.Event(), threading.Event(), []

        def tut():
            tutamac.append(k.CreateMutexW(None, 1, ad))
            hazir.set()
            if not terk:
                birak.wait(50)
                k.ReleaseMutex(tutamac[0])
        parcacik = threading.Thread(target=tut, daemon=True)
        parcacik.start()
        hazir.wait(10)
        if terk:
            parcacik.join(10)
        try:
            yield
        finally:
            birak.set()
            parcacik.join(10)
            k.CloseHandle(tutamac[0])

    def dpi_durumu(self):
        u = self.user32
        baglam = u.GetThreadDpiAwarenessContext()
        return {'farkindalik': u.GetAwarenessFromDpiAwarenessContext(baglam),
                'gdiscaled': bool(u.AreDpiAwarenessContextsEqual(baglam, -5)),
                'unaware': bool(u.AreDpiAwarenessContextsEqual(baglam, -1))}

    def dpapi_koru(self, veri):
        class Blob(C.Structure):
            _fields_ = [('boy', C.c_uint32), ('veri', C.c_void_p)]
        ham = C.create_string_buffer(veri, len(veri))
        giren, cikan = Blob(len(veri), C.addressof(ham)), Blob()
        if not self.crypt32.CryptProtectData(C.byref(giren), None, None, None, None, 1, C.byref(cikan)):
            raise self.hata('CryptProtectData')
        try:
            return C.string_at(cikan.veri, cikan.boy)
        finally:
            self.kernel32.LocalFree(cikan.veri)


class Is:
    """Kapaninca icindeki butun surecleri bitiren job; yarim kalan dinleyici ya da tarayici geride kalmaz."""

    def __init__(self, win, ayrilabilir=False):
        class Temel(C.Structure):
            _fields_ = [('a', C.c_int64), ('b', C.c_int64), ('bayrak', C.c_uint32), ('c', C.c_size_t), ('d', C.c_size_t),
                        ('e', C.c_uint32), ('f', C.c_size_t), ('g', C.c_uint32), ('h', C.c_uint32)]

        class Genis(C.Structure):
            _fields_ = [('temel', Temel), ('io', C.c_uint64 * 6), ('bellek', C.c_size_t * 4)]
        self.k = win.kernel32
        self.job = self.k.CreateJobObjectW(None, None)
        sinir = Genis()
        sinir.temel.bayrak = 0x2000 | (0x800 if ayrilabilir else 0)
        if not self.job or not self.k.SetInformationJobObject(self.job, 9, C.byref(sinir), C.sizeof(sinir)):
            raise win.hata('job')

    def ekle(self, surec):
        self.k.AssignProcessToJobObject(self.job, int(surec._handle))

    def kapat(self):
        if self.job:
            self.k.CloseHandle(self.job)
            self.job = None


# ---------------------------------------------------------------- ortak kucuk araclar

def bekle(kosul, sure):
    son = time.monotonic() + sure
    while time.monotonic() < son:
        if kosul():
            return True
        time.sleep(0.05)
    return bool(kosul())


def kisa_ozet(veri):
    return hashlib.sha256(veri).hexdigest()[:12]


def png_yap(en, boy):
    """Deterministik RGBA PNG: egim, yari saydam bir serit."""
    satirlar = b''.join(b'\0' + b''.join(bytes((x * 255 // en, y * 255 // boy, (x * y) & 255, 255 if x % 40 < 30 else 90))
                                         for x in range(en)) for y in range(boy))

    def parca(tur, veri):
        return struct.pack('>I', len(veri)) + tur + veri + struct.pack('>I', zlib.crc32(tur + veri))
    return (b'\x89PNG\r\n\x1a\n' + parca(b'IHDR', struct.pack('>IIBBBBB', en, boy, 8, 6, 0, 0, 0)) +
            parca(b'IDAT', zlib.compress(satirlar)) + parca(b'IEND', b''))


def dib_yap(en, boy):
    pikseller = b''.join(bytes((x * 20 & 255, y * 40 & 255, 200, 255)) for y in range(boy) for x in range(en))
    return struct.pack('<IiiHHIIiiII', 40, en, boy, 1, 32, 0, len(pikseller), 0, 0, 0, 0) + pikseller


def png_ozet(png, en=None, boy=None):
    if not isinstance(png, (bytes, bytearray)):
        return png
    png, ham, at = bytes(png), b'', 8
    while at + 8 <= len(png):
        uzunluk, tur = struct.unpack_from('>I4s', png, at)
        if tur == b'IDAT':
            ham += png[at + 8:at + 8 + uzunluk]
        at += 12 + uzunluk
    piksel = zlib.decompress(ham) if ham else b''
    return {'en': en, 'boy': boy, 'bayt': len(png), 'sha': kisa_ozet(png), 'ton': len(set(piksel[::97]))}


def goruntu(yapilan):
    """(png, en, boy) ya da okuyucunun {'png','width','height'} yaniti."""
    if isinstance(yapilan, dict) and yapilan.get('png'):
        return dict(png_ozet(yapilan['png'], yapilan.get('width'), yapilan.get('height')), yontem=yapilan.get('method'))
    return png_ozet(*yapilan) if isinstance(yapilan, tuple) else yapilan


def dolu_goruntu(deger):
    return isinstance(deger, dict) and (deger.get('en') or 0) > 300 and (deger.get('ton') or 0) > 3


def powershell(betik, sure=45):
    yol = os.path.join(os.environ.get('SystemRoot') or 'C:\\Windows', 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
    # pwsh 7 adimindan gelen PSModulePath, 5.1'in kendi modullerini bozar.
    ortam = {ad: deger for ad, deger in os.environ.items() if ad.upper() != 'PSMODULEPATH'}
    kod = base64.b64encode(("$ErrorActionPreference = 'Stop'\n" + betik).encode('utf-16le')).decode('ascii')
    sonuc = subprocess.run([yol, '-NoProfile', '-NonInteractive', '-EncodedCommand', kod], stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=sure, env=ortam, creationflags=0x08000000)
    if sonuc.returncode:
        raise OSError('powershell %d: %s' % (sonuc.returncode, sonuc.stderr.decode('utf-8', 'replace')[-300:]))


def kisayollari_oku(T, yollar):
    """.lnk ozellikleri. Kopyasi okunur: Baslat menusu gibi sanal klasorlerde ParseName bos donebiliyor."""
    okuma = Path(tempfile.mkdtemp(prefix='oku', dir=T))
    betik, var = ['$s = New-Object -ComObject Shell.Application', '$o = @()'], {}
    for sira, yol in enumerate(yollar):
        var[sira] = Path(yol).is_file()
        if var[sira]:
            shutil.copyfile(yol, okuma / ('k%d.lnk' % sira))
            betik.append("$i = $s.NameSpace('%s').ParseName('k%d.lnk'); $l = $i.GetLink" %
                         (str(okuma).replace("'", "''"), sira))
            betik.append("$o += @{ sira = %d; hedef = $l.Path; arg = $l.Arguments; aciklama = $l.Description; "
                         "klasor = $l.WorkingDirectory; goster = [int]$l.ShowCommand; tus = [int]$l.Hotkey; "
                         "aumid = [string]$i.ExtendedProperty('System.AppUserModel.ID') }" % sira)
    cikti = okuma / 'cikti.json'
    betik.append("[IO.File]::WriteAllText('%s', (ConvertTo-Json -InputObject @($o) -Depth 4), "
                 "(New-Object Text.UTF8Encoding $false))" % str(cikti).replace("'", "''"))
    powershell('\n'.join(betik))
    okunan = {satir.pop('sira'): satir for satir in json.loads(cikti.read_text(encoding='utf-8'))}
    return [okunan.get(sira, 'yok') for sira in var]


def sade(baglam):
    """Pano sira numarasi her yazmada degisir; yalniz sayi olup olmadigi kiyaslanir."""
    if not isinstance(baglam, dict):
        return baglam
    baglam = dict(baglam)
    baglam['pano_sira'] = type(baglam.get('pano_sira')).__name__
    return baglam


def kasa_kur(T, ad="Örnek Beyin & Şifre'nin \u2019 📥 kasası", durum='durum'):
    kasa, durum = Path(T) / ad, Path(T) / durum
    kasa.mkdir(parents=True, exist_ok=True)
    durum.mkdir(parents=True, exist_ok=True)
    (kasa / '.beyin-runtime.json').write_text(json.dumps({'state': str(durum)}), encoding='utf-8')
    (kasa / 'not.md').write_text('# Not\n', encoding='utf-8')
    return kasa, durum


class Sonuclar(dict):
    """Olcumun cagrilari: ad -> {deger, kanit}. Yarida kalirsa bekci o ana kadarini yazar."""
    simdi = None

    def al(self, ad, cagri, kanit=None):
        self.simdi = ad
        try:
            deger = cagri()
        except Exception as exc:
            deger = {'hata': type(exc).__name__, '_ileti': str(exc)[:300]}
        try:
            olumlu = bool(deger) and not (isinstance(deger, dict) and 'hata' in deger) if kanit is None else bool(kanit(deger))
        except Exception:
            olumlu = False
        self[ad] = {'deger': deger, 'kanit': olumlu}
        return deger


def beklenen_hata(*adlar):
    return lambda deger: isinstance(deger, dict) and deger.get('hata') in adlar


# ---------------------------------------------------------------- olcumler: (M modul, W testin Windows'u, S sahne, T klasor, R sonuc)

OLCUMLER = []


def olcum(sahne):
    def kaydet(islev):
        OLCUMLER.append((islev.__name__, sahne, islev))
        return islev
    return kaydet


@olcum('yok')
def surec_isi(M, W, S, T, R):
    """Job nesnesi, askida baslatma, Toolhelp, zaman asiminda torunun da olmesi."""
    R.al('calistir', lambda: M._run([sys.executable, '-c', 'print("merhaba \\u011f")'], 25),
         lambda v: v[0] == 0 and 'merhaba ğ' in v[1])
    R.al('cikis_kodu', lambda: M._run([sys.executable, '-c', 'raise SystemExit(7)'], 25)[0], lambda v: v == 7)
    pid = Path(T) / 'torun.pid'
    betik = ('import subprocess, sys, time\n'
             'p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(50)"], creationflags=0x08000000)\n'
             'open(sys.argv[1], "w").write(str(p.pid))\ntime.sleep(50)')
    R.al('zaman_asimi', lambda: M._run([sys.executable, '-c', betik, str(pid)], 8), beklenen_hata('TimeoutExpired'))
    R.al('torun_oldu', lambda: bekle(lambda: not W.yasiyor(int(pid.read_text())), 5))
    R.al('olmayan_program', lambda: M._run([str(Path(T) / 'yok.exe')], 5), beklenen_hata('FileNotFoundError'))


@olcum('yok')
def kabuk_ve_sifre(M, W, S, T, R):
    R.al('indirilenler', M._agent_downloads)
    duz = 'zz gizli ş'.encode('utf-8')
    R.al('dpapi_gidis_donus', lambda: M._agent_music_dpapi(M._agent_music_dpapi(duz, True), False) == duz)
    R.al('dpapi_baskasinin_sifresi', lambda: M._agent_music_dpapi(W.dpapi_koru(duz), False) == duz)
    R.al('dpapi_bozuk', lambda: M._agent_music_dpapi(b'bozuk veri', False), beklenen_hata('ValueError'))
    png = png_yap(200, 120)
    R.al('gdiplus_kucult', lambda: png_ozet(M._win_resize_png(png, 77, 46), *M.png_info(M._win_resize_png(png, 77, 46))[:2]),
         lambda v: (v['en'], v['boy']) == (77, 46))
    R.al('gdiplus_bozuk', lambda: M._win_resize_png(b'png degil', 10, 10), lambda v: v is None)


@olcum('yok')
def tek_ornek_kilidi(M, W, S, T, R):
    kasa, _durum = kasa_kur(T)
    ad = 'Local\\AvenoxCapture-' + hashlib.sha256(str(kasa.resolve()).casefold().encode('utf-8')).hexdigest()

    def kilitle():
        with M._WindowsCommitLock(kasa):
            return W.kilit(ad)
    R.al('al_birak', lambda: [W.kilit(ad), kilitle(), W.kilit(ad)], lambda v: v == ['yok', 'dolu', 'yok'])
    with W.kilit_tut(ad):
        R.al('baskasi_tutuyor', kilitle, beklenen_hata('OSError'))
    with W.kilit_tut(ad, terk=True):
        R.al('terk_edilmis', lambda: [kilitle(), W.kilit(ad)], lambda v: v == ['dolu', 'bos'])


@olcum('yok')
def klavye(M, W, S, T, R):
    u = W.user32

    def olay(tus=None, durum=0):
        masa = (C.c_ubyte * 256)()
        if tus:
            masa[tus] = 0x80
        u.SetKeyboardState(masa)
        return M._win_escape_modified(types.SimpleNamespace(state=durum))
    R.al('esc_degistirici', lambda: [olay(), olay(0x5B), olay(0x5C), olay(0x41), olay(durum=1)],
         lambda v: v == [False, True, True, False, True])
    u.SetKeyboardState((C.c_ubyte * 256)())

    def kod(tus):
        try:
            return list(M._windows_hotkey_vk(tus))
        except ValueError as exc:
            return str(exc)
    R.al('kisayol_kodlari', lambda: {tus: kod(tus) for tus in (TUS, 'ctrl+alt+b', 'ctrl+alt+i', 'ctrl+alt+ş', 'cmd+b', 'alt+1')},
         lambda v: v[TUS] == [0x4007, 0x7A])

    def turkce():
        yuklenen = u.LoadKeyboardLayoutW('0000041F', 1)
        user32, _kernel32 = M._win32()
        degisken, tus = M._windows_hotkey_vk('ctrl+alt+i')
        alindi = bool(user32.RegisterHotKey(None, 43, degisken, tus))
        if alindi:
            user32.UnregisterHotKey(None, 43)
        return {'duzen_yuklendi': bool(yuklenen), 'alindi': alindi, 'esc': olay(0x5B)}
    R.al('turkce_duzende', turkce, lambda v: v['alindi'] and v['esc'])


@olcum('yok')
def pencere_susu(M, W, S, T, R):
    """Modulun kendi Tk penceresine uyguladigi DPI, cerceve, konum ve DWM cagrilari."""
    import tkinter as tk
    R.al('dpi_once', W.dpi_durumu)
    M._win_dpi()
    R.al('dpi_sonra', W.dpi_durumu, lambda v: v['gdiscaled'] or v['unaware'])
    kok = tk.Tk()
    kok.title('ZZ susleme')
    kok.geometry('300x200+80+90')
    kok.update()
    R.al('tk_olcek', lambda: round(float(kok.tk.call('tk', 'scaling')), 4))
    hwnd = M._win_hwnd(kok)

    def sus():
        once, ayni = W.stil(hwnd), M._win_managed_chrome(kok) == hwnd
        kok.update()
        return {'ayni_hwnd': ayni, 'once': once, 'sonra': W.stil(hwnd)}
    R.al('cerceve', sus, lambda v: v['ayni_hwnd'] and v['once'] != v['sonra'])

    def dwm(sira):
        deger = C.c_int(-1)
        return [W.dwmapi.DwmGetWindowAttribute(hwnd, sira, C.byref(deger), 4) & 0xffffffff, deger.value]
    R.al('dwm_koyu_tema', lambda: dwm(20), lambda v: v[0] == 0)
    R.al('dwm_kose', lambda: dwm(33))
    R.al('konum', lambda: [M._win_place(kok, -30, 45, 300, 200), W.dikdortgen(hwnd), M._win_place(kok, 10, 20), W.dikdortgen(hwnd)],
         lambda v: v[0] and v[1][:2] == [-30, 45] and v[3][:2] == [10, 20])
    R.al('monitor', lambda: M._win_monitor(hwnd))
    kok.destroy()


def pano_ozet(W, okunan):
    if not isinstance(okunan, dict):
        return okunan
    okunan = dict(okunan)
    okunan['sequence'] = okunan.get('sequence') == W.user32.GetClipboardSequenceNumber()
    for ad in ('png', 'dib'):
        if isinstance(okunan.get(ad), bytes):
            okunan[ad] = [len(okunan[ad]), kisa_ozet(okunan[ad])]
    return okunan


def pano_olc(M, W, R, ad, bicimler, kanit, okuyucu=False):
    W.pano_yaz(bicimler)
    R.al(ad, lambda: pano_ozet(W, M._win_clipboard_payload()), lambda v: v['sequence'] and kanit(v))
    if okuyucu:  # gercek yol: yalitilmis okuyucu sureci (uretimdeki 1 sn sinir burada 25)
        R.al(ad + '_okuyucu', lambda: pano_ozet(W, M._windows_read('clipboard', {}, 25)), lambda v: v['sequence'] and kanit(v))


@olcum('yok')
def pano_metin_gorsel(M, W, S, T, R):
    metin = (13, METIN.encode('utf-16-le') + b'\0\0')
    pano_olc(M, W, R, 'metin', [metin], lambda v: v['text'] == METIN, okuyucu=True)
    pano_olc(M, W, R, 'bos', [], lambda v: v['text'] == '' and v['image'] is False)
    pano_olc(M, W, R, 'gorsel_dib', [(8, dib_yap(12, 6))], lambda v: v['image'] and v['dib'], okuyucu=True)
    R.al('gorsel_dib_png', lambda: goruntu(M.dib_to_png((M._win_clipboard_payload() or {}).get('dib'))), lambda v: v['en'] == 12)
    pano_olc(M, W, R, 'gorsel_png', [('PNG', png_yap(24, 16)), (8, dib_yap(24, 16)), metin], lambda v: v['png'] and v['text'] == METIN)


@olcum('yok')
def pano_dosya_gizli(M, W, S, T, R):
    klasor = Path(T) / 'panodaki dosyalar ğ 📥'
    klasor.mkdir()
    yollar = [klasor / ('dosya %02d ş.txt' % sira) for sira in range(23)]
    for yol in yollar:
        yol.write_text('x', encoding='utf-8')

    def birak(liste):
        return (15, struct.pack('<IiiII', 20, 0, 0, 0, 1) + '\0'.join(map(str, liste)).encode('utf-16-le') + b'\0\0\0\0')
    pano_olc(M, W, R, 'uc_dosya', [birak([*yollar[:3], klasor / 'yok.txt'])], lambda v: len(v['dosyalar']) == 3, okuyucu=True)
    pano_olc(M, W, R, 'cok_dosya', [birak(yollar)], lambda v: len(v['dosyalar']) == 20 and v['dosyalar_disinda'] == 3)
    metin = (13, 'parola'.encode('utf-16-le') + b'\0\0')
    for ad, isaret, gizli in (('gizli_isaret', ('ExcludeClipboardContentFromMonitorProcessing', b'\1\0\0\0'), True),
                              ('gecmise_girmesin', ('CanIncludeInClipboardHistory', bytes(4)), True),
                              ('gecmise_girebilir', ('CanIncludeInClipboardHistory', b'\1\0\0\0'), False)):
        pano_olc(M, W, R, ad, [metin, isaret], lambda v, gizli=gizli: bool(v.get('gizli')) is gizli)
    W.pano_yaz([(13, METIN.encode('utf-16-le') + b'\0\0')])


@olcum('yok')
def kisayol_dosyasi(M, W, S, T, R):
    """Baslat menusu ve Baslangic .lnk dosyalari: yaz, geri oku."""
    kasa, _durum = kasa_kur(T)
    programlar, gonder, _baslangic = M._windows_dirs()
    yollar = [programlar / 'Beyne At.lnk', gonder / 'Beyne At.lnk', M._windows_listener_link(kasa)]
    R.al('adlar', lambda: [str(yol) for yol in yollar])
    satir = M._argline([M.__file__, 'pencere', '--vault', kasa])
    R.al('yaz', lambda: [M._windows_shortcut(yol, sys.executable, satir) or yol.is_file() for yol in yollar], all)
    R.al('oku', lambda: kisayollari_oku(T, yollar), lambda v: all(k['arg'] == satir and k['hedef'] for k in v))


@olcum('yok')
def bildirim_kaydi(M, W, S, T, R):
    """COM ile AUMID'li kisayol (IShellLinkW, IPropertyStore, IPersistFile), sonra bildirim."""
    bildirim_olc(M, T, R)


@olcum('yok')
def bildirim_gercek_menu(M, W, S, T, R):
    """Ayni is gercek Baslat menusunde: Windows bildirimi ancak orada kayitli kimlige gosterir. Yalniz CI'da."""
    if os.environ.get('GITHUB_ACTIONS') != 'true' or not S.get('gercek_appdata'):
        return R.al('atlandi', lambda: 'kisinin kendi Baslat menusune yazilmaz', lambda v: False)
    os.environ['APPDATA'] = S['gercek_appdata']
    yol = M._agent_toast_location()
    if yol.exists():
        return R.al('atlandi', lambda: 'kisayol zaten var', lambda v: False)
    try:
        bildirim_olc(M, T, R)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(yol)


def bildirim_olc(M, T, R):
    kasa, durum = kasa_kur(T)
    yol = M._agent_toast_location()
    R.al('kaydet', lambda: M._agent_register_toast(durum, kasa), lambda v: v is True)
    R.al('kayitli', lambda: M._agent_toast_registered(durum), lambda v: v is True)
    R.al('oku', lambda: kisayollari_oku(T, [yol])[0], lambda v: v['aumid'] == M.AGENT_TOAST_AUMID and v['goster'] == 7)
    R.al('yeniden_kaydet', lambda: M._agent_register_toast(durum, kasa), lambda v: v is True)
    R.al('bildir', lambda: M._agent_notify(durum, 'zz-kart', 'completed', 'not.md', vault=kasa), lambda v: v is True)

    def gunluk():
        metin = (M._agent_root(durum) / 'zz-kart.log').read_text(encoding='utf-8')
        return re.findall(r'notification=.*', metin)
    R.al('gunluk', gunluk, lambda v: v and v[-1].startswith('notification=accepted'))


@olcum('yok')
def kur_kaldir(M, W, S, T, R):
    """Gercek kurulum: uc kisayol, dinleyici sureci, sonra kaldirma."""
    kasa, durum = kasa_kur(T)
    asil = M._windows_listener_ok
    M._windows_listener_ok = lambda vault, process, timeout=8.0: asil(vault, process, 20)
    programlar, gonder, _baslangic = M._windows_dirs()
    yollar = [programlar / 'Beyne At.lnk', gonder / 'Beyne At.lnk', M._windows_listener_link(kasa)]
    degisken, kod = M._windows_hotkey_vk(TUS)
    R.al('kur', lambda: M.install(kasa, durum, hotkey=True, spec=TUS), lambda v: v['kisayol_calisiyor'] is True)
    R.al('tus_dolu', lambda: W.tus_dene(degisken, kod), lambda v: v == [False, 1409])
    R.al('oku', lambda: kisayollari_oku(T, yollar), lambda v: all(k['hedef'] for k in v))
    R.al('kaldir', lambda: M.uninstall(kasa, durum))
    R.al('kalan', lambda: [yol.exists() for yol in yollar] + [M._windows_listener_running(kasa)], lambda v: not any(v))
    R.al('tus_serbest', lambda: bekle(lambda: W.tus_dene(degisken, kod)[0], 5))


# -------- testin Tk penceresi on planda

@olcum('pencere')
def on_pencere(M, W, S, T, R):
    W.imlec(S['orta'])
    hwnd, pid = S['hwnd'], S['pid']
    R.al('baglam', lambda: sade(M.windows_context(read_url=False)),
         lambda v: v['hwnd'] == hwnd and v['pid'] == pid and v['pencere'] == S['baslik'] and v['imlec'] == S['orta'])
    R.al('kim', lambda: [M._win_foreground(b) for b in ({'hwnd': hwnd, 'pid': pid}, {'hwnd': hwnd, 'pid': pid + 1},
                                                       {'pencere': S['baslik']}, {'hwnd': hwnd + 2}, {})],
         lambda v: v == [hwnd, 0, hwnd, 0, 0])
    R.al('baslik', lambda: [M._win_title(hwnd), M._win_title(0)], lambda v: v == [S['baslik'], ''])
    R.al('surec_yolu', lambda: [M._win_process_path(p) for p in (pid, 4, 0x7ffffffc)], lambda v: v[0])
    R.al('sahip', lambda: [M._windows_window_owner(hwnd, p) for p in (pid, 1)], lambda v: v == [True, False])
    R.al('surec_kimligi', lambda: M._agent_process_identity(pid), lambda v: int(v['birth']) > 10 ** 17)
    R.al('olu_surec', lambda: M._agent_process_identity(0x7ffffffc), lambda v: v is None)


@olcum('pencere')
def pencere_listesi(M, W, S, T, R):
    """Modulun Windows'ta pencere aradigi iki yerden biri: FindWindowExW ile Hatirla. Oteki edge_msaa.cizici."""
    hatirla = S['hatirla']
    W.user32.ShowWindow(hatirla, 6)
    bekle(lambda: W.user32.IsIconic(hatirla), 3)
    R.al('bul', lambda: [M._find_recall_window(p) for p in (S['pid'], 1, 0)], lambda v: v == [hatirla, None, None])
    R.al('one_getir', lambda: [M._focus_existing_recall(S['pid']), bekle(lambda: not W.user32.IsIconic(hatirla), 3)],
         lambda v: v == [hatirla, True])
    R.al('kendi_pencereleri', lambda: sorted(M._escape_own_windows(types.SimpleNamespace(
        _preview_windows=[5], _recall_side_active=True, _recall_pid=S['pid']))), lambda v: v == sorted([5, hatirla]))
    W.one(S['hwnd'])
    R.al('odak', lambda: [M._win_focus(hatirla), M._win_focus(S['hwnd'])], lambda v: v == [True, True])


@olcum('pencere')
def monitor_imlec(M, W, S, T, R):
    hwnd, orta = S['hwnd'], S['orta']
    R.al('monitor', lambda: M._win_monitor(hwnd))
    W.imlec(orta)
    R.al('imlec', lambda: [M._win_pointer_in_window(hwnd), M._win_pointer_in_window(hwnd, orta),
                           M._win_pointer_in_window(hwnd, [-9000, -9000])], lambda v: v == [tuple(orta), tuple(orta), None])


@olcum('pencere')
def goruntu_printwindow(M, W, S, T, R):
    R.al('dogrudan', lambda: goruntu(M._win_window_png(S['hwnd'])), dolu_goruntu)
    R.al('okuyucu', lambda: goruntu(M._windows_read('printwindow', {'hwnd': S['hwnd']}, 25)), dolu_goruntu)
    R.al('arka_plandaki', lambda: M._win_window_png(S['hatirla']), lambda v: v is None)


@olcum('pencere')
def goruntu_wgc(M, W, S, T, R):
    R.al('dogrudan', lambda: goruntu(M._win_wgc_png(S['hwnd'], 8)), dolu_goruntu)
    R.al('okuyucu', lambda: goruntu(M._windows_read('wgc', {'hwnd': S['hwnd']}, 25)), dolu_goruntu)


@olcum('pencere')
def goruntu_ust_akis(M, W, S, T, R):
    def al():
        resim = M.window_image({'hwnd': S['hwnd'], 'pid': S['pid']})
        if not resim:
            return resim
        return dict(png_ozet(Path(resim['path']).read_bytes(), resim['width'], resim['height']), yontem=resim['method'])
    R.al('window_image', al, dolu_goruntu)


@olcum('pencere')
def uia_ve_msaa_tk(M, W, S, T, R):
    R.al('uia_olmayan_sinif', lambda: M._uia_address_bar(S['hwnd'], 'YokBoyleSinif'), lambda v: v is None)
    R.al('uia_olu_pencere', lambda: M._uia_address_bar(0, 'OmniboxViewViews'), beklenen_hata('OSError'))
    R.al('com_dengeli', lambda: com_dengesi(), lambda v: v == 0)
    R.al('msaa_agac', lambda: msaa_agac(M, S, S['orta']), lambda v: len(v['dugumler']) > 0)
    R.al('com_dengeli_msaa', lambda: com_dengesi(), lambda v: v == 0)


def com_dengesi():
    """0 (S_OK): modul COM'u bu is parcaciginda acik birakmadi; 1 (S_FALSE) ya da hata: birakti."""
    ole = C.WinDLL('ole32')
    ole.CoInitializeEx.argtypes, ole.CoInitializeEx.restype = [C.c_void_p, C.c_uint], C.c_int
    kod = ole.CoInitializeEx(None, 2)
    if kod >= 0:
        ole.CoUninitialize()
    return kod


def msaa_agac(M, S, nokta, sinir=60):
    """_WindowsMSAA'nin butun yontemleri gercek bir pencerede: rol, durum, ad, deger, yer, cocuk, ust, nokta."""
    okuyan = M._WindowsMSAA()

    def dene(cagri):
        try:
            return cagri()
        except Exception as exc:
            return 'X:' + type(exc).__name__

    def anlat(dugum):
        return [dene(lambda: okuyan.integer(dugum, 13)), dene(lambda: okuyan.integer(dugum, 14)),
                dene(lambda: okuyan.text(dugum, 10)), dene(lambda: okuyan.text(dugum, 11)), dene(lambda: okuyan.rectangle(dugum)),
                dene(lambda: okuyan.identity(dugum) == okuyan.identity(dugum))]
    try:
        dugumler, kuyruk = [], [(okuyan.root(S['hwnd']), 0)]
        while kuyruk and len(dugumler) < sinir:
            dugum, derinlik = kuyruk.pop(0)
            altlar = dene(lambda: okuyan.children(dugum, 300))
            dugumler.append([derinlik, len(altlar) if isinstance(altlar, list) else altlar, *anlat(dugum)])
            if isinstance(altlar, list):
                kuyruk.extend((alt, derinlik + 1) for alt in altlar)
        bulunan = dene(lambda: okuyan.at_point(nokta))
        zincir = []
        while not isinstance(bulunan, str) and len(zincir) < 12:
            zincir.append(anlat(bulunan))
            bulunan = dene(lambda: okuyan.parent(bulunan))
        return {'dugumler': dugumler, 'noktadan_yukari': zincir, 'zincir_sonu': bulunan if isinstance(bulunan, str) else 'sinir'}
    finally:
        okuyan.close()


@olcum('pencere')
def kisayol_al_birak(M, W, S, T, R):
    user32, _kernel32 = M._win32()
    degisken, kod = M._windows_hotkey_vk(TUS)

    def al(kimlik):
        C.set_last_error(0)
        alindi = bool(user32.RegisterHotKey(None, kimlik, degisken, kod))
        return [alindi, 0 if alindi else C.get_last_error()]
    R.al('al', lambda: al(41), lambda v: v == [True, 0])
    R.al('ikinci_kez', lambda: al(42), lambda v: v == [False, 1409])
    R.al('baskasi_icin_dolu', lambda: W.tus_dene(degisken, kod), lambda v: v == [False, 1409])
    R.al('birak', lambda: [bool(user32.UnregisterHotKey(None, 41)), bool(user32.UnregisterHotKey(None, 41))], lambda v: v == [True, False])
    R.al('yeniden_serbest', lambda: W.tus_dene(degisken, kod), lambda v: v == [True, 0])


def dinle(M, kasa, durum):
    sonuc = {}

    def kos():
        try:
            sonuc['cikis'] = M.listen_windows(str(kasa), M.__file__, TUS, durum)
        except SystemExit as exc:
            sonuc['cikis'] = str(exc.code)
        except BaseException as exc:
            sonuc['cikis'] = 'HATA %s: %s' % (type(exc).__name__, exc)
    parcacik = threading.Thread(target=kos, daemon=True)
    parcacik.start()
    return parcacik, sonuc


@olcum('pencere')
def dinleyici(M, W, S, T, R):
    """listen_windows'un kendisi; yalniz acilan pencere yerine kayit tutan bir vekil var."""
    kasa, durum = kasa_kur(T)
    baska, baska_durum = kasa_kur(T, 'Başka Beyin', 'durum2')
    kayit, basis = {}, []

    class Vekil:
        error = None

        def __init__(self, command, grant, log, on_ready=None, on_failure=None, **_):
            kayit.update(izin=bool(grant(os.getpid())), komut=[str(p) for p in command('--x')], hata_bildir=on_failure)
            on_ready()

        def press(self, context):
            basis.append(context)
            return True

        def close(self):
            kayit['kapandi'] = True
    M._WindowsPopupBroker = Vekil
    W.imlec(S['orta'])
    degisken, kod = M._windows_hotkey_vk(TUS)
    parcacik, sonuc = dinle(M, kasa, durum)
    R.al('calisiyor', lambda: bekle(lambda: M._windows_listener_running(kasa) and M._windows_listener_ready(kasa), 12))
    R.al('baska_kasa_calismiyor', lambda: M._windows_listener_running(baska), lambda v: v is False)
    R.al('tus_dolu', lambda: W.tus_dene(degisken, kod), lambda v: v == [False, 1409])

    def ikinci(hangi, hangi_durum):
        is_, cikis = dinle(M, hangi, hangi_durum)
        is_.join(10)
        return cikis.get('cikis', 'bitmedi')
    R.al('ayni_kasa_ikinci', lambda: ikinci(kasa, durum), lambda v: v == 0)
    R.al('baska_kasa_ikinci', lambda: ikinci(baska, baska_durum), lambda v: 'Baska bir vault' in v)
    W.one(S['hwnd'])
    W.tus(*TUS_KODLARI)
    R.al('gercek_tus_basisi', lambda: bekle(lambda: basis, 4))
    if not basis:  # oturum girdi almiyorsa ayni ileti kuyruktan
        W.user32.PostThreadMessageW(parcacik.native_id, 0x0312, 1, 0)
        bekle(lambda: basis, 4)
    R.al('basis_baglami', lambda: sade(basis[0]) if basis else None, lambda v: v['hwnd'] == S['hwnd'])
    kayit.pop('hata_bildir', lambda: None)()  # PostThreadMessageW; error bos oldugu icin dinleyici surer
    time.sleep(0.3)
    R.al('surer', parcacik.is_alive)
    R.al('durdur', lambda: [M._windows_stop_listener(kasa, timeout=10), parcacik.join(10), sonuc.get('cikis', 'bitmedi')],
         lambda v: v[2] == 0)
    R.al('kayit', lambda: kayit, lambda v: v.get('kapandi') and v.get('komut'))
    R.al('sonra', lambda: [M._windows_listener_running(kasa), M._windows_listener_ready(kasa), W.tus_dene(degisken, kod)],
         lambda v: v == [False, False, [True, 0]])
    W.user32.RegisterHotKey(None, 78, degisken, kod)
    R.al('tus_baskasinda', lambda: ikinci(kasa, durum), lambda v: '1409' in str(v))
    W.user32.UnregisterHotKey(None, 78)


@olcum('pencere')
def esc_kancasi(M, W, S, T, R):
    import tkinter as tk
    M._win_dpi()
    kok = tk.Tk()
    kok.withdraw()
    kok.update()
    acilan = M._win_hwnd(kok)

    def dene(kaynak, tuslar, sure):
        W.one(S['hwnd'])
        olay = []
        dur = M._win_escape_guard(kok, acilan, kaynak, lambda: olay.append('kapat'))
        kuruldu = bool(dur.armed)
        W.tus(*tuslar)
        son = time.monotonic() + sure
        while not olay and time.monotonic() < son:
            kok.update()
            time.sleep(0.01)
        dur()
        return [kuruldu, olay]
    R.al('esc_kaynakta', lambda: dene(S['hwnd'], [0x1B], 5), lambda v: v == [True, ['kapat']])
    R.al('esc_baska_pencerede', lambda: dene(1, [0x1B], 5), lambda v: v == [True, ['kapat']])
    R.al('harf_gecer', lambda: dene(S['hwnd'], [0x41], 1.5), lambda v: v == [True, []])
    R.al('shift_esc_gecer', lambda: dene(S['hwnd'], [0x10, 0x1B], 1.5), lambda v: v == [True, []])
    kok.destroy()


@olcum('pencere')
def uctan_uca(M, W, S, T, R):
    """Hicbir sey degistirilmeden: dinleyici, isinmis gercek pencere, tus, acilan pencere, Esc, durdurma."""
    kasa, durum = kasa_kur(T)
    M._WindowsPopupBroker.WARM_TIMEOUT, M._WindowsPopupBroker.ACTIVE_TIMEOUT = 22, 12
    onceki = {p['hwnd'] for p in W.pencereler()}
    parcacik, sonuc = dinle(M, kasa, durum)
    if not R.al('pencere_hazir', lambda: bekle(lambda: M._windows_listener_ready(kasa) or not parcacik.is_alive(), 24)
                and M._windows_listener_ready(kasa)):
        M._windows_stop_listener(kasa, timeout=8)
        return
    W.one(S['hwnd'])

    def acilan():
        return next((p for p in W.pencereler() if p['gorunur'] and p['hwnd'] not in onceki and p['sinif'] == 'TkTopLevel'), None)
    W.tus(*TUS_KODLARI)
    if not bekle(acilan, 7):
        W.user32.PostThreadMessageW(parcacik.native_id, 0x0312, 1, 0)
        bekle(acilan, 5)
    pencere = acilan()
    R.al('acildi', lambda: pencere and {'baslik': pencere['baslik'], 'stil': W.stil(pencere['hwnd']),
                                        '_yer': W.dikdortgen(pencere['hwnd'])})
    if pencere:
        time.sleep(0.5)
        W.tus(0x1B)
        R.al('esc_kapatti', lambda: bekle(lambda: not W.user32.IsWindowVisible(pencere['hwnd']), 5))
    R.al('durdur', lambda: [M._windows_stop_listener(kasa, timeout=8), parcacik.join(8), sonuc.get('cikis', 'bitmedi')],
         lambda v: v[2] == 0)


# -------- Edge, sonra Firefox on planda

@olcum('edge_dosya')
def edge_file_adresi(M, W, S, T, R):
    R.al('adres_cubugu', lambda: M._uia_address_bar(S['hwnd'], S['sinif']), lambda v: 'html' in v)
    R.al('okuyucu', lambda: M._windows_read('uia', {'hwnd': S['hwnd'], 'class': S['sinif']}, 25),
         lambda v: 'value' in v and 'error' not in v)
    R.al('yerel_adres_verilmez', lambda: M.windows_browser_url(S['hwnd'], 'msedge'), lambda v: v is None)


@olcum('edge')
def edge_uia(M, W, S, T, R):
    hwnd, sinif = S['hwnd'], S['sinif']
    R.al('adres_cubugu', lambda: M._uia_address_bar(hwnd, sinif), lambda v: SITE in v)
    R.al('tam_adres', lambda: M._chromium_committed_url(hwnd, sinif), lambda v: v == SAYFA_URL)
    R.al('okuyucu', lambda: M._windows_read('uia', {'hwnd': hwnd, 'class': sinif}, 25), lambda v: v['value'] == SAYFA_URL)
    R.al('windows_browser_url', lambda: M.windows_browser_url(hwnd, 'msedge'), lambda v: v == SAYFA_URL)
    R.al('com_dengeli', lambda: com_dengesi(), lambda v: v == 0)


@olcum('edge')
def edge_baglanti(M, W, S, T, R):
    hwnd, sol, sag = S['hwnd'], S['sol'], S['sag']
    hedef = 'http://' + SITE + '/hedef'
    R.al('imlecin_altinda', lambda: M._uia_link_at_cursor(hwnd, sol), lambda v: v['value'] == hedef)
    W.imlec(sol)
    R.al('gercek_imlec', lambda: M._uia_link_at_cursor(hwnd), lambda v: v['value'] == hedef)
    R.al('gonderi', lambda: M._uia_link_at_cursor(hwnd, sag, posts=True),
         lambda v: v['value'] == 'https://x.com/zzolcum/status/111' and v['quote'] == 'https://x.com/baska/status/222')
    R.al('bagsiz_yer', lambda: M._uia_link_at_cursor(hwnd, sag), lambda v: v is None)
    R.al('pencere_disi', lambda: M._uia_link_at_cursor(hwnd, [-9000, -9000]), lambda v: v is None)
    R.al('okuyucu', lambda: M.windows_hovered_link(hwnd, 'msedge', sol), lambda v: v[0] == hedef)


@olcum('edge')
def edge_msaa(M, W, S, T, R):
    hwnd = S['hwnd']
    cizici = R.al('cizici', lambda: M._opera_renderer(hwnd), lambda v: v[1] == S['pid'])  # EnumChildWindows
    if isinstance(cizici, tuple):
        R.al('uyandir', lambda: M._uia_touch(cizici[0]), lambda v: v is None)
        R.al('belge', lambda: M._msaa_document(cizici[0]), lambda v: v['value'] == SAYFA_URL)
    R.al('anlik', lambda: M._opera_snapshot(hwnd, S['sol']), lambda v: v['value'] == SAYFA_URL and v.get('hover_value'))
    R.al('kimlik', lambda: M._win_document_identity(hwnd, 'msedge'), lambda v: v[1] == S['pid'])
    R.al('agac', lambda: msaa_agac(M, S, S['sol']), lambda v: len(v['dugumler']) > 3)
    R.al('com_dengeli', lambda: com_dengesi(), lambda v: v == 0)


@olcum('edge')
def edge_baglam(M, W, S, T, R):
    W.imlec(S['sol'])
    baglam = R.al('windows_context', lambda: sade(M.windows_context()), lambda v: v['url'] == SAYFA_URL)
    R.al('windows_enrich', lambda: M.windows_enrich(baglam), lambda v: v['url_imlec'] == 'http://' + SITE + '/hedef')


@olcum('firefox')
def firefox_msaa(M, W, S, T, R):
    hwnd = S['hwnd']
    R.al('kimlik', lambda: M._win_document_identity(hwnd, 'firefox'), lambda v: v[1] == S['pid'])
    R.al('anlik', lambda: M._gecko_snapshot(hwnd, 'firefox', S['sol']),
         lambda v: v['value'] == SAYFA_URL and v['hover_value'] == 'http://' + SITE + '/hedef')
    R.al('agac', lambda: msaa_agac(M, S, S['sol'], 40), lambda v: len(v['dugumler']) > 3)
    R.al('okuyucu', lambda: M.windows_browser_url(hwnd, 'firefox'), lambda v: v == SAYFA_URL)
    W.imlec(S['sol'])
    R.al('windows_enrich', lambda: M.windows_enrich(sade(M.windows_context(read_url=False))),
         lambda v: v['url'] == SAYFA_URL and v['url_yontem'] == 'windows-msaa-gecko')
    R.al('com_dengeli', lambda: com_dengesi(), lambda v: v == 0)


# ---------------------------------------------------------------- kapsam

SARILAN = ('_com_call', '_get', '_abi_query', '_structure')
MAC_YERLERI = ('_mac_window_cursor', '_MacAX.bounds', 'listen_mac', '_agent_process_identity')


def kapsam_kur(M):
    """Yeni modulde kosulan bildirim adlari ile COM ve yapi cagrilarinin satirlari. Satir numarasi com_yerleri'ndekiyle ayni."""
    kapsam = {'cagri': {}, 'sifirsiz': [], 'satir': [], 'yuva': []}
    asil_native = M._native

    def native(library, **options):
        gercek = asil_native(library, **options)

        class Sayan:
            def __getattr__(self, ad):
                islev = getattr(gercek, ad)

                def cagir(*girdiler):
                    kapsam['cagri'][ad] = kapsam['cagri'].get(ad, 0) + 1
                    sonuc = islev(*girdiler)
                    if sonuc and ad not in kapsam['sifirsiz']:
                        kapsam['sifirsiz'].append(ad)
                    return sonuc
                setattr(self, ad, cagir)
                return cagir
        return Sayan()

    def sar(asil):
        def cagir(*girdiler, **secenek):
            satir = sys._getframe(1).f_lineno
            if satir not in kapsam['satir']:
                kapsam['satir'].append(satir)
            if len(girdiler) > 1 and type(girdiler[1]) is int and [satir, girdiler[1]] not in kapsam['yuva']:
                kapsam['yuva'].append([satir, girdiler[1]])  # yuvasi degiskenden gelen yerler icin gercek numara
            return asil(*girdiler, **secenek)
        return cagir
    M._native = native
    for ad in ('_com_call', '_abi_query', '_structure'):
        setattr(M, ad, sar(getattr(M, ad)))
    M._UIAutomation._get = sar(M._UIAutomation._get)
    return kapsam


def com_yerleri(metin):
    """Modul metnindeki her COM ve yapi cagrisi: (satir, tur, islev, yuva ya da alanlar)."""
    yerler, yigin = [], []

    class Gez(ast.NodeVisitor):
        def icine(self, dugum):
            yigin.append(dugum.name)
            self.generic_visit(dugum)
            yigin.pop()
        visit_FunctionDef = visit_ClassDef = icine

        def visit_Call(self, dugum):
            ad = getattr(dugum.func, 'id', getattr(dugum.func, 'attr', None))
            if ad in SARILAN:
                ne = ast.unparse(dugum.args[1]) if len(dugum.args) > 1 else ', '.join(k.arg or '**' for k in dugum.keywords)
                yerler.append((dugum.lineno, 'yapi' if ad == '_structure' else 'com', '.'.join(yigin), ne[:60]))
            self.generic_visit(dugum)
    Gez().visit(ast.parse(metin))
    return sorted(yerler)


def windows_bildirimleri(metin):
    """_PROTOTYPES'in Windows bolumu: `# macOS:` satirina kadar."""
    bas = metin.index('_PROTOTYPES = {')
    return re.findall(r"'(\w+)': '", metin[bas:metin.index('# macOS:', bas)])


# ---------------------------------------------------------------- alt surec

def duzle(deger, yollar):
    """JSON'a girer; iki tarafta zorunlu olarak ayri olan klasor adlari ortak ada iner."""
    if isinstance(deger, (bytes, bytearray)):
        return {'bayt': len(deger), 'sha': kisa_ozet(bytes(deger))}
    if isinstance(deger, dict):
        return {str(ad): duzle(ic, yollar) for ad, ic in deger.items()}
    if isinstance(deger, (list, tuple, set, frozenset)):
        return [duzle(ic, yollar) for ic in deger]
    if deger is None or isinstance(deger, (bool, int, float)):
        return deger
    metin = str(deger)
    for yol, ad in yollar:
        for bicim in {yol, yol.replace('\\', '/')}:
            metin = re.sub(re.escape(bicim), lambda _: ad, metin, flags=re.I)
    return metin


def cocuk_main(istek_yolu):
    istek = json.loads(Path(istek_yolu).read_text(encoding='utf-8'))
    faulthandler.enable(sys.stderr)
    modul, T, cikti = Path(istek['modul']), istek['klasor'], Path(istek['cikti'])
    yollar = [(str(modul.parent), '<M>'), (T, '<T>')]
    sonuc, kapsam, ek, yazildi = Sonuclar(), {}, {}, threading.Lock()

    def yaz(durum):
        if not yazildi.acquire(blocking=False):
            return
        veri = {'durum': durum, 'sonuc': {ad: {'deger': duzle(k['deger'], yollar), 'kanit': k['kanit']} for ad, k in list(sonuc.items())},
                'kapsam': kapsam, **ek}
        gecici = cikti.with_suffix('.tmp')
        gecici.write_text(json.dumps(veri, ensure_ascii=True), encoding='ascii')
        os.replace(gecici, cikti)

    def bekci():
        faulthandler.dump_traceback(sys.stderr)
        yaz('zaman asimi: ' + str(sonuc.simdi))
        os._exit(3)
    zil = threading.Timer(IC_SURE, bekci)
    zil.daemon = True
    zil.start()
    sys.path[0] = str(modul.parent)
    ad = 'yakala_' + istek['taraf']
    tanim = importlib.util.spec_from_file_location(ad, modul)
    M = importlib.util.module_from_spec(tanim)
    sys.modules[ad] = M
    tanim.loader.exec_module(M)
    # Uretim sinirlari (1-2,5 sn) yavas makinede iki tarafta da "timeout" olcer; burada islev olculuyor.
    for sinir, deger in (('ADDRESS_TIMEOUT', 20.0), ('OPERA_TIMEOUT', 20.0), ('OPERA_WARMUP', 5.0),
                         ('WGC_TIMEOUT', 20.0), ('PRINTWINDOW_TIMEOUT', 20.0)):
        if not hasattr(M, sinir):
            raise AttributeError(sinir)
        setattr(M, sinir, deger)
    if istek['taraf'] == 'yeni':
        kapsam.update(kapsam_kur(M))  # ayni ic sozlukler: yaz() o ana kadarki sayilari gorur
    W, S = Win(), istek['sahne']
    durum = 'tamam'
    try:
        if S.get('hwnd'):
            ek['on_plan'] = W.one(S['hwnd'])
        next(islev for isim, _sahne, islev in OLCUMLER if isim == istek['olcum'])(M, W, S, T, sonuc)
    except Exception as exc:
        durum = 'yarida: ' + type(exc).__name__  # ileti iki tarafta ayri klasor adi tasiyabilir; izi ZZ-AYRINTI'da
        traceback.print_exc()
    yaz(durum)
    sys.stderr.flush()
    os._exit(0)  # asili kalan bir is parcacigi ya da COM cikisi sonucu geciktirmesin


def sahne_main(durum_yolu):
    """Olculen pencere: desenli bir Tk penceresi ve ikinci, 'Hatırla' baslikli pencere. stdin kapaninca biter."""
    import tkinter as tk
    kok = tk.Tk()
    kok.title(PENCERE_BASLIK)
    kok.geometry('420x260+60+60')
    tuval = tk.Canvas(kok, bg='#2355aa', highlightthickness=0)
    tuval.pack(fill='both', expand=True)
    for sira in range(8):
        tuval.create_rectangle(20 + sira * 48, 30 + sira * 12, 60 + sira * 48, 120 + sira * 12, outline='',
                               fill='#%02x%02x33' % (40 + sira * 25, 230 - sira * 25))
    tuval.create_text(210, 230, text='ZZ ölçüm ğüşİı', fill='#ffffff', font=('Segoe UI', 14))
    hatirla = tk.Toplevel(kok)
    hatirla.title('Hatırla')
    hatirla.geometry('260x120+560+420')
    kok.update()
    durum = {'hwnd': int(kok.wm_frame(), 16), 'hatirla': int(hatirla.wm_frame(), 16), 'pid': os.getpid(), 'baslik': PENCERE_BASLIK}
    gecici = Path(durum_yolu + '.tmp')
    gecici.write_text(json.dumps(durum), encoding='utf-8')
    os.replace(gecici, durum_yolu)
    bitti = threading.Event()

    def dinle_stdin():
        sys.stdin.buffer.read()
        bitti.set()
    threading.Thread(target=dinle_stdin, daemon=True).start()

    def bak():
        if bitti.is_set():
            kok.destroy()
        else:
            kok.after(100, bak)
    bak()
    kok.mainloop()


# ---------------------------------------------------------------- ana surec

def yaz_satir(*parcalar):
    satir = '|'.join(str(parca).replace('|', '¦').replace('\r', ' ').replace('\n', ' ') for parca in parcalar)
    sys.stderr.flush()
    sys.stderr.buffer.write((satir + '\n').encode('utf-8', 'backslashreplace'))
    sys.stderr.buffer.flush()


def goster(deger, sinir=260):
    metin = json.dumps(deger, ensure_ascii=False)
    return metin if len(metin) <= sinir else metin[:sinir] + '...(%d, sha %s)' % (len(metin), kisa_ozet(metin.encode('utf-8', 'replace')))


def temel(deger):
    """Kiyaslanan kisim: `_` ile baslayan alanlar (hata iletisi, olcu) yalniz gosterilir."""
    if isinstance(deger, dict):
        return {ad: temel(ic) for ad, ic in deger.items() if not ad.startswith('_')}
    return [temel(ic) for ic in deger] if isinstance(deger, list) else deger


def ilk_fark(a, b, yol=''):
    if isinstance(a, dict) and isinstance(b, dict):
        for ad in [*a, *(ad for ad in b if ad not in a)]:
            if a.get(ad, '<yok>') != b.get(ad, '<yok>'):
                return ilk_fark(a.get(ad, '<yok>'), b.get(ad, '<yok>'), yol + '.' + ad)
    if isinstance(a, list) and isinstance(b, list):
        for sira, (x, y) in enumerate(zip(a, b)):
            if x != y:
                return ilk_fark(x, y, '%s[%d]' % (yol, sira))
        return yol + ' uzunluk', len(a), len(b)
    return yol or '(deger)', a, b


def kiyasla(eski, yeni):
    """{cagri: (durum, eski, yeni)} bir turun iki alt sureci icin."""
    yok = {'deger': {'hata': 'CAGRILMADI'}, 'kanit': False}
    satirlar = {}
    for ad in [*eski['sonuc'], *(ad for ad in yeni['sonuc'] if ad not in eski['sonuc'])]:
        a, b = eski['sonuc'].get(ad, yok), yeni['sonuc'].get(ad, yok)
        ayni = temel(a['deger']) == temel(b['deger'])
        satirlar[ad] = 'ayni' if ayni and a['kanit'] and b['kanit'] else 'ayni (bos)' if ayni else 'FARK', a['deger'], b['deger']
    a, b = eski['durum'], yeni['durum']
    satirlar['alt_surec'] = 'FARK' if a != b else 'ayni' if a == 'tamam' else 'ayni (bos)', a, b
    return satirlar


class Olcum:
    def __init__(self, kok):
        self.kok, self.win = Path(kok), Win()
        self.sayac = {'ayni': 0, 'ayni (bos)': 0, 'FARK': 0, 'OLCULEMEDI': 0, 'hata': 0}
        self.farklar, self.kapsam, self.sira = [], {'cagri': {}, 'sifirsiz': set(), 'satir': set(), 'yuva': set()}, 0
        self.son = time.monotonic() + TOPLAM_SURE
        self.moduller, self.sunucu = {}, None

    # hazirlik
    def moduller_hazirla(self):
        for taraf in ('eski', 'yeni'):
            klasor = self.kok / taraf  # ayni uzunlukta yollar
            klasor.mkdir()
            for kaynak in BETIKLER.glob('*.py'):
                shutil.copyfile(kaynak, klasor / kaynak.name)
            if taraf == 'eski':
                shutil.copyfile(ESKI_METIN, klasor / MODUL)
            py_compile.compile(str(klasor / MODUL), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
            self.moduller[taraf] = klasor / MODUL
            yaz_satir('ZZ-BILGI', 'modul ' + taraf, 'sha256 ' + hashlib.sha256((klasor / MODUL).read_bytes()).hexdigest()[:16],
                      '%d satir' % len((klasor / MODUL).read_text(encoding='utf-8').splitlines()))

    def makine(self):
        u, oturum = self.win.user32, C.c_uint32(0xffffffff)
        self.win.kernel32.ProcessIdToSessionId(os.getpid(), C.byref(oturum))
        bayrak, gerek = (C.c_uint32 * 3)(), C.c_uint32()
        gorunur = bool(u.GetUserObjectInformationW(u.GetProcessWindowStation(), 1, bayrak, 12, C.byref(gerek))) and bool(bayrak[2] & 1)
        masa = u.OpenInputDesktop(0, 0, 0x100)
        if masa:
            u.CloseDesktop(masa)
        duzen = C.create_unicode_buffer(16)
        u.GetKeyboardLayoutNameW(duzen)
        on = self.win.pencere(u.GetForegroundWindow())
        yaz_satir('ZZ-BILGI', 'makine', 'Windows %s' % (sys.getwindowsversion(),), 'Python ' + sys.version.split()[0],
                  '%d bit' % (C.sizeof(C.c_void_p) * 8), sys.executable)
        yaz_satir('ZZ-BILGI', 'masaustu', 'oturum %d' % oturum.value, 'pencere istasyonu gorunur: %s' % gorunur,
                  'girdi masaustu acik: %s' % bool(masa), 'ekran %dx%d' % (u.GetSystemMetrics(0), u.GetSystemMetrics(1)),
                  'klavye ' + duzen.value, 'on plan: ' + goster(on))
        if not gorunur or not masa:
            yaz_satir('ZZ-BILGI', 'MASAUSTU OTURUMU YOK', 'pencere, tus, goruntu ve tarayici olcumleri bos cikar')
        if os.environ.get('GITHUB_ACTIONS') == 'true':
            u.SystemParametersInfoW(0x2001, 0, None, 0)  # SPI_SETFOREGROUNDLOCKTIMEOUT: on plan kilidi yok

    # bir alt surec
    def kos(self, taraf, olcum_adi, sahne):
        self.sira += 1
        klasor, on = self.kok / 'is', self.kok / 'sonuc' / ('%03d-%s' % (self.sira, taraf))
        for _ in range(20):  # onceki olcumun surecleri klasoru birakana kadar
            shutil.rmtree(klasor, ignore_errors=True)
            if not klasor.exists():
                break
            time.sleep(0.25)
        klasor.mkdir(parents=True, exist_ok=True)
        on.parent.mkdir(exist_ok=True)
        istek, cikti, iz = (on.with_suffix(ek) for ek in ('.istek', '.json', '.txt'))
        istek.write_text(json.dumps({'taraf': taraf, 'modul': str(self.moduller[taraf]), 'olcum': olcum_adi, 'klasor': str(klasor),
                                     'cikti': str(cikti), 'sahne': {**sahne, 'gercek_appdata': os.environ.get('APPDATA')}}),
                         encoding='utf-8')
        ortam = dict(os.environ, APPDATA=str(klasor / 'appdata'), PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
        durum, is_ = None, Is(self.win)
        try:
            with open(iz, 'wb') as cikis:
                surec = subprocess.Popen([sys.executable, str(BU_DOSYA), '--cocuk', str(istek)], stdin=subprocess.DEVNULL,
                                         stdout=cikis, stderr=cikis, cwd=str(self.kok), env=ortam, creationflags=0x08000000)
                is_.ekle(surec)
                try:
                    kod = surec.wait(SURE)
                except subprocess.TimeoutExpired:
                    kod, durum = None, 'zaman asimi (%d sn, dis sinir)' % SURE
        finally:
            is_.kapat()
        with contextlib.suppress(subprocess.TimeoutExpired):
            surec.wait(10)
        try:
            sonuc = json.loads(cikti.read_text(encoding='ascii'))
        except (OSError, ValueError):
            sonuc = {'durum': durum or 'coktu: cikis 0x%08X' % ((kod or 0) & 0xffffffff), 'sonuc': {}, 'kapsam': {}}
        if sonuc['durum'] != 'tamam':
            son = iz.read_bytes().decode('utf-8', 'replace').strip()[-1800:]
            yaz_satir('ZZ-AYRINTI', olcum_adi, taraf, sonuc['durum'], son.replace('\n', ' // '))
        if sonuc.get('on_plan') is False:
            yaz_satir('ZZ-BILGI', 'on plan alinamadi', olcum_adi, taraf)
        for ad, sayi in sonuc['kapsam'].get('cagri', {}).items():
            self.kapsam['cagri'][ad] = self.kapsam['cagri'].get(ad, 0) + sayi
        for ad in ('sifirsiz', 'satir'):
            self.kapsam[ad].update(sonuc['kapsam'].get(ad, ()))
        self.kapsam['yuva'].update(map(tuple, sonuc['kapsam'].get('yuva', ())))
        return sonuc

    def olc(self, ad, sahne):
        """Eski ve yeni; fark cikarsa ters sirayla yeniden. Gercek fark her turda durur, zamanlama farki durmaz."""
        turlar = {}
        for tur in range(TUR):
            sirali = ('eski', 'yeni') if tur % 2 == 0 else ('yeni', 'eski')
            tur_sonucu = {taraf: self.kos(taraf, ad, sahne) for taraf in sirali}
            for cagri, satir in kiyasla(tur_sonucu['eski'], tur_sonucu['yeni']).items():
                turlar.setdefault(cagri, []).append(satir)
            kalan = {self.karar(satirlar)[0] for satirlar in turlar.values()}
            # Bos cikan bir kez daha denenir (on plan kacmis olabilir), fark cikan TUR kez.
            if 'FARK' not in kalan and ('ayni (bos)' not in kalan or tur) or time.monotonic() > self.son:
                break
        for cagri, satirlar in turlar.items():
            tam, (durum, eski, yeni) = ad + '.' + cagri, self.karar(satirlar)
            self.sayac[durum] += 1
            yaz_satir('ZZ', tam, goster(eski), goster(yeni), durum)
            if durum == 'FARK':
                self.farklar.append(tam)
                yer, a, b = ilk_fark(temel(eski), temel(yeni))
                yaz_satir('ZZ-AYRINTI', tam, '%d turda; ilk fark: %s' % (len(satirlar), yer), goster(a, 1500), goster(b, 1500))
            for tur, (tur_durumu, eski, yeni) in enumerate(satirlar, 1):
                if durum != 'FARK' and tur_durumu == 'FARK':
                    yaz_satir('ZZ-TEKRAR', tam, 'tur %d farkliydi' % tur, goster(eski), goster(yeni))

    @staticmethod
    def karar(satirlar):
        """Kanitli bir esitlik yeter; yoksa tek bir fark bile FARK'tir. Bos esitlik farki silmez."""
        return next((satir for aranan in ('ayni', 'FARK', 'ayni (bos)') for satir in satirlar if satir[0] == aranan))

    # sahneler
    @contextlib.contextmanager
    def sahne(self, ad):
        is_, pidler = Is(self.win, ayrilabilir=True), []
        try:
            yield {'yok': lambda *_: {}, 'pencere': self.tk_sahnesi, 'edge_dosya': self.edge_sahnesi,
                   'edge': self.edge_sahnesi, 'firefox': self.firefox_sahnesi}[ad](is_, pidler, ad)
        finally:
            for pid in pidler:
                self.win.oldur(pid)
            is_.kapat()

    def baslat(self, is_, komut, **secenek):
        surec = subprocess.Popen([str(parca) for parca in komut], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 cwd=str(self.kok), **secenek)
        is_.ekle(surec)
        return surec

    def tk_sahnesi(self, is_, pidler, _ad):
        durum = self.kok / 'pencere.json'
        # stdin'i acik tutan surec nesnesi sahne boyunca yasamali
        self.tk_sureci = self.baslat(is_, [sys.executable, BU_DOSYA, '--sahne', durum], stdin=subprocess.PIPE, creationflags=0x08000000)
        if not bekle(durum.is_file, 45):
            raise OSError('Tk penceresi acilmadi (cikis %s)' % self.tk_sureci.poll())
        S = json.loads(durum.read_text(encoding='utf-8'))
        sol, ust, sag, alt = self.win.dikdortgen(S['hwnd'])
        S['orta'] = [(sol + sag) // 2, (ust + alt) // 2]
        return S

    def tarayici_penceresi(self, pidler, sinif, program):
        def bul():
            return next((p for p in self.win.pencereler() if p['gorunur'] and p['sinif'] == sinif and SAYFA_BASLIK in p['baslik']
                         and self.win.surec_yolu(p['pid']).lower().endswith('\\' + program)), None)
        bekle(bul, 60)
        pencere = bul()
        if not pencere:
            raise OSError('sayfanin penceresi bulunamadi; gorunenler: ' +
                          goster([(p['sinif'], p['baslik']) for p in self.win.pencereler() if p['gorunur']], 900))
        pidler.append(pencere['pid'])
        self.win.one(pencere['hwnd'])
        time.sleep(3)  # sayfa ve erisilebilirlik agaci yerlessin
        eski = self.win.user32.SetThreadDpiAwarenessContext(-4)  # UI Automation gibi fiziksel piksel
        try:
            cizici = [p for p in self.win.cocuklar(pencere['hwnd']) if p['gorunur'] and p['sinif'] == 'Chrome_RenderWidgetHostHWND']
            sol, ust, sag, alt = self.win.dikdortgen(cizici[0]['hwnd'] if cizici else pencere['hwnd'])
        finally:
            if eski:
                self.win.user32.SetThreadDpiAwarenessContext(eski)
        y = ust + (alt - ust) * 6 // 10
        solda, sagda = [sol + (sag - sol) // 4, y], [sol + (sag - sol) * 3 // 4, y]
        if self.win.user32.GetForegroundWindow() == pencere['hwnd']:
            self.win.tikla(sagda)  # bagsiz yere: odak adres cubugundan sayfaya gecer, odakli cubuk hic okunmaz
            time.sleep(0.5)
        return dict(pencere, sol=solda, sag=sagda, _cizici_sayisi=len(cizici))

    def program(self, *parcalar):
        for kok in ('ProgramFiles(x86)', 'ProgramFiles', 'ProgramW6432'):
            yol = Path(os.environ.get(kok) or 'C:\\yok', *parcalar)
            if yol.is_file():
                return yol
        raise OSError(parcalar[-1] + ' bu makinede yok')

    def vekil(self):
        """Her adresi yerelden yanitlayan HTTP vekili: olcum aga cikmaz, adres yine herkese acik gorunur."""
        if self.sunucu is None:
            from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

            class Yanit(BaseHTTPRequestHandler):
                def do_GET(self):
                    bizim = SITE in self.path
                    govde = SAYFA.encode('utf-8') if bizim else b''
                    self.send_response(200 if bizim else 404)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(govde)))
                    self.end_headers()
                    self.wfile.write(govde)

                def log_message(self, *_):
                    pass
            self.sunucu = ThreadingHTTPServer(('127.0.0.1', 0), Yanit)
            self.sunucu.daemon_threads = True
            threading.Thread(target=self.sunucu.serve_forever, daemon=True).start()
        return self.sunucu.server_address[1]

    def edge_sahnesi(self, is_, pidler, ad):
        edge = self.program('Microsoft', 'Edge', 'Application', 'msedge.exe')
        adres = SAYFA_URL
        if ad == 'edge_dosya':
            dosya = self.kok / 'olcum-sayfasi.html'
            dosya.write_text(SAYFA, encoding='utf-8')
            adres = dosya.as_uri()
        self.baslat(is_, [
            edge, '--user-data-dir=' + str(self.kok / ('profil-' + ad)), '--no-first-run', '--no-default-browser-check',
            '--disable-sync', '--disable-extensions', '--disable-component-update', '--force-renderer-accessibility',
            '--disable-features=HttpsUpgrades,HttpsFirstBalancedMode,HttpsFirstBalancedModeAutoEnable,msEdgeWelcomePage',
            '--proxy-server=http://127.0.0.1:%d' % self.vekil(), '--window-position=80,10', '--window-size=860,680',
            '--new-window', adres], stdin=subprocess.DEVNULL)
        return dict(self.tarayici_penceresi(pidler, 'Chrome_WidgetWin_1', 'msedge.exe'), sinif='OmniboxViewViews')

    def firefox_sahnesi(self, is_, pidler, _ad):
        firefox, profil = self.program('Mozilla Firefox', 'firefox.exe'), self.kok / 'profil-firefox'
        profil.mkdir()
        ayarlar = {
            'network.proxy.type': 1, 'network.proxy.http': '127.0.0.1', 'network.proxy.http_port': self.vekil(),
            'dom.security.https_first': False, 'dom.security.https_only_mode': False, 'accessibility.force_disabled': -1,
            'browser.shell.checkDefaultBrowser': False, 'browser.aboutwelcome.enabled': False,
            'browser.preonboarding.enabled': False, 'termsofuse.bypassNotification': True,
            'browser.startup.homepage_override.mstone': 'ignore', 'browser.startup.page': 0,
            'datareporting.policy.dataSubmissionEnabled': False, 'toolkit.telemetry.reportingpolicy.firstRun': False,
            'app.update.enabled': False, 'browser.sessionstore.resume_from_crash': False}
        (profil / 'user.js').write_text(''.join('user_pref("%s", %s);\n' % (ad, json.dumps(deger)) for ad, deger in ayarlar.items()),
                                        encoding='utf-8')
        self.baslat(is_, [firefox, '-no-remote', '-profile', profil, '-width', '860', '-height', '680', '-new-window', SAYFA_URL],
                    stdin=subprocess.DEVNULL)
        return self.tarayici_penceresi(pidler, 'MozillaWindowClass', 'firefox.exe')

    # akis
    def hepsi(self):
        for sahne_adi in dict.fromkeys(sahne for _ad, sahne, _islev in OLCUMLER):
            adlar = [ad for ad, sahne, _islev in OLCUMLER if sahne == sahne_adi]
            bas, neden = time.monotonic(), None
            try:
                with self.sahne(sahne_adi) as S:
                    if S:
                        yaz_satir('ZZ-BILGI', 'sahne ' + sahne_adi, goster(S, 700))
                    if sahne_adi in ('edge', 'edge_dosya', 'firefox'):
                        # Tarayici erisilebilirlik agacini ilk soruda kurar: ilk soran (eski) haksiz yere bos kalmasin.
                        self.kos('eski', adlar[0], S)
                    while adlar:
                        if time.monotonic() > self.son:
                            neden = 'toplam sure doldu'
                            break
                        ad = adlar.pop(0)
                        try:
                            self.olc(ad, S)
                        except Exception as exc:
                            self.hata(ad, exc)
            except Exception as exc:
                neden = 'sahne kurulamadi: %s: %s' % (type(exc).__name__, exc)
                self.hata('sahne ' + sahne_adi, exc)
            for ad in adlar:
                self.sayac['OLCULEMEDI'] += 1
                yaz_satir('ZZ', ad, '-', '-', 'OLCULEMEDI', neden)
            yaz_satir('ZZ-BILGI', 'sahne %s bitti' % sahne_adi, '%.0f sn' % (time.monotonic() - bas))

    def hata(self, nerede, exc):
        self.sayac['hata'] += 1
        yaz_satir('ZZ-HATA', nerede, type(exc).__name__, exc, traceback.format_exc()[-1200:].replace('\n', ' // '))

    def kapsam_yaz(self):
        metin = (BETIKLER / MODUL).read_text(encoding='utf-8')
        adlar, cagri = windows_bildirimleri(metin), self.kapsam['cagri']
        kosulan = [ad for ad in adlar if cagri.get(ad)]
        yaz_satir('ZZ-KAPSAM', 'bildirim', '%d / %d Windows girdisi kosuldu' % (len(kosulan), len(adlar)),
                  ' '.join('%s=%d' % (ad, cagri[ad]) for ad in kosulan))
        yaz_satir('ZZ-KAPSAM', 'hep 0 ya da None donen (HRESULT islevlerinde 0 basaridir)',
                  ' '.join(ad for ad in kosulan if ad not in self.kapsam['sifirsiz']))
        yaz_satir('ZZ-KAPSAM', 'tabloda olmayip varsayilanla (int) cagrilan', ' '.join(sorted(set(cagri) - set(adlar))) or '-')
        kutuphaneler = ('kernel32', 'user32', 'gdi32', 'dwmapi', 'ole32', 'oleaut32', 'oleacc', 'shell32', 'shlwapi', 'crypt32',
                        'combase', 'd3d11')
        for ad in adlar:
            yer = [dll for dll in kutuphaneler if hasattr(C.WinDLL(dll), ad)]
            if not yer:
                yaz_satir('ZZ-KAPSAM', 'HICBIR DLL\'DE YOK', ad)
            if not cagri.get(ad):
                neden = 'yalniz 32 bit Python kullanir' if ad in ('GetWindowLongW', 'SetWindowLongW') else ''
                yaz_satir('ZZ-KOSULMADI', 'bildirim', ad, ','.join(yer) or 'DLL yok', neden)
        yerler = com_yerleri(metin)
        for tur in ('com', 'yapi'):
            hepsi = [yer for yer in yerler if yer[1] == tur]
            eksik = [yer for yer in hepsi if yer[0] not in self.kapsam['satir']]
            yaz_satir('ZZ-KAPSAM', tur, '%d / %d cagri yeri kosuldu' % (len(hepsi) - len(eksik), len(hepsi)))
            for satir, _tur, islev, ne in eksik:
                yaz_satir('ZZ-KOSULMADI', tur, 'satir %d' % satir, islev, ne, 'macOS kodu' if islev in MAC_YERLERI else '')
        yaz_satir('ZZ-KAPSAM', 'yuvasi degiskenden gelen com yerleri', '; '.join(
            '%s satir %d: %s' % (islev, satir, ','.join(str(y) for s, y in sorted(self.kapsam['yuva']) if s == satir) or 'kosulmadi')
            for satir, tur, islev, ne in yerler if tur == 'com' and ne == 'slot'))

    def ozet(self):
        yaz_satir('ZZ-OZET', *('%s=%d' % ikili for ikili in self.sayac.items()), 'farklar: ' + (', '.join(self.farklar) or 'yok'))


@unittest.skipUnless(WINDOWS, 'gercek Windows cagrilarinin olcumu')
class WinYakalaOlcumu(unittest.TestCase):
    def test_eski_ve_yeni_modul_windowsta_ayni(self):
        with tempfile.TemporaryDirectory(prefix='zz', ignore_cleanup_errors=True) as gecici:
            olcum_ = Olcum(Path(gecici).resolve())
            for ad, adim in (('makine', olcum_.makine), ('moduller', olcum_.moduller_hazirla), ('olcumler', olcum_.hepsi),
                             ('kapsam', olcum_.kapsam_yaz)):
                try:
                    adim()
                except Exception as exc:  # testin kendi hatasi yesil kalir, log'da ZZ-HATA olur
                    olcum_.hata(ad, exc)
            if olcum_.sunucu:
                olcum_.sunucu.shutdown()
                olcum_.sunucu.server_close()
            olcum_.ozet()
        self.assertEqual(olcum_.farklar, [], 'eski ve yeni modul ayrildi; log\'da ZZ-AYRINTI satirlari')


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--cocuk':
        cocuk_main(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == '--sahne':
        sahne_main(sys.argv[2])
    else:
        unittest.main()
