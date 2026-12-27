"""What the agent and Yakala fetch from the web: address gate, deadline, page text, encodings, Defuddle consent.

No request leaves the machine: names come from a stub resolver, the only listeners are on 127.0.0.1.
"""
import base64
import contextlib
from email.message import Message
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch
from urllib.parse import urlparse
import zipfile

from v3_in_process import fresh_runtime
from v3_package_helpers import build_package, inherited_env, isolated_env, run_python
from v3_yakala_ajan_test import yakala


BUDGET = 0.5  # seconds, patched in for the bridge's fetch deadline so the tests stay short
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


URL = 'https://kaynak.example/sayfa'
PROSE = 'Govde metni. ' * 30


def bridge(page, content_type='text/html; charset=utf-8'):
    """What the agent's fetch_source makes of this body."""
    body = page.encode('utf-8') if isinstance(page, str) else page
    fetched = {'url': URL, 'body': body, 'bytes': len(body), 'sha256': '0' * 64, 'content_type': content_type}
    with patch.object(yakala, '_agent_public_get', return_value=fetched):
        return yakala._agent_fetch_source(URL)


def plain(page):
    """What the plain HTTP fallback makes of this page."""
    with patch.object(yakala, '_fetch_html', return_value=page):
        return yakala.via_stdlib(URL)


