"""The plain-HTTP fallback of `yakala isle` has a total deadline: a page that sends its headers or its
body one byte at a time, each byte well inside the per-read timeout, cannot hold the queue."""
from email.message import Message
import io
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as yakala  # noqa: E402
from v3_package_helpers import isolate_user_state  # noqa: E402
isolate_user_state(yakala)  # card locks stay out of the real user state root

NO_TOOLS = {key: None for key in ('npx', 'yt_dlp', 'whisper', 'pdftotext', 'ffmpeg')}
PUBLIC = '8.8.8.8'  # the address the fake resolver gives the "public" test name
BUDGET = 1  # seconds, patched in for FETCH_BUDGET so the test stays short
WAIT = 20  # seconds the test waits for `isle` before calling it stuck; generous for a loaded machine


class FetchDeadlineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault, self.state = Path(self.tmp.name) / 'vault', Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        self.stop = threading.Event()
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen(8)
        self.addCleanup(self.listener.close)
        self.addCleanup(self.stop.set)
        self.dripped = []

    def serve(self, head, tail):
        """Loopback stub for a public site: sends `head` at once, then `tail` one byte at a time."""
        def drip(client):
            try:
                client.recv(65536)
                client.sendall(head)
                for byte in tail:
                    if self.stop.wait(0.05):
                        break
                    client.sendall(bytes([byte]))
                    self.dripped.append(byte)
                self.stop.wait()  # the request never completes on its own
            except OSError:
                pass
            finally:
                client.close()

        def accept():
            while not self.stop.is_set():
                try:
                    client, _ = self.listener.accept()
                except OSError:
                    return
                threading.Thread(target=drip, args=(client,), daemon=True).start()
        threading.Thread(target=accept, daemon=True).start()

    def network(self):
        port, dns, dial = self.listener.getsockname()[1], socket.getaddrinfo, socket.create_connection

        def answer(host, *args, **kwargs):
            if host == 'yavas.example':
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (PUBLIC, args[0] if args else 80))]
            return dns(host, *args, **kwargs)

        def connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
            if address[0] == PUBLIC:
                return dial(('127.0.0.1', port), timeout)
            return dial(address, timeout, source_address)
        return patch.object(socket, 'getaddrinfo', side_effect=answer), \
            patch.object(socket, 'create_connection', side_effect=connect)

    def isle_returns_within_budget(self):
        dns, dial = self.network()
        outcome = {}
        with dns, dial, patch.object(urllib.request, 'getproxies', return_value={}), \
                patch.object(yakala, 'tools', return_value=NO_TOOLS), \
                patch.object(yakala, 'FETCH_BUDGET', BUDGET, create=True):
            hostile = yakala.capture(self.vault, url='http://yavas.example/makale', state=self.state)
            later = yakala.capture(self.vault, text='Kullanicinin sonraki notu. ' * 20, title='Sonraki not',
                                   state=self.state)

            def run():
                outcome['result'] = yakala.process(self.vault, state=self.state)
            worker = threading.Thread(target=run, daemon=True)
            started = time.monotonic()
            worker.start()
            worker.join(WAIT)
            elapsed = time.monotonic() - started
            stuck = worker.is_alive()
            if stuck:  # end the stub so the stuck run finishes before the vault is removed
                self.stop.set()
                worker.join(WAIT)
        self.assertFalse(stuck, 'isle still running after %.0f s (%d bytes dripped)' %
                         (elapsed, len(self.dripped)))
        self.assertLess(elapsed, BUDGET + 10)
        states = {entry['id']: entry['durum'] for entry in outcome['result']['kartlar']}
        self.assertEqual(set(states), {hostile['id'], later['id']})  # the queue goes on past the slow page
        self.assertNotEqual(states[hostile['id']], 'cikarildi')  # no partial page is stored as the source text
        self.assertEqual(states[later['id']], 'cikarildi')
        self.assertTrue(self.dripped)  # the stub really was dripping when the deadline hit

    def test_body_dripped_under_the_read_timeout_stops_at_the_budget(self):
        self.serve(b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 10000000\r\n\r\n<html><body>',
                   b'a' * 100000)
        self.isle_returns_within_budget()

    def test_headers_dripped_under_the_read_timeout_stop_at_the_budget(self):
        self.serve(b'HTTP/1.1 200 OK\r\n', b'X-Yavas: ' + b'a' * 60000)
        self.isle_returns_within_budget()

    def test_a_body_cut_short_of_its_length_is_not_stored_as_the_page(self):
        body = b'<html><body><p>' + b'Uzun makale metni. ' * 40 + b'</p></body></html>'
        for name, length, expected in (('cut', len(body) + 500, 'hata'), ('whole', len(body), 'cikarildi')):
            with self.subTest(name):
                head = b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: %d\r\n\r\n' % length

                def answer(listener=self.listener, reply=head + body):
                    client, _ = listener.accept()
                    with client:
                        client.recv(65536)
                        client.sendall(reply)
                server = threading.Thread(target=answer, daemon=True)
                server.start()
                dns, dial = self.network()
                with dns, dial, patch.object(urllib.request, 'getproxies', return_value={}), \
                        patch.object(yakala, 'tools', return_value=NO_TOOLS):
                    card = yakala.capture(self.vault, url='http://yavas.example/' + name, state=self.state)
                    entry, = yakala.process(self.vault, card_ids=[card['id']], state=self.state)['kartlar']
                server.join(WAIT)
                self.assertEqual(entry['durum'], expected, entry)

    def test_fallback_still_keeps_the_first_5_mb_of_a_larger_page(self):
        page = ('<html><head><title>Buyuk sayfa</title></head><body><p>' + 'Uzun makale metni. ' * 20 +
                '</p><p>' + 'x' * 5_100_000 + '</p></body></html>').encode()

        class Response(io.BytesIO):
            headers = Message()
            headers['Content-Type'] = 'text/html; charset=utf-8'

        opener = Mock()
        opener.open.return_value = Response(page)
        with patch.object(yakala, '_safe_network_url', side_effect=lambda url: url), \
                patch.object(yakala, '_public_opener', return_value=opener):
            text = yakala.via_stdlib('https://example.com/buyuk')
        self.assertTrue(text.startswith('# Buyuk sayfa\n\nUzun makale metni.'))
        self.assertLess(len(text), 5_000_000)


if __name__ == '__main__':
    unittest.main()
