from email.message import Message
import threading
import io
import time
from unittest.mock import Mock, patch
import urllib.request

from v3_yakala_helpers import NO_TOOLS, YakalaCase, internet, yakala

from v3_yakala_agent_fetch_test import BUDGET, LIMIT, drip, loopback

class FetchDeadlineTest(YakalaCase):
    def server(self, reply):
        self.start(*internet(loopback(self, reply)), patch.object(urllib.request, 'getproxies', return_value={}))

    def slow_queue(self, head):
        started = threading.Event()
        def reply(client, stop):
            started.set()
            drip(client, stop, head)
        self.server(reply)
        hostile = yakala.capture(self.vault, url='http://yavas.example/makale', state=self.state)
        later = yakala.capture(self.vault, text='Kullanicinin sonraki notu. ' * 20, state=self.state)
        with patch.object(yakala, 'tools', return_value=NO_TOOLS), patch.object(yakala, 'FETCH_BUDGET', BUDGET):
            before = time.monotonic()
            entries = yakala.process(self.vault, state=self.state)['kartlar']
            self.assertLess(time.monotonic() - before, LIMIT)
        self.assertTrue(started.is_set())
        states = {entry['id']: entry['durum'] for entry in entries}
        self.assertEqual(states, {hostile['id']: 'hata', later['id']: 'cikarildi'})

    def test_body_dripped_under_the_read_timeout_stops_at_the_budget(self):
        self.slow_queue(b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 10000000\r\n\r\n<html><body>')

    def test_headers_dripped_under_the_read_timeout_stop_at_the_budget(self):
        self.slow_queue(b'HTTP/1.1 200 OK\r\nX-Yavas: ')

    def test_a_body_cut_short_of_its_length_is_not_stored_as_the_page(self):
        body = b'<html><body><p>' + b'Uzun makale metni. ' * 40 + b'</p></body></html>'
        for name, length, expected in (('cut', len(body) + 500, 'hata'), ('whole', len(body), 'cikarildi')):
            with self.subTest(name):
                head = b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: %d\r\n\r\n' % length

                dns, dial = internet(loopback(self, lambda client, stop, data=head + body: client.sendall(data)))
                with dns, dial, patch.object(urllib.request, 'getproxies', return_value={}):
                    entry, _ = self.isle(yakala.capture(self.vault, url='http://yavas.example/' + name)['id'])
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
