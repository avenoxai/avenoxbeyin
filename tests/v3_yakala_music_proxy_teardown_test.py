"""Tests for _AgentMusicProxy teardown race and late-socket leakage."""
from __future__ import annotations

import socket
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_yakala as yakala  # noqa: E402


class YakalaMusicProxyTeardownTest(unittest.TestCase):
    def test_consume_rejects_after_exit(self):
        proxy = yakala._AgentMusicProxy('youtube', time.monotonic() + 30)
        with proxy:
            proxy.consume(1)
        with self.assertRaises(TimeoutError):
            proxy.consume(1)

    def test_late_connect_during_exit_closes_remote_and_leaves_no_channel(self):
        in_connect = threading.Event()
        release_connect = threading.Event()
        remote_a, remote_b = socket.socketpair()
        self.addCleanup(remote_b.close)
        connect_returned = threading.Event()

        def slow_connect(url, deadline, tls=False):
            in_connect.set()
            release_connect.wait(timeout=5)
            connect_returned.set()
            return remote_a

        proxy = yakala._AgentMusicProxy('youtube', time.monotonic() + 30)
        client_response = []

        def send_connect(port, auth):
            sock = socket.create_connection(('127.0.0.1', port), timeout=5)
            try:
                sock.sendall(
                    f'CONNECT www.youtube.com:443 HTTP/1.1\r\n'
                    f'Host: www.youtube.com:443\r\n'
                    f'Proxy-Authorization: {auth}\r\n\r\n'.encode('ascii')
                )
                sock.settimeout(2)
                client_response.append(sock.recv(1024))
            except OSError:
                client_response.append(b'')
            finally:
                sock.close()

        with mock.patch.object(yakala, '_agent_music_connect', side_effect=slow_connect):
            proxy.__enter__()
            port = proxy.server.server_address[1]
            auth = proxy.auth
            t = threading.Thread(target=send_connect, args=(port, auth), daemon=True)
            t.start()
            self.assertTrue(in_connect.wait(timeout=5), 'CONNECT handler never reached _agent_music_connect')

            # Exit while handler is paused inside _agent_music_connect.
            proxy.__exit__(None, None, None)

            # Now let _agent_music_connect return a fresh outbound socket.
            release_connect.set()
            self.assertTrue(connect_returned.wait(timeout=5))
            t.join(timeout=5)
            # Give the handler's finally block a brief moment to settle.
            time.sleep(0.1)

        try:
            self.assertEqual(proxy.channels, set(), 'Closed proxy retained leaked socket(s) in channels')
            self.assertNotIn(
                b'200 Connection Established',
                b''.join(client_response),
                'Closed proxy must not establish a tunnel after __exit__',
            )
            self.assertEqual(remote_a.fileno(), -1, 'Late remote socket was not closed after proxy teardown')
        finally:
            try:
                remote_a.close()
            except OSError:
                pass


if __name__ == '__main__':
    unittest.main()
