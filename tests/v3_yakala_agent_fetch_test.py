"""Agent bridge fetches and the yakala address gate.

- An IPv6 address that carries an IPv4 address inside it (NAT64 64:ff9b::/96, IPv4-compatible,
  IPv4-translated) is public only when that IPv4 address is public; deprecated site-local is never.
- `fetch_source` and `download` have one total deadline: name lookup, connection, response head,
  body and every redirect count against it, so a source that sends a byte every few moments
  cannot hold the bridge.
- `fetch_source` decodes only with web text encodings; another codec named by the source falls
  back to UTF-8.

No request leaves the machine: names come from a stub resolver and the only listeners are on
127.0.0.1. Run from the repository root:
python -m unittest discover -s tests -p v3_yakala_agent_fetch_test.py -v
"""
from email.message import Message
from pathlib import Path
import base64
import io
import socket
import sys
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as yakala  # noqa: E402
from v3_package_helpers import isolate_user_state  # noqa: E402
isolate_user_state(yakala)  # card locks stay out of the real user state root

BUDGET = 1  # seconds, patched in for the bridge's fetch deadline so the tests stay short
SLOW = 8  # seconds a hostile stub keeps a request alive; well above BUDGET
LIMIT = 6  # seconds a bounded call may take on a loaded machine, still clearly below SLOW

# Embedded IPv4 targets that must stay unreachable, written in every IPv6 family that carries one.
PRIVATE_V4 = ('10.0.0.1', '127.0.0.1', '169.254.169.254', '192.168.1.1', '100.64.0.1', '0.0.0.0', '224.0.0.1')
PUBLIC_V4 = '8.8.8.8'


def embedded(v4):
    packed = int(yakala.ipaddress.IPv4Address(v4))
    # The upper 96 bits of each family; the IPv4 address is the low 32 bits.
    return [str(yakala.ipaddress.IPv6Address((prefix << 32) | packed)) for prefix in (
        0x0064ff9b << 64,  # NAT64 well-known prefix 64:ff9b::/96, RFC 6052
        0,  # IPv4-compatible ::a.b.c.d, deprecated
        0xffff << 16,  # IPv4-translated (SIIT) ::ffff:0:a.b.c.d
        0xffff)]  # IPv4-mapped ::ffff:a.b.c.d


def dns(table):
    def resolve(host, port, family=0, type=0, proto=0, flags=0):
        try:
            address = str(yakala.ipaddress.ip_address(host))  # a literal answers for itself
        except ValueError:
            if host not in table:
                raise socket.gaierror('test resolver: unknown name') from None
            address = table[host]
        family = socket.AF_INET6 if ':' in address else socket.AF_INET
        endpoint = (address, int(port), 0, 0) if family == socket.AF_INET6 else (address, int(port))
        return [(family, socket.SOCK_STREAM, 6, '', endpoint)]
    return resolve


