from email.message import Message
import io
import socket
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlparse

from v3_yakala_helpers import dns_rows, fake_dns, serve, yakala

BUDGET, LIMIT, SLOW = 0.4, 3, 8  # seconds, allow scheduler slack but stop before the server does

PRIVATE_V4 = ('10.0.0.1', '127.0.0.1', '169.254.169.254', '192.168.1.1', '100.64.0.1', '0.0.0.0', '224.0.0.1')

def plain(page):
    with patch.object(yakala, '_fetch_html', return_value=page):
        return yakala.via_stdlib('https://kaynak.example/sayfa')

def agent(body, content_type='text/html'):
    body = body.encode('utf-8') if isinstance(body, str) else body
    fetched = {'url': 'https://kaynak.example/sayfa', 'body': body, 'bytes': len(body),
               'sha256': '0' * 64, 'content_type': content_type}
    with patch.object(yakala, '_agent_public_get', return_value=fetched):
        return yakala._agent_fetch_source(fetched['url'])

class EmbeddedIPv4GateTest(unittest.TestCase):
    def test_private_literals_and_dns_answers_never_reach_a_socket(self):
        # NAT64, IPv4 compatible, translated, mapped, and deprecated site-local.
        addresses = ['fec0::1'] + [prefix + ip for prefix in ('64:ff9b::', '::', '::ffff:0:', '::ffff:')
                                    for ip in PRIVATE_V4]
        with patch('socket.socket') as channel, patch('socket.create_connection') as dial:
            for ip in addresses:
                with self.subTest(ip=ip), fake_dns(ip):
                    self.assertRaises(yakala._LocalAddress, yakala._safe_source_url, f'http://[{ip}]/')
                    for reader in (yakala._safe_network_url, yakala._agent_fetch_source):
                        self.assertRaises(ValueError, reader, 'https://ornek.example/')
        channel.assert_not_called()
        dial.assert_not_called()

        with fake_dns('64:ff9b::808:808'):
            self.assertTrue(yakala._safe_network_url('https://ornek.example/'))
            self.assertTrue(yakala._agent_public_addresses('https://ornek.example/')[1])

    def test_private_dns64_targets_are_blocked_for_helpers_too(self):
        from v3_yakala_egress_test import ask
        guard = yakala._EgressGuard({})
        self.addCleanup(guard.close)
        original = socket.create_connection
        def loopback_only(address, *args, **kwargs):
            self.assertEqual(address, ('127.0.0.1', urlparse(guard.url).port))
            return original(address, *args, **kwargs)
        def resolve(name, port, *args, **kwargs):
            return dns_rows(name if name == '127.0.0.1' else '64:ff9b::a9fe:a9fe', port=port)
        with patch.object(socket, 'create_connection', loopback_only), patch.object(socket, 'getaddrinfo', resolve):
            for host in ('imds.example:443', '[64:ff9b::a00:1]:443'):
                reply = ask(guard.url, f'CONNECT {host} HTTP/1.1\r\nHost: {host}\r\n\r\n'.encode())
                self.assertTrue(reply.startswith(b'HTTP/1.1 403'), reply[:80])

class PageTitleTest(unittest.TestCase):
    def test_titles_in_both_readers(self):
        body = '<p>' + 'Govde metni. ' * 30 + '</p>'
        icon = '<svg><title>Menu ikonu</title></svg>'
        cases = [(icon, ''), ('<header>' + icon + '<title>Eski Site</title></header>', 'Eski Site'),
                 ('<title>Asil\n   Baslik</title>' + icon, 'Asil Baslik')]
        cases.extend((f'<title>{blank}</title><title>Dolu</title>', 'Dolu') for blank in ('', ' ', '\n  '))
        for head, title in cases:
            with self.subTest(head=head):
                page = f'<html><body>{head}{body}{icon}</body></html>'
                result, whole = agent(page), plain(page)
                self.assertEqual(result['title'], title)
                self.assertNotIn('ikonu', result['text'] + whole)
                self.assertTrue(result['text'].startswith('Govde metni.'), result)
                prefix = f'# {title}\n\n' if title else ''
                self.assertTrue(whole.startswith(prefix + 'Govde metni.'), whole[:80])

    def test_feed_keeps_item_titles(self):
        items = ''.join('<item><title>Yazi %d</title><p>%s</p></item>' % (n, 'Govde metni. ' * 20) for n in (1, 2))
        page = f'<rss><channel><title>Blog</title>{items}</channel></rss>'
        result, whole = agent(page), plain(page)
        self.assertEqual(result['title'], 'Blog')
        self.assertTrue(whole.startswith('# Blog\n'))
        for text in (result['text'], whole):
            for name in ('Yazi 1', 'Yazi 2'):
                self.assertIn(name, text)

