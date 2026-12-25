#!/usr/bin/env python3
"""Bağımsız kullanım paneli (#1029): yalnız token, gecikme ve hata istatistikleri.

Çekirdek `beyin_v3_web` sunucusunun `index_page`, `Handler`, `RUNNING` veya `STATIC`
nesnelerini değiştirmez; kendi yerel loopback (127.0.0.1) sunucusuyla ayrı çalışır.
Vault'a, konuşma geçmişine veya envanter dosyalarına dokunmaz; ham kullanıcı mesajı
metnini saklamaz. Saf Python standart kütüphanesi kullanır.
"""
import argparse
from contextlib import contextmanager
import hashlib
import hmac
import html
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import socket
import socketserver
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser

if __name__ == '__main__':
    # Doğrudan CLI çalıştırılırken kasa içine veya yanına __pycache__ yazılmasını engelle.
    sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import jev  # noqa: E402
import usage  # noqa: E402

HOST = '127.0.0.1'
PORTS = tuple(range(7474, 7495))
IDLE_SECONDS = 30 * 60
MAX_BODY = 64 * 1024
MAX_SESSIONS = 16
MAX_CONNECTIONS = 32
SOCKET_TIMEOUT = 10
INGEST_EVERY = 60
RUNNING = 'running.json'
LAUNCH_FILES = 'ac-*.html'
LINUX = sys.platform.startswith('linux')
PROOF_LABEL = b'kullanim-paneli-kimlik\0'
LAUNCH_HOP = ('<!DOCTYPE html>\n<html lang="tr"><head><meta charset="utf-8">'
              '<meta http-equiv="refresh" content="0;url={app}"><title>Kullanım Paneli</title></head>'
              '<body><p><a href="{app}">Kullanım paneline geç</a></p></body></html>\n')
STATIC_DIR = HERE / 'static'

