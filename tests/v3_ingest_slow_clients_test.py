import contextlib
import select
import socket
import threading
import time
import unittest
from unittest.mock import patch

from v3_ingest_server_test import IngestCase, TOKEN, ingest_server, read_to_end, status_of, wait_until

def _handler_threads():
    return [t for t in threading.enumerate() if 'process_request_thread' in t.name]

class _WinsockShutdownSocket(socket.socket):
    # Winsock sends FIN without waking a local thread blocked in recv().
    def shutdown(self, how):
        if how in (socket.SHUT_WR, socket.SHUT_RDWR):
            super().shutdown(socket.SHUT_WR)

def _winsock_shutdown():
    accept = ingest_server.IngestServer.get_request

    def get_request(server):
        conn, address = accept(server)
        return _WinsockShutdownSocket(conn.family, conn.type, conn.proto, fileno=conn.detach()), address

    return patch.object(ingest_server.IngestServer, 'get_request', get_request)

class SlowClientTest(IngestCase):
    def slow(self, server):
        return self.connect(server, end=False)

    def upload(self, server, length):
        return self.connect(server, 'Content-Type: text/plain', f'Authorization: Bearer {TOKEN}',
                            f'Content-Length: {length}')

    @staticmethod
    def _closed_by_server(sock):
        try:
            readable, _, _ = select.select([sock], [], [], 0)
            if not readable:
                return False
            sock.recv(4096)
            return True
        except OSError:
            return True

    def seconds_until_closed(self, client, chunk):
        """Every piece arrives well inside the per-read timeout; only an absolute deadline ends it."""
        started = time.monotonic()
        while time.monotonic() - started < 8:
            try:
                if self._closed_by_server(client):
                    break
                client.sendall(chunk)
            except OSError:
                break
            time.sleep(0.1)
        return time.monotonic() - started

    def capture(self, server, token=TOKEN):
        try:
            return self.request(server, b'yakalama', token, timeout=3)[0]
        except OSError as error:
            return f'{type(error).__name__}: {error}'

    def test_a_drip_of_headers_or_body_is_cut_at_its_deadline(self):
        with patch.multiple(ingest_server, HEADER_DEADLINE_SECONDS=0.5, REQUEST_DEADLINE_SECONDS=1.0):
            server = self.serve(TOKEN)
            self.assertLess(self.seconds_until_closed(self.slow(server), b'X-a: b\r\n'), 5)
            self.assertLess(self.seconds_until_closed(self.upload(server, 1000), b'a'), 5)
        self.assertEqual(self.notes(), [])

    def test_a_flood_is_capped_and_a_capture_lands_during_it(self):
        # Loopback has no per-address cap: the flood's source ports are labelled one LAN peer.
        flood_ports = set()
        one_address = {
            '_address_key': staticmethod(lambda address: 'lan-peer' if address[1] in flood_ports else 'phone')}
        cases = (('total', 16, patch.object(ingest_server, 'MAX_CONNECTIONS', 16)),
                 ('per address', ingest_server.MAX_CONNECTIONS_PER_ADDRESS,
                  patch.multiple(ingest_server.IngestServer, **one_address)))
        for name, cap, limit in cases:
            for wakes, platform in (('posix', contextlib.nullcontext()), ('winsock', _winsock_shutdown())):
                with self.subTest(name, shutdown=wakes), limit, platform:
                    server = self.serve(TOKEN)
                    baseline = len(_handler_threads())
                    flood = []
                    for _ in range(50):
                        client = socket.socket()
                        self.addCleanup(client.close)
                        client.settimeout(5)
                        client.bind(('127.0.0.1', 0))
                        flood_ports.add(client.getsockname()[1])
                        with contextlib.suppress(OSError):
                            client.connect(server.server_address)
                            client.sendall(b'POST /ingest HTTP/1.1\r\nHost: x\r\n')
                            flood.append(client)
                        time.sleep(0.005)
                    self.assertTrue(wait_until(lambda: sum(not self._closed_by_server(c) for c in flood) == cap))
                    self.assertLessEqual(len(_handler_threads()) - baseline, cap)
                    held = [client for client in flood if not self._closed_by_server(client)]
                    self.assertEqual(len(held), cap)
                    self.assertEqual(self.capture(server), 201)
                    flood_ports.clear()

    def test_same_address_reconnecting_slow_clients_do_not_block_captures(self):
        def attack(server, stop):
            while not stop.is_set():
                with contextlib.suppress(OSError), \
                        contextlib.closing(socket.create_connection(server.server_address, timeout=5)) as client:
                    client.sendall(b'POST /ingest HTTP/1.1\r\nHost: x\r\n')
                    client.settimeout(0.5)
                    while not stop.is_set():
                        try:
                            client.recv(1)  # reply or close: reconnect
                            break
                        except socket.timeout:
                            client.sendall(b'X-a: b\r\n')

        for token in (TOKEN, None):
            with self.subTest(token=bool(token)):
                server, stop = self.serve(token), threading.Event()
                threads = [threading.Thread(target=attack, args=(server, stop), daemon=True) for _ in range(16)]
                for thread in threads:
                    thread.start()
                try:
                    self.assertTrue(wait_until(lambda: len(server._slots) >= 8))
                    for number in range(4):
                        outcomes = []
                        while len(outcomes) < 3 and 201 not in outcomes:  # as a phone that tries again
                            outcomes.append(self.capture(server, token))
                        self.assertEqual(outcomes[-1], 201, f'capture {number} during the attack: {outcomes}')
                finally:
                    stop.set()
                    for thread in threads:
                        thread.join(timeout=5)

    def test_full_server_closes_oldest_slow_connection_for_a_capture(self):
        with patch.object(ingest_server, 'MAX_CONNECTIONS', 4):
            server = self.serve(TOKEN)
            slow = [self.slow(server) for _ in range(4)]
            self.assertTrue(wait_until(lambda: len(server._pending) == 4))
            self.assertFalse(any(self._closed_by_server(client) for client in slow))
            self.assertEqual(self.capture(server), 201)
            self.assertTrue(wait_until(lambda: self._closed_by_server(slow[0])),
                            'oldest slow connection was not closed')
            self.assertFalse(self._closed_by_server(slow[-1]), 'newest slow connection was closed')

    def test_connection_past_its_headers_is_not_closed_for_a_newcomer(self):
        with patch.object(ingest_server, 'MAX_CONNECTIONS', 2):
            server = self.serve(TOKEN)
            upload = self.upload(server, 11)
            slow = self.slow(server)
            self.assertEqual(self.capture(server), 201)
            self.assertTrue(wait_until(lambda: self._closed_by_server(slow)), 'slow connection kept its slot')
            self.assertFalse(self._closed_by_server(upload), 'upload in progress was closed')
            upload.sendall(b'kept upload')
            self.assertEqual(status_of(upload.recv(4096)), 201)

    def test_full_server_without_slow_connections_answers_busy(self):
        with patch.object(ingest_server, 'MAX_CONNECTIONS', 1):
            server = self.serve(TOKEN)
            upload = self.upload(server, 5)
            self.assertTrue(wait_until(lambda: server._slots and not server._pending))
            extra = socket.create_connection(server.server_address, timeout=5)
            self.addCleanup(extra.close)  # still open while the server ends its side
            reply = read_to_end(extra)
            self.assertTrue(reply.startswith(b'HTTP/1.0 503'), reply[:60])
            self.assertIn(b'Retry-After: 5', reply)
            upload.sendall(b'hello')
            self.assertEqual(status_of(upload.recv(4096)), 201)

    def test_a_connection_whose_read_fails_unexpectedly_does_not_stop_the_server(self):
        server = self.serve(TOKEN)
        real_read = ingest_server.IngestServer._read_headers
        failed = []

        def read_headers(server, conn):
            if not failed:
                failed.append(conn)
                raise RuntimeError('unexpected failure while reading one connection')
            return real_read(server, conn)

        with patch.object(ingest_server.IngestServer, '_read_headers', read_headers):
            unlucky = self.slow(server)
            self.assertTrue(wait_until(lambda: failed), 'the first connection never reached the header reader')
            self.assertTrue(wait_until(lambda: self._closed_by_server(unlucky)), 'the failed connection was left open')
            self.assertEqual(self.capture(server), 201)

