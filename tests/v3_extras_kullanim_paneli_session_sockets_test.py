"""CookieJar models the browser's shared cookies across loopback ports."""
import http.cookiejar
import socket
import struct
import sys
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request

from v3_kullanim_paneli_helpers import ServerCase, panel

USAGE_MARK = b'"session": "s1"'


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class SessionCookieScopeTest(ServerCase):
    def login(self, server):
        jar = http.cookiejar.CookieJar()
        browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), _NoRedirect())
        origin = f'http://127.0.0.1:{server.port}'
        with self.assertRaises(urllib.error.HTTPError) as result:
            browser.open(origin + '/?token=' + server.launch_token, timeout=20)
        with result.exception as redirect:
            self.assertEqual(redirect.code, 303)
            self.assertEqual(len(jar), 1)
            self.assertEqual(redirect.headers['Location'], server.app_path)
        return origin, browser, jar

    def test_other_local_ports_never_receive_the_session_cookie(self):
        server = self.start()
        origin, browser, jar = self.login(server)
        app = server.app_path
        self.assertTrue(app.startswith('/') and app != '/')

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
        for path, marker in (('', b'panel-csrf'), ('api/usage?gun=0&yenile=1', USAGE_MARK)):
            with browser.open(origin + app + path, timeout=20) as response:
                self.assertEqual(response.status, 200)
                self.assertIn(marker, response.read())

    def test_a_copied_cookie_outside_the_app_path_opens_nothing(self):
        server = self.start()
        origin, _, jar = self.login(server)
        entry, = jar
        cookie = {'Cookie': f'{entry.name}={entry.value}'}
        _, page = self.request(server, '/', 401, cookie)
        self.assertNotIn(b'panel-csrf', page)
        for path in ('/api/durum', '/api/usage?gun=0', '/api/jev', '/api/oturum?id=s1'):
            _, body = self.request(server, path, 401, cookie)
            self.assertNotIn(USAGE_MARK, body)
        headers = {**cookie, 'Origin': origin, 'Content-Type': 'application/json'}
        self.request(server, '/api/kapat', 401, headers, b'{}')
        self.assertTrue(panel.alive({'port': server.port, 'token': server.token}))


class SlowClientTest(ServerCase):
    def setUp(self):
        super().setUp()
        # Paketin kendi varsayılanı bir zaman aşımıdır; testi hızlandırmak için yalnız kısaltılır.
        shipped = panel.PanelHandler.timeout
        self.assertTrue(isinstance(shipped, (int, float)) and 0 < shipped <= 30, shipped)
        self.enterContext(mock.patch.object(panel.PanelHandler, 'timeout', 1))

    def check_owner(self, server):
        self.request(server, '/api/durum', headers={'Authorization': 'Bearer ' + server.token})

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
        self.check_owner(server)

    def test_connections_beyond_the_cap_are_turned_away_at_once(self):
        server = self.start()
        held = [self.connect(server.port) for _ in range(panel.MAX_CONNECTIONS)]
        extra = self.connect(server.port)
        started = time.monotonic()
        self.assertTrue(self.closed_by_server(extra, 15))
        self.assertLess(time.monotonic() - started, 0.9)  # zaman aşımından önce, sıra beklemeden
        for sock in held:
            self.assertTrue(self.closed_by_server(sock, 15))
        self.check_owner(server)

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
            self.check_owner(server)
            time.sleep(1.5)
        handle_error.assert_not_called()


if __name__ == '__main__':
    unittest.main()