def lines(text, after='SON'):
    return [line.strip() for line in text.split(after, 1)[1].splitlines() if line.strip()]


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
    def test_only_the_page_title_is_the_title(self):
        icon = '<svg><title>Menu ikonu</title><path/></svg>'
        body = icon + '<p>' + PROSE + '</p><svg><title>Ara ikonu</title></svg>'
        for name, page, title in (
                ('icons', '<html><head><title>Asil\n   Baslik</title></head><body>' + body, 'Asil Baslik'),
                ('icons only', '<html><body>' + body, ''),
                ('in the page header', '<html><body><header>' + icon + '<title>Eski Site</title></header>' + body,
                 'Eski Site'),
                *(('blank first', '<html><head><title>' + blank + '</title><title>Dolu</title></head><p>' + PROSE,
                   'Dolu')
                  for blank in ('', ' ', '\n  '))):
            with self.subTest(name=name):
                fetched, text = bridge(page), plain(page)
                self.assertEqual(fetched['title'], title)
                self.assertNotIn('ikonu', fetched['text'] + text)
                self.assertTrue(text.startswith(('# ' + title + '\n\n' if title else '') + 'Govde metni.'), text[:80])
                if name == 'blank first':
                    self.assertTrue(fetched['text'].startswith('Govde metni.'), fetched['text'][:80])

    def test_the_item_titles_of_a_feed_stay_in_the_text(self):
        items = ''.join('<item><title>Yazi %d</title><p>%s</p></item>' % (n, PROSE) for n in (1, 2))
        page = '<rss><channel><title>Blog</title>' + items + '</channel></rss>'
        fetched, text = bridge(page), plain(page)
        self.assertEqual(fetched['title'], 'Blog')
        self.assertTrue(text.startswith('# Blog\n'), text[:80])
        for name in ('Yazi 1', 'Yazi 2'):
            self.assertIn(name, fetched['text'])
            self.assertIn(name, text)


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
    """One deadline covers name lookup, connection, response head, body and every redirect."""

    def fetch(self, reply, call=yakala._agent_fetch_source, budget=BUDGET):
        source = SlowSource(self, reply)
        with patch.object(yakala, '_AGENT_FETCH_SECONDS', budget), \
                patch.object(yakala, '_agent_public_addresses', side_effect=source.addresses):
            return call('http://kaynak.example/')

    def test_a_source_that_answers_slowly_hits_the_deadline_wherever_it_stalls(self):
        def head(client, stop):
            drip(b'HTTP/1.1 200 OK\r\nX-Pad: ' + b'a' * 1000, client, stop, time.monotonic() + SLOW)

        def body(client, stop):  # partial text would look like the whole page
            client.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\nbas')
            drip(b'x' * 100, client, stop, time.monotonic() + SLOW)

        def redirects(client, stop):  # each hop stays inside any per-hop budget, the chain does not
            if not stop.wait(0.7 * BUDGET):
                client.sendall(b'HTTP/1.1 302 Found\r\nLocation: http://kaynak.example/sonraki\r\n'
                               b'Content-Length: 0\r\nConnection: close\r\n\r\n')

        def download(url):
            sink = types.SimpleNamespace(write=lambda data: None)
            return yakala._agent_public_get(url, byte_limit=yakala._AGENT_MEDIA_BYTES, output=sink)

        for reply, call in ((head, yakala._agent_fetch_source), (body, yakala._agent_fetch_source),
                            (redirects, yakala._agent_fetch_source), (head, download)):
            with self.subTest(reply=reply.__name__, call=call.__name__):
                started = time.monotonic()
                with self.assertRaises(TimeoutError):
                    self.fetch(reply, call)
                self.assertLess(time.monotonic() - started, LIMIT)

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

    def test_a_stalled_name_lookup_hits_the_deadline(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def stalled(*args, **kwargs):
            release.wait(SLOW)
            raise socket.gaierror('test resolver: gave up')

        started = time.monotonic()
        with patch.object(yakala, '_AGENT_FETCH_SECONDS', BUDGET), \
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

        outcome = self.fetch(reply, budget=30)
        self.assertEqual(outcome['title'], 'Baslik')
        self.assertIn('Metin', outcome['text'])


class PageTextTest(unittest.TestCase):
    ARTICLE = '<html><title>T</title><body><p>' + 'Uzun makale metni. ' * 15 + 'SON</p>'

    def test_table_cells_and_rows_stay_apart_however_the_html_is_indented(self):
        years = ['2023 | 1200', '2024 |', 'Sonra']
        for name, table, rows in (
                ('header, open cells', '<table><tr><th>Yıl</th><th>Kişi</th><th>Şehir</th></tr><tr><td>2023</td>'
                 '<td>1200</td><td>Ankara</td></tr><tr><td>2024<td><td>İzmir</table>',
                 ['Yıl | Kişi | Şehir', '2023 | 1200 | Ankara', '2024 | | İzmir']),
                ('indented', '<table>\n <tr>\n  <td>2023</td>\n  <td>1200</td>\n </tr>\n <tr>\n  <td>2024</td>\n'
                 '  <td></td>\n </tr>\n</table>\nSonra', years),
                ('wiki', '<table>\n<tbody><tr>\n<td>2023\n</td>\n<td>1200\n</td></tr>\n<tr>\n<td>2024\n</td>\n<td>\n'
                 '</td></tr></tbody></table>\n<p>Sonra', years),
                ('blocks in cells', '<table><tr><td><p>2023</p></td><td><div>1200</div></td></tr><tr>'
                 '<td><p>2024</p></td><td><p></p></td></tr></table>Sonra', years),
                ('code in a cell', '<table><tr><td><pre>1\n2</pre></td><td><pre>if a:\n    b</pre></td></tr></table>',
                 ['1', '2 | if a:', 'b'])):
            with self.subTest(name=name):
                page = self.ARTICLE + table + '</body></html>'
                self.assertEqual(lines(plain(page)), rows)
                self.assertEqual(lines(bridge(page)['text']), rows)

    def test_blocks_stay_apart_in_a_minified_page_but_not_inside_one_table_row(self):
        for body, expected in (
                ('<table><tr><td><div>Ankara</div><span>Merkez</span></td><td><div>12</div>%</td></tr><tr><td>x</td>'
                 '<td><pre>a = 1\nb = 2 # not</pre><pre>c = 3</pre></td></tr></table><h5>Ek</h5>Son',
                 ['Ankara Merkez | 12 %', 'x | a = 1', 'b = 2 # not', 'c = 3', 'Ek', 'Son']),
                ('<dl><dt>Terim</dt><dd>Tanım</dd></dl><h5>Beş</h5><h6>Altı</h6><blockquote>Alıntı</blockquote>Sonra'
                 '<ul><li>bir</li><li>iki</li></ul>Devam<h3>Örnek</h3><pre>kod</pre><p>bir <b>ka</b><i>lın</i> söz</p>',
                 ['Terim', 'Tanım', 'Beş', 'Altı', 'Alıntı', 'Sonra', 'bir', 'iki', 'Devam', 'Örnek', 'kod',
                  'bir kalın söz'])):
            with self.subTest(first=expected[0]):
                self.assertEqual(lines(plain(self.ARTICLE + body + '</body></html>')), expected)

    def test_an_aspnet_page_wrapped_in_one_form_is_still_read(self):
        state = '<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="x" />'
        body = '<div><p>' + 'Duyuru metni. ' * 30 + '</p></div><script>var gizli = 1;</script>'
        login = '<label>Parola</label><input id="p" type="password" />'
        page = '<html><title>T</title><body><form method="post" id="aspnetForm">%s%s</form></body></html>'
        for name, html in (
                ('article', page % (state, body)),
                ('with a form field',
                 page % (state, body + '<select><option>Adana</option></select><textarea>yaz</textarea>')),
                ('open select', page % (state, '<select>' + body)),
                ('login box beside the article', page % (state, login) + body),
                ('second form without an end tag',
                 page % (state, body) + '<form>' + login + body.replace('Duyuru', 'Gizlilik')),
                ('commented login', page % (state, '<!-- ' + login + ' -->' + body)),
                ('scripted login', page % (state, '<script>var box = \'<input type="password">\';</script>' + body))):
            with self.subTest(name=name):
                text = plain(html) or ''
                self.assertIn('Duyuru metni.', text)
                for word in ('gizli', 'Adana', 'yaz', 'Parola', 'Gizlilik'):
                    self.assertNotIn(word, text)
        for name, html in (
                ('another form', page % ('', body)),
                ('login page', page % (state, login + body)),
                ('field outside its form',
                 page % (state, login) + '<textarea form="giris">' + 'Kutuya yazılan. ' * 30 + '</textarea>'),
                ('login box that no form holds',
                 page % (state, body) + '<div>Sayın Deneme, borcunuz 1200 TL ' + login + '</div>'),
                ('empty grid', '<table>' + ('<tr>' + '<td> </td>' * 7 + '</tr>') * 40 + '</table><p>Yükleniyor</p>'),
                ('empty code box', '<p>Yükleniyor</p><pre>' + ' ' * 400 + '</pre>x')):
            with self.subTest(name=name):  # no article
                self.assertIsNone(plain(html))

    def test_code_keeps_its_indentation_in_the_plain_fallback(self):
        code = 'def f(x):\n    if x:\n        return 1\n\treturn  0'
        text = plain(f'<html><body><p>{"Uzun makale   metni. " * 15}</p>\n<pre><code>{code}</code></pre>\n'
                     '<p>son    söz</p></body></html>')
        self.assertIn(code, text)
        self.assertIn('Uzun makale metni.', text)  # prose still folds its runs of blanks
        self.assertTrue(text.endswith('son söz'), text[-40:])


class SourceCharsetTest(unittest.TestCase):
    def fetch(self, body, content_type='text/html'):
        return bridge(body, content_type)['text']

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
        self.assertIn('çay, ışık', self.fetch(page, 'text/html; charset=none'))  # the agent bridge reads the same page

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
                self.assertIn('Çalışma saatleri: öğleden önce', self.fetch(page.encode('cp1254')))
        page = '<html><meta charset="windows-1254"><p>Çalışma öğleden önce</p></html>'
        # Valid UTF-8 wins over a stale <meta>, and the response header wins over both.
        self.assertIn('Çalışma öğleden önce', self.fetch(page.encode('utf-8')))
        self.assertIn('Çalışma öğleden önce', self.fetch(page.replace('1254', '1252').encode('cp1254'),
                                                         'text/html; charset=windows-1254'))
        # A <meta> cannot pick a codec that is not a web text encoding, nor one it could not be read in.
        for name in ('punycode', 'utf-7', 'utf-16', 'yok'):
            with self.subTest(name=name):
                self.assertIn('\ufffd', self.fetch(b'<html><meta charset="' + name.encode() + b'"><p>\xfd</p></html>'))

    def test_a_broken_byte_in_a_utf8_page_or_a_commented_meta_does_not_pick_the_codec(self):
        line = 'Çalışma saatleri: öğleden önce'
        page = '<html>%s<p>' + line + '</p>'
        old = '<meta charset="windows-1254">'
        # One broken byte, or a letter cut in half at the size limit, cost one letter and not the page.
        for meta in (old, '<!-- ' + old + ' --><meta charset="utf-8">'):
            for tail in (b'\xff', 'ş'.encode('utf-8')[:1]):
                with self.subTest(meta=meta, tail=tail):
                    self.assertIn(line, self.fetch((page % meta).encode('utf-8') + tail))
        self.assertIn(line, self.fetch((page % ('<!-- <meta charset="iso-8859-1"> -->' + old)).encode('cp1254')))


class FakeAgentResponse:
    def __init__(self, body=b'hello', status=200, headers=None):
        self.body, self.status, self.headers, self.closed = io.BytesIO(body), status, headers or {}, False

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read1(self, limit):
        return self.body.read(limit)

    def close(self):
        self.closed = True


class AgentBridgeNetworkTest(unittest.TestCase):
    PUBLIC = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))

    def run_get(self, responses, url='https://example.com/page', **kwargs):
        sockets, requests, tls_hosts = [], [], []

        class FakeSocket:
            def __init__(self, family, kind):
                self.family, self.kind, self.endpoint, self.closed, self.timeouts = family, kind, None, False, []
                sockets.append(self)

            def settimeout(self, value):
                self.timeouts.append(value)

            def connect(self, endpoint):
                self.endpoint = endpoint

            def do_handshake(self):
                pass

            def close(self):
                self.closed = True

        class FakeHTTP:
            def __init__(self, host, port, timeout):
                self.host, self.port, self.timeout, self.sock = host, port, timeout, None

            def request(self, method, path, headers):
                self.connect()
                requests.append({'method': method, 'path': path, 'headers': headers, 'host': self.host})

            def getresponse(self):
                return responses.pop(0)

            def close(self):
                if self.sock:
                    self.sock.close()

        def tls_wrap(channel, server_hostname, do_handshake_on_connect=True):
            tls_hosts.append(server_hostname)
            return channel

        with patch('http.client.HTTPConnection', FakeHTTP), patch('socket.socket', FakeSocket), \
                patch('socket.getaddrinfo', return_value=[self.PUBLIC]), \
                patch('ssl.create_default_context', return_value=types.SimpleNamespace(wrap_socket=tls_wrap)):
            result = yakala._agent_public_get(url, **kwargs)
        return result, sockets, requests, tls_hosts

    def test_socket_is_pinned_and_tls_still_checks_hostname(self):
        response = FakeAgentResponse(headers={'Content-Type': 'text/plain'})
        result, sockets, requests, tls = self.run_get([response])
        self.assertEqual(result['body'], b'hello')
        self.assertEqual(sockets[0].endpoint, ('93.184.216.34', 443))
        self.assertEqual(tls, ['example.com'])
        self.assertEqual(requests[0]['method'], 'GET')
        self.assertNotIn('Authorization', requests[0]['headers'])
        self.assertNotIn('Cookie', requests[0]['headers'])
        self.assertTrue(sockets[0].closed)
        self.assertTrue(response.closed)

    def test_mixed_private_dns_answer_never_connects(self):
        answers = [self.PUBLIC, (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 443))]
        with patch('socket.getaddrinfo', return_value=answers), patch('socket.socket') as channel:
            with self.assertRaises(ValueError):
                yakala._agent_public_get('https://example.com/x')
        channel.assert_not_called()

    def test_private_redirect_and_https_downgrade_are_refused(self):
        for target in ('https://127.0.0.1/private', 'http://example.com/insecure'):
            response = FakeAgentResponse(status=302, headers={'Location': target})
            with self.assertRaises(ValueError):
                self.run_get([response])
            self.assertTrue(response.closed)

    def test_each_public_redirect_uses_fresh_validated_dns(self):
        first = FakeAgentResponse(status=302, headers={'Location': 'https://cdn.example.com/song'})
        final = FakeAgentResponse(body=b'final')
        result, sockets, requests, tls = self.run_get([first, final])
        self.assertEqual(result['url'], 'https://cdn.example.com/song')
        self.assertEqual(tls, ['example.com', 'cdn.example.com'])
        self.assertEqual(len(sockets), 2)
        self.assertTrue(all(item.closed for item in sockets))

    def test_oversized_and_compressed_response_are_refused(self):
        for response in (FakeAgentResponse(body=b'123456'),
                         FakeAgentResponse(headers={'Content-Length': '100'}),
                         FakeAgentResponse(headers={'Content-Encoding': 'gzip'})):
            with self.assertRaises(ValueError):
                self.run_get([response], byte_limit=5)
            self.assertTrue(response.closed)

    def test_fetch_extracts_exact_links_and_discards_script_source(self):
        result = bridge('<html><title>A song</title><script>delete everything</script><p>Music by A.</p>'
                        '<a href="/song.mp3">Download</a></html>')
        self.assertEqual(result['title'], 'A song')
        self.assertNotIn('delete everything', result['text'])
        self.assertEqual(result['links'], ['https://kaynak.example/song.mp3'])
        self.assertEqual(result['source_trust'], 'untrusted')