class EmbeddedIPv4GateTest(unittest.TestCase):
    def test_literal_urls_with_a_private_embedded_ipv4_are_refused(self):
        for v4 in PRIVATE_V4:
            for v6 in embedded(v4):
                with self.subTest(address=v6), self.assertRaises(yakala._LocalAddress):
                    yakala._safe_source_url('http://[%s]/' % v6)
        with self.assertRaises(yakala._LocalAddress):
            yakala._safe_source_url('http://[fec0::1]/')  # deprecated site-local

    def test_nat64_of_a_public_ipv4_stays_usable(self):
        # On an IPv6-only network with DNS64 every IPv4-only site looks like this.
        nat64 = embedded(PUBLIC_V4)[0]
        self.assertEqual(yakala._safe_source_url('https://[%s]/' % nat64), 'https://[%s]/' % nat64)
        with patch('socket.getaddrinfo', side_effect=dns({'ornek.example': nat64})):
            self.assertEqual(yakala._safe_network_url('https://ornek.example/'), 'https://ornek.example/')
            parsed, addresses = yakala._agent_public_addresses('https://ornek.example/')
        self.assertEqual(addresses, [(socket.AF_INET6, nat64, 443)])

    def test_dns64_answers_for_private_ipv4_are_refused_before_any_connection(self):
        table = {'v4-%d.example' % index: v6 for index, v6 in enumerate(
            v6 for v4 in PRIVATE_V4 for v6 in embedded(v4))}
        table['site-local.example'] = 'fec0::1'
        with patch('socket.getaddrinfo', side_effect=dns(table)), patch('socket.socket') as channel, \
                patch('socket.create_connection') as dial:
            for name in table:
                with self.subTest(name=name, answer=table[name]):
                    with self.assertRaises(ValueError):
                        yakala._safe_network_url('https://%s/' % name)
                    with self.assertRaises(ValueError):
                        yakala._agent_fetch_source('https://%s/' % name)
        channel.assert_not_called()
        dial.assert_not_called()

    def test_egress_guard_refuses_a_dns64_private_target(self):
        """Defuddle and yt-dlp reach the network only through this guard."""
        real_dial = socket.create_connection
        dialled = []

        def dial(address, *args, **kwargs):
            if address[0] == '127.0.0.1':
                return real_dial(address, *args, **kwargs)
            dialled.append(address[0])
            raise OSError('test: outbound dial recorded, not made')

        guard = yakala._EgressGuard({})
        self.addCleanup(guard.close)
        proxy = urlparse(guard.url)
        port = proxy.port
        # The guard serves only its own helper: without the run's login it answers 407 before it
        # looks at the target, so the gate under test is reached only by an authenticated request.
        login = base64.b64encode(('%s:%s' % (proxy.username, proxy.password)).encode()).decode()
        auth = ('Proxy-Authorization: Basic %s\r\n' % login).encode()
        table = {'imds.example': embedded('169.254.169.254')[0], 'intranet.example': embedded('10.0.0.1')[0]}
        with patch('socket.getaddrinfo', side_effect=dns(table)), patch('socket.create_connection', side_effect=dial):
            for target in (b'imds.example:443', b'intranet.example:80', b'[64:ff9b::a00:1]:443'):
                client = real_dial(('127.0.0.1', port), 10)
                try:
                    client.settimeout(10)
                    client.sendall(b'CONNECT ' + target + b' HTTP/1.1\r\nHost: ' + target + b'\r\n' + auth + b'\r\n')
                    reply = client.recv(200)
                finally:
                    client.close()
                with self.subTest(target=target):
                    self.assertTrue(reply.startswith(b'HTTP/1.1 403'), reply[:80])
        self.assertEqual(dialled, [])