SECURITY_HEADERS = (
    ('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"),
    ('X-Content-Type-Options', 'nosniff'),
    ('X-Frame-Options', 'DENY'),
    ('Referrer-Policy', 'no-referrer'),
    ('Cross-Origin-Resource-Policy', 'same-origin'),
    ('Cross-Origin-Opener-Policy', 'same-origin'),
    ('Cache-Control', 'no-store'),
)

_INDEX = """<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="panel-csrf" content="{csrf}">
<title>Kullanım Paneli</title>
<link rel="icon" href="data:,">
<link rel="stylesheet" href="/panel.css">
<script src="/panel.js" defer></script>
</head>
<body>
<div class="kabuk">
  <aside class="yan">
    <div class="marka"><span class="limon" aria-hidden="true">🍋</span><div><strong>Kullanım Paneli</strong><small id="state-adi"></small></div></div>
    <nav aria-label="Bölümler">
      <a href="#usage" data-gorunum="usage">Kullanım</a>
      <a href="#usage-jev" data-gorunum="usage-jev">Kullanım-Jev</a>
    </nav>
    <div class="alt">
      <span class="rozet iyi">Salt okunur · Metinsiz</span>
      <button id="kapat" type="button" class="ikincil">Sunucuyu kapat</button>
      <small id="bosta-notu" class="aciklama"></small>
    </div>
  </aside>
  <main>
    <section id="gorunum-usage" class="gorunum">
      <h1>Kullanım</h1>
      <p class="aciklama">Token ve bağlam sayaçları. Ham kullanıcı mesajı metni saklanmaz; ölçüm state klasöründeki ambara yazılır. "tahmin" etiketliler karakter uzunluğundan hesaplanır.</p>
      <div id="usage-icerik"><p class="bos">Yükleniyor…</p></div>
    </section>
    <section id="gorunum-usage-jev" class="gorunum" hidden>
      <h1>Kullanım-Jev</h1>
      <p class="aciklama">Jev çağrı günlüğünden (jev-calls.jsonl) gecikme, hata, cache isabeti ve token özeti. Fiyat isteğe bağlıdır.</p>
      <div id="jev-icerik"><p class="bos">Yükleniyor…</p></div>
    </section>
  </main>
</div>
<div id="bildirim" aria-live="polite"></div>
</body>
</html>
"""

_UNLOCK = """<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kullanım Paneli: oturum</title>
<link rel="icon" href="data:,">
<link rel="stylesheet" href="/panel.css">
</head>
<body>
<div class="kilit"><div class="kart">
  <div class="marka"><span class="limon" aria-hidden="true">🍋</span><strong>Kullanım Paneli</strong></div>
  <p>{message}</p>
  <form method="get" action="/">
    <input type="password" name="token" required autocomplete="off" aria-label="Oturum belirteci" placeholder="Oturum belirteci">
    <button type="submit">Aç</button>
  </form>
</div></div>
</body>
</html>
"""


class PanelError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def index_page(csrf):
    return _INDEX.format(csrf=html.escape(csrf, quote=True))


def unlock_page(failed):
    message = ('Belirteç geçersiz ya da bu sunucu yeniden başladı. ' if failed else '') + \
        'Oturum açmak için terminalde panel.py ac çalıştır ya da yazdırdığı adresteki belirteci gir.'
    return _UNLOCK.format(message=html.escape(message))


def _static(name, kind):
    return (kind, (STATIC_DIR / name).read_text(encoding='utf-8'))


@contextmanager
def _without_bytecode():
    """Kasa modüllerini içe aktarırken __pycache__ / .pyc yazımını geçici olarak kapatır."""
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        yield
    finally:
        sys.dont_write_bytecode = previous


def load_cli(vault=None):
    """Varsa beyin CLI modülünü bulur; bulunamazsa panel CLI olmadan da çalışır."""
    candidates = []
    if vault is not None:
        candidates.append(Path(vault).expanduser() / '.claude' / 'scripts' / 'beyin_v3_cli.py')
    # Yalnız panelin kendi deposu (extras/kullanim-paneli -> depo kökü); üst klasörler taranmaz.
    candidates.append(HERE.parent.parent / 'scripts' / 'beyin_v3.py')
    for path in candidates:
        if path.is_file():
            with _without_bytecode():
                spec = importlib.util.spec_from_file_location('beyin_panel_cli', path)
                if spec is None or spec.loader is None:
                    continue
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module
    return None


RUNTIME_PIN_BYTES = 64 * 1024  # the installer writes about a hundred bytes


def _runtime_pin(vault):
    """The parsed .beyin-runtime.json, read like `beyin.py` reads it (scripts/beyin_entry.py in the repo).

    Only a regular file of at most RUNTIME_PIN_BYTES is read, and a pipe or device never blocks
    the reader. A UTF-8 BOM (Notepad, PowerShell 5) is accepted, as the installer accepts it.
    Raises OSError or ValueError (a JSONDecodeError for nesting past the decoder limit too).
    """
    import stat
    path = os.path.join(vault, '.beyin-runtime.json')
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise OSError('.beyin-runtime.json normal bir dosya degil')
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0))
    with open(descriptor, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError('.beyin-runtime.json normal bir dosya degil')
        data = stream.read(RUNTIME_PIN_BYTES + 1)
    if len(data) > RUNTIME_PIN_BYTES:
        raise ValueError('.beyin-runtime.json beklenenden buyuk')
    try:
        return json.loads(data.decode('utf-8-sig'))
    except RecursionError:  # as beyin_v3.load_json: nesting past the decoder's limit is malformed JSON
        raise json.JSONDecodeError('JSON nested too deeply', '', 0) from None


def _default_state_root():
    return (Path.home() / '.beyin' / 'kullanim-paneli-state').resolve()


def resolve_state(vault=None, state=None, cli=None):
    """State dizinini belirler; vault biliniyorsa state'in vault dışında olduğunu doğrular."""
    resolved_vault = Path(vault).expanduser().resolve() if vault is not None else None
    if state is not None:
        resolved_state = Path(state).expanduser().resolve()
    elif resolved_vault is not None:
        raw = None
        try:
            raw = _runtime_pin(resolved_vault).get('state')
        except (OSError, ValueError, AttributeError):
            raw = None
        if isinstance(raw, str) and raw and Path(raw).expanduser().is_absolute():
            resolved_state = cli.resolve_state(resolved_vault, Path(raw)) if cli and hasattr(cli, 'resolve_state') else Path(raw).expanduser().resolve()
        elif cli and hasattr(cli, 'default_state'):
            resolved_state = Path(cli.default_state(resolved_vault)).resolve()
        else:
            resolved_state = _default_state_root()
    else:
        resolved_state = _default_state_root()

    if resolved_vault is not None and (resolved_state == resolved_vault or resolved_vault in resolved_state.parents):
        raise PanelError(400, 'state klasörü vault dışında olmalı')
    return resolved_vault, resolved_state


def _int(value, default, low, high):
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def _hour(value):
    # isdecimal: '²' isdigit() içinde rakamdır ama int() onu okuyamaz. int() 4300 basamağı da aşamaz.
    return int(value) if value.isdecimal() and len(value) < 19 and int(value) < 24 else None


class PanelCore:
    def __init__(self, state, vault=None, cli=None, projects_dir=None):
        self.state = Path(state)
        self.vault = Path(vault) if vault is not None else None
        self.cli = cli
        self.projects_dir = Path(projects_dir) if projects_dir is not None else None
        self._last_ingest = 0.0
        self._ingest_lock = threading.Lock()

    def usage_summary(self, query):
        refresh = query.get('yenile', [''])[0] == '1'
        with self._ingest_lock:
            if refresh or (time.time() - self._last_ingest > INGEST_EVERY):
                usage.ingest(self.state, projects_dir=self.projects_dir)
                self._last_ingest = time.time()
        days = _int(query.get('gun', ['30'])[0], 30, 0, 3650)
        project = query.get('proje', [''])[0] or None
        day = query.get('tarih', [''])[0]
        day = day if re.fullmatch(r'\d{4}-\d{2}-\d{2}', day) else None
        hour = _hour(query.get('saat', [''])[0])
        return usage.summary(self.state, days=days or None, project=project, day=day, hour=hour,
                             projects_dir=self.projects_dir)

    def jev_summary(self, query):
        day = query.get('tarih', [''])[0] or query.get('gun', [''])[0]
        day = day if re.fullmatch(r'\d{4}-\d{2}-\d{2}', day) else None
        hour = _hour(query.get('saat', [''])[0])
        return jev.summary(self.state, self.cli, day=day, hour=hour)

    def session_detail(self, session_id):
        return usage.session_detail(self.state, (session_id or '')[:80])


class PanelServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name not in ('nt', 'cygwin')
    request_queue_size = 64

    def __init__(self, port, core):
        self.core = core
        self.token = secrets.token_urlsafe(32)
        self.launch_token = secrets.token_urlsafe(24)
        self.sessions = {}
        # Çerezler porta göre ayrılmaz: tarayıcı Path=/ bir çerezi 127.0.0.1 üzerindeki her porta
        # gönderir. Oturum çerezi yalnız bu tahmin edilemez uygulama yolunda geçerlidir, böylece
        # başka bir yerel porttaki sayfa onu hiçbir istekte almaz.
        self.app_path = '/s/' + secrets.token_urlsafe(18) + '/'
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.last_activity = time.monotonic()
        super().__init__((HOST, port), PanelHandler)
        self.port = self.server_address[1]

    def process_request(self, request, client_address):
        # Bağlantı başına bir iş parçacığı açılır; sınır dolunca fazlası beklemeden kapatılır.
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def server_bind(self):
        # Match core web: a numeric loopback listener needs no reverse DNS to start.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def touch(self):
        with self._lock:
            self.last_activity = time.monotonic()

    def idle_expired(self):
        with self._lock:
            return time.monotonic() - self.last_activity >= IDLE_SECONDS

    def new_launch_token(self):
        with self._lock:
            self.launch_token = secrets.token_urlsafe(24)
            return self.launch_token

    def consume_launch_token(self, token):
        with self._lock:
            launch = self.launch_token
            if not launch or not hmac.compare_digest(token.encode(), launch.encode()):
                return False
            self.launch_token = None
            return True

    def lookup_session(self, cookie_value):
        if not cookie_value:
            return None
        needle = cookie_value.encode()
        with self._lock:
            for known in self.sessions:
                if hmac.compare_digest(known.encode(), needle):
                    return known
        return None

    def session_csrf(self, cookie):
        with self._lock:
            return self.sessions.get(cookie)

    def new_session(self):
        cookie = secrets.token_urlsafe(24)
        csrf = secrets.token_urlsafe(24)
        with self._lock:
            while len(self.sessions) >= MAX_SESSIONS:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[cookie] = csrf
        return cookie

    def stop_soon(self):
        threading.Thread(target=self.shutdown, daemon=True).start()


class PanelHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    timeout = SOCKET_TIMEOUT  # boşta ya da yarım gönderilmiş bağlantı bir iş parçacığını sonsuza dek tutmaz

    def handle(self):
        try:
            super().handle()
        except (ConnectionError, TimeoutError, socket.timeout):
            pass

    def log_message(self, format, *args):  # noqa: A002
        return

    def _authorities(self):
        return {f'127.0.0.1:{self.server.port}', f'localhost:{self.server.port}'}

    def _send(self, status, body, content_type, extra=()):
        self.send_response(status)
        for name, value in SECURITY_HEADERS + extra:
            self.send_header(name, value)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, status, data):
        self._send(status, json.dumps(data, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')

    def _fail(self, status, message):
        self._json(status, {'durum': 'hata', 'mesaj': message})

    def _launch_navigation(self, url):
        """Tek kullanımlık giriş bağlantısının üst düzey sayfa yüklemesi. CLI tarayıcıya bu
        bağlantıya yönlendiren özel bir dosya verir; file:// sayfası site dışı gezinir. Oturumu
        yalnız belirteç açtığı için bu tek gezinme her siteden gelebilir."""
        return (url.path == '/' and 'token' in urllib.parse.parse_qs(url.query)
                and (self.headers.get('Sec-Fetch-Mode') or '').strip().lower() == 'navigate'
                and (self.headers.get('Sec-Fetch-Dest') or '').strip().lower() == 'document')

    def _cross_site(self):
        site = self.headers.get('Sec-Fetch-Site')
        return site is not None and site.strip().lower() not in ('same-origin', 'none')

    def _guard(self, launch=False):
        hosts = self.headers.get_all('Host') or []
        if len(hosts) != 1 or hosts[0].strip().lower() not in self._authorities():
            self._fail(403, 'Bu sunucu yalnız kendi yerel adresinden kullanılabilir')
            return False
        origin = self.headers.get('Origin')
        if origin is not None and origin.strip().lower() not in {'http://' + a for a in self._authorities()}:
            self._fail(403, 'Başka bir siteden gelen istek reddedildi')
            return False
        if self._cross_site() and not launch:
            self._fail(403, 'Başka bir siteden gelen istek reddedildi')
            return False
        return True

    def _session(self):
        # Tarayıcı çerezi yalnız uygulama yolunda gönderir; başka bir yolda gelen çerez kopyalanmıştır.
        if not urllib.parse.urlsplit(self.path).path.startswith(self.server.app_path):
            return None
        name = f'kullanim_paneli_{self.server.port}'
        for header in self.headers.get_all('Cookie') or []:
            for part in header.split(';'):
                key, _, value = part.strip().partition('=')
                if key == name and value:
                    found = self.server.lookup_session(value)
                    if found is not None:
                        return found
        return None

    def _bearer(self):
        value = self.headers.get('Authorization', '')
        return value.startswith('Bearer ') and hmac.compare_digest(value[7:].encode(), self.server.token.encode())

    def _read_body(self):
        length = self.headers.get('Content-Length')
        if self.headers.get('Transfer-Encoding') or length is None or not length.isdecimal():
            self.close_connection = True
            self._fail(411 if length is None else 400, 'Geçersiz istek gövdesi')
            return None
        if int(length) > MAX_BODY:
            self.close_connection = True
            self._fail(413, 'İstek gövdesi çok büyük')
            return None
        body = self.rfile.read(int(length)) if int(length) else b''
        if len(body) != int(length):
            self.close_connection = True
            self._fail(400, 'Eksik istek gövdesi')
            return None
        return body

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if not self._guard(self._launch_navigation(url)):
            return
        if url.path == '/panel.css':
            ctype, text = _static('panel.css', 'text/css; charset=utf-8')
            self._send(200, text.encode('utf-8'), ctype)
            return
        if url.path == '/panel.js':
            ctype, text = _static('panel.js', 'text/javascript; charset=utf-8')
            self._send(200, text.encode('utf-8'), ctype)
            return
        if url.path == '/':
            self._page(urllib.parse.parse_qs(url.query).get('token', [''])[0])
            return
        if re.fullmatch(r'/s/[^/]+/', url.path):  # uygulama sayfası; eski bir sunucunun yolu kilit ekranına düşer
            self._page('')
            return
        session = self._session()
        if url.path.startswith('/s/') and not session:
            self._fail(401, 'Oturum yok; panel.py ac ile yeniden aç')
            return
        path = '/' + url.path[len(self.server.app_path):] if session else url.path
        if not path.startswith('/api/'):
            self._fail(404, 'Bulunamadı')
            return
        if path == '/api/kimlik':  # herhangi bir kimlik bilgisinden önce: sunucu kendini kanıtlar
            nonce = urllib.parse.parse_qs(url.query).get('n', [''])[0]
            if not 16 <= len(nonce) <= 128:
                self._fail(400, 'Geçersiz kimlik sorusu')
                return
            self._json(200, {'kanit': server_proof(self.server.token, nonce)})
            return
        if not (session or self._bearer()):
            self._fail(401, 'Oturum yok; panel.py ac ile yeniden aç')
            return
        if session:
            self.server.touch()
        core = self.server.core
        query = urllib.parse.parse_qs(url.query)
        routes = {
            '/api/durum': lambda: {'kasa': core.vault.name if core.vault else None, 'state': str(core.state),
                                   'bosta_kapanma_dk': IDLE_SECONDS // 60},
            '/api/usage': lambda: core.usage_summary(query),
            '/api/jev': lambda: core.jev_summary(query),
            '/api/oturum': lambda: core.session_detail(query.get('id', [''])[0]),
        }
        self._route(routes.get(path))

    def _page(self, token):
        if token:
            if not self.server.consume_launch_token(token):
                self._send(401, unlock_page(True).encode('utf-8'), 'text/html; charset=utf-8')
                return
            clear_launch_files(self.server.core.state)  # içlerindeki her belirteç artık geçersiz
            cookie = self.server.new_session()
            self.server.touch()
            app = self.server.app_path
            set_cookie = ('Set-Cookie', f'kullanim_paneli_{self.server.port}={cookie}; HttpOnly; SameSite=Strict; Path={app}')
            if self._cross_site():
                # Yönlendirme site dışı başlangıcı korur ve Strict çerez gitmez; sonraki yükleme bu
                # sayfadan başladığı için aynı kökenlidir.
                self._send(200, LAUNCH_HOP.format(app=app).encode('utf-8'), 'text/html; charset=utf-8', (set_cookie,))
                return
            self._send(303, b'', 'text/plain; charset=utf-8', (set_cookie, ('Location', app)))
            return
        session = self._session()
        csrf = self.server.session_csrf(session) if session else None
        if csrf is None:
            self._send(401, unlock_page(False).encode('utf-8'), 'text/html; charset=utf-8')
            return
        self.server.touch()
        self._send(200, index_page(csrf).encode('utf-8'), 'text/html; charset=utf-8')

    def _route(self, handler):
        if handler is None:
            self._fail(404, 'Bulunamadı')
            return
        try:
            self._json(200, handler())
        except PanelError as exc:
            self._fail(exc.status, exc.message)
        except (jev.DosyaHatasi, sqlite3.DatabaseError) as exc:
            self._fail(500, _file_problem(exc, self.server.core.state))
        except Exception as exc:  # noqa: BLE001
            self._fail(500, (type(exc).__name__ + ': ' + str(exc))[:300])

    def do_POST(self):
        body = self._read_body()
        if body is None or not self._guard():
            return
        path = urllib.parse.urlsplit(self.path).path
        if self._bearer() and self.headers.get('Origin') is None:
            if path == '/api/kapat':
                self._json(200, {'durum': 'kapaniyor'})
                self.server.stop_soon()
                return
            if path == '/api/ac':
                self._json(200, {'token': self.server.new_launch_token()})
                return
        session = self._session()
        csrf = self.server.session_csrf(session) if session else None
        if csrf is None:
            self._fail(401, 'Oturum yok; panel.py ac ile yeniden aç')
            return
        path = '/' + path[len(self.server.app_path):]
        if self.headers.get('Origin') is None:
            self._fail(403, 'İstek kaynak (Origin) başlığı taşımalı')
            return
        if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
            self._fail(415, 'İstek JSON olmalı')
            return
        if not hmac.compare_digest(self.headers.get('X-Panel-CSRF', '').encode(), csrf.encode()):
            self._fail(403, 'CSRF belirteci geçersiz; sayfayı yenile')
            return
        try:
            data = json.loads(body.decode('utf-8') or '{}')
        except (UnicodeDecodeError, ValueError):
            data = None
        if not isinstance(data, dict):
            self._fail(400, 'İstek gövdesi bir JSON nesnesi olmalı')
            return
        self.server.touch()
        if path == '/api/etkinlik':
            self._json(200, {'durum': 'tamam'})
            return
        if path == '/api/kapat':
            self._json(200, {'durum': 'kapaniyor'})
            self.server.stop_soon()
            return
        self._fail(404, 'Bulunamadı')


# --- yaşam döngüsü ----------------------------------------------------------

def _running_path(state):
    return Path(state) / 'kullanim-paneli' / RUNNING


def _file_problem(exc, state):
    """Okunamayan kayıt ya da ambar için dosya, neden ve tek sonraki adım."""
    if not isinstance(exc, sqlite3.DatabaseError):
        return str(exc)
    path = usage.db_path(state)
    if path.is_dir():
        return f'{path} bir dosya değil, klasör. Klasörü başka yere taşıyın.'
    if path.is_symlink() and not path.exists():
        return f'{path} olmayan bir dosyaya bağlantı. Bağlantıyı düzeltin ya da kaldırın.'
    if 'locked' in str(exc):
        return f'{path} başka bir işlemde açık. Biraz sonra yeniden deneyin.'
    if 'readonly' in str(exc) or 'unable to open' in str(exc):
        return f'{path} açılamadı ya da yazılamıyor. Dosyanın ve klasörünün iznini düzeltin.'
    if 'disk' in str(exc) and 'full' in str(exc):
        return f'{path} yazılamadı, disk dolu. Yer açıp yeniden deneyin.'
    if 'malformed' in str(exc) or 'not a database' in str(exc):
        return (f'{path} bozuk, geçerli bir SQLite ambarı değil. Dosyayı başka yere taşıyıp yeniden deneyin; '
                'ambar diskte duran dökümlerden yeniden kurulur.')
    return f'{path} okunamadı ({type(exc).__name__}: {str(exc)[:200]}). Paneli güncelleyip yeniden deneyin.'


def read_running(state):
    try:
        data = json.loads(_running_path(state).read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError):
        return None
    if (not isinstance(data, dict) or type(data.get('port')) is not int or not isinstance(data.get('token'), str)
            or not 0 < data['port'] < 65536):
        return None
    return data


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


def write_running(state, server):
    path = _running_path(state)
    if path.is_dir():
        raise PanelError(500, f'{path} bir dosya değil, klasör. Klasörü başka yere taşıyın.')
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = {'schema': 1, 'port': server.port, 'pid': os.getpid(), 'token': server.token,
            'started_at': int(time.time())}
    handle, temporary = tempfile.mkstemp(prefix='.running-', dir=path.parent)
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as stream:
            json.dump(data, stream)
        os.chmod(temporary, 0o600)
        _patiently(os.replace, temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def clear_running(state, token=None):
    current = read_running(state)
    if token is not None and (current is None or not hmac.compare_digest(current['token'].encode(), token.encode())):
        return
    try:
        _patiently(os.unlink, _running_path(state))
    except OSError:
        pass


def server_proof(token, nonce):
    """Kaydın belirtecini yalnız tutan sunucunun taze bir soruya verebileceği yanıt."""
    return hmac.new(token.encode('utf-8'), PROOF_LABEL + nonce.encode('utf-8'), hashlib.sha256).hexdigest()


def _launch_page(url):
    target = html.escape(url, quote=True)
    return ('<!DOCTYPE html>\n<html lang="tr"><head><meta charset="utf-8">'
            '<meta name="referrer" content="no-referrer">'
            f'<meta http-equiv="refresh" content="0;url={target}"><title>Kullanım Paneli</title></head>'
            f'<body><p>Kullanım paneli açılıyor. Açılmazsa <a href="{target}" rel="noreferrer">bu bağlantıyı</a> '
            'kullanın.</p></body></html>\n')


def clear_launch_files(state):
    for path in (Path(state) / 'kullanim-paneli').glob(LAUNCH_FILES):
        try:
            _patiently(os.unlink, path)
        except OSError:
            pass


def write_launch_file(state, url):
    """Tek kullanımlık bağlantı komut satırına değil, yalnız bu kullanıcının okuyabildiği bir
    dosyaya yazılır: Linux'ta tarayıcı başlatıcısının argümanlarını her yerel kullanıcı görür.
    Açılacak file:// adresini döndürür; yeni bağlantı eskileri geçersiz kıldığı için eski
    dosyalar silinir."""
    folder = Path(state) / 'kullanim-paneli'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    clear_launch_files(state)
    path = folder / f'ac-{secrets.token_hex(8)}.html'
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    with os.fdopen(os.open(path, flags, 0o600), 'wb') as stream:
        stream.write(_launch_page(url).encode('utf-8'))
    return path.resolve().as_uri()


def _request(running, method, path, timeout=2.0, bearer=True):
    connection = http.client.HTTPConnection(HOST, running['port'], timeout=timeout)
    try:
        headers = {'Host': f"127.0.0.1:{running['port']}"}
        if bearer:  # yalnız belirteci tuttuğunu kanıtlamış bir dinleyiciye (alive)
            headers['Authorization'] = 'Bearer ' + running['token']
        if method == 'POST':
            headers.update({'Content-Type': 'application/json', 'Content-Length': '2'})
        connection.request(method, path, body=b'{}' if method == 'POST' else None, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def alive(running):
    """Dinleyici kaydın belirtecini tuttuğunu kanıtlarsa True; belirtecin kendisi gönderilmez,
    böylece kirli bir çıkıştan sonra aynı portu tutan başka bir program ne belirteci alır ne de
    panel yerine geçer."""
    nonce = secrets.token_urlsafe(24)
    try:
        status_code, body = _request(running, 'GET', '/api/kimlik?n=' + nonce, bearer=False)
        proof = json.loads(body).get('kanit') if status_code == 200 else None
    except (OSError, http.client.HTTPException, ValueError, AttributeError):
        return False
    return isinstance(proof, str) and hmac.compare_digest(proof.encode(), server_proof(running['token'], nonce).encode())


def launch_url(running):
    status_code, body = _request(running, 'POST', '/api/ac')
    if status_code != 200:
        raise PanelError(status_code, 'Kullanım paneli için yeni açılış bağlantısı alınamadı')
    try:
        token = json.loads(body).get('token')
    except (ValueError, TypeError):
        token = None
    if not isinstance(token, str) or not token:
        raise PanelError(502, 'Kullanım paneli geçersiz açılış bağlantısı döndürdü')
    return f"http://127.0.0.1:{running['port']}/?token={token}"


def bind(core, port=None):
    candidates = (port,) if port else PORTS + (0,)
    last = None
    for candidate in candidates:
        try:
            return PanelServer(candidate, core)
        except OSError as exc:
            last = exc
    raise PanelError(409, f'Port kullanılamıyor: {port}' if port else 'Boş port bulunamadı') from last


def _say(as_json, data, text):
    print(json.dumps(data, ensure_ascii=True) if as_json else text, flush=True)


def _replace_unprintable(stream):
    """Terminal kendi kodlamasında kalır; dosyaya ya da başka programa giden çıktı UTF-8 olur."""
    if stream is None or not hasattr(stream, 'reconfigure'):
        return
    if stream.isatty():
        stream.reconfigure(errors='replace')
    else:
        stream.reconfigure(encoding='utf-8', errors='replace')


def _manual_launch_help():
    return ('Yeni oturum için ayrı bir terminalde panel.py ac --no-browser --json çalıştırın. '
            'JSON adres alanı tek kullanımlık giriş bağlantısı içerir; paylaşmayın veya kaydetmeyin.')


def _launch_file_help():
    """Linux'ta state klasörü ~/.local altındadır ve snap paketli tarayıcı (Ubuntu'nun varsayılanı)
    $HOME altındaki gizli klasörleri okuyamaz; WSL içinden Windows tarayıcısı file:///home adresini açamaz."""
    if not LINUX:
        return ''
    return ('\nTarayıcı açılış dosyasına erişemezse (snap paketli tarayıcı ya da WSL içinden Windows tarayıcısı): '
            + _manual_launch_help())


def serve(core, port=None, open_browser=True, as_json=False):
    running = read_running(core.state)
    if running and alive(running):
        url = launch_url(running)
        display_url = f'http://127.0.0.1:{running["port"]}/'
        _say(as_json, {'durum': 'zaten_calisiyor', 'adres': url},
             'Kullanım paneli zaten çalışıyor: ' + display_url
             + (_launch_file_help() if open_browser else '\n' + _manual_launch_help()))
        if open_browser:
            webbrowser.open(write_launch_file(core.state, url))
        return 0
    server = bind(core, port)
    try:
        write_running(core.state, server)
        url = f'http://127.0.0.1:{server.port}/?token={server.launch_token}'
        launch = write_launch_file(core.state, url) if open_browser else None
        display_url = f'http://127.0.0.1:{server.port}/'
        _say(as_json, {'durum': 'basladi', 'adres': url},
             '\n'.join(('Kullanım paneli açıldı (yalnız bu bilgisayar, ham mesaj metni saklanmaz).',
                        ('Tarayıcıda açılıyor: ' + display_url + ' (tek kullanımlık bağlantı, terminallerde gösterilmiyor)'
                         + _launch_file_help() if open_browser else 'Tarayıcı açılmadı: ' + display_url + '\n' + _manual_launch_help()),
                        f'{IDLE_SECONDS // 60} dakika kullanılmazsa kapanır. Kapatmak için Ctrl+C ya da panel.py durdur.')))
    except BaseException:
        server.server_close()
        clear_running(core.state, server.token)
        clear_launch_files(core.state)
        raise
    if launch:
        webbrowser.open(launch)

    def watchdog():
        while not stopped.wait(15):
            if server.idle_expired():
                server.shutdown()
                return
    stopped = threading.Event()
    threading.Thread(target=watchdog, daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stopped.set()
        server.server_close()
        clear_running(core.state, server.token)
        clear_launch_files(core.state)
    if not as_json:
        _say(False, None, 'Kullanım paneli kapandı.')
    return 0


def status(state):
    running = read_running(state)
    if running and alive(running):
        return {'durum': 'calisiyor', 'adres': f"http://127.0.0.1:{running['port']}/", 'port': running['port']}
    return {'durum': 'calismiyor', 'eski_kayit': running is not None}


def stop(state):
    running = read_running(state)
    if not running:
        return {'durum': 'calismiyor'}
    if alive(running):
        try:
            _request(running, 'POST', '/api/kapat')
        except (OSError, http.client.HTTPException):
            pass
        deadline = time.monotonic() + 5
        while alive(running) and time.monotonic() < deadline:
            time.sleep(0.1)
        if alive(running):
            return {'durum': 'durdurulamadi', 'port': running['port']}
        clear_running(state, running['token'])
        return {'durum': 'durduruldu', 'port': running['port']}
    clear_running(state, running['token'])
    return {'durum': 'calismiyor', 'eski_kayit_temizlendi': True}


def _human(result):
    st = result['durum']
    if st == 'calisiyor':
        return 'Kullanım paneli çalışıyor: ' + result['adres']
    if st == 'durduruldu':
        return 'Kullanım paneli durduruldu.'
    if st == 'durdurulamadi':
        return 'Kullanım paneli durdurulamadı (port ' + str(result['port']) + '); terminalindeki sunucuyu Ctrl+C ile kapat.'
    return 'Kullanım paneli çalışmıyor.' + (' Eski çalışma kaydı temizlendi.' if result.get('eski_kayit_temizlendi') else '')


def _human_ozet(usage_data, jev_data):
    t = usage_data['toplam']
    donem = f"son {usage_data['gun']} gün" if usage_data.get('gun') else 'tüm kayıtlar'
    lines = [
        f"Token özeti ({donem}):",
        f"  Taze: {t.get('taze', 0)} · Toplam: {t.get('toplam', 0)} · Output: {t.get('out', 0)} · İstek: {t.get('istek', 0)}",
        f"  Oturum: {usage_data.get('oturum_sayisi', 0)}",
    ]
    if jev_data.get('pencere_cagri'):
        lines.append(
            f"Jev özeti (son {jev_data['gun']} gün): {jev_data['cagri']} çağrı · "
            f"medyan {jev_data['gecikme_medyan_ms']} ms · p95 {jev_data['gecikme_p95_ms']} ms · "
            f"degraded {jev_data['degraded']} · hata {jev_data['hata_sayisi']}"
        )
    else:
        lines.append('Jev özeti: son dönemde kayıt yok.')
    return '\n'.join(lines)


def _detect_cwd_vault():
    """Çalışma dizini yalnız panel o kasanın içine kurulmuşsa (<kasa>/scripts/kullanim-paneli ya da
    <kasa>/extras/kullanim-paneli) kasa sayılır. Başka bir klasör, deponun ya da kasanın üstündeki
    klasörler dahil, kasaya benzese de Python modülleri yüklenmez ve .beyin-runtime.json dosyası
    ambarın yerini seçemez; o kasa için --vault açıkça verilmeli."""
    try:
        cwd = Path.cwd().resolve()
    except OSError:
        return None
    if HERE.parent.name not in ('scripts', 'extras') or cwd != HERE.parent.parent:
        return None
    if (cwd / '.beyin-runtime.json').is_file() or (cwd / 'beyin.py').is_file():
        return cwd
    return None


def main(argv=None):
    with _without_bytecode():
        return _main(argv)


def _main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        _replace_unprintable(stream)
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument('--json', action='store_true', help=argparse.SUPPRESS)
    common.add_argument('--vault', type=Path, help=argparse.SUPPRESS)
    common.add_argument('--state', type=Path, help=argparse.SUPPRESS)
    common.add_argument('--projects-dir', type=Path, help=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(prog='panel.py', parents=[common],
                                     description='Bağımsız kullanım paneli (yalnız 127.0.0.1, ham mesaj metni saklamaz)')
    sub = parser.add_subparsers(dest='komut')
    start = sub.add_parser('ac', parents=[common], help='Sunucuyu başlat ve tarayıcıda aç')
    start.add_argument('--port', type=int, help='Tercih edilen port (varsayılan 7474-7494 arası ilk boş port)')
    start.add_argument('--no-browser', action='store_true', help='Tarayıcıyı açma; manuel giriş bağlantısı için --json ekle')
    sub.add_parser('durum', parents=[common], help='Çalışıyor mu?')
    sub.add_parser('durdur', parents=[common], help='Çalışan sunucuyu kapat')
    sub.add_parser('guncelle', parents=[common], help='Token ambarını şimdi yenile')
    ozet_p = sub.add_parser('ozet', parents=[common], help='Sunucu açmadan token, gecikme ve hata özetini yazdır')
    ozet_p.add_argument('--days', type=int, default=30, help='Gün penceresi (0 = tümü)')
    ozet_p.add_argument('--project', default=None, help='Proje filtresi')

    defaults = argparse.Namespace(json=False, vault=None, state=None, projects_dir=None)
    args = parser.parse_args(argv, namespace=defaults)
    port = getattr(args, 'port', None)
    if port is not None and not 1024 <= port <= 65535:
        parser.error('--port 1024 ile 65535 arasında olmalı')
    if args.vault is not None and not Path(args.vault).expanduser().is_dir():
        parser.error('--vault mevcut bir klasör olmalı')

    vault_arg = args.vault if args.vault is not None else _detect_cwd_vault()
    # Explicit state needs no CLI, even if the terminal happens to be inside a vault.
    cli = load_cli(vault_arg) if args.state is None else None
    try:
        resolved_vault, resolved_state = resolve_state(vault=vault_arg, state=args.state, cli=cli)
        cmd = args.komut or 'ac'
        if cmd in ('durum', 'durdur'):
            result = status(resolved_state) if cmd == 'durum' else stop(resolved_state)
            _say(args.json, result, _human(result))
            return 0 if result['durum'] != 'durdurulamadi' else 1
        usage.prepare_state(resolved_state, owned=resolved_state == _default_state_root())
        if cmd == 'guncelle':
            result = usage.ingest(resolved_state, projects_dir=args.projects_dir)
            _say(args.json, result, f"Tarandı: {result.get('taranan', 0)} · güncellendi: {result.get('guncellenen', 0)}")
            return 0
        if cmd == 'ozet':
            usage.ingest(resolved_state, projects_dir=args.projects_dir)
            days = args.days or None
            u = usage.summary(resolved_state, days=days, project=args.project, projects_dir=args.projects_dir)
            u['gun'] = days
            j = jev.summary(resolved_state, cli)
            _say(args.json, {'usage': u, 'jev': j}, _human_ozet(u, j))
            return 0
        core = PanelCore(resolved_state, vault=resolved_vault, cli=cli, projects_dir=args.projects_dir)
        return serve(core, port=port, open_browser=not getattr(args, 'no_browser', False), as_json=args.json)
    except PanelError as exc:
        _say(args.json, {'durum': 'hata', 'mesaj': exc.message}, 'Hata: ' + exc.message)
        return 1
    except (jev.DosyaHatasi, sqlite3.DatabaseError) as exc:
        message = _file_problem(exc, resolved_state)
        _say(args.json, {'durum': 'hata', 'mesaj': message}, 'Hata: ' + message)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
