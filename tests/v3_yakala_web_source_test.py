"""`yakala isle` on web pages as ordinary sites serve them, against a loopback page server.

Only the DNS answer and the address the socket dials are replaced: the request, the decoding, the
HTML-to-text, the cards and `isle` are the real ones. No external network and no installed helper.
"""
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.request

from v3_package_helpers import isolate_user_state

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as yakala  # noqa: E402
isolate_user_state(yakala)  # card locks stay out of the real user state root

SITE, PUBLIC = 'http://ornek.example', '8.8.8.8'
NO_TOOLS = dict.fromkeys(('npx', 'yt_dlp', 'whisper', 'pdftotext', 'ffmpeg'))
BODY = '<p>' + 'Duyurunun herkese açık metni. ' * 10 + '</p>'


class WebSourceCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='yakala-web-source-')
        self.addCleanup(tmp.cleanup)
        self.vault, self.state = Path(tmp.name) / 'vault', Path(tmp.name) / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.pages, self.asked = {}, []
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                test.asked.append(self.path)
                content_type, body = test.pages.get(self.path, ('text/html', b''))
                self.send_response(200 if body else 404)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = HTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.shutdown)
        dns, connect = socket.getaddrinfo, socket.create_connection

        def answer(host, port, *args, **kwargs):
            if str(host).endswith('.example'):
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (PUBLIC, port))]
            return dns('127.0.0.1', port, *args, **kwargs)

        def dial(address, timeout=30, source_address=None):
            self.assertEqual(address[0], PUBLIC)
            return connect(('127.0.0.1', server.server_port), timeout, source_address)
        self.found = dict(NO_TOOLS)
        for patcher in (
                patch.object(socket, 'getaddrinfo', side_effect=answer),
                patch.object(socket, 'create_connection', side_effect=dial),
                patch.object(urllib.request, 'getproxies', return_value={}),
                patch.object(yakala, 'tools', return_value=self.found)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def page(self, path, html, content_type='text/html; charset=utf-8'):
        self.pages[path] = (content_type, html if isinstance(html, bytes) else html.encode('utf-8'))

    def process(self, card_id):
        """The `isle` entry of one card and the source text its `.ham/` record holds (None without one)."""
        entry = yakala.process(self.vault, [card_id], state=self.state)['kartlar'][0]
        if not entry.get('ham'):
            return entry, None
        raw = (self.vault / entry['ham']).read_text(encoding='utf-8')
        return entry, raw.split(':baslangic -->\n', 1)[1].rsplit('\n<!-- yakala-kaynak:', 1)[0]

    def isle(self, url):
        return self.process(yakala.capture(self.vault, url=url, state=self.state)['id'])


class ReadableAddressTest(WebSourceCase):
    def test_an_address_with_turkish_letters_is_requested(self):
        for address, sent in (('/wiki/İstanbul', '/wiki/%C4%B0stanbul'), ('/ara?q=çay&n=1', '/ara?q=%C3%A7ay&n=1'),
                              # What is ASCII already goes out as it was written, escapes included.
                              ('/a%20b/%c5%9f|x?q=%2F&r=[1]', '/a%20b/%c5%9f|x?q=%2F&r=[1]')):
            with self.subTest(address=address):
                self.page(sent, '<html>' + BODY + '</html>')
                entry, text = self.isle(SITE + address)
                self.assertEqual((entry['durum'], entry.get('yontem')), ('cikarildi', 'http'))
                self.assertIn('herkese açık metni', text)
                self.assertEqual(self.asked.pop(), sent)
                self.assertEqual(entry['url'], SITE + address)  # the card keeps the address as it was captured


class LegacyCharsetTest(WebSourceCase):
    """Pages that name iso-8859-9/-1 hold Windows bytes; browsers read those names as windows-1254/-1252."""
    TEXT = 'Türkiye’nin “büyük” dönüşümü… Bilet 100 € – öğrenciye yarı fiyat.'
    LATIN = 'L’été “à Paris”… 100 € – déjà vu.'

    def test_quotes_dashes_and_the_euro_sign_survive(self):
        cases = [(name, codec, text, where) for name, codec, text in (
                    ('iso-8859-9', 'cp1254', self.TEXT), ('ISO_8859-9', 'cp1254', self.TEXT), ('latin5', 'cp1254', self.TEXT),
                    ('windows-1254', 'cp1254', self.TEXT), ('iso-8859-1', 'cp1252', self.LATIN), ('us-ascii', 'cp1252', self.LATIN))
                 for where in ('header', 'meta')]
        for number, (name, codec, text, where) in enumerate(cases):
            with self.subTest(name=name, where=where):
                html = '<html><head>%s</head><p>%s</p>%s</html>' % (
                    '<meta charset="' + name + '">' if where == 'meta' else '', text, '<p>' + 'Uzun yazi metni. ' * 20 + '</p>')
                content_type = 'text/html; charset=' + name if where == 'header' else 'text/html'
                self.page('/%d' % number, html.encode(codec), content_type)
                entry, stored = self.isle(SITE + '/%d' % number)
                self.assertEqual(entry.get('yontem'), 'http')
                self.assertIn(text, stored)
                with patch.object(yakala, '_agent_public_get', return_value={
                        'url': SITE, 'body': html.encode(codec), 'bytes': 1, 'sha256': '0' * 64, 'content_type': content_type}):
                    self.assertIn(text, yakala._agent_fetch_source(SITE)['text'])

    def test_a_header_charset_python_does_not_know_does_not_lose_the_page(self):
        self.page('/yazi', '<html>' + BODY + '</html>', 'text/html; charset=utf8mb4')
        entry, stored = self.isle(SITE + '/yazi')
        self.assertEqual(entry.get('yontem'), 'http')
        self.assertIn('herkese açık metni', stored)


class FileLinkTest(WebSourceCase):
    def test_a_link_to_a_file_says_to_capture_the_file(self):
        self.page('/rapor.pdf', b'%PDF-1.4 fixture', 'application/pdf')
        self.page('/pdf/2401.12345', b'%PDF-1.4 fixture', 'application/pdf')
        self.page('/tez', b'PK fixture', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')
        for path in ('/rapor.pdf', '/pdf/2401.12345', '/tez', '/silinmis.pdf'):  # the last one is a 404
            with self.subTest(path=path):
                entry, _ = self.isle(SITE + path)
                self.assertEqual(entry['durum'], 'hata')
                self.assertIn('dosya olarak yakala', entry['not'])
                self.assertNotIn('Web Clipper', entry['not'])

    def test_a_page_keeps_its_own_advice(self):
        self.page('/kabuk', '<html><div id="root"></div></html>')
        self.page('/buyuk-harf', '<html>' + BODY + '</html>', 'Text/HTML; charset=utf-8')
        for path in ('/kabuk', '/yok'):
            with self.subTest(path=path):
                entry, _ = self.isle(SITE + path)
                self.assertIn('Web Clipper ile sayfa acikken yakala', entry['not'])
        self.assertEqual(self.isle(SITE + '/buyuk-harf')[0].get('yontem'), 'http')


class PageShapeTest(WebSourceCase):
    """Parts of a page the plain-HTTP text used to lose, and the furniture it still leaves out."""

    def text(self, html):
        self.page('/sayfa', '<html><head><title>Sayfa</title></head><body>' + html + '</body></html>')
        entry, text = self.isle(SITE + '/sayfa')
        return text if entry['durum'] == 'cikarildi' else None

    def test_a_page_inside_a_form_is_read(self):
        # ASP.NET WebForms wraps the whole body in one form; old pages leave a search form unclosed.
        options = '<select><option>Adana ili</option><option>Adıyaman ili</option></select>'
        for name, html in (('aspnet', '<form id="aspnetForm" action="./Duyuru.aspx"><input type="hidden" value="x">' + options + BODY + '</form>'),
                           ('unclosed', '<form action="/ara"><input name="q">' + BODY)):
            with self.subTest(name=name):
                text = self.text(html)
                self.assertIn('herkese açık metni', text or '')
                self.assertNotIn('Adana ili', text)

    def test_search_comment_and_login_forms_stay_out(self):
        search = '<form action="/ara"><label>Sitede ara</label><input name="q"><button>Bul</button></form>'
        login = ('<form><label>E-posta</label><input type="email"><label>Parola</label><input type=PASSWORD>'
                 + '<p>Parolanı unuttuysan yardım sayfasına bak. </p>' * 8)
        self.assertIsNone(self.text('<h1>Giriş yap</h1>' + login + '</form>'))  # a login page is still no source
        self.assertIsNone(self.text('<h1>Giriş yap</h1>' + login))
        text = self.text(search + login + '</form>' + BODY + '<form><p>Yorum yaz</p><textarea></textarea></form>')
        self.assertIn('herkese açık metni', text)
        for part in ('Sitede ara', 'Bul', 'E-posta', 'Parola', 'Yorum yaz'):
            self.assertNotIn(part, text)

    def test_the_header_of_an_article_is_text_and_the_site_header_is_not(self):
        lead = '<header><h1>Köprü açıldı</h1><p>Köprü bugün trafiğe açıldı.</p></header>'
        menu = '<header><p>Site menüsü</p></header>'
        for name, html in (('article', menu + '<article>' + lead + BODY + '</article>' + menu),
                           ('main', menu + '<main>' + lead + BODY + '</main>'),
                           ('unclosed article in the site header', '<header><p>Site menüsü</p><article></header>' + lead + BODY)):
            with self.subTest(name=name):
                text = self.text(html)
                self.assertIn('Köprü bugün trafiğe açıldı.', text or '')
                self.assertIn('herkese açık metni', text)
                self.assertNotIn('Site menüsü', text)


class ShortPostTest(WebSourceCase):
    """Defuddle's answer for an X post holds only the post, so a short one is whole and no error text."""

    def defuddle(self, url, **answer):
        with patch.dict(self.found, npx='synthetic-npx'), patch.object(yakala, '_HelperNetwork', lambda: nullcontext()), \
                patch.object(yakala, '_defuddle_approval_granted', return_value=True), \
                patch.object(yakala, '_run', return_value=(0, json.dumps(answer), '')):
            return self.isle(url)

    def test_a_short_x_post_is_kept(self):
        post = {'title': 'Post by @ornek on X', 'author': '@ornek', 'site': 'X (Twitter)'}
        for number, content in enumerate(('Tamam.', 'Ajana önce bitiş ölçütünü yaz, sonra işi anlat.', 'k' * 81)):
            with self.subTest(content=content):
                entry, text = self.defuddle('http://x.example/ornek/status/%d' % number, content=content, **post)
                self.assertEqual((entry['durum'], entry.get('yontem')), ('cikarildi', 'defuddle'))
                self.assertEqual(text, content)

    def test_a_short_answer_that_is_no_post_is_still_refused(self):
        for number, answer in enumerate((
                {'content': 'Something went wrong. Try again.', 'site': 'X (formerly Twitter)', 'author': ''},
                {'content': 'Something went wrong. Try again.', 'site': 'X (Twitter)'},
                {'content': 'Please enable JavaScript.', 'site': 'Ornek', 'author': '@ornek'},
                {'content': '', 'site': 'X (Twitter)', 'author': '@ornek'})):
            with self.subTest(answer=answer):
                self.assertEqual(self.defuddle(SITE + '/%d' % number, **answer)[0]['durum'], 'hata')


if __name__ == '__main__':
    unittest.main()