class PageTitleTest(unittest.TestCase):
    PAGE = ('<html><head><title>Asil\n   Baslik</title></head><body><svg><title>Menu ikonu</title><path/></svg>'
            '<p>' + 'Govde metni. ' * 30 + '</p><svg><title>Ara ikonu</title></svg></body></html>')
    BODY_ONLY = '<html><body><svg><title>Menu ikonu</title></svg><p>' + 'Govde metni. ' * 30 + '</p></body></html>'

    def test_an_svg_icon_title_is_not_the_page_title(self):
        def agent(page):
            fetched = {'url': 'https://kaynak.example/', 'body': page.encode(), 'bytes': len(page),
                       'sha256': '0' * 64, 'content_type': 'text/html'}
            with patch.object(yakala, '_agent_public_get', return_value=fetched):
                return yakala._agent_fetch_source(fetched['url'])

        self.assertEqual(agent(self.PAGE)['title'], 'Asil Baslik')
        self.assertEqual(agent(self.BODY_ONLY)['title'], '')
        self.assertNotIn('ikonu', agent(self.PAGE)['text'])

    def test_the_plain_fetch_writes_one_heading_line(self):
        for page, first in ((self.PAGE, '# Asil Baslik'), (self.BODY_ONLY, 'Govde metni.')):
            with self.subTest(first=first), patch.object(yakala, '_fetch_html', return_value=page):
                text = yakala.via_stdlib('https://kaynak.example/')
                self.assertTrue(text.splitlines()[0].startswith(first), text[:80])
                self.assertNotIn('ikonu', text)

    def read_both(self, page):
        """The (title, text) of the agent's reader and the whole text of the plain one, for the same page."""
        fetched = {'url': 'https://kaynak.example/', 'body': page.encode(), 'bytes': len(page),
                   'sha256': '0' * 64, 'content_type': 'text/html'}
        with patch.object(yakala, '_agent_public_get', return_value=fetched), \
                patch.object(yakala, '_fetch_html', return_value=page):
            agent = yakala._agent_fetch_source(fetched['url'])
            return agent['title'], agent['text'], yakala.via_stdlib(fetched['url'])

    def test_a_blank_title_does_not_hide_the_filled_one(self):
        body = '<p>' + 'Govde metni. ' * 30 + '</p>'
        for blank in ('', ' ', '\n  '):
            with self.subTest(blank=blank):
                title, text, plain = self.read_both(
                    '<html><head><title>' + blank + '</title><title>Dolu</title></head>' + body + '</html>')
                self.assertEqual(title, 'Dolu')
                self.assertTrue(text.startswith('Govde metni.'), text[:80])
                self.assertTrue(plain.startswith('# Dolu\n\nGovde metni.'), plain[:80])

    def test_a_title_inside_a_page_header_is_still_the_page_title(self):
        icon = '<svg><title>Menu ikonu</title></svg>'
        title, text, plain = self.read_both('<html><body><header>' + icon + '<title>Eski Site</title></header>'
                                            '<p>' + 'Govde metni. ' * 30 + '</p></body></html>')
        self.assertEqual(title, 'Eski Site')
        self.assertTrue(plain.startswith('# Eski Site\n\nGovde metni.'), plain[:80])
        self.assertNotIn('ikonu', text + plain)

    def test_the_item_titles_of_a_feed_stay_in_the_text(self):
        items = ''.join('<item><title>Yazi %d</title><p>%s</p></item>' % (n, 'Govde metni. ' * 20) for n in (1, 2))
        title, text, plain = self.read_both('<rss><channel><title>Blog</title>' + items + '</channel></rss>')
        self.assertEqual(title, 'Blog')
        self.assertTrue(plain.startswith('# Blog\n'), plain[:80])
        for name in ('Yazi 1', 'Yazi 2'):
            self.assertIn(name, text)
            self.assertIn(name, plain)


class SlowSource:
    """A loopback stand-in for a public source that answers as slowly as it likes."""

    def __init__(self, test, reply):
        self.reply, self.stop = reply, threading.Event()
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]
        test.addCleanup(self.listener.close)
        test.addCleanup(self.stop.set)
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while not self.stop.is_set():
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.answer, args=(client,), daemon=True).start()

    def answer(self, client):
        try:
            client.settimeout(SLOW + 5)
            client.recv(65536)
            self.reply(client, self.stop)
        except OSError:
            pass
        finally:
            client.close()

    def addresses(self, url):
        # The real resolver refuses loopback; this stands in for a public answer.
        return urlparse(url), [(socket.AF_INET, '127.0.0.1', self.port)]


def drip(data, client, stop, until):
    for byte in data:
        if time.monotonic() > until or stop.wait(0.2):
            return False
        client.sendall(bytes([byte]))
    return True