def loopback(test, reply):
    stop = threading.Event()

    def handle(sock, *_):
        try:
            sock.settimeout(SLOW + 5)
            sock.recv(65536)
            reply(sock, stop)
        except OSError:
            pass  # the reader closed at its deadline

    port = serve(test, handle)
    test.addCleanup(stop.set)
    return port

def drip(client, stop, head):
    client.sendall(head)
    until = time.monotonic() + SLOW
    while time.monotonic() < until and not stop.wait(0.03):
        client.sendall(b'x')

class TotalDeadlineTest(unittest.TestCase):
    def fetch(self, reply, call=yakala._agent_fetch_source, budget=BUDGET):
        port = loopback(self, reply)
        url = 'http://kaynak.example/'
        addresses = (urlparse(url), [(socket.AF_INET, '127.0.0.1', port)])
        with patch.object(yakala, '_AGENT_FETCH_SECONDS', budget), \
                patch.object(yakala, '_agent_public_addresses', return_value=addresses):
            return call(url)

    def test_one_deadline_for_headers_body_redirects_and_downloads(self):
        def headers(client, stop):
            drip(client, stop, b'HTTP/1.1 200 OK\r\nX-Pad: ')
        def body(client, stop):
            drip(client, stop, b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\nbas')
        def redirect(client, stop):
            if not stop.wait(0.6 * BUDGET):
                client.sendall(b'HTTP/1.1 302 Found\r\nLocation: /next\r\nContent-Length: 0\r\n\r\n')
        def download(url):
            return yakala._agent_public_get(url, byte_limit=yakala._AGENT_MEDIA_BYTES, output=io.BytesIO())

        for reply, call in ((headers, download), (headers, yakala._agent_fetch_source),
                            (body, yakala._agent_fetch_source), (redirect, yakala._agent_fetch_source)):
            with self.subTest(reply=reply.__name__, call=call.__name__):
                started = time.monotonic()
                self.assertRaises(TimeoutError, self.fetch, reply, call)
                self.assertLess(time.monotonic() - started, LIMIT)

    def test_a_stalled_name_lookup_hits_the_deadline(self):
        release = threading.Event()
        self.addCleanup(release.set)
        def stalled(*args, **kwargs):
            release.wait(SLOW)
            raise socket.gaierror('test resolver: gave up')

        started = time.monotonic()
        with patch.object(yakala, '_AGENT_FETCH_SECONDS', BUDGET), \
                patch('socket.getaddrinfo', side_effect=stalled), patch('socket.socket') as channel:
            self.assertRaises(TimeoutError, yakala._agent_fetch_source, 'https://yavas-dns.example/')
        self.assertLess(time.monotonic() - started, LIMIT)
        channel.assert_not_called()

class TableTextTest(unittest.TestCase):
    def test_only_viewstate_forms_without_login_fields_are_articles(self):
        hidden = '<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="x" />'
        body = '<div><p>' + 'Duyuru metni. ' * 30 + '</p></div><script>var gizli = 1;</script>'
        page = '<html><body><form method="post" id="aspnetForm">%s</form></body></html>'
        login = '<label>Parola</label><input id="p" type="password" />'
        article = page % (hidden + body)
        box = page % (hidden + login)
        choices = '<select><option>Adana</option></select><textarea>yaz</textarea>'
        for html in (page % body, page % (hidden + login + body), article + login,
                     box + '<textarea form="giris">' + 'Kutuya yazılan. ' * 30 + '</textarea>'):
            self.assertIsNone(plain(html))
        for html in (article, box + body, page % (hidden + body + choices), page % (hidden + '<select>' + body),
                     page % (hidden + '<!--' + login + '-->' + body), article + '<form>' + login + body.replace('Duyuru', 'Özel')):
            text = plain(html)
            self.assertIn('Duyuru metni.', text or '')
            for word in ('gizli', 'Adana', 'yaz', 'Parola', 'Özel'):
                self.assertNotIn(word, text)

    def test_table_rows_and_visible_line_breaks(self):
        for both, html, expected in (
                (True, '<table><tr><th>Yıl</th><th>Kişi</th><th>Şehir</th></tr>\n'
                 '<tr>\n<td>2023</td>\n<td>1200</td><td>Ankara</td></tr><tr><td>2024<td><td>İzmir</table>',
                 ['Yıl | Kişi | Şehir', '2023 | 1200 | Ankara', '2024 | | İzmir']),
                (False, '<table><tr><td><div>Ankara</div><span>Merkez</span></td><td><div>12</div>%</td></tr>'
                 '<tr><td>x</td><td><pre>a = 1\nb = 2 # not</pre><pre>c = 3</pre></td></tr></table><h5>Ek</h5>Son',
                 ['Ankara Merkez | 12 %', 'x | a = 1', 'b = 2 # not', 'c = 3', 'Ek', 'Son']),
                (False, '<dl><dt>Terim</dt><dd>Tanım</dd></dl><h5>Beş</h5><h6>Altı</h6><blockquote>Alıntı</blockquote>'
                 'Sonra<ul><li>bir</li><li>iki</li></ul>Devam<h3>Örnek</h3><pre>kod</pre><p>bir <b>ka</b><i>lın</i> söz</p>',
                 ['Terim', 'Tanım', 'Beş', 'Altı', 'Alıntı', 'Sonra', 'bir', 'iki', 'Devam', 'Örnek', 'kod', 'bir kalın söz'])):
            page = '<html><body><p>' + 'Uzun makale metni. ' * 15 + 'SON</p>' + html + '</body></html>'
            texts = [plain(page)]
            if both:
                texts.append(agent(page)['text'])
            for text in texts:
                self.assertEqual([s.strip() for s in text.split('SON', 1)[1].splitlines() if s.strip()], expected)

    def test_an_empty_grid_or_code_box_is_not_taken_for_an_article(self):
        grid = '<table>' + ('<tr>' + '<td> </td>' * 7 + '</tr>') * 40 + '</table><p>Yükleniyor</p>'
        for body in (grid, '<p>Yükleniyor</p><pre>' + ' ' * 400 + '</pre>x'):
            with self.subTest(body=body[:40]):
                self.assertIsNone(plain('<html><body>' + body + '</body></html>'))

    def test_code_keeps_its_indentation_in_the_plain_fallback(self):
        code = 'def f(x):\n    if x:\n        return 1\n\treturn  0'
        page = f'<html><body><p>{"Uzun makale   metni. " * 15}</p>\n<pre><code>{code}</code></pre>\n<p>son    söz</p></body></html>'
        text = plain(page)
        self.assertIn(code, text)
        self.assertIn('Uzun makale metni.', text)  # prose still folds its runs of blanks
        self.assertTrue(text.endswith('son söz'), text[-40:])

class SourceCharsetTest(unittest.TestCase):
    def fetch(self, body, content_type):
        return agent(body, content_type)['text']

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

    def test_a_codec_that_is_not_a_web_text_encoding_falls_back_to_utf8(self):
        for charset, body in (('punycode', b'abc-def'), ('utf-7', b'+AGEAYgBj-'), ('unicode_escape', b'\\u0041'),
                              ('raw_unicode_escape', b'\\u0041'), ('idna', b'xn--abc'), ('rot13', b'nop'),
                              ('hex', b'4142'), ('base64', b'QUJD')):
            self.assertEqual(self.fetch(body, 'text/plain; charset=' + charset), body.decode('utf-8'), charset)

    def test_plain_text_encodings(self):
        for codec, value in (('windows-1254', 'ışğ'), ('ISO-8859-9', 'ı'), ('utf-8', 'çay'), ('latin1', 'café'),
                             ('shift_jis', 'テスト'), ('koi8-r', 'мир'), ('UTF-16LE', 'ab'), ('gb18030', '中文')):
            self.assertEqual(self.fetch(value.encode(codec), 'text/plain; charset=' + codec), value, codec)

    def test_a_charset_named_only_in_the_page_is_honored(self):
        for meta in ('<meta charset="windows-1254">', "<META CHARSET='iso-8859-9'>",
                     '<meta http-equiv="Content-Type" content="text/html; charset=windows-1254">'):
            with self.subTest(meta=meta):
                page = '<html><head>' + meta + '<title>Işık</title></head><p>Çalışma saatleri: öğleden önce</p></html>'
                self.assertIn('Çalışma saatleri: öğleden önce', self.fetch(page.encode('cp1254'), 'text/html'))
        page = '<html><meta charset="windows-1254"><p>Çalışma öğleden önce</p></html>'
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
        for meta in (old, '<!-- ' + old + ' --><meta charset="utf-8">'):
            for tail in (b'\xff', 'ş'.encode('utf-8')[:1]):
                with self.subTest(meta=meta, tail=tail):
                    self.assertIn(line, self.fetch((page % meta).encode('utf-8') + tail, 'text/html'))
        self.assertIn(line, self.fetch((page % ('<!-- <meta charset="iso-8859-1"> -->' + old)).encode('cp1254'), 'text/html'))

class MetaPropertyTest(unittest.TestCase):
    def test_a_valueless_meta_property_does_not_fail_and_og_media_links_stay(self):
        page = (
            '<html><head><title>Ornek</title>'
            '<meta property>'
            '<meta property content="https://kaynak.example/yoksay.mp4">'
            '<meta property="og:video" content="https://kaynak.example/video.mp4">'
            '<meta property="og:audio" content="https://kaynak.example/ses.mp3">'
            '</head><body><p>Govde metni.</p></body></html>'
        )
        result = agent(page)
        self.assertEqual(result['title'], 'Ornek')
        self.assertIn('Govde metni.', result['text'])
        self.assertEqual(
            result['links'],
            ['https://kaynak.example/video.mp4', 'https://kaynak.example/ses.mp3'],
        )
