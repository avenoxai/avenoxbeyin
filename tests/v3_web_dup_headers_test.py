"""Duplicate Origin and Sec-Fetch-* headers must not bypass beyin_v3_web guards.

All values are synthetic.
"""
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_web as web  # noqa: E402


class _DummyCore:
    def __init__(self, vault, state):
        self.vault = vault
        self.state = state

    def version(self):
        return 'test'

    def runtime_changed(self):
        return False

    doctor = tasks = search = record = receipts = memory = inventory = None
    usage_panel = inventory_preview = inventory_links = review = None


class WebDuplicateHeadersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        vault, state = root / 'kasa-ornek', root / 'state-ornek'
        vault.mkdir()
        state.mkdir()
        self.server = web.WebServer(0, _DummyCore(vault, state), read_only=False)
        self.port = self.server.port
        self.cookie = self.server.new_session()
        self.csrf = self.server.sessions[self.cookie]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def _raw_request(self, method, path, headers, body=b''):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in headers:
                conn.putheader(name, value)
            if body:
                conn.putheader('Content-Length', str(len(body)))
            conn.endheaders(body if body else None)
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def _base_headers(self):
        return [
            ('Host', f'127.0.0.1:{self.port}'),
            ('Cookie', f'beyin_web_{self.port}={self.cookie}'),
        ]

    def test_duplicate_origin_rejected_on_get_and_post(self):
        good = f'http://127.0.0.1:{self.port}'
        status, _ = self._raw_request('GET', '/api/durum', self._base_headers() + [
            ('Origin', good),
            ('Origin', 'https://evil.example'),
        ])
        self.assertEqual(status, 403)

        payload = json.dumps({}).encode('utf-8')
        status, _ = self._raw_request('POST', '/api/etkinlik', self._base_headers() + [
            ('Origin', good),
            ('Origin', 'https://evil.example'),
            ('Content-Type', 'application/json'),
            ('X-Beyin-CSRF', self.csrf),
        ], payload)
        self.assertEqual(status, 403)

    def test_duplicate_sec_fetch_site_rejected_on_get_and_post(self):
        good = f'http://127.0.0.1:{self.port}'
        status, _ = self._raw_request('GET', '/api/durum', self._base_headers() + [
            ('Sec-Fetch-Site', 'same-origin'),
            ('Sec-Fetch-Site', 'cross-site'),
        ])
        self.assertEqual(status, 403)

        payload = json.dumps({}).encode('utf-8')
        status, _ = self._raw_request('POST', '/api/etkinlik', self._base_headers() + [
            ('Origin', good),
            ('Sec-Fetch-Site', 'same-origin'),
            ('Sec-Fetch-Site', 'cross-site'),
            ('Content-Type', 'application/json'),
            ('X-Beyin-CSRF', self.csrf),
        ], payload)
        self.assertEqual(status, 403)

    def test_duplicate_sec_fetch_mode_or_dest_blocks_launch_bypass(self):
        token = self.server.launch_token
        status, _ = self._raw_request('GET', f'/?token={token}', [
            ('Host', f'127.0.0.1:{self.port}'),
            ('Sec-Fetch-Site', 'cross-site'),
            ('Sec-Fetch-Mode', 'navigate'),
            ('Sec-Fetch-Mode', 'cors'),
            ('Sec-Fetch-Dest', 'document'),
        ])
        self.assertEqual(status, 403)
        self.assertEqual(self.server.launch_token, token)

        status, _ = self._raw_request('GET', f'/?token={token}', [
            ('Host', f'127.0.0.1:{self.port}'),
            ('Sec-Fetch-Site', 'cross-site'),
            ('Sec-Fetch-Mode', 'navigate'),
            ('Sec-Fetch-Dest', 'document'),
            ('Sec-Fetch-Dest', 'image'),
        ])
        self.assertEqual(status, 403)
        self.assertEqual(self.server.launch_token, token)

    def test_single_valid_origin_and_sec_fetch_site_allowed(self):
        good = f'http://127.0.0.1:{self.port}'
        status, _ = self._raw_request('GET', '/api/durum', self._base_headers() + [
            ('Origin', good),
            ('Sec-Fetch-Site', 'same-origin'),
        ])
        self.assertEqual(status, 200)

        payload = json.dumps({}).encode('utf-8')
        status, _ = self._raw_request('POST', '/api/etkinlik', self._base_headers() + [
            ('Origin', good),
            ('Sec-Fetch-Site', 'same-origin'),
            ('Content-Type', 'application/json'),
            ('X-Beyin-CSRF', self.csrf),
        ], payload)
        self.assertEqual(status, 200)


if __name__ == '__main__':
    unittest.main()
