"""Web view: a client that sends its request slowly cannot hold the server.

Reading a request (request line, headers, body) has one absolute deadline, and it happens
beside other requests instead of in front of them. The work itself (the CLI, sessions) still
runs one request at a time, and closing the server lets running work finish first.
"""
import http.client
from pathlib import Path
import select
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beyin_v3_web as web  # noqa: E402
from v3_package_helpers import clean_environ  # noqa: E402

CLI = web.load_cli()


class SlowClientTest(unittest.TestCase):
    def setUp(self):
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        vault, state = Path(temp.name) / 'vault', Path(temp.name) / 'state'
        (vault / 'notes').mkdir(parents=True)
        (vault / 'notes/a.md').write_text('---\ntitle: A\n---\nbody\n', encoding='utf-8')
        self.server = web.WebServer(0, web.Core(vault, state, CLI))
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.host = f'127.0.0.1:{self.server.port}'
        self.dripping = threading.Event()
        self.addCleanup(self.dripping.set)  # runs before stop_server: a stuck server gets free

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=10)

    def get(self, path='/app.css', timeout=8):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.port, timeout=timeout)
        try:
            connection.request('GET', path, headers={'Host': self.host})
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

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

    def test_a_dripping_request_line_does_not_hold_other_requests(self):
        self.drip(b'GET /app.css HTTP/1.1\r\n')
        for _ in range(2):
            status, body = self.get()
            self.assertEqual(status, 200)
            self.assertIn(b'{', body)

    def test_a_dripping_request_line_is_cut_at_the_request_deadline(self):
        with patch.object(web, 'REQUEST_SECONDS', 1.0, create=True):
            worker, result = self.drip(b'GET /app.css HTTP/1.1\r\n', seconds=12)
            worker.join(15)
        self.assertIn('closed', result, 'the server kept a dripping request line open')
        self.assertLess(result['closed'], 8)

    def test_a_dripping_header_block_is_cut_at_the_request_deadline(self):
        with patch.object(web, 'REQUEST_SECONDS', 1.0, create=True):
            worker, result = self.drip(f'GET /app.css HTTP/1.1\r\nHost: {self.host}\r\nX-Dolgu: '.encode(), seconds=12)
            worker.join(15)
        self.assertIn('closed', result, 'the server kept a dripping header open')
        self.assertLess(result['closed'], 8)

    def test_a_slow_body_neither_holds_other_requests_nor_outlives_the_deadline(self):
        head = (f'POST /api/kapat HTTP/1.1\r\nHost: {self.host}\r\nContent-Type: application/json\r\n'
                'Content-Length: 4000\r\n\r\n').encode()
        with patch.object(web, 'REQUEST_SECONDS', 3.0, create=True):
            worker, result = self.drip(head, seconds=12)
            status, _ = self.get(timeout=6)
            self.assertEqual(status, 200)
            worker.join(15)
        self.assertIn('closed', result, 'the server kept a dripping body open')
        self.assertLess(result['closed'], 10)
        self.assertEqual(self.get()[0], 200)  # the server still serves, and was not stopped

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
