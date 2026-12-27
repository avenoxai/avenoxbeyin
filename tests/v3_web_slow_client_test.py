"""A slow reader cannot hold a web server. CLI work remains serial."""
import select
import socket
import threading
import time
import unittest
from unittest.mock import patch

from v3_web_test import WebFixture, web


class SlowClientTest(WebFixture):
    def seed(self):
        self.write('notes/a.md', '---\ntitle: A\n---\nbody\n')

    def setUp(self):
        super().setUp()
        self.dripping = threading.Event()
        self.addCleanup(self.dripping.set)  # runs before stop_server: a stuck server gets free

    def get(self, path='/app.css', timeout=8):
        response, body = self.request('GET', path, timeout=timeout)
        return response.status, body

    def drip(self, head, seconds=15.0, step=0.25):
        """A client that sends `head`, then one byte every `step` seconds; returns how long the
        server kept the connection open (None when it never closed it within `seconds`)."""
        connection = socket.create_connection(('127.0.0.1', self.server.port), timeout=5)
        self.addCleanup(connection.close)
        result = {}
        opened = threading.Event()

        def run():
            start = time.monotonic()
            try:
                connection.sendall(head)
                opened.set()
                while not self.dripping.is_set() and time.monotonic() - start < seconds:
                    readable, _, _ = select.select([connection], [], [], step)
                    if readable and not connection.recv(4096):
                        result['closed'] = time.monotonic() - start
                        return
                    connection.sendall(b'X')
            except OSError:
                result['closed'] = time.monotonic() - start
            finally:
                opened.set()
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        opened.wait(5)
        time.sleep(0.3)  # the server has accepted it and is reading
        return worker, result

    def test_slow_client_does_not_monopolize_requests_or_outlive_deadline(self):
        for head, deadline in [
            (b'GET /app.css HTTP/1.1\r\n', 1),
            (f'GET /app.css HTTP/1.1\r\nHost: {self.host}\r\nX-Dolgu: '.encode(), 1),
            (f'POST /api/kapat HTTP/1.1\r\nHost: {self.host}\r\nContent-Type: application/json\r\n'
             'Content-Length: 4000\r\n\r\n'.encode(), 3),
        ]:
            with self.subTest(head=head), patch.object(web, 'REQUEST_SECONDS', deadline):
                worker, result = self.drip(head, seconds=12)
                for _ in range(2):
                    status, body = self.get(timeout=6)
                    self.assertEqual(status, 200)
                    self.assertIn(b'{', body)
                worker.join(15)
                self.assertLess(result['closed'], deadline + 7)
                self.assertEqual(self.get()[0], 200)

    def test_stopping_is_not_held_by_a_dripping_client(self):
        self.drip(b'GET /app.css HTTP/1.1\r\n')
        stopping = threading.Thread(target=self.server.shutdown, daemon=True)
        stopping.start()
        stopping.join(6)
        self.assertFalse(stopping.is_alive(), 'shutdown waited for a client that never finished its request')

    def test_request_work_still_runs_one_at_a_time(self):
        original, lock = web.Handler.do_GET, threading.Lock()
        active, peak = [0], [0]

        def counted(handler):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            try:
                time.sleep(0.2)
                return original(handler)
            finally:
                with lock:
                    active[0] -= 1
        statuses = []
        with patch.object(web.Handler, 'do_GET', counted):
            workers = [threading.Thread(target=lambda: statuses.append(self.get(timeout=20)[0])) for _ in range(4)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(30)
        self.assertEqual(statuses, [200] * 4)
        self.assertEqual(peak[0], 1)

    def test_closing_lets_running_work_finish(self):
        original, entered, release = web.Handler.do_GET, threading.Event(), threading.Event()

        def slow(handler):
            entered.set()
            release.wait(20)
            return original(handler)
        answers = []
        with patch.object(web.Handler, 'do_GET', slow):
            client = threading.Thread(target=lambda: answers.append(self.get(timeout=30)[0]), daemon=True)
            client.start()
            self.assertTrue(entered.wait(10))
            self.server.shutdown()
            closing = threading.Thread(target=self.server.server_close, daemon=True)
            closing.start()
            closing.join(0.5)
            self.assertTrue(closing.is_alive(), 'the server closed under running work')
            release.set()
            closing.join(10)
            client.join(10)
        self.assertFalse(closing.is_alive())
        self.assertEqual(answers, [200])


if __name__ == '__main__':
    unittest.main()
