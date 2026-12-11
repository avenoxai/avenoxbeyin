"""Ingest server: slow or numerous clients cannot pin it indefinitely.

A client that dribbles header lines (no token needed) or, after a valid
token, dribbles the body must be cut off by an absolute deadline, and a
flood of connections must not grow handler threads without bound. At the
cap a slow connection makes room for a new one, so slow clients that keep
reconnecting from the owner's own address cannot lock out captures.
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


class _WinsockShutdownSocket(socket.socket):
    """shutdown() as Winsock does it for a socket another thread is reading.

    The peer still gets FIN, but SD_RECEIVE signals nothing locally, so a
    thread of this process blocked in select()/recv() on the socket sleeps on
    until its own timeout. On Linux and macOS shutdown() wakes that thread.
    """

    def shutdown(self, how):
        if how in (socket.SHUT_WR, socket.SHUT_RDWR):
            super().shutdown(socket.SHUT_WR)


def _winsock_shutdown():
    accept = ingest_server.IngestServer.get_request

    def get_request(server):
        conn, address = accept(server)
        return _WinsockShutdownSocket(conn.family, conn.type, conn.proto, fileno=conn.detach()), address

    return patch.object(ingest_server.IngestServer, 'get_request', get_request)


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
        with patch.object(ingest_server, 'HEADER_DEADLINE_SECONDS', 1.5, create=True), \
                patch.object(ingest_server, 'MAX_CONNECTIONS', 16, create=True):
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
            self.assertLessEqual(held, 16, f'{held} handler threads for 60 idle tokenless connections')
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

    def _capture_with_retries(self, port, text, token, attempts=3):
        results = []
        for _ in range(attempts):
            headers = {'Content-Type': 'application/json'}
            if token:
                headers['Authorization'] = f'Bearer {token}'
            req = urllib.request.Request(f'http://127.0.0.1:{port}/ingest',
                                         data=json.dumps({'text': text}).encode(), headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=3) as response:
                    results.append(response.status)
            except urllib.error.HTTPError as err:
                err.close()
                results.append(err.code)
            except (OSError, urllib.error.URLError) as err:
                results.append(type(err).__name__)
            if results[-1] == 201:
                break
            time.sleep(0.2)
        return results

    def test_same_address_reconnecting_slow_clients_do_not_block_captures(self):
        # Every local client shares 127.0.0.1: a handful of slow clients that
        # reconnect whenever they are cut must not lock out the owner's captures.
        for token in (TOKEN, None):
            with self.subTest(token=bool(token)):
                port = self._start(token=token)
                stop = threading.Event()

                def attacker():
                    while not stop.is_set():
                        try:
                            sock = socket.create_connection(('127.0.0.1', port), timeout=5)
                        except OSError:
                            time.sleep(0.01)
                            continue
                        try:
                            sock.sendall(b'POST /ingest HTTP/1.1\r\nHost: x\r\n')
                            while not stop.is_set():
                                sock.settimeout(0.5)
                                try:
                                    sock.recv(1)  # reply or close: reconnect
                                    break
                                except socket.timeout:
                                    sock.sendall(b'X-a: b\r\n')
                        except OSError:
                            pass
                        finally:
                            sock.close()

                threads = [threading.Thread(target=attacker, daemon=True) for _ in range(16)]
                for thread in threads:
                    thread.start()
                try:
                    time.sleep(1.0)
                    outcomes = [self._capture_with_retries(port, f'capture {i}', token) for i in range(6)]
                finally:
                    stop.set()
                    for thread in threads:
                        thread.join(timeout=5)
                for outcome in outcomes:
                    self.assertEqual(outcome[-1], 201, f'captures during the attack: {outcomes}')

    def test_full_server_closes_oldest_slow_connection_for_a_capture(self):
        with patch.object(ingest_server, 'MAX_CONNECTIONS', 4, create=True):
            port = self._start(token=TOKEN)
            slow = []
            for _ in range(4):
                slow.append(self._connect(port))
                time.sleep(0.05)
            time.sleep(0.2)
            self.assertFalse(any(self._closed_by_server(sock) for sock in slow))
            self.assertEqual(self._capture(port, 'capture at the cap'), 201)
            time.sleep(0.2)
            self.assertTrue(self._closed_by_server(slow[0]), 'oldest slow connection was not closed')
            self.assertFalse(self._closed_by_server(slow[-1]), 'newest slow connection was closed')

    def test_connection_past_its_headers_is_not_closed_for_a_newcomer(self):
        with patch.object(ingest_server, 'MAX_CONNECTIONS', 2, create=True):
            port = self._start(token=TOKEN)
            body = json.dumps({'text': 'kept upload'}).encode()
            upload = self._connect(port, (
                'POST /ingest HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n'
                f'Authorization: Bearer {TOKEN}\r\nContent-Length: {len(body)}\r\n\r\n').encode())
            time.sleep(0.3)
            slow = self._connect(port)
            time.sleep(0.3)
            # Full: the newcomer takes the slow client's slot, not the upload's.
            self.assertEqual(self._capture(port, 'newcomer'), 201)
            time.sleep(0.2)
            self.assertTrue(self._closed_by_server(slow), 'slow connection kept its slot')
            self.assertFalse(self._closed_by_server(upload), 'upload in progress was closed')
            upload.sendall(body)
            self.assertIn(b' 201 ', upload.recv(4096))

    def test_full_server_without_slow_connections_answers_busy(self):
        with patch.object(ingest_server, 'MAX_CONNECTIONS', 1, create=True):
            port = self._start(token=TOKEN)
            upload = self._connect(port, (
                'POST /ingest HTTP/1.1\r\nHost: x\r\nContent-Type: text/plain\r\n'
                f'Authorization: Bearer {TOKEN}\r\nContent-Length: 5\r\n\r\n').encode())
            time.sleep(0.3)
            extra = socket.create_connection(('127.0.0.1', port), timeout=5)
            self.sockets.append(extra)
            reply = b''
            while True:
                chunk = extra.recv(4096)
                if not chunk:
                    break
                reply += chunk
            self.assertTrue(reply.startswith(b'HTTP/1.0 503'), reply[:60])
            self.assertIn(b'Retry-After: 5', reply)
            upload.sendall(b'hello')
            self.assertIn(b' 201 ', upload.recv(4096))

    def test_one_remote_address_cannot_take_every_slot(self):
        # All test traffic is loopback, which has no per-address cap; label the
        # flood's source ports as one LAN peer and everything else as the phone.
        flood_ports = set()

        def address_key(client_address):
            return 'lan-peer' if client_address[1] in flood_ports else 'phone'

        with patch.object(ingest_server.IngestServer, '_address_key', staticmethod(address_key)), \
                patch.object(ingest_server.IngestServer, '_per_address_limited', staticmethod(lambda key: True)):
            port = self._start(token=TOKEN)
            baseline = len(_handler_threads())
            flood = []
            for _ in range(40):
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.sockets.append(sock)
                sock.settimeout(5)
                sock.bind(('127.0.0.1', 0))
                flood_ports.add(sock.getsockname()[1])
                try:
                    sock.connect(('127.0.0.1', port))
                    sock.sendall(b'POST /ingest HTTP/1.1\r\nHost: x\r\n')
                except OSError:
                    continue
                flood.append(sock)
                time.sleep(0.005)
            time.sleep(0.5)
            held = len(_handler_threads()) - baseline
            self.assertLessEqual(held, ingest_server.MAX_CONNECTIONS_PER_ADDRESS,
                                 f'one address holds {held} handler threads')
            open_flood = [sock for sock in flood if not self._closed_by_server(sock)]
            self.assertEqual(len(open_flood), ingest_server.MAX_CONNECTIONS_PER_ADDRESS)
            # Another address (the owner's phone) is served at once, while the
            # flood is inside its header deadline.
            self.assertEqual(self._capture(port, 'other address capture'), 201)


    def test_a_connection_whose_read_fails_unexpectedly_does_not_stop_the_server(self):
        """The serving thread reads every connection's headers; an error there ends one connection only."""
        port = self._start(token=TOKEN)
        real_read = ingest_server.IngestServer._read_headers
        failed = []

        def read_headers(server, conn):
            if not failed:
                failed.append(conn)
                raise RuntimeError('unexpected failure while reading one connection')
            return real_read(server, conn)

        with patch.object(ingest_server.IngestServer, '_read_headers', read_headers):
            unlucky = self._connect(port)
            deadline = time.monotonic() + 5
            while not failed and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(failed, 'the first connection never reached the header reader')
            deadline = time.monotonic() + 5
            while not self._closed_by_server(unlucky) and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(self._closed_by_server(unlucky), 'the failed connection was left open')
            self.assertEqual(self._capture(port, 'okuma hatasından sonra gelen yakalama'), 201)

    def test_caps_hold_where_shutdown_does_not_wake_a_reader(self):
        # Windows CI, before the serving thread read headers itself: 20 handler
        # threads at a cap of 16, and 40 for one address capped at 8, because
        # each evicted connection kept its thread until the header deadline.
        # What an attacker holds and whether a capture lands must not depend on
        # how the platform wakes a thread blocked reading a closed socket.
        with _winsock_shutdown(), \
                patch.object(ingest_server, 'MAX_CONNECTIONS', 16, create=True):
            port = self._start(token=TOKEN)
            baseline = len(_handler_threads())
            for _ in range(60):
                try:
                    self._connect(port)
                except OSError:
                    pass
                time.sleep(0.005)
            time.sleep(0.5)
            held = len(_handler_threads()) - baseline
            open_flood = [sock for sock in self.sockets if not self._closed_by_server(sock)]
            self.assertLessEqual(held, 16, f'{held} handler threads for 60 idle tokenless connections')
            self.assertLessEqual(len(open_flood), 16, f'the flood keeps {len(open_flood)} connections open')
            # Inside the header deadline, with every slot taken by the flood.
            self.assertEqual(self._capture(port, 'capture during the flood'), 201)

    def test_address_cap_holds_where_shutdown_does_not_wake_a_reader(self):
        flood_ports = set()

        def address_key(client_address):
            return 'lan-peer' if client_address[1] in flood_ports else 'phone'

        with _winsock_shutdown(), \
                patch.object(ingest_server.IngestServer, '_address_key', staticmethod(address_key)), \
                patch.object(ingest_server.IngestServer, '_per_address_limited', staticmethod(lambda key: True)):
            port = self._start(token=TOKEN)
            baseline = len(_handler_threads())
            flood = []
            for _ in range(40):
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.sockets.append(sock)
                sock.settimeout(5)
                sock.bind(('127.0.0.1', 0))
                flood_ports.add(sock.getsockname()[1])
                try:
                    sock.connect(('127.0.0.1', port))
                    sock.sendall(b'POST /ingest HTTP/1.1\r\nHost: x\r\n')
                except OSError:
                    continue
                flood.append(sock)
                time.sleep(0.005)
            time.sleep(0.5)
            held = len(_handler_threads()) - baseline
            open_flood = [sock for sock in flood if not self._closed_by_server(sock)]
            self.assertLessEqual(held, ingest_server.MAX_CONNECTIONS_PER_ADDRESS,
                                 f'one address holds {held} handler threads')
            self.assertEqual(len(open_flood), ingest_server.MAX_CONNECTIONS_PER_ADDRESS)
            self.assertEqual(self._capture(port, 'other address capture'), 201)


if __name__ == '__main__':
    unittest.main()
