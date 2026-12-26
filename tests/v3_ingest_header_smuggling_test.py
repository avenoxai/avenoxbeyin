"""HTTP header ambiguity and request-smuggling checks for beyin_v3_ingest_server.IngestHandler."""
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

import beyin_v3_ingest_server as ingest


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


class IngestHeaderSmugglingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self.tmp.name) / 'vault'
        self.vault.mkdir()
        self.server = ingest.create_server(self.vault, host='127.0.0.1', port=0, token=None)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def _inbox_notes(self):
        inbox = self.vault / '000-Inbox'
        return list(inbox.glob('*.md')) if inbox.exists() else []

    def test_transfer_encoding_with_content_length_rejected(self):
        body = json.dumps({'text': 'smuggled'}).encode('utf-8')
        headers = [
            ('Host', f'127.0.0.1:{self.port}'),
            ('Content-Type', 'application/json'),
            ('Transfer-Encoding', 'chunked'),
            ('Content-Length', str(len(body))),
        ]
        self.assertEqual(_raw_request(self.port, 'POST', '/ingest', headers, body), 400)
        self.assertEqual(self._inbox_notes(), [])

    def test_duplicate_content_length_rejected(self):
        body = json.dumps({'text': 'dup-cl'}).encode('utf-8')
        headers = [
            ('Host', f'127.0.0.1:{self.port}'),
            ('Content-Type', 'application/json'),
            ('Content-Length', str(len(body))),
            ('Content-Length', str(len(body))),
        ]
        self.assertEqual(_raw_request(self.port, 'POST', '/ingest', headers, body), 400)
        self.assertEqual(self._inbox_notes(), [])

    def test_non_strict_content_length_rejected(self):
        body = json.dumps({'text': 'plus-cl'}).encode('utf-8')
        for bad in (f'+{len(body)}', f'1_{len(body)}', f'0_{len(body)}'):
            headers = [
                ('Host', f'127.0.0.1:{self.port}'),
                ('Content-Type', 'application/json'),
                ('Content-Length', bad),
            ]
            self.assertEqual(_raw_request(self.port, 'POST', '/ingest', headers, body), 400, msg=bad)
        self.assertEqual(self._inbox_notes(), [])

    def test_duplicate_sec_fetch_site_cross_site_rejected(self):
        body = json.dumps({'text': 'csrf'}).encode('utf-8')
        headers = [
            ('Host', f'127.0.0.1:{self.port}'),
            ('Content-Type', 'application/json'),
            ('Sec-Fetch-Site', 'same-origin'),
            ('Sec-Fetch-Site', 'cross-site'),
            ('Content-Length', str(len(body))),
        ]
        self.assertEqual(_raw_request(self.port, 'POST', '/ingest', headers, body), 403)
        self.assertEqual(self._inbox_notes(), [])

    def test_duplicate_authorization_header_rejected(self):
        auth_tmp = tempfile.TemporaryDirectory()
        auth_vault = Path(auth_tmp.name) / 'vault'
        auth_vault.mkdir()
        token = 'strong-test-token-abcdefghijklmnopqrstuvwxyz'
        server = ingest.create_server(auth_vault, host='127.0.0.1', port=0, token=token)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        thread.start()
        try:
            body = json.dumps({'text': 'dup-auth'}).encode('utf-8')
            headers = [
                ('Host', f'127.0.0.1:{port}'),
                ('Content-Type', 'application/json'),
                ('Authorization', f'Bearer {token}'),
                ('Authorization', 'Bearer wrong'),
                ('Content-Length', str(len(body))),
            ]
            self.assertEqual(_raw_request(port, 'POST', '/ingest', headers, body), 401)
            inbox = auth_vault / '000-Inbox'
            self.assertEqual(list(inbox.glob('*.md')) if inbox.exists() else [], [])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
            auth_tmp.cleanup()

    def test_normal_post_still_accepted(self):
        body = json.dumps({'text': 'valid note'}).encode('utf-8')
        headers = [
            ('Host', f'127.0.0.1:{self.port}'),
            ('Content-Type', 'application/json'),
            ('Content-Length', str(len(body))),
        ]
        self.assertEqual(_raw_request(self.port, 'POST', '/ingest', headers, body), 201)
        self.assertEqual(len(self._inbox_notes()), 1)


if __name__ == '__main__':
    unittest.main()