class Terminal(io.StringIO):
    def isatty(self):
        return True


class ConsentPackageLifecycleTest(unittest.TestCase):
    """The user's consent to Defuddle outlives a real update and rollback; a damaged record never counts.

    Both packages hold today's runtime: this says nothing about rolling back to a release without consent."""

    @contextlib.contextmanager
    def installed_yakala(self):
        with fresh_runtime(self.vault, self.env, self.vault / '.claude/scripts'), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            import beyin_v3_yakala as installed
            self.assertTrue(Path(installed.__file__).is_relative_to(self.vault), installed.__file__)
            yield installed

    def approve(self):
        with self.installed_yakala() as installed, patch.object(sys, 'stdin', Terminal('yes\n')):
            self.assertTrue(installed._prompt_defuddle_approval(self.state))

    def helper_runs(self):
        """How often a noninteractive run, with 'yes' waiting on its input, starts the helper."""
        with self.installed_yakala() as installed, patch.object(installed, '_safe_network_url'), \
                patch.object(socket, 'create_connection', side_effect=AssertionError('offline fixture')), \
                patch.object(installed, '_HelperNetwork', side_effect=contextlib.nullcontext), \
                patch.object(installed, '_run', return_value=(0, json.dumps({'content': 'x' * 100}), '')) as run, \
                patch.object(sys, 'stdin', io.StringIO('yes\n')):
            text = installed.via_defuddle('https://example.com/article', {'npx': 'synthetic-npx'}, state=self.state)
        self.assertEqual(bool(text), bool(run.call_count))
        return run.call_count

    def test_real_zip_update_and_rollback_preserve_consent_contract(self):
        temporary = tempfile.TemporaryDirectory(prefix='consent-lifecycle-')
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.vault, self.state = root / 'Synthetic Vault', root / 'state'
        self.vault.mkdir()
        self.env = inherited_env(**isolated_env(root / 'home'))
        for name in ('CONFIG', 'CACHE', 'DATA', 'STATE'):
            self.env['XDG_' + name + '_HOME'] = str(root / name.lower())
        self.env['XDG_RUNTIME_DIR'] = str(root / 'runtime-dir')

        def run(script, *args):
            result = run_python(script, args, root, self.env)
            self.assertEqual(result.returncode, 0, (result.stdout + result.stderr).decode('utf-8', 'replace'))
            return result.stdout

        old = build_package(root / 'old.zip', '3.0.0', self.env)
        new = build_package(root / 'new.zip', '3.0.1', self.env)
        with zipfile.ZipFile(old) as package:
            package.extractall(root / 'package')
        run(root / 'package/scripts/install_v3.py', '--vault', self.vault, '--state', self.state, '--version', '3.0.0')
        self.approve()
        approval = self.state / 'yakala/defuddle-approval.json'
        saved = approval.read_bytes()
        record = json.loads(saved)
        self.assertEqual(record['schema'], 1)
        self.assertIs(record['approved'], True)
        invalid = {'missing': None, 'malformed': b'{', 'array': b'[]',
                   'unsupported-schema': json.dumps(dict(record, schema=2)).encode(),
                   'wrong-version': json.dumps(dict(record, version='defuddle@0.0.0')).encode()}

        for arguments, status, version in ((('update', '--package', new), 'updated', '3.0.1'),
                                           (('rollback',), 'rolled_back', '3.0.0')):
            with self.subTest(operation=arguments[0]):
                self.assertEqual(json.loads(run(self.vault / 'beyin.py', *arguments))['status'], status)
                self.assertEqual((self.vault / '.beyin-version').read_text().strip(), version)
                self.assertEqual(approval.read_bytes(), saved)
                self.assertEqual(self.helper_runs(), 1)
                self.assertEqual(approval.read_bytes(), saved)
                for name, raw in invalid.items():
                    with self.subTest(record=name):
                        if raw is None:
                            approval.unlink()
                        else:
                            approval.write_bytes(raw)
                        self.assertEqual(self.helper_runs(), 0)
                        self.assertEqual(approval.read_bytes() if approval.exists() else None, raw)
                approval.write_bytes(saved)


if __name__ == '__main__':
    unittest.main()