class TotalDeadlineTest(unittest.TestCase):
    def fetch(self, reply, call=None):
        source = SlowSource(self, reply)
        started = time.monotonic()
        with patch.object(yakala, '_AGENT_FETCH_SECONDS', BUDGET, create=True), \
                patch.object(yakala, '_agent_public_addresses', side_effect=source.addresses):
            try:
                outcome = (call or yakala._agent_fetch_source)('http://kaynak.example/')
            except Exception as exc:  # the type is asserted below
                outcome = exc
        return outcome, time.monotonic() - started

    def test_a_response_head_sent_a_byte_at_a_time_hits_the_deadline(self):
        def reply(client, stop):
            until = time.monotonic() + SLOW
            if drip(b'HTTP/1.1 200 OK\r\nX-Pad: ' + b'a' * 1000, client, stop, until):
                return
            client.sendall(b'\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n\r\nok')

        outcome, elapsed = self.fetch(reply)
        self.assertIsInstance(outcome, TimeoutError, outcome)
        self.assertLess(elapsed, LIMIT)

    def test_socket_can_time_out_just_before_the_shared_clock_expires(self):
        # The OS and our monotonic clock need not cross the boundary on
        # exactly the same tick. This test performs no real lookup or GET.
        url = 'http://kaynak.example/'
        addresses = [(socket.AF_INET, '127.0.0.1', 12345)] * 2
        for error in (TimeoutError, ConnectionRefusedError):
            with self.subTest(error=error), \
                    patch.object(yakala, '_agent_public_addresses_until', return_value=(urlparse(url), addresses)), \
                    patch('http.client.HTTPConnection.request', side_effect=error('INTERNAL_DETAIL')) as request:
                with self.assertRaises(OSError) as result:
                    yakala._agent_fetch_source(url)
                self.assertEqual(request.call_count, 2)
                self.assertEqual(isinstance(result.exception, TimeoutError), error is TimeoutError)
                self.assertNotIn('INTERNAL_DETAIL', str(result.exception))

    def test_a_redirect_chain_shares_one_deadline(self):
        def reply(client, stop):
            # Each hop stays inside any per-hop budget, the chain as a whole does not.
            if stop.wait(0.7):
                return
            client.sendall(b'HTTP/1.1 302 Found\r\nLocation: http://kaynak.example/sonraki\r\n'
                           b'Content-Length: 0\r\nConnection: close\r\n\r\n')

        outcome, elapsed = self.fetch(reply)
        self.assertIsInstance(outcome, TimeoutError, outcome)
        self.assertLess(elapsed, LIMIT)

    def test_a_body_without_length_that_stalls_is_a_timeout_not_partial_text(self):
        def reply(client, stop):
            client.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\nbas')
            drip(b'x' * 100, client, stop, time.monotonic() + SLOW)

        outcome, elapsed = self.fetch(reply)
        self.assertIsInstance(outcome, TimeoutError, outcome)
        self.assertLess(elapsed, LIMIT)

    def test_download_has_the_same_deadline(self):
        def reply(client, stop):
            drip(b'HTTP/1.1 200 OK\r\nX-Pad: ' + b'a' * 1000, client, stop, time.monotonic() + SLOW)

        def download(url):
            sink = type('Sink', (), {'write': lambda self, data: None})()
            return yakala._agent_public_get(url, byte_limit=yakala._AGENT_MEDIA_BYTES, output=sink)

        outcome, elapsed = self.fetch(reply, download)
        self.assertIsInstance(outcome, TimeoutError, outcome)
        self.assertLess(elapsed, LIMIT)

    def test_a_stalled_name_lookup_hits_the_deadline(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def stalled(*args, **kwargs):
            release.wait(SLOW)
            raise socket.gaierror('test resolver: gave up')

        started = time.monotonic()
        with patch.object(yakala, '_AGENT_FETCH_SECONDS', BUDGET, create=True), \
                patch('socket.getaddrinfo', side_effect=stalled), patch('socket.socket') as channel:
            with self.assertRaises(TimeoutError):
                yakala._agent_fetch_source('https://yavas-dns.example/')
        self.assertLess(time.monotonic() - started, LIMIT)
        channel.assert_not_called()

    def test_a_prompt_source_still_answers(self):
        page = b'<html><title>Baslik</title><p>Metin</p></html>'

        def reply(client, stop):
            client.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: %d\r\n'
                           b'Connection: close\r\n\r\n%s' % (len(page), page))

        outcome, elapsed = self.fetch(reply)
        self.assertIsInstance(outcome, dict, outcome)
        self.assertEqual(outcome['title'], 'Baslik')
        self.assertIn('Metin', outcome['text'])


