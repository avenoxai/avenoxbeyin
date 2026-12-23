"""A refused capture gets its HTTP answer even when the body is still on its way."""
import contextlib
import io
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template' / '.claude' / 'scripts'))

import beyin_v3_ingest_server as ingest_server

TOKEN = 'k7Qw2-Zr9xLm4_Tb8nVc3-Hd6yPs'
GAP = 0.1  # long enough for the server to answer and close before the next piece of the body


class IngestRefusalDeliveryTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='v3-ingest-refusal-')
        self.addCleanup(temporary.cleanup)
        self.vault = Path(temporary.name).resolve()
        quiet = contextlib.redirect_stderr(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def serve(self, token=TOKEN):
        server = ingest_server.create_server(self.vault, host='127.0.0.1', port=0, token=token)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(5)))
        return server

    def connect(self, server, *headers, path='/ingest'):
        client = socket.create_connection(server.server_address, timeout=10)
        self.addCleanup(client.close)
        client.sendall('\r\n'.join((f'POST {path} HTTP/1.1', 'Host: x', *headers, '', '')).encode('ascii'))
        return client

    def status(self, server, *headers, path='/ingest'):
        client = self.connect(server, *headers, path=path)
        try:
            for _ in range(2):  # a closed peer answers the first piece with a reset; the second one meets it
                time.sleep(GAP)
                client.sendall(b'x' * 15)
            answer = b''
            while chunk := client.recv(65536):
                answer += chunk
        except ConnectionError as error:
            return type(error).__name__
        return int(answer.split(b' ', 2)[1])

    def test_refusals_reach_a_client_that_sends_its_body_after_the_headers(self):
        good, bad, size = f'Authorization: Bearer {TOKEN}', 'Authorization: Bearer tahmin', 'Content-Length: 30'
        cases = (('no token', (size,), '/ingest', 401),
                 ('unknown path', (good, size), '/baska', 404),
                 ('no length', (good,), '/ingest', 411),
                 ('invalid length', (good, 'Content-Length: otuz'), '/ingest', 400),
                 ('too large', (good, 'Content-Length: 2000000'), '/ingest', 413))
        server = self.serve()
        for name, headers, path, expected in cases:
            with self.subTest(name):
                self.assertEqual(self.status(server, *headers, path=path), expected)
        with self.subTest('wrong token'):
            self.assertEqual([self.status(server, bad, size) for _ in range(6)], [401] * 5 + [429])
        with self.subTest('browser page'):
            self.assertEqual(self.status(self.serve(token=None), 'Origin: https://example.org', size), 403)
        self.assertEqual(list(self.vault.rglob('*.md')), [])

    def test_a_refused_client_that_keeps_sending_is_still_cut(self):
        with patch.object(ingest_server, 'REFUSED_BODY_SECONDS', 0.3):
            server = self.serve()
            client = self.connect(server, 'Content-Length: 1000000')
            started = time.monotonic()
            with self.assertRaises(ConnectionError):
                while time.monotonic() - started < 20:
                    client.sendall(b'x')
                    time.sleep(0.02)
            deadline = time.monotonic() + 10
            while server._slots and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(server._slots, {})


if __name__ == '__main__':
    unittest.main()
