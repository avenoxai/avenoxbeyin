"""HTTP header ambiguity and request-smuggling checks for beyin_v3_web.Handler."""
import http.client
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_web as web


class _FakeCore:
    def __init__(self, vault):
        self.vault = Path(vault)
        self.state = Path(vault).parent / 'state'
        self.state.mkdir(parents=True, exist_ok=True)
        self.created = []

    def version(self):
        return '3.38.0'

    def runtime_changed(self):
        return False

    def create_task(self, data):
        self.created.append(data)
        return {'durum': 'olusturuldu', 'gorev': {'id': 't1', 'baslik': data.get('baslik', '')}}

    def doctor(self):
        return {'durum': 'observed_metadata'}

    def set_status(self, data):
        return {'durum': 'guncellendi', 'gorev': data}


def _raw_request(port, method, path, header_lines, body=b''):
    raw = (f'{method} {path} HTTP/1.1\r\n'
           + ''.join(f'{k}: {v}\r\n' for k, v in header_lines)
           + 'Connection: close\r\n\r\n').encode('latin-1') + body
    with socket.create_connection(('127.0.0.1', port), timeout=3) as sock:
        sock.settimeout(3)
        sock.sendall(raw)
        chunks = []
        while True:
            data = sock.recv(4096)
            if not data:
                break
            chunks.append(data)
    head, _, _ = b''.join(chunks).partition(b'\r\n\r\n')
    status_line = head.split(b'\r\n', 1)[0].decode('latin-1')
    return int(status_line.split(' ')[1])


class WebHeaderAmbiguityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self.tmp.name) / 'vault'
        self.vault.mkdir()
        self.core = _FakeCore(self.vault)
        self.server = web.WebServer(0, self.core, read_only=False, token='test-bearer-token-1234567890')
        self.port = self.server.port
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        self.thread.start()
        self.cookie = self.server.new_session()
        self.csrf = self.server.sessions[self.cookie]
        self.host = f'127.0.0.1:{self.port}'
        self.origin = f'http://{self.host}'
        self.cookie_hdr = f'beyin_web_{self.port}={self.cookie}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def _base_post_headers(self, body):
        return [
            ('Host', self.host),
            ('Cookie', self.cookie_hdr),
            ('Content-Type', 'application/json'),
            ('X-Beyin-CSRF', self.csrf),
            ('Content-Length', str(len(body))),
        ]

    def test_duplicate_origin_rejected(self):
        body = json.dumps({'baslik': 'x', 'sorumlu': 'a'}).encode('utf-8')
        headers = self._base_post_headers(body) + [
            ('Origin', self.origin),
            ('Origin', 'https://evil.example'),
        ]
        self.assertEqual(_raw_request(self.port, 'POST', '/api/gorev', headers, body), 403)
        self.assertEqual(self.core.created, [])

    def test_duplicate_sec_fetch_site_rejected_on_get(self):
        headers = [
            ('Host', self.host),
            ('Cookie', self.cookie_hdr),
            ('Sec-Fetch-Site', 'same-origin'),
            ('Sec-Fetch-Site', 'cross-site'),
        ]
        self.assertEqual(_raw_request(self.port, 'GET', '/api/durum', headers), 403)

    def test_duplicate_content_length_rejected(self):
        body = b'{}'
        headers = [
            ('Host', self.host),
            ('Cookie', self.cookie_hdr),
            ('Origin', self.origin),
            ('Content-Type', 'application/json'),
            ('X-Beyin-CSRF', self.csrf),
            ('Content-Length', '2'),
            ('Content-Length', '2'),
        ]
        self.assertEqual(_raw_request(self.port, 'POST', '/api/etkinlik', headers, body), 400)

    def test_empty_transfer_encoding_rejected(self):
        body = b'{}'
        headers = [
            ('Host', self.host),
            ('Cookie', self.cookie_hdr),
            ('Origin', self.origin),
            ('Content-Type', 'application/json'),
            ('X-Beyin-CSRF', self.csrf),
            ('Transfer-Encoding', ''),
            ('Content-Length', '2'),
        ]
        self.assertEqual(_raw_request(self.port, 'POST', '/api/etkinlik', headers, body), 400)

    def test_duplicate_authorization_bearer_rejected(self):
        headers = [
            ('Host', self.host),
            ('Authorization', f'Bearer {self.server.token}'),
            ('Authorization', 'Bearer wrong-token'),
        ]
        self.assertEqual(_raw_request(self.port, 'GET', '/api/durum', headers), 401)

    def test_duplicate_csrf_and_content_type_rejected(self):
        body = b'{}'
        headers_csrf = [
            ('Host', self.host),
            ('Cookie', self.cookie_hdr),
            ('Origin', self.origin),
            ('Content-Type', 'application/json'),
            ('X-Beyin-CSRF', self.csrf),
            ('X-Beyin-CSRF', 'forged'),
            ('Content-Length', '2'),
        ]
        self.assertEqual(_raw_request(self.port, 'POST', '/api/etkinlik', headers_csrf, body), 403)
        headers_ct = [
            ('Host', self.host),
            ('Cookie', self.cookie_hdr),
            ('Origin', self.origin),
            ('Content-Type', 'application/json'),
            ('Content-Type', 'text/plain'),
            ('X-Beyin-CSRF', self.csrf),
            ('Content-Length', '2'),
        ]
        self.assertEqual(_raw_request(self.port, 'POST', '/api/etkinlik', headers_ct, body), 415)

    def test_duplicate_launch_fetch_headers_not_exempt(self):
        headers = [
            ('Host', self.host),
            ('Sec-Fetch-Site', 'cross-site'),
            ('Sec-Fetch-Mode', 'navigate'),
            ('Sec-Fetch-Mode', 'cors'),
            ('Sec-Fetch-Dest', 'document'),
        ]
        self.assertEqual(_raw_request(self.port, 'GET', f'/?token={self.server.launch_token}', headers), 403)
        # Single valid launch navigation must still succeed.
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        try:
            conn.request('GET', f'/?token={self.server.launch_token}', headers={
                'Host': self.host,
                'Sec-Fetch-Site': 'cross-site',
                'Sec-Fetch-Mode': 'navigate',
                'Sec-Fetch-Dest': 'document',
            })
            self.assertEqual(conn.getresponse().status, 200)
        finally:
            conn.close()


if __name__ == '__main__':
    unittest.main()