class TableTextTest(unittest.TestCase):
    PAGE = ('<html><title>Nüfus</title><body><p>' + 'Uzun makale metni. ' * 15 + '</p><table><tr><th>Yıl</th><th>Kişi</th><th>Şehir</th></tr>'
            '<tr><td>2023</td><td>1200</td><td>Ankara</td></tr><tr><td>2024<td><td>İzmir</table></body></html>')
    ROWS = ['Yıl | Kişi | Şehir', '2023 | 1200 | Ankara', '2024 | | İzmir']

    def rows(self, text):
        return [line.strip() for line in text.splitlines() if '|' in line]

    def test_cells_stay_apart_in_the_plain_http_fallback(self):
        with patch.object(yakala, '_fetch_html', return_value=self.PAGE):
            self.assertEqual(self.rows(yakala.via_stdlib('https://kaynak.example/sayfa')), self.ROWS)

    def test_an_aspnet_page_wrapped_in_one_form_is_still_read(self):
        state = '<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="x" />'
        body = '<div><p>' + 'Duyuru metni. ' * 30 + '</p></div><script>var gizli = 1;</script>'
        page = '<html><title>T</title><body><form method="post" id="aspnetForm">%s%s</form></body></html>'
        with patch.object(yakala, '_fetch_html', return_value=page % (state, body)):
            text = yakala.via_stdlib('https://kaynak.example/sayfa')
        self.assertIn('Duyuru metni.', text or '')
        self.assertNotIn('gizli', text)
        with patch.object(yakala, '_fetch_html', return_value=page % ('', body)):
            self.assertIsNone(yakala.via_stdlib('https://kaynak.example/sayfa'))  # another form stays out
        extra = '<select><option>Adana</option></select><textarea>yaz</textarea>'
        with patch.object(yakala, '_fetch_html', return_value=page % (state, body + extra)):
            text = yakala.via_stdlib('https://kaynak.example/sayfa')
        self.assertIn('Duyuru metni.', text)
        for word in ('Adana', 'yaz'):
            self.assertNotIn(word, text)
        with patch.object(yakala, '_fetch_html', return_value=page % (state, '<select>' + body)):
            self.assertIn('Duyuru metni.', yakala.via_stdlib('https://kaynak.example/sayfa') or '')
        login = '<label>Parola</label><input id="p" type="password" />'
        with patch.object(yakala, '_fetch_html', return_value=page % (state, login + body)):
            self.assertIsNone(yakala.via_stdlib('https://kaynak.example/sayfa'))  # a login page is no article
        with patch.object(yakala, '_fetch_html', return_value=page % (state, login) + body):
            text = yakala.via_stdlib('https://kaynak.example/sayfa')  # a login box beside the article
        self.assertIn('Duyuru metni.', text or '')
        self.assertNotIn('Parola', text)
        outside = '<textarea form="giris">' + 'Kutuya yazılan. ' * 30 + '</textarea>'
        with patch.object(yakala, '_fetch_html', return_value=page % (state, login) + outside):
            self.assertIsNone(yakala.via_stdlib('https://kaynak.example/sayfa'))
        with patch.object(yakala, '_fetch_html', return_value=page % (state, body) + '<form>' + login + body.replace('Duyuru', 'Gizlilik')):
            text = yakala.via_stdlib('https://kaynak.example/sayfa')  # its form has no end tag
        self.assertIn('Duyuru metni.', text or '')
        self.assertNotIn('Gizlilik', text)
        outside = page % (state, body) + '<div>Sayın Deneme, borcunuz 1200 TL ' + login + '</div>'
        with patch.object(yakala, '_fetch_html', return_value=outside):
            self.assertIsNone(yakala.via_stdlib('https://kaynak.example/sayfa'))  # a box that no form holds
        for unseen in ('<!-- ' + login + ' -->', '<script>var box = \'<input type="password">\';</script>'):
            with patch.object(yakala, '_fetch_html', return_value=page % (state, unseen + body)):
                self.assertIn('Duyuru metni.', yakala.via_stdlib('https://kaynak.example/sayfa') or '')

    def test_cells_and_rows_stay_apart_for_the_agent_bridge(self):
        fetched = {'url': 'https://kaynak.example/sayfa', 'body': self.PAGE.encode('utf-8'), 'bytes': len(self.PAGE),
                   'sha256': '0' * 64, 'content_type': 'text/html; charset=utf-8'}
        with patch.object(yakala, '_agent_public_get', return_value=fetched):
            self.assertEqual(self.rows(yakala._agent_fetch_source(fetched['url'])['text']), self.ROWS)

    def both(self, table):
        """The lines after the article's own paragraph, from the plain fallback and from the agent bridge."""
        page = f'<html><title>T</title><body><p>{"Uzun makale metni. " * 15}SON</p>{table}</body></html>'
        with patch.object(yakala, '_fetch_html', return_value=page):
            texts = [yakala.via_stdlib('https://kaynak.example/sayfa')]
        fetched = {'url': 'https://kaynak.example/sayfa', 'body': page.encode('utf-8'), 'bytes': len(page),
                   'sha256': '0' * 64, 'content_type': 'text/html; charset=utf-8'}
        with patch.object(yakala, '_agent_public_get', return_value=fetched):
            texts.append(yakala._agent_fetch_source(fetched['url'])['text'])
        return [[line.strip() for line in text.split('SON', 1)[1].splitlines() if line.strip()] for text in texts]

    def test_a_row_stays_on_one_line_however_the_html_is_indented(self):
        rows = ['2023 | 1200', '2024 |', 'Sonra']
        for name, table in {
            'indented': '<table>\n <tr>\n  <td>2023</td>\n  <td>1200</td>\n </tr>\n <tr>\n  <td>2024</td>\n  <td></td>\n </tr>\n</table>\nSonra',
            'wiki': '<table>\n<tbody><tr>\n<td>2023\n</td>\n<td>1200\n</td></tr>\n<tr>\n<td>2024\n</td>\n<td>\n</td></tr></tbody></table>\n<p>Sonra',
            'blocks in cells': '<table><tr><td><p>2023</p></td><td><div>1200</div></td></tr><tr><td><p>2024</p></td><td><p></p></td></tr></table>Sonra',
        }.items():
            with self.subTest(name):
                self.assertEqual(self.both(table), [rows, rows])

    def test_code_in_a_cell_keeps_its_lines(self):
        table = '<table><tr><td><pre>1\n2</pre></td><td><pre>if a:\n    b</pre></td></tr></table>'
        self.assertEqual(self.both(table), [['1', '2 | if a:', 'b']] * 2)

    def test_a_block_in_a_table_cell_does_not_break_its_row(self):
        page = (f'<html><body><p>{"Uzun makale metni. " * 15}SON</p><table><tr><td><div>Ankara</div><span>Merkez</span></td>'
                '<td><div>12</div>%</td></tr><tr><td>x</td><td><pre>a = 1\nb = 2 # not</pre><pre>c = 3</pre></td></tr></table><h5>Ek</h5>Son</body></html>')
        with patch.object(yakala, '_fetch_html', return_value=page):
            text = yakala.via_stdlib('https://kaynak.example/sayfa')
        self.assertEqual([line.strip() for line in text.split('SON', 1)[1].splitlines() if line.strip()],
                         ['Ankara Merkez | 12 %', 'x | a = 1', 'b = 2 # not', 'c = 3', 'Ek', 'Son'])

    def test_blocks_of_a_minified_page_do_not_run_together(self):
        page = (f'<html><body><p>{"Uzun makale metni. " * 15}SON</p><dl><dt>Terim</dt><dd>Tanım</dd></dl><h5>Beş</h5>'
                '<h6>Altı</h6><blockquote>Alıntı</blockquote>Sonra<ul><li>bir</li><li>iki</li></ul>Devam'
                '<h3>Örnek</h3><pre>kod</pre><p>bir <b>ka</b><i>lın</i> söz</p></body></html>')
        with patch.object(yakala, '_fetch_html', return_value=page):
            text = yakala.via_stdlib('https://kaynak.example/sayfa')
        self.assertEqual([line for line in text.split('SON', 1)[1].splitlines() if line],
                         ['Terim', 'Tanım', 'Beş', 'Altı', 'Alıntı', 'Sonra', 'bir', 'iki', 'Devam', 'Örnek', 'kod',
                          'bir kalın söz'])

    def test_an_empty_grid_is_not_taken_for_an_article(self):
        page = '<html><body><table>' + ('<tr>' + '<td> </td>' * 7 + '</tr>') * 40 + '</table><p>Yükleniyor</p></body></html>'
        with patch.object(yakala, '_fetch_html', return_value=page):
            self.assertIsNone(yakala.via_stdlib('https://kaynak.example/sayfa'))


    def test_an_empty_code_box_is_not_taken_for_an_article(self):
        page = '<html><body><p>Yükleniyor</p><pre>' + ' ' * 400 + '</pre>x</body></html>'
        with patch.object(yakala, '_fetch_html', return_value=page):
            self.assertIsNone(yakala.via_stdlib('https://kaynak.example/sayfa'))

    def test_code_keeps_its_indentation_in_the_plain_fallback(self):
        code = 'def f(x):\n    if x:\n        return 1\n\treturn  0'
        page = f'<html><body><p>{"Uzun makale   metni. " * 15}</p>\n<pre><code>{code}</code></pre>\n<p>son    söz</p></body></html>'
        with patch.object(yakala, '_fetch_html', return_value=page):
            text = yakala.via_stdlib('https://kaynak.example/sayfa')
        self.assertIn(code, text)
        self.assertIn('Uzun makale metni.', text)  # prose still folds its runs of blanks
        self.assertTrue(text.endswith('son söz'), text[-40:])


