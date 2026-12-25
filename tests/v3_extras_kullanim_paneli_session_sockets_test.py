"""Kullanım paneli: oturum çerezi başka yerel portlara gitmez, boşta ya da yarım bağlantılar
sunucuyu tutmaz.

Tarayıcı çerezleri porta göre ayırmaz; 127.0.0.1 üzerindeki her port aynı çerezi alır. Bu yüzden
oturum çerezi yalnız sunucunun rastgele uygulama yolunda geçerli olmalı. `http.cookiejar` da
çerezleri porta göre ayırmaz ve yola göre süzer; tarayıcının bu davranışını burada o temsil eder.
"""
import http.client
import http.cookiejar
import json
from pathlib import Path
import re
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(PACK))

import panel  # noqa: E402

PROJECT = 'GizliMusteriProjesi'
USAGE_MARK = b'"session": "s1"'


def _write_transcript(projects):
    folder = projects / ('-tmp-' + PROJECT)
    folder.mkdir(parents=True)
    rows = [
        {'type': 'user', 'timestamp': '2026-11-30T10:00:00Z', 'message': {'role': 'user', 'content': 'merhaba'}},
        {'type': 'assistant', 'timestamp': '2026-11-30T10:00:05Z', 'requestId': 'r1',
         'message': {'id': 'm1', 'model': 'claude-test', 'usage': {'input_tokens': 42, 'output_tokens': 18}}},
    ]
    (folder / 's1.jsonl').write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='kullanim-paneli-oturum-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        _write_transcript(root / 'projects')
        self.core = panel.PanelCore(root / 'state', projects_dir=root / 'projects')

    def start(self):
        server = panel.PanelServer(0, self.core)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(timeout=10)))
        return server

    def request(self, port, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=20)
        try:
            sent = {'Host': f'127.0.0.1:{port}'}
            sent.update(headers or {})
            conn.request(method, path, body=body, headers=sent)
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()


class SessionCookieScopeTest(Base):
    def browser(self):
        jar = http.cookiejar.CookieJar()
        return jar, urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), _NoRedirect())

    def open(self, opener, url, **headers):
        request = urllib.request.Request(url, headers=headers)
        try:
            with opener.open(request, timeout=20) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            return error.code, dict(error.headers), error.read()

    def test_other_local_ports_never_receive_the_session_cookie(self):
        server = self.start()
        jar, browser = self.browser()
        origin = f'http://127.0.0.1:{server.port}'
        status, headers, _ = self.open(browser, origin + '/?token=' + server.launch_token)
        self.assertEqual(status, 303)
        app = headers['Location']
        self.assertTrue(app.startswith('/') and app != '/', app)
        self.assertEqual(len(jar), 1)

        # Aynı bilgisayarda başka bir porttan yayın yapan bir sunucunun sayfası ve alt istekleri.
        other = socket.socket()
        self.addCleanup(other.close)
        other.bind(('127.0.0.1', 0))
        elsewhere = f'http://127.0.0.1:{other.getsockname()[1]}'
        for path in ('/', '/favicon.ico', '/beacon', '/api/usage', app.rstrip('/'), '/s/'):
            request = urllib.request.Request(elsewhere + path)
            jar.add_cookie_header(request)
            self.assertIsNone(request.get_header('Cookie'), path)

        # Panelin kendisi oturumu kendi yolunda tanır ve çalışır.
        status, _, page = self.open(browser, origin + app)
        self.assertEqual(status, 200)
        self.assertIn(b'panel-csrf', page)
        status, _, body = self.open(browser, origin + app + 'api/usage?gun=0&yenile=1')
        self.assertEqual(status, 200)
        self.assertIn(USAGE_MARK, body)

    def test_a_copied_cookie_outside_the_app_path_opens_nothing(self):
        server = self.start()
        _, browser = self.browser()
        status, headers, _ = self.open(browser, f'http://127.0.0.1:{server.port}/?token=' + server.launch_token)
        self.assertEqual(status, 303)
        name, value = headers['Set-Cookie'].split(';')[0].split('=', 1)
        cookie = {'Cookie': f'{name}={value}'}
        status, page = self.request(server.port, 'GET', '/', cookie)
        self.assertEqual(status, 401)
        self.assertNotIn(b'panel-csrf', page)
        for path in ('/api/durum', '/api/usage?gun=0', '/api/jev', '/api/oturum?id=s1'):
            status, body = self.request(server.port, 'GET', path, cookie)
            self.assertEqual(status, 401, path)
            self.assertNotIn(USAGE_MARK, body)
        status, _ = self.request(server.port, 'POST', '/api/kapat', {
            **cookie, 'Origin': f'http://127.0.0.1:{server.port}', 'Content-Type': 'application/json',
            'Content-Length': '2'}, b'{}')
        self.assertEqual(status, 401)
        self.assertTrue(panel.alive({'port': server.port, 'token': server.token}))


