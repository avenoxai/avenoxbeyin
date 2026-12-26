#!/usr/bin/env python3
"""Sahne klasörü için önbelleksiz, sessiz statik sunucu.

`python -m http.server` yerine bunu kullan:
- Her yanıta `Cache-Control: no-store` ekler; sahneyi düzeltince tarayıcı eski sürümü göstermez.
- İstek logu basmaz; log borusu dolunca sunucunun kilitlenmesini önler.
- Yalnız 127.0.0.1'de dinler; ağdaki başka makine sahneni göremez.
- Yalnız kendi adresine (127.0.0.1:<port> ya da localhost:<port>) gelen isteği yanıtlar; başka bir
  sitenin adı üzerinden (DNS rebinding) gelen istek 403 alır.
- Klasör listesi vermez, nokta ile başlayan yolları (.env, .git, .claude) sunmaz ve gerçek yolu kökün
  dışına çıkan bağlantıyı izlemez.
- Not kasasını, kasanın bir alt klasörünü ya da ev klasörünü kök olarak kabul etmez.

Kullanım: python3 sunucu.py [--kok KLASOR] [--port N]   (varsayılan: bulunduğun klasör, 4981)
Kare almak için ayrıca sunucu açman gerekmez; bak.mjs kendi geçici sunucusunu açar. Bu sunucu
sahneyi kendi tarayıcında açıp izlemek içindir.
"""
import argparse
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socketserver
import sys

# Kökte ya da üst klasörlerinden birinde bunlardan biri varsa orası bir not kasasıdır.
KASA_ISARETLERI = (".beyin-version", ".beyin-preferences.json", ".obsidian", ".claude/scripts/beyin_v3.py")


def _icinde(yol, kok):
    yol, kok = os.path.normcase(yol), os.path.normcase(kok)
    return yol == kok or yol.startswith(kok.rstrip(os.sep) + os.sep)


def kok_sorunu(kok):
    """Kök sunulamayacaksa nedenini döndürür, sunulabilirse None."""
    gercek = Path(os.path.realpath(kok))
    try:
        ev = Path(os.path.realpath(Path.home()))
    except (RuntimeError, KeyError, OSError):
        ev = None
    if ev is not None and (gercek == ev or gercek in ev.parents):
        return f"{gercek} ev klasörünü kapsıyor; sunucu yalnız sahne proje klasörünü sunar. --kok ile proje klasörünü ver."
    # Skill kasaya kurulur ve komutlar kasadan göreli yolla çalışır; kök bu aracın kendisini kapsıyorsa
    # sahne projesi değil, skill'in kurulu olduğu yerdir (çoğunlukla not kasası).
    arac = Path(__file__).absolute()
    if _icinde(str(arac), os.path.abspath(kok)) or _icinde(os.path.realpath(arac), str(gercek)):
        return (f"{gercek} bu skill'in kurulu olduğu klasörü kapsıyor (çoğunlukla not kasası). "
                "Sahneyi kasanın dışındaki bir proje klasöründe aç ve --kok ile o klasörü ver.")
    for kat in (gercek, *gercek.parents):
        for isaret in KASA_ISARETLERI:
            try:
                var = (kat / isaret).exists()
            except OSError:
                var = False
            if var:
                return (f"{gercek} bir not kasasının içinde ({kat}); kasadaki notlar sunulmaz. "
                        "Sahneyi kasanın dışındaki bir proje klasöründe aç ve --kok ile o klasörü ver.")
    return None


class Sessiz(SimpleHTTPRequestHandler):
    # ES modülleri doğru MIME türü ister; bazı sistemler .mjs'i tanımaz.
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map,
                      ".js": "text/javascript", ".mjs": "text/javascript", ".wasm": "application/wasm",
                      ".json": "application/json", ".glsl": "text/plain"}

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _host_uygun(self):
        port = self.server.server_address[1]
        hostlar = self.headers.get_all("Host") or []
        return len(hostlar) == 1 and hostlar[0].strip().lower() in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _yol_uygun(self, yol):
        """Nokta ile başlayan parça yok ve gerçek yol kökün içinde."""
        gercek_yol = os.path.realpath(yol)
        gercek_kok = os.path.realpath(self.directory)
        if not _icinde(gercek_yol, gercek_kok):
            return False
        for goreli in (os.path.relpath(yol, self.directory), os.path.relpath(gercek_yol, gercek_kok)):
            if any(parca.startswith(".") for parca in Path(goreli).parts):
                return False
        return True

    def send_head(self):
        if not self._host_uygun():
            self.send_error(HTTPStatus.FORBIDDEN, explain="Bu sunucu yalnız kendi yerel adresinden kullanılabilir.")
            return None
        yol = self.translate_path(self.path)
        adaylar = [yol]
        if os.path.isdir(yol):  # klasörde index.html sunulur; o dosya da kökün içinde kalmalı
            adaylar += [a for a in (os.path.join(yol, "index.html"), os.path.join(yol, "index.htm")) if os.path.lexists(a)]
        if not all(self._yol_uygun(a) for a in adaylar):
            self.send_error(HTTPStatus.NOT_FOUND)
            return None
        return super().send_head()

    def list_directory(self, path):
        self.send_error(HTTPStatus.NOT_FOUND)
        return None

    def log_message(self, *args):
        pass


class Sunucu(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer.server_bind makinenin adını DNS'e sorar; bu, açılışı yarım dakika bekletebilir.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def sunucu_kur(kok, port=4981):
    """Sunucuyu kurar ama başlatmaz; çağıran `serve_forever()` ve `shutdown()` ile yönetir.

    Kök bir not kasası, kasanın alt klasörü ya da ev klasörüyse ValueError verir."""
    sorun = kok_sorunu(kok)
    if sorun:
        raise ValueError(sorun)
    sunucu = Sunucu(("127.0.0.1", port), partial(Sessiz, directory=str(Path(kok).resolve())))
    sunucu.daemon_threads = True
    return sunucu


def main(argv=None):
    # Windows borusu yerel kod sayfasıyla açılır (ör. cp1252); Türkçe çıktı orada çöker.
    for akis in (sys.stdout, sys.stderr):
        if hasattr(akis, "reconfigure"):
            akis.reconfigure(encoding="utf-8", errors="replace")
    ayrac = argparse.ArgumentParser(description="Önbelleksiz, sessiz statik sunucu (yalnız 127.0.0.1)")
    ayrac.add_argument("--kok", default=".", help="sunulacak klasör (proje kökü)")
    ayrac.add_argument("--port", type=int, default=4981, help="port; 0 boş bir port seçer")
    secim = ayrac.parse_args(argv)
    kok = Path(secim.kok).expanduser()
    if not kok.is_dir():
        print(f"Klasör yok: {kok}", file=sys.stderr)
        return 2
    try:
        sunucu = sunucu_kur(kok, secim.port)
    except ValueError as hata:
        print(f"Bu kök sunulmaz: {hata}", file=sys.stderr)
        return 2
    except OSError as hata:
        print(f"Sunucu açılamadı (port {secim.port}): {hata}. Başka bir --port dene.", file=sys.stderr)
        return 2
    print(f"http://127.0.0.1:{sunucu.server_address[1]}/  (kök: {kok.resolve()}, durdurmak için Ctrl+C)", flush=True)
    try:
        sunucu.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        sunucu.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