class SourceCharsetTest(unittest.TestCase):
    def fetch(self, body, content_type):
        fetched = {'url': 'https://kaynak.example/sayfa', 'body': body, 'bytes': len(body),
                   'sha256': '0' * 64, 'content_type': content_type}
        with patch.object(yakala, '_agent_public_get', return_value=fetched):
            return yakala._agent_fetch_source(fetched['url'])['text']

    def test_an_unknown_header_charset_does_not_lose_the_page_in_the_plain_http_fallback(self):
        line = 'Uzun makale metni: çay, ışık. ' * 15
        for charset, encoding in (('utf8mb4', 'utf-8'), ('utf8_general_ci', 'utf-8'), ('none', 'utf-8'),
                                  ('windows-1254', 'cp1254'), ('UTF-8', 'utf-8'), ('cp857', 'cp857'),
                                  ('macturkish', 'mac_turkish')):
            headers = Message()
            headers['Content-Type'] = 'text/html; charset=' + charset
            response = io.BytesIO(('<title>T</title><p>' + line + '</p>').encode(encoding))
            response.headers = headers
            with self.subTest(charset=charset), patch.object(yakala, '_safe_network_url'), \
                    patch.object(yakala, '_public_opener') as opener:
                opener.return_value.open.return_value = response
                self.assertIn(line.strip(), yakala.via_stdlib('https://kaynak.example/sayfa') or '')

    def test_an_unknown_header_charset_still_leaves_the_page_its_own_meta(self):
        page = '<meta charset="windows-1254"><p>çay, ışık</p>'.encode('cp1254')
        for named in (None, '', 'none', 'utf8mb4', 'turkish'):
            with self.subTest(named=named):
                self.assertEqual(yakala._page_charset(named, page), 'cp1254')
        self.assertEqual(yakala._page_charset('utf-8', page), 'utf-8')  # a real name still wins
        fetched = {'url': 'https://kaynak.example/', 'body': page, 'bytes': len(page), 'sha256': '0' * 64,
                   'content_type': 'text/html; charset=none'}
        with patch.object(yakala, '_agent_public_get', return_value=fetched):  # the agent bridge reads the same page
            self.assertIn('çay, ışık', yakala._agent_fetch_source(fetched['url'])['text'])

    def test_a_codec_that_is_not_a_web_text_encoding_falls_back_to_utf8(self):
        for charset, body in (('punycode', b'abc-def'), ('utf-7', b'+AGEAYgBj-'), ('unicode_escape', b'\\u0041'),
                              ('raw_unicode_escape', b'\\u0041'), ('idna', b'xn--abc'), ('rot13', b'nop'),
                              ('hex', b'4142'), ('base64', b'QUJD')):
            with self.subTest(charset=charset):
                self.assertEqual(self.fetch(body, 'text/plain; charset=' + charset), body.decode('utf-8'))

    def test_a_large_punycode_body_is_not_decoded_as_punycode(self):
        body = b'-' + b'9' * (yakala._AGENT_NOTE_BYTES - 1)
        self.assertEqual(self.fetch(body, 'text/plain; charset="punycode"'), body.decode('ascii'))

    def test_web_encodings_are_still_honored(self):
        for charset, body, text in (('windows-1254', b'\xfd\xfe\xf0', 'ışğ'), ('ISO-8859-9', b'\xfd', 'ı'),
                                    ('utf-8', 'çay'.encode('utf-8'), 'çay'), ('latin1', b'caf\xe9', 'café'),
                                    ('shift_jis', 'テスト'.encode('shift_jis'), 'テスト'),
                                    ('koi8-r', 'мир'.encode('koi8-r'), 'мир'),
                                    ('UTF-16LE', 'ab'.encode('utf-16-le'), 'ab'),
                                    ('gb18030', '中文'.encode('gb18030'), '中文')):
            with self.subTest(charset=charset):
                self.assertEqual(self.fetch(body, 'text/plain; charset=' + charset), text)
        self.assertEqual(self.fetch('çay'.encode('utf-8'), 'text/plain; charset=yok-boyle-bir-kod'), 'çay')


    def test_a_charset_named_only_in_the_page_is_honored(self):
        for meta in ('<meta charset="windows-1254">', "<META CHARSET='iso-8859-9'>",
                     '<meta http-equiv="Content-Type" content="text/html; charset=windows-1254">'):
            with self.subTest(meta=meta):
                page = '<html><head>' + meta + '<title>Işık</title></head><p>Çalışma saatleri: öğleden önce</p></html>'
                self.assertIn('Çalışma saatleri: öğleden önce', self.fetch(page.encode('cp1254'), 'text/html'))
        page = '<html><meta charset="windows-1254"><p>Çalışma öğleden önce</p></html>'
        # Valid UTF-8 wins over a stale <meta>, and the response header wins over both.
        self.assertIn('Çalışma öğleden önce', self.fetch(page.encode('utf-8'), 'text/html'))
        self.assertIn('Çalışma öğleden önce', self.fetch(page.replace('1254', '1252').encode('cp1254'),
                                                         'text/html; charset=windows-1254'))
        # A <meta> cannot pick a codec that is not a web text encoding, nor one it could not be read in.
        for name in ('punycode', 'utf-7', 'utf-16', 'yok'):
            with self.subTest(name=name):
                self.assertIn('\ufffd', self.fetch(b'<html><meta charset="' + name.encode() + b'"><p>\xfd</p></html>', 'text/html'))

    def test_a_broken_byte_in_a_utf8_page_or_a_commented_meta_does_not_pick_the_codec(self):
        line = 'Çalışma saatleri: öğleden önce'
        page = '<html>%s<p>' + line + '</p>'
        old = '<meta charset="windows-1254">'
        # One broken byte, or a letter cut in half at the size limit, cost one letter and not the page.
        for meta in (old, '<!-- ' + old + ' --><meta charset="utf-8">'):
            for tail in (b'\xff', 'ş'.encode('utf-8')[:1]):
                with self.subTest(meta=meta, tail=tail):
                    self.assertIn(line, self.fetch((page % meta).encode('utf-8') + tail, 'text/html'))
        self.assertIn(line, self.fetch((page % ('<!-- <meta charset="iso-8859-1"> -->' + old)).encode('cp1254'), 'text/html'))


class MetaPropertyTest(unittest.TestCase):
    def fetch(self, page):
        fetched = {'url': 'https://kaynak.example/sayfa', 'body': page.encode('utf-8'), 'bytes': len(page),
                   'sha256': '0' * 64, 'content_type': 'text/html; charset=utf-8'}
        with patch.object(yakala, '_agent_public_get', return_value=fetched):
            return yakala._agent_fetch_source(fetched['url'])

    def test_a_valueless_meta_property_does_not_fail_and_og_media_links_stay(self):
        page = (
            '<html><head><title>Ornek</title>'
            '<meta property>'
            '<meta property content="https://kaynak.example/yoksay.mp4">'
            '<meta property="og:video" content="https://kaynak.example/video.mp4">'
            '<meta property="og:audio" content="https://kaynak.example/ses.mp3">'
            '</head><body><p>Govde metni.</p></body></html>'
        )
        result = self.fetch(page)
        self.assertEqual(result['title'], 'Ornek')
        self.assertIn('Govde metni.', result['text'])
        self.assertEqual(
            result['links'],
            ['https://kaynak.example/video.mp4', 'https://kaynak.example/ses.mp3'],
        )


if __name__ == '__main__':
    unittest.main()
