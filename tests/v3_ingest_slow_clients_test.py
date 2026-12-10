"""Ingest server: slow or numerous clients cannot pin it indefinitely.

A client that dribbles header lines (no token needed) or, after a valid
token, dribbles the body must be cut off by an absolute deadline, and a
flood of connections must not grow handler threads without bound.
"""
import json
from pathlib import Path
import select
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_ingest_server as ingest_server

TOKEN = 'slow-client-test-token-0123456789abcdef'


def _handler_threads():
    return [t for t in threading.enumerate() if 'process_request_thread' in t.name]


class IngestSlowClientTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-ingest-slow-')
        self.addCleanup(self.tmp.cleanup)
        self.vault = (Path(self.tmp.name) / 'vault').resolve()
        self.vault.mkdir()
        self.sockets = []
        self.addCleanup(self._close_sockets)

    def _close_sockets(self):
        for sock in self.sockets:
            try:
                sock.close()
            except OSError:
                pass

    def _start(self, token=None):
        server = ingest_server.create_server(self.vault, host='127.0.0.1', port=0, token=token)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()

        def stop():
            self._close_sockets()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        self.addCleanup(stop)
        return server.server_address[1]

    def _connect(self, port, first=b'POST /ingest HTTP/1.1\r\nHost: x\r\n', source=None):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sockets.append(sock)
        sock.settimeout(5)
        if source:
            sock.bind((source, 0))
        sock.connect(('127.0.0.1', port))
        sock.sendall(first)
        return sock

    @staticmethod
    def _closed_by_server(sock):
        """True once the server closed or answered (EOF, reset or response bytes)."""
        try:
            readable, _, _ = select.select([sock], [], [], 0)
            if not readable:
                return False
            sock.recv(4096)
            return True
        except OSError:
            return True

    def _drip_until_closed(self, sock, chunk, limit, interval=0.25):
        started = time.monotonic()
        while time.monotonic() - started < limit:
            if self._closed_by_server(sock):
                return time.monotonic() - started
            try:
                sock.sendall(chunk)
            except OSError:
                return time.monotonic() - started
            time.sleep(interval)
        return None

    def _capture(self, port, text, timeout=3):
        req = urllib.request.Request(
            f'http://127.0.0.1:{port}/ingest', data=json.dumps({'text': text}).encode(),
            headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {TOKEN}'})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return response.status
        except urllib.error.HTTPError as err:
            err.close()
            return err.code
        except (OSError, urllib.error.URLError) as err:
            return f'{type(err).__name__}: {err}'

    def test_header_drip_without_token_is_cut_at_header_deadline(self):
        with patch.object(ingest_server, 'HEADER_DEADLINE_SECONDS', 1.0, create=True):
            port = self._start(token=TOKEN)
            sock = self._connect(port)
            # One header line every 0.25 s keeps every single recv well inside
            # the per-read timeout; only an absolute deadline can end it.
            elapsed = self._drip_until_closed(sock, b'X-a: b\r\n', limit=6)
        self.assertIsNotNone(elapsed, 'slow header client was still connected after 6 s')
        self.assertLess(elapsed, 5)

    def test_body_drip_after_valid_token_is_cut_at_request_deadline(self):
        with patch.object(ingest_server, 'HEADER_DEADLINE_SECONDS', 1.0, create=True), \
                patch.object(ingest_server, 'REQUEST_DEADLINE_SECONDS', 2.0, create=True):
            port = self._start(token=TOKEN)
            sock = self._connect(port, (
                'POST /ingest HTTP/1.1\r\nHost: x\r\nContent-Type: text/plain\r\n'
                f'Authorization: Bearer {TOKEN}\r\nContent-Length: 1000\r\n\r\n').encode())
            elapsed = self._drip_until_closed(sock, b'a', limit=8)
        self.assertIsNotNone(elapsed, 'slow body client was still connected after 8 s')
        self.assertLess(elapsed, 7)
        self.assertEqual(list(self.vault.rglob('*.md')), [])

    def test_connection_flood_is_capped_and_authenticated_capture_lands(self):
        with patch.object(ingest_server, 'HEADER_DEADLINE_SECONDS', 1.5, create=True):
            port = self._start(token=TOKEN)
            baseline = len(_handler_threads())
            refused = 0
            for _ in range(60):
                try:
                    self._connect(port)
                except OSError:
                    refused += 1
                time.sleep(0.005)
            time.sleep(0.5)
            held = len(_handler_threads()) - baseline
            self.assertLessEqual(held, 32, f'{held} handler threads for 60 idle tokenless connections')
            refused += sum(1 for sock in self.sockets if self._closed_by_server(sock))
            self.assertGreater(refused, 0, 'no connection over the cap was refused')

            # The flood holds its slots only until the header deadline; an
            # authenticated capture from the same address gets through after it.
            deadline = time.monotonic() + 10
            status = None
            while time.monotonic() < deadline:
                for sock in self.sockets:
                    try:
                        sock.sendall(b'X-a: b\r\n')
                    except OSError:
                        pass
                status = self._capture(port, 'flood capture')
                if status == 201:
                    break
                time.sleep(0.2)
        self.assertEqual(status, 201)

    def test_one_address_cannot_take_every_slot(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind(('127.0.0.2', 0))
        except OSError:
            self.skipTest('127.0.0.2 is not a usable source address on this host')
        finally:
            probe.close()
        port = self._start(token=TOKEN)
        baseline = len(_handler_threads())
        for _ in range(40):
            try:
                self._connect(port, source='127.0.0.2')
            except OSError:
                pass
            time.sleep(0.005)
        time.sleep(0.5)
        held = len(_handler_threads()) - baseline
        self.assertLessEqual(held, 8, f'one address holds {held} handler threads')
        # Another address (the owner's phone) is still served at once, while the
        # flood is inside its header deadline.
        self.assertEqual(self._capture(port, 'other address capture'), 201)


if __name__ == '__main__':
    unittest.main()
