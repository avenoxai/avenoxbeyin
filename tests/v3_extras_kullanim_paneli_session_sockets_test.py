import http.client
import http.cookiejar
import json
import re
import socket
import struct
import sys
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request

from v3_extras_kullanim_paneli_test import PanelCase, MESSAGE_CANARY, panel

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

class ServerCase(PanelCase):
    USAGE_MARK = b'"session": "s1"'

    def setUp(self):
        super().setUp()
        self.write_session()
        self.core = panel.PanelCore(self.state, projects_dir=self.projects)

    def start(self):
        with mock.patch('socket.getfqdn', side_effect=AssertionError('unnecessary reverse DNS')):
            server = panel.PanelServer(0, self.core)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(timeout=10)))
        self.port, self.origin = server.port, f'http://127.0.0.1:{server.port}'
        return server

    def request(self, method, path, body=None, **headers):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=20)
        try:
            headers = {name.replace('_', '-'): value for name, value in headers.items()}
            conn.request(method, path, body=body, headers={'Host': f'127.0.0.1:{self.port}', **headers})
            response = conn.getresponse()
            return response, response.read()
        finally:
            conn.close()

    def assert_owner_gets_in(self, server):
        response, _ = self.request('GET', '/api/durum', Authorization='Bearer ' + server.token)
        self.assertEqual(response.status, 200)

