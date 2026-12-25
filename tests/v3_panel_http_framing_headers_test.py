import http.client
import importlib.util
from pathlib import Path
import socket
import tempfile
import threading
import unittest


def _load_panel():
    path = Path(__file__).resolve().parent.parent / 'extras' / 'kullanim-paneli' / 'panel.py'
    spec = importlib.util.spec_from_file_location('panel_under_test', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _raw_request(port, raw_bytes):
    with socket.create_connection(('127.0.0.1', port), timeout=5) as sock:
        sock.sendall(raw_bytes)
        sock.shutdown(socket.SHUT_WR)
        chunks = []
        while True:
            data = sock.recv(4096)
            if not data:
                break
            chunks.append(data)
    return b''.join(chunks)


def _status_code(raw_response):
    head = raw_response.split(b'\r\n', 1)[0].decode('ascii', 'replace')
    parts = head.split()
    return int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0


class PanelHttpFramingHeadersTest(unittest.TestCase):
    def setUp(self):
        self.panel = _load_panel()
        self.tmp = tempfile.TemporaryDirectory(prefix='panel-framing-')
        state = Path(self.tmp.name) / 'state'
        state.mkdir()
        core = self.panel.PanelCore(state)
        self.server = self.panel.PanelServer(0, core)
        self.port = self.server.port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def _open_session(self):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.request('GET', f'/?token={self.server.launch_token}',
                         headers={'Host': f'127.0.0.1:{self.port}'})
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 303)
            cookie = resp.getheader('Set-Cookie').split(';', 1)[0]
            csrf = next(iter(self.server.sessions.values()))
            return cookie, csrf
        finally:
            conn.close()

    def test_duplicate_origin_header_rejected(self):
        cookie, csrf = self._open_session()
        raw = (
            f'POST {self.server.app_path}api/etkinlik HTTP/1.1\r\n'
            f'Host: 127.0.0.1:{self.port}\r\n'
            f'Origin: http://127.0.0.1:{self.port}\r\n'
            'Origin: https://evil.example\r\n'
            f'Cookie: {cookie}\r\n'
            f'X-Panel-CSRF: {csrf}\r\n'
            'Content-Type: application/json\r\n'
            'Content-Length: 2\r\n'
            'Connection: close\r\n'
            '\r\n'
            '{}'
        ).encode('ascii')
        self.assertEqual(_status_code(_raw_request(self.port, raw)), 403)

    def test_duplicate_sec_fetch_site_rejected(self):
        raw = (
            'GET /panel.js HTTP/1.1\r\n'
            f'Host: 127.0.0.1:{self.port}\r\n'
            'Sec-Fetch-Site: same-origin\r\n'
            'Sec-Fetch-Site: cross-site\r\n'
            'Connection: close\r\n'
            '\r\n'
        ).encode('ascii')
        self.assertEqual(_status_code(_raw_request(self.port, raw)), 403)

    def test_duplicate_content_length_rejected(self):
        cookie, csrf = self._open_session()
        raw = (
            f'POST {self.server.app_path}api/etkinlik HTTP/1.1\r\n'
            f'Host: 127.0.0.1:{self.port}\r\n'
            f'Origin: http://127.0.0.1:{self.port}\r\n'
            f'Cookie: {cookie}\r\n'
            f'X-Panel-CSRF: {csrf}\r\n'
            'Content-Type: application/json\r\n'
            'Content-Length: 2\r\n'
            'Content-Length: 10\r\n'
            'Connection: close\r\n'
            '\r\n'
            '{}12345678'
        ).encode('ascii')
        self.assertEqual(_status_code(_raw_request(self.port, raw)), 400)

    def test_duplicate_bearer_header_rejected(self):
        raw = (
            'POST /api/ac HTTP/1.1\r\n'
            f'Host: 127.0.0.1:{self.port}\r\n'
            f'Authorization: Bearer {self.server.token}\r\n'
            'Authorization: Bearer invalid\r\n'
            'Content-Type: application/json\r\n'
            'Content-Length: 2\r\n'
            'Connection: close\r\n'
            '\r\n'
            '{}'
        ).encode('ascii')
        self.assertEqual(_status_code(_raw_request(self.port, raw)), 401)

    def test_duplicate_csrf_header_rejected(self):
        cookie, csrf = self._open_session()
        raw = (
            f'POST {self.server.app_path}api/etkinlik HTTP/1.1\r\n'
            f'Host: 127.0.0.1:{self.port}\r\n'
            f'Origin: http://127.0.0.1:{self.port}\r\n'
            f'Cookie: {cookie}\r\n'
            f'X-Panel-CSRF: {csrf}\r\n'
            'X-Panel-CSRF: invalid\r\n'
            'Content-Type: application/json\r\n'
            'Content-Length: 2\r\n'
            'Connection: close\r\n'
            '\r\n'
            '{}'
        ).encode('ascii')
        self.assertEqual(_status_code(_raw_request(self.port, raw)), 403)

    def test_unicode_content_length_rejected(self):
        cookie, csrf = self._open_session()
        raw = (
            f'POST {self.server.app_path}api/etkinlik HTTP/1.1\r\n'
            f'Host: 127.0.0.1:{self.port}\r\n'
            f'Origin: http://127.0.0.1:{self.port}\r\n'
            f'Cookie: {cookie}\r\n'
            f'X-Panel-CSRF: {csrf}\r\n'
            'Content-Type: application/json\r\n'
            'Content-Length: \u0662\r\n'
            'Connection: close\r\n'
            '\r\n'
            '{}'
        ).encode('utf-8')
        self.assertEqual(_status_code(_raw_request(self.port, raw)), 400)

    def test_post_rejects_bad_host_before_reading_oversized_body(self):
        raw = (
            'POST /api/etkinlik HTTP/1.1\r\n'
            'Host: evil.example\r\n'
            'Content-Type: application/json\r\n'
            'Content-Length: 999999\r\n'
            'Connection: close\r\n'
            '\r\n'
        ).encode('ascii')
        self.assertEqual(_status_code(_raw_request(self.port, raw)), 403)

    def test_valid_session_post_still_works(self):
        cookie, csrf = self._open_session()
        raw = (
            f'POST {self.server.app_path}api/etkinlik HTTP/1.1\r\n'
            f'Host: 127.0.0.1:{self.port}\r\n'
            f'Origin: http://127.0.0.1:{self.port}\r\n'
            f'Cookie: {cookie}\r\n'
            f'X-Panel-CSRF: {csrf}\r\n'
            'Content-Type: application/json\r\n'
            'Content-Length: 2\r\n'
            'Connection: close\r\n'
            '\r\n'
            '{}'
        ).encode('ascii')
        self.assertEqual(_status_code(_raw_request(self.port, raw)), 200)


if __name__ == '__main__':
    unittest.main()
