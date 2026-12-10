"""`jev status --check` with provider laya: a hostile or broken /health reply on the loopback port.

Whatever listens on the configured port (laya-serve is down and another local process bound it,
or a buggy server) controls the reply. The probe must return a bounded status, never raise, and
keep its documented one-second budget as a total deadline, not a per-recv timeout.
Offline: every server is a raw socket on 127.0.0.1:0 in a daemon thread.
"""
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import windows_runtime_env

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_jev_client as client


class RawServer:
    """Answers every connection with `reply(conn, stop)`; stopped and closed on cleanup."""

    def __init__(self, test, reply):
        self.stop = threading.Event()
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(8)
        self.sock.settimeout(0.1)
        self.url = 'http://127.0.0.1:%d' % self.sock.getsockname()[1]
        self.reply = reply
        threading.Thread(target=self.serve, daemon=True).start()
        test.addCleanup(self.close)

    def serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                continue
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn):
        try:
            conn.settimeout(5)
            conn.recv(4096)
            self.reply(conn, self.stop)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.stop.set()
        self.sock.close()


def full_reply(body):
    def reply(conn, stop):
        conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n'
                     b'Connection: close\r\n\r\n' % len(body) + body)
    return reply


def dribble_reply(conn, stop):
    # The header one byte every 0.2 s (about 15 s in all): each recv succeeds well inside a
    # one-second socket timeout. A real peer can keep this up far longer; the cap only keeps
    # the red run of this test short.
    head = b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 4000\r\n\r\n'
    for byte in head:
        if stop.wait(0.2):
            return
        conn.sendall(bytes([byte]))
    conn.sendall(b' ' * 4000)


class LayaProbeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / 'state'
        patcher = patch.dict(os.environ, windows_runtime_env(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def probe(self, server):
        client.set_mode(self.state, 'shadow', provider='laya', laya=dict(base_url=server.url))
        started = time.monotonic()
        result = client.probe(self.state)
        return result, time.monotonic() - started

    def test_deeply_nested_reply_is_reported_as_invalid_not_raised(self):
        for body in (b'[' * 4000, b'{"":' * 1020 + b'1'):
            with self.subTest(size=len(body)):
                self.assertLessEqual(len(body), 4096)
                result, _ = self.probe(RawServer(self, full_reply(body)))
                self.assertEqual((result['checked'], result['reachable'], result['code']), (True, True, 'response_invalid'))
                self.assertNotIn('status', result)

    def test_malformed_http_reply_is_reported_as_invalid_not_raised(self):
        # http.client raises HTTPException subclasses for these, and HTTPException is not an OSError.
        head = b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n'
        replies = dict(
            bad_status_line=b'garbage\r\n\r\n',
            header_line_too_long=head + b'X: ' + b'a' * 70000 + b'\r\n\r\n{}',
            too_many_headers=head + b''.join(b'X%d: y\r\n' % i for i in range(150)) + b'\r\n{}',
            bad_chunk_size=head + b'Transfer-Encoding: chunked\r\n\r\nzz\r\n{}\r\n0\r\n\r\n',
        )
        for name, data in replies.items():
            with self.subTest(name):
                result, _ = self.probe(RawServer(self, lambda conn, stop, data=data: conn.sendall(data)))
                self.assertEqual((result['checked'], result['reachable'], result['code']), (True, True, 'response_invalid'))
                self.assertNotIn('status', result)

    def test_dribbling_server_cannot_stretch_the_one_second_probe(self):
        result, elapsed = self.probe(RawServer(self, dribble_reply))
        # The dribbled header alone takes about 15 s; generous slack for a loaded CI runner.
        self.assertLess(elapsed, 6, result)
        self.assertEqual((result['checked'], result['reachable'], result['code']), (True, False, 'deadline_exceeded'))

    def test_healthy_reply_still_reports_bounded_fields(self):
        body = json.dumps(dict(status='ok', device='cpu', loaded=['multilingual', 'other'])).encode()
        result, _ = self.probe(RawServer(self, full_reply(body)))
        self.assertEqual((result['reachable'], result['status'], result['device'], result['loaded']),
                         (True, 'ok', 'cpu', ['multilingual']))
        self.assertIs(result['pinned_model_loaded'], True)
        self.assertNotIn('code', result)


if __name__ == '__main__':
    unittest.main()