class SlowClientTest(Base):
    def setUp(self):
        super().setUp()
        # Paketin kendi varsayılanı bir zaman aşımıdır; testi hızlandırmak için yalnız kısaltılır.
        shipped = panel.PanelHandler.timeout
        self.assertTrue(isinstance(shipped, (int, float)) and 0 < shipped <= 30, shipped)
        patcher = mock.patch.object(panel.PanelHandler, 'timeout', 1)
        patcher.start()
        self.addCleanup(patcher.stop)

    def connect(self, port, payload=b''):
        sock = socket.create_connection(('127.0.0.1', port), timeout=20)
        self.addCleanup(sock.close)
        if payload:
            sock.sendall(payload)
        return sock

    def closed_by_server(self, sock, within):
        sock.settimeout(within)
        try:
            while True:
                data = sock.recv(4096)
                if not data:
                    return True
        except (ConnectionError, OSError) as error:
            return not isinstance(error, (socket.timeout, TimeoutError))

    def test_idle_and_half_sent_connections_are_dropped_and_the_owner_still_gets_in(self):
        server = self.start()
        held = [self.connect(server.port) for _ in range(10)]
        held.append(self.connect(server.port, b'GET /api/durum HTTP/1.1\r\nHost: 127.0.0.1\r\n'))
        held.append(self.connect(server.port, (f'POST /api/kapat HTTP/1.1\r\nHost: 127.0.0.1:{server.port}\r\n'
                                               'Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{"a"')
                                 .encode()))
        for index, sock in enumerate(held):
            self.assertTrue(self.closed_by_server(sock, 15), index)
        status, _ = self.request(server.port, 'GET', '/api/durum',
                                 {'Authorization': 'Bearer ' + server.token})
        self.assertEqual(status, 200)

    def test_connections_beyond_the_cap_are_turned_away_at_once(self):
        server = self.start()
        held = [self.connect(server.port) for _ in range(panel.MAX_CONNECTIONS)]
        extra = self.connect(server.port)
        started = time.monotonic()
        self.assertTrue(self.closed_by_server(extra, 15))
        self.assertLess(time.monotonic() - started, 0.9)  # zaman aşımından önce, sıra beklemeden
        for sock in held:
            self.assertTrue(self.closed_by_server(sock, 15))
        status, _ = self.request(server.port, 'GET', '/api/durum',
                                 {'Authorization': 'Bearer ' + server.token})
        self.assertEqual(status, 200)

    def test_a_port_in_use_is_never_shared(self):
        # Windows'ta SO_REUSEADDR, dinlenen bir portu ikinci bir sunucuya da açardı (#2829).
        with socket.socket() as other:
            other.bind(('127.0.0.1', 0))
            other.listen()
            with self.assertRaises(panel.PanelError):
                panel.bind(self.core, other.getsockname()[1]).server_close()

    def test_a_reset_connection_is_not_reported_as_a_server_error(self):
        server = self.start()
        with mock.patch.object(server, 'handle_error') as handle_error:
            sock = self.connect(server.port, b'GET /api/durum HTTP/1.1\r\n')
            # Winsock linger iki short, POSIX iki int kullanır.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('hh' if sys.platform == 'win32' else 'ii', 1, 0))
            sock.close()
            status, _ = self.request(server.port, 'GET', '/api/durum',
                                     {'Authorization': 'Bearer ' + server.token})
            self.assertEqual(status, 200)
            time.sleep(1.5)
        handle_error.assert_not_called()


if __name__ == '__main__':
    unittest.main()