class RefusalDeliveryTest(IngestCase):
    def status(self, server, *headers, path='/ingest'):
        client = self.connect(server, *headers, path=path)
        try:
            # EOF confirms the refusal arrived before either chunk of the body.
            status = status_of(read_to_end(client))
            client.sendall(b'x' * 15)
            client.sendall(b'x' * 15)
            return status
        except ConnectionError as error:
            return type(error).__name__

    def test_refusals_reach_a_client_that_sends_its_body_after_the_headers(self):
        good, bad, size = f'Authorization: Bearer {TOKEN}', 'Authorization: Bearer tahmin', 'Content-Length: 30'
        cases = (('no token', (size,), '/ingest', 401),
                 ('unknown path', (good, size), '/baska', 404),
                 ('no length', (good,), '/ingest', 411),
                 ('invalid length', (good, 'Content-Length: otuz'), '/ingest', 400),
                 ('too large', (good, 'Content-Length: 2000000'), '/ingest', 413),
                 ('wrong token', (bad, size), '/ingest', 401))
        server = self.serve(TOKEN)
        for name, headers, path, expected in cases:
            with self.subTest(name):
                self.assertEqual(self.status(server, *headers, path=path), expected)
        with self.subTest('locked out'):
            self.assertEqual([self.post(server, 'tahmin') for _ in range(4)], [401] * 4)
            self.assertEqual(self.status(server, bad, size), 429)
        with self.subTest('browser page'):
            self.assertEqual(self.status(self.serve(), 'Origin: https://example.org', size), 403)
        self.assertEqual(self.notes(), [])

    def test_a_refused_client_that_keeps_sending_is_still_cut(self):
        with patch.object(ingest_server, 'REFUSED_BODY_SECONDS', 0.3):
            server = self.serve(TOKEN)
            client = self.connect(server, 'Content-Length: 1000000')
            started = time.monotonic()
            with self.assertRaises(ConnectionError):
                while time.monotonic() - started < 20:
                    client.sendall(b'x')
                    time.sleep(0.02)
            wait_until(lambda: not server._slots)
            self.assertEqual(server._slots, {})

    def test_the_answer_ends_at_once_and_only_a_refusal_lingers(self):
        with patch.multiple(ingest_server, REFUSED_BODY_SECONDS=60.0, READ_TIMEOUT_SECONDS=60.0):
            server = self.serve(TOKEN)
            refused = self.connect(server, 'Content-Length: 30')
            self.assertEqual(status_of(read_to_end(refused)), 401)
            self.assertEqual(len(server._slots), 1)  # still open, waiting for the body
            refused.close()
            accepted = self.connect(server, f'Authorization: Bearer {TOKEN}', 'Content-Length: 5')
            accepted.sendall(b'selam')
            self.assertEqual(status_of(read_to_end(accepted)), 201)
            wait_until(lambda: not server._slots)
            self.assertEqual(server._slots, {})  # the client has not closed its side

    def test_refused_clients_that_stay_open_do_not_take_the_place_of_a_capture(self):
        limits = {'total': patch.object(ingest_server, 'MAX_CONNECTIONS', 8),
                  'per address': patch.object(ingest_server.IngestServer, '_per_address_limited',
                                              staticmethod(lambda key: True))}
        for name, limit in limits.items():
            with self.subTest(name), limit, \
                    patch.multiple(ingest_server, REFUSED_BODY_SECONDS=60.0, READ_TIMEOUT_SECONDS=60.0):
                server = self.serve(TOKEN)
                refused = [self.connect(server, 'Content-Length: 30') for _ in range(12)]
                for client in refused:  # all twelve are in and answered, so the caps below no longer move up
                    with contextlib.suppress(ConnectionError):
                        client.recv(4096)
                wait_until(lambda: len(server._slots) <= 4)
                client = self.connect(server, f'Authorization: Bearer {TOKEN}', 'Content-Length: 5')
                client.sendall(b'selam')
                self.assertEqual(status_of(client.recv(4096)), 201)

if __name__ == '__main__':
    unittest.main()
