#!/usr/bin/env python3
"""Sahne klasörü için önbelleksiz, sessiz statik sunucu.

`python -m http.server` yerine bunu kullan:
- Her yanıta `Cache-Control: no-store` ekler; sahneyi düzeltince tarayıcı eski sürümü göstermez.
- İstek logu basmaz; log borusu dolunca sunucunun kilitlenmesini önler.
- Yalnız 127.0.0.1'de dinler; ağdaki başka makine sahneni göremez.

Kullanım: python3 sunucu.py [--kok KLASOR] [--port N]   (varsayılan: bulunduğun klasör, 4981)
Kare almak için ayrıca sunucu açman gerekmez; bak.mjs kendi geçici sunucusunu açar. Bu sunucu
sahneyi kendi tarayıcında açıp izlemek içindir.
"""
import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys


class Sessiz(SimpleHTTPRequestHandler):
    # ES modülleri doğru MIME türü ister; bazı sistemler .mjs'i tanımaz.
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map,
                      ".js": "text/javascript", ".mjs": "text/javascript", ".wasm": "application/wasm",
                      ".json": "application/json", ".glsl": "text/plain"}

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, *args):
        pass


def sunucu_kur(kok, port=4981):
    """Sunucuyu kurar ama başlatmaz; çağıran `serve_forever()` ve `shutdown()` ile yönetir."""
    sunucu = ThreadingHTTPServer(("127.0.0.1", port), partial(Sessiz, directory=str(Path(kok).resolve())))
    sunucu.daemon_threads = True
    return sunucu


def main(argv=None):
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
