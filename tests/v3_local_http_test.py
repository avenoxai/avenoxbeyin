"""Synthetic client contracts shared by the local HTTP services."""
import http.client
import http.cookiejar
import io
import json
from pathlib import Path
import socketserver
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_ingest_server as ingest
import beyin_v3_web as web


class LocalHTTPTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def start(self, server):
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}'

    def test_browser_preconnections_start_no_workers_until_used(self):
        accepted = threading.Event()
        clients = []

        class Page(web.WebServer):
            count = 0

            def process_request(self, sock, address):
                super().process_request(sock, address)
                self.count += 1
                if self.count == 6:
                    accepted.set()

        server = Page(0, None)
        self.start(server)
        mixin = socketserver.ThreadingMixIn
        with patch.object(mixin, 'process_request', autospec=True, side_effect=mixin.process_request) as dispatch:
            for _ in range(6):
                client = http.client.HTTPConnection(web.HOST, server.port, timeout=5)
                self.addCleanup(client.close)
                client.connect()
                clients.append(client)
            self.assertTrue(accepted.wait(5))
            idle = dispatch.call_count
            clients[0].request('GET', '/app.css')
            with clients[0].getresponse() as response:
                self.assertEqual(response.read(), web.ui.APP_CSS.encode())
            self.assertEqual((idle, dispatch.call_count), (0, 1))

    def test_cookie_jar_keeps_the_session_on_the_app_path(self):
        server = web.WebServer(0, SimpleNamespace(state=self.root))
        base = self.start(server)
        jar = http.cookiejar.CookieJar()
        browser = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))
        with browser.open(base + '/?token=' + server.launch_token, timeout=5) as page:
            self.assertIn(b'beyin-csrf', page.read())
            app = page.geturl()

        def sends_cookie(url):
            request = urllib.request.Request(url)
            jar.add_cookie_header(request)
            return request.has_header('Cookie')

        self.assertTrue(sends_cookie(app + 'api/durum'))
        self.assertEqual(sum(sends_cookie(base + asset) for asset in web.STATIC), 0)
        self.assertFalse(sends_cookie(base + '/'))
        self.assertFalse(sends_cookie(base + '/api/durum'))

    def test_a_tab_from_an_earlier_start_gets_the_login_page(self):
        server = web.WebServer(0, SimpleNamespace(state=self.root))
        self.start(server)
        cookie = {'Cookie': f'beyin_web_{server.port}={server.new_session()}'}
        for path, status, kind in [(server.app_path, 200, 'text/html'), ('/s/earlier-start/', 401, 'text/html'),
                                   ('/s/earlier-start/api/durum', 401, 'application/json'),
                                   (server.app_path + 'yok', 404, 'application/json')]:
            with self.subTest(path=path):
                client = http.client.HTTPConnection(web.HOST, server.port, timeout=5)
                self.addCleanup(client.close)
                client.request('GET', path, headers=cookie)
                with client.getresponse() as response:
                    response.read()
                    self.assertEqual((response.status, response.headers.get_content_type()), (status, kind))

    def test_capture_receipt_and_health_are_typed_and_not_cached(self):
        server = ingest.create_server(self.root, port=0, token='synthetic')
        self.start(server)
        # Cross the selector's buffer boundary, preserving every byte of the note.
        note = ('Öğle\n' * 20000 + 'İzmir').encode()
        for method, path, body, status in [('GET', '/health', None, 200), ('POST', '/yakala', note, 201)]:
            with self.subTest(path=path):
                client = http.client.HTTPConnection(web.HOST, server.server_port, timeout=5)
                self.addCleanup(client.close)
                client.request(method, path, body, {'Authorization': 'Bearer synthetic', 'Content-Type': 'text/plain'})
                with client.getresponse() as response:
                    self.assertEqual(response.status, status)
                    result = json.load(response)
                    if body:
                        self.assertTrue((self.root / result['file']).read_bytes().endswith(body + b'\n'))
                    self.assertEqual(response.headers.get_content_type(), 'application/json')
                    self.assertEqual(response.headers.get('Cache-Control'), 'no-store')
                    self.assertEqual(response.headers.get('X-Content-Type-Options'), 'nosniff')

    def test_one_byte_count_before_either_handler_reads(self):
        for handler in (web.Handler, ingest.IngestHandler):
            for extra in (None, 'Content-Length', 'Transfer-Encoding'):
                with self.subTest(handler=handler.__name__, extra=extra):
                    request = object.__new__(handler)
                    request.headers = http.client.HTTPMessage()
                    request.headers['Content-Length'] = '02'
                    request.rfile = io.BytesIO('ğ'.encode())
                    if extra is None:
                        self.assertEqual(request.read_body(2), 'ğ'.encode())
                    else:
                        request.headers[extra] = '2' if extra == 'Content-Length' else 'identity'
                        with self.assertRaisesRegex(ValueError, 'Invalid Content-Length'):
                            request.read_body(2)
                        self.assertEqual(request.rfile.tell(), 0)