class ServerSecurityTest(ServerCase):
    def test_server_auth_security_headers_and_endpoints(self):
        server = self.start()
        for path in ('/', '/api/durum', '/api/usage', '/api/jev', '/api/oturum?id=s1'):
            self.assertEqual(self.request('GET', path)[0].status, 401, path)
        for headers in ({'Host': 'evil.example:80'}, {'Origin': 'http://evil.example'},
                        {'Sec_Fetch_Site': 'cross-site'}):
            self.assertEqual(self.request('GET', '/', **headers)[0].status, 403, headers)

        login = '/?token=' + server.new_launch_token()
        response, _ = self.request('GET', login)
        app = server.app_path
        self.assertEqual((response.status, response.getheader('Location')), (303, app))
        for part in ('HttpOnly', 'SameSite=Strict', 'Path=' + app):
            self.assertIn(part, response.getheader('Set-Cookie'))
        cookie = response.getheader('Set-Cookie').split(';')[0]
        self.assertEqual(self.request('GET', login)[0].status, 401)

        response, page = self.request('GET', app, Cookie=cookie)
        self.assertEqual(response.status, 200)
        self.assertIn("script-src 'self'", response.getheader('Content-Security-Policy'))
        self.assertEqual((response.getheader('X-Content-Type-Options'), response.getheader('X-Frame-Options')),
                         ('nosniff', 'DENY'))
        csrf = re.search(rb'name="panel-csrf" content="([^"]+)"', page).group(1).decode()
        for path in ('/panel.css', '/panel.js'):
            response, body = self.request('GET', path)
            self.assertEqual((response.status, bool(body)), (200, True), path)

        answers = {}
        for path in ('api/usage?gun=0', 'api/jev', 'api/oturum?id=s1'):
            response, raw = self.request('GET', app + path, Cookie=cookie)
            self.assertEqual(response.status, 200, path)
            self.assertNotIn(MESSAGE_CANARY.encode(), raw)
            answers[path] = json.loads(raw)
        total, calls = answers['api/usage?gun=0']['toplam'], answers['api/jev']
        self.assertEqual((total['inp'], total['out']), (42, 18))
        self.assertEqual((calls['cagri'], calls['hata_kodlari']), (1, [{'kod': 'rate_limit', 'adet': 1}]))

        for token, status in (('yanlis', 403), (csrf, 200)):
            response, _ = self.request('POST', app + 'api/etkinlik', b'{}', Cookie=cookie, Origin=self.origin,
                                       Content_Type='application/json', X_Panel_CSRF=token)
            self.assertEqual(response.status, status)

    def browser(self):
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), _NoRedirect())

        def visit(url):
            try:
                with opener.open(url, timeout=20) as response:
                    return response.status, response.headers, response.read()
            except urllib.error.HTTPError as error:
                return error.code, error.headers, error.read()
        return jar, visit

    def test_other_local_ports_never_receive_the_session_cookie(self):
        server = self.start()
        jar, visit = self.browser()
        status, headers, _ = visit(self.origin + '/?token=' + server.launch_token)
        app = headers['Location']
        self.assertEqual((status, len(jar)), (303, 1))
        self.assertTrue(app.startswith('/') and app != '/', app)
        # Aynı bilgisayarda başka bir porttan yayın yapan bir sunucunun sayfası ve alt istekleri.
        other = socket.socket()
        self.addCleanup(other.close)
        other.bind(('127.0.0.1', 0))
        for path in ('/', '/favicon.ico', '/beacon', '/api/usage', app.rstrip('/'), '/s/'):
            request = urllib.request.Request(f'http://127.0.0.1:{other.getsockname()[1]}{path}')
            jar.add_cookie_header(request)
            self.assertIsNone(request.get_header('Cookie'), path)
        for path, mark in (('', b'panel-csrf'), ('api/usage?gun=0&yenile=1', self.USAGE_MARK)):
            status, _, body = visit(self.origin + app + path)
            self.assertEqual(status, 200)
            self.assertIn(mark, body)

    def test_a_copied_cookie_outside_the_app_path_opens_nothing(self):
        server = self.start()
        headers = self.browser()[1](self.origin + '/?token=' + server.launch_token)[1]
        cookie = headers['Set-Cookie'].split(';')[0]
        for path in ('/', '/api/durum', '/api/usage?gun=0', '/api/jev', '/api/oturum?id=s1'):
            response, body = self.request('GET', path, Cookie=cookie)
            self.assertEqual(response.status, 401, path)
            self.assertNotIn(b'panel-csrf', body)
            self.assertNotIn(self.USAGE_MARK, body)
        response, _ = self.request('POST', '/api/kapat', b'{}', Cookie=cookie, Origin=self.origin,
                                   Content_Type='application/json')
        self.assertEqual(response.status, 401)
        self.assertTrue(panel.alive({'port': server.port, 'token': server.token}))

    def test_a_port_in_use_is_never_shared(self):
        # Windows'ta SO_REUSEADDR, dinlenen bir portu ikinci bir sunucuya da açardı (#2829).
        with socket.socket() as other:
            other.bind(('127.0.0.1', 0))
            other.listen()
            with self.assertRaises(panel.PanelError):
                panel.bind(self.core, other.getsockname()[1]).server_close()

    def test_concurrent_launch_token_is_consumed_at_most_once(self):
        server = self.start()
        token = server.new_launch_token()
        barrier = threading.Barrier(2)
        real_compare = panel.hmac.compare_digest

        def slow_compare(a, b):
            try:
                barrier.wait(timeout=0.3)
            except threading.BrokenBarrierError:
                pass
            return real_compare(a, b)

        results = []

        def hit():
            results.append(self.request('GET', '/?token=' + token)[0].status)

        with mock.patch.object(panel.hmac, 'compare_digest', side_effect=slow_compare):
            threads = [threading.Thread(target=hit), threading.Thread(target=hit)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
        self.assertEqual(sorted(results), [303, 401])
        self.assertEqual(len(server.sessions), 1)
        self.assertIsNone(server.launch_token)

class SlowClientTest(ServerCase):
    def setUp(self):
        super().setUp()
        # Paketin kendi varsayılanı bir zaman aşımıdır; testi hızlandırmak için yalnız kısaltılır.
        shipped = panel.PanelHandler.timeout
        self.assertTrue(isinstance(shipped, (int, float)) and 0 < shipped <= 30, shipped)
        self.enterContext(mock.patch.object(panel.PanelHandler, 'timeout', 0.5))

    def connect(self, payload=''):
        sock = socket.create_connection(('127.0.0.1', self.port), timeout=20)
        self.addCleanup(sock.close)
        sock.sendall(payload.encode())
        return sock

    def closed_by_server(self, sock):
        sock.settimeout(15)
        try:
            while sock.recv(4096):
                pass
        except TimeoutError:
            return False
        except OSError:
            pass
        return True

    def test_idle_connections_are_dropped_and_those_beyond_the_cap_turned_away_at_once(self):
        server = self.start()
        held = [self.connect('GET /api/durum HTTP/1.1\r\nHost: 127.0.0.1\r\n'),
                self.connect(f'POST /api/kapat HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n'
                             'Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{"a"')]
        held += [self.connect() for _ in range(panel.MAX_CONNECTIONS - len(held))]
        extra = self.connect()
        started = time.monotonic()
        self.assertTrue(self.closed_by_server(extra))
        self.assertLess(time.monotonic() - started, 0.9)  # zaman aşımından önce, sıra beklemeden
        for index, sock in enumerate(held):
            self.assertTrue(self.closed_by_server(sock), index)
        self.assert_owner_gets_in(server)

    def test_a_reset_connection_is_not_reported_as_a_server_error(self):
        server = self.start()
        finished, shutdown_request = threading.Semaphore(0), server.shutdown_request

        def finish(sock):
            shutdown_request(sock)
            finished.release()

        with mock.patch.object(server, 'handle_error') as handle_error, \
                mock.patch.object(server, 'shutdown_request', finish):
            sock = self.connect('GET /api/durum HTTP/1.1\r\n')
            # Winsock linger iki short, POSIX iki int kullanır.
            linger = struct.pack('hh' if sys.platform == 'win32' else 'ii', 1, 0)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            sock.close()
            self.assert_owner_gets_in(server)
            for _ in range(2):  # iki bağlantı da bitsin; hata bitişten önce bildirilirdi
                self.assertTrue(finished.acquire(timeout=20))
        handle_error.assert_not_called()

if __name__ == "__main__":
    unittest.main()
