"""`yakala isle` on web pages: ordinary sites as a loopback server gives them, and the consent before Defuddle.

Only the DNS answer and the address the socket dials are replaced: the request, the decoding, the
HTML-to-text, the cards and `isle` are the real ones. No external network and no installed helper.
"""
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler
import io
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.request

from local_server import HTTPServer
from v3_in_process import beyin_here, run_here
from v3_package_helpers import ScratchDirectory, clean_environ, inherited_env, isolate_user_state, run_installer
from v3_yakala_defuddle_consent_test import TerminalInput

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
        self.missing = 404  # the status of a path without a page
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                test.asked.append(self.path)
                content_type, body = test.pages.get(self.path, ('text/html', b''))
                self.send_response(200 if body else test.missing)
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
    STATE = '<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="x">'  # every ASP.NET WebForms page has it
    PRIVACY = ('<p>Devam ederek Kullanım Koşulları’nı ve Kişisel Verilerin Korunması Aydınlatma Metni’ni okuduğunu kabul '
               'edersin. Kişisel verilerin hizmeti sunmak ve geliştirmek için işlenir. Sorun yaşarsan destek ekibine yaz.</p>') * 2

    def text(self, html):
        self.page('/sayfa', '<html><head><title>Sayfa</title></head><body>' + html + '</body></html>')
        entry, text = self.isle(SITE + '/sayfa')
        return text if entry['durum'] == 'cikarildi' else None

    def test_a_page_inside_a_form_is_read(self):
        # ASP.NET WebForms wraps the whole body in one form; old pages leave a search form unclosed.
        options = '<select><option>Adana ili</option><option>Adıyaman ili</option></select>'
        search = '<form action="/ara"><label>Sitede ara</label><input name="q">'
        comment = '<form><p>Yorum yaz</p><input type="email">' + self.PRIVACY + '</form>'
        aspnet = '<form id="aspnetForm" action="./Duyuru.aspx">' + self.STATE
        for name, html in (('aspnet', aspnet + options + BODY + '</form>'),
                           ('aspnet, search form inside', aspnet + search + '</form>' + BODY + '</form>'),
                           ('aspnet, newsletter in the footer', aspnet + BODY + '<footer><input type="email"></footer></form>'),
                           ('article', '<form action="/kaydet"><article>' + BODY + '</article></form>'),
                           ('unclosed', search + BODY), ('unclosed, comment form after it', search + BODY + comment)):
            with self.subTest(name=name):
                text = self.text(html)
                self.assertIn('herkese açık metni', text or '')
                self.assertNotIn('Adana ili', text)
                self.assertNotIn('Yorum yaz', text)
                self.assertNotIn('Aydınlatma', text)

    def test_newsletter_comment_and_contact_boxes_do_not_make_an_aspnet_page_a_login_page(self):
        button, mail = '<input type="submit" value="Gönder">', '<input type="text" name="ctl00$txtEposta" placeholder="E-posta">'
        for name, box in (('newsletter', '<input type="email" name="ctl00$txtBulten" placeholder="E-posta adresiniz">' + button),
                          ('footer control', '<input type="text" name="ctl00$ucFooter$txtMail">' + button),
                          ('comment', '<input name="txtAd">' + mail + '<textarea name="txtYorum"></textarea>' + button),
                          ('contact, captcha', mail + '<TEXTAREA></TEXTAREA><div data-sitekey="x"></div><button>Gönder</button>')):
            with self.subTest(name=name):
                self.assertIn('herkese açık metni', self.text('<form>' + self.STATE + BODY + box + '</form>') or '')
        # The same boxes on a login page change nothing: its own field has its own button.
        contact = self.PRIVACY + '<input name="txtAd"><textarea></textarea>' + button
        for name, html in (('contact box', mail + button + contact), ('password', '<input type="password">' + contact),
                           ('newsletter', mail + button + self.PRIVACY + '<input type="email" name="txtBulten">' + button),
                           ('terms', mail + '<textarea readonly>Koşullar</textarea>' + button + self.PRIVACY),
                           ('code', '<input type="text" name="txtKod" placeholder="Doğrulama kodu">' + button + self.PRIVACY),
                           ('sms', '<input type="text" name="txtSmsKod">' + button + self.PRIVACY),
                           ('captcha on the button', '<button data-sitekey="x">Devam</button>' + self.PRIVACY)):
            with self.subTest(login=name):
                self.assertIsNone(self.text('<form>' + self.STATE + '<h1>Giriş yap</h1>' + html + '</form>'))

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

    def test_a_login_consent_or_captcha_page_in_a_form_is_no_source(self):
        # None of these has a password field, and each has more text than the 200 characters a page needs.
        login = '<h1>Devam etmek için giriş yap</h1>%s' + self.PRIVACY + '<button>Kod gönder</button>'
        fields = ('<input type="email" name="u">', '<input type=TEL>', '<input name="email">', '<input autocomplete="one-time-code">',
                  '<input type="text" name="ctl00$Icerik$txtGiris" placeholder="Kullanıcı adı">', '<input type="text" name="ctl00$txtTCNo">',
                  '<input type="text" name="txtSifre">', '<input type="text" name="uyeNo">', '<div data-sitekey="x"></div>')
        shapes = [(field + tail, '<form action="/giris">' + state + login % field + tail)
                  for field in fields for state, tail in (('', '</form>'), (self.STATE, '</form>'), ('', ''))]
        shapes += [('consent', '<form class="consent"><h1>Devam etmeden önce</h1><p>Çerez kullanıyoruz.</p>' + self.PRIVACY
                    + '<button>Tümünü kabul et</button></form>'),
                   ('captcha', '<form id="challenge-form"><h1>Robot olmadığını doğrula</h1>' + self.PRIVACY + '</form>'),
                   ('contact form of an empty shell', '<div id="root"></div><form><h3>Bize yaz</h3>' + self.PRIVACY + '</form>')]
        for name, html in shapes:
            with self.subTest(name=name):
                self.page('/uye', '<html><title>Giriş yap</title>' + html + '</html>')
                entry, _ = self.isle(SITE + '/uye')
                self.assertEqual(entry['durum'], 'hata')
                self.assertIn('Web Clipper ile sayfa acikken yakala', entry['not'])

    def test_a_long_form_beside_the_article_stays_out(self):
        article = '<article><h1>Haber</h1>' + BODY + '</article>'
        brands = ''.join('<label><input type="checkbox">Marka %d</label> ' % number for number in range(60))
        for name, html in (('comment', article + '<form><p>Yorum yaz</p>' + self.PRIVACY + '</form>'),
                           ('filter', '<form action="/filtre">' + brands + '</form>' + article)):
            with self.subTest(name=name):
                text = self.text(html)
                self.assertIn('herkese açık metni', text or '')
                for part in ('Yorum yaz', 'Aydınlatma', 'Marka'):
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


class ShortClipTest(WebSourceCase):
    """A Web Clipper card holds the text the user saw signed in; 200 characters or fewer is still that text."""
    TWEET = 'Ajana iş verirken önce **bitiş ölçütünü** yaz, sonra [işi anlat](https://ornek.example/is); tersi hep dağılıyor.'
    LOGIN = '<html><h1>Giriş yap</h1>' + '<p>Bu içeriği görmek için hesabınla giriş yap.</p>' * 8 + '</html>'

    def clip(self, name, url, content):
        """A card as the shipped template writes it."""
        template = yakala.clipper_template(yakala.find_inbox(self.vault, self.state))
        values = {'title': 'Sayfa', 'url': url, 'content': content, 'selection': ''}

        def fill(text):
            return re.sub(r'\{\{(.*?)\}\}', lambda match: values.get(match.group(1), '2026-12-24T10:00:00+03:00'), text)
        head = {item['name']: fill(item['value']) for item in template['properties']}
        path = self.vault / template['path'] / (name + '.md')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('---\n' + ''.join(key + ': ' + json.dumps(value, ensure_ascii=False) + '\n'
                                          for key, value in head.items())
                        + '---\n' + fill(template['noteContentFormat']), encoding='utf-8', newline='\n')
        return path

    def test_the_clip_is_used_when_the_page_cannot_be_fetched(self):
        self.page('/ornek/status/1', '<html><div id="react-root"></div></html>')
        for name, url in (('tweet', 'http://x.example/ornek/status/1'), ('yok', SITE + '/yok')):
            with self.subTest(name=name):
                path = self.clip(name, url, self.TWEET)
                entry, text = self.process(name)
                self.assertEqual((entry['durum'], entry.get('yontem'), text), ('cikarildi', 'web-clipper', self.TWEET))
                self.assertIn('kisa Web Clipper metni kullanildi', entry['not'])
                card = yakala.find_card(self.vault, name, self.state)
                self.assertIn('Sayfa alinamadi', card['meta']['uyari'])  # the card itself says what is missing
                self.assertIn('## Icerik\n\n' + self.TWEET + '\n', path.read_text(encoding='utf-8'))
                before = path.read_bytes()
                again, text = self.process(name)  # a second run tries again and keeps card and record
                self.assertEqual((again, text, path.read_bytes()), (entry, self.TWEET, before))

    def test_a_clip_of_a_file_link_says_to_capture_the_file(self):
        self.page('/rapor.pdf', b'%PDF-1.4 fixture', 'application/pdf')
        path = self.clip('pdf', SITE + '/rapor.pdf', self.TWEET)
        for _ in range(2):  # the second run adds nothing
            entry, text = self.process('pdf')
            self.assertEqual((entry['durum'], text), ('cikarildi', self.TWEET))
            self.assertEqual(entry['not'].count('dosyayi indirip dosya olarak yakala'), 1)
            self.assertNotIn('--tekrar', path.read_text(encoding='utf-8'))
        self.assertEqual(yakala.process(self.vault, retry=True, state=self.state)['kartlar'], [])  # a file stays a file

    def test_the_page_is_fetched_once_the_site_is_back(self):
        page = '<html><article><h1>Uzun yazı</h1><p>Ajana iş verirken önce bitiş ölçütünü yaz, sonra işi anlat; tersi hep ' \
               'dağılıyor.</p>' + BODY * 3 + '</article></html>'
        refused = patch.object(socket, 'create_connection', side_effect=ConnectionRefusedError('kapali'))
        for name, status, outage, ids in (('bakim', 503, nullcontext(), None), ('yok', 404, nullcontext(), None),
                                          ('zaman-asimi', 404, patch.object(socket, 'create_connection', side_effect=TimeoutError()), None),
                                          ('kapali', 404, refused, None), ('kimlikle', 503, nullcontext(), ['kimlikle'])):
            with self.subTest(name=name):
                self.missing = status
                path = self.clip(name, SITE + '/' + name, self.TWEET)
                with outage:
                    entry, text = self.process(name)
                self.assertEqual((entry['durum'], entry.get('yontem'), text), ('cikarildi', 'web-clipper', self.TWEET))
                self.page('/' + name, page)
                result = yakala.process(self.vault, ids, retry=not ids, state=self.state)['kartlar']
                self.assertEqual([(card['id'], card['durum'], card.get('yontem'), card.get('not')) for card in result],
                                 [(name, 'cikarildi', 'http', None)])
                raw = (self.vault / result[0]['ham']).read_text(encoding='utf-8')
                self.assertIn('herkese açık metni', raw)
                self.assertNotIn('uyari', yakala.find_card(self.vault, name, self.state)['meta'])
                self.assertIn(self.TWEET, path.read_text(encoding='utf-8'))
                self.assertEqual(yakala.process(self.vault, retry=True, state=self.state)['kartlar'], [])  # nothing left to try

    def test_the_users_own_warning_stays_and_a_longer_text_ends_the_retries(self):
        def warning(name):
            return yakala.find_card(self.vault, name, self.state)['meta'].get('uyari')
        for name in ('sayfa', 'uzun'):
            path = self.clip(name, SITE + '/' + name, self.TWEET)
            path.write_text(path.read_text(encoding='utf-8').replace('---\n', '---\nuyari: Kaynağı Ayşe’ye sor.\n', 1), encoding='utf-8')
            for _ in range(2):  # a second failure does not repeat the text
                self.process(name)
                self.assertRegex(warning(name), r'^Kaynağı Ayşe’ye sor\. Sayfa alinamadi; [^;]*$')
        self.page('/sayfa', '<html>' + BODY + '</html>')
        path.write_text(path.read_text(encoding='utf-8').replace(self.TWEET, self.TWEET + ' Devamı.' * 30), encoding='utf-8')
        entries = yakala.process(self.vault, retry=True, state=self.state)['kartlar']
        self.assertEqual({entry['id']: entry.get('yontem') for entry in entries}, {'sayfa': 'http', 'uzun': 'web-clipper'})
        for name in ('sayfa', 'uzun'):
            self.assertEqual(warning(name), 'Kaynağı Ayşe’ye sor.')
        self.assertEqual(yakala.process(self.vault, retry=True, state=self.state)['kartlar'], [])

    def test_the_clip_survives_a_login_page_and_an_offline_retry(self):
        path = self.clip('uye', SITE + '/uye', self.TWEET)
        self.process('uye')
        with patch.object(socket, 'getaddrinfo', side_effect=socket.gaierror('offline')):
            entry, text = self.process('uye')  # the record is there already: being offline does not make it an error
        self.assertEqual((entry['durum'], entry.get('yontem'), text), ('cikarildi', 'web-clipper', self.TWEET))
        self.page('/uye', self.LOGIN)
        for _ in range(2):
            entry, text = self.process('uye')
            self.assertEqual(entry.get('yontem'), 'http')
            self.assertLess(text.index(self.TWEET), text.index('hesabınla giriş yap'))
        self.assertIn(self.TWEET, path.read_text(encoding='utf-8'))

    def test_a_finished_card_is_not_tried_again(self):
        self.clip('bitti', SITE + '/bitti', self.TWEET)
        self.process('bitti')
        yakala.finish(self.vault, 'bitti', summary='kalıcı ders yok', state=self.state)
        self.assertEqual(yakala.process(self.vault, retry=True, state=self.state)['kartlar'], [])

    def test_the_clip_of_a_mail_is_used_without_a_request(self):
        mail = 'Toplantı 5 Ocak 14:00’e alındı. Taslağı o güne kadar gönderir misin?'
        self.clip('mail', 'https://mail.google.com/mail/u/0/#inbox/x', mail)
        entry, text = self.process('mail')
        self.assertEqual((entry['durum'], entry.get('yontem'), text), ('cikarildi', 'web-clipper', mail))
        self.assertNotIn('uyari', yakala.find_card(self.vault, 'mail', self.state)['meta'])  # there is no page to miss
        # Text selected in the same mail later is read together with the clip.
        url = 'https://mail.google.com/mail/u/0/#inbox/x'
        self.assertEqual(yakala.capture(self.vault, url=url, text='Saat değişti: 15:00', state=self.state)['id'], 'mail')
        for _ in range(2):
            entry, text = self.process('mail')
            self.assertIn(mail, text)
            self.assertIn('Saat değişti: 15:00', text)
        self.clip('bos', 'https://mail.google.com/mail/u/0/#inbox/y', '')
        self.assertEqual(self.process('bos')[0]['durum'], 'hata')
        self.assertEqual(self.asked, [])

    def test_an_older_card_that_may_hold_several_mails_says_so(self):
        first = 'https://mail.yandex.com.tr/?uid=1#message/12'
        card = yakala.capture(self.vault, url=first, text='Birinci mail', state=self.state)
        path = self.vault / card['path']
        path.write_text(path.read_text(encoding='utf-8') + '\n## Yeniden yakalandi (2026-12-01 10:00)\n\n> Ikinci mail\n',
                        encoding='utf-8', newline='\n')  # what a release before 3.37.0 did with `#message/13`
        entry, text = self.process(card['id'])
        self.assertIn('Ikinci mail', text)
        self.assertIn('baska bir maile ait olabilir', entry['not'])

    def test_a_fetched_page_without_the_clip_does_not_replace_it(self):
        self.page('/uye', self.LOGIN)
        self.clip('uye', SITE + '/uye', self.TWEET)
        entry, text = self.process('uye')
        self.assertEqual((entry['durum'], entry.get('yontem')), ('cikarildi', 'http'))
        self.assertLess(text.index(self.TWEET), text.index('hesabınla giriş yap'))
        self.assertIn('giris sayfasi olabilir', entry['not'])

    def test_a_fetched_page_that_holds_the_clip_is_the_text(self):
        self.page('/acik', '<html><p>Ajana iş verirken önce <b>bitiş ölçütünü</b> yaz, sonra <a href="/is">işi anlat</a>; '
                           'tersi hep dağılıyor.</p>' + BODY + '</html>')
        self.clip('acik', SITE + '/acik', self.TWEET)
        entry, text = self.process('acik')
        self.assertEqual((entry.get('yontem'), entry.get('not')), ('http', None))
        self.assertTrue(text.startswith('Ajana iş verirken önce bitiş ölçütünü yaz'))
        # The page is gone on a later run: the stored page is not traded for the short clip.
        self.pages.clear()
        entry, _ = self.process('acik')
        self.assertEqual(entry['durum'], 'hata')
        self.assertIn('herkese açık metni', (self.vault / yakala.find_inbox(self.vault, self.state) / yakala.RAW / 'acik.md')
                      .read_text(encoding='utf-8'))

    def test_an_address_on_a_private_network_uses_the_clip_and_a_dns_failure_waits(self):
        private = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.5', 80))]
        for name, answer, expected in (('ozel', dict(return_value=private), ('cikarildi', 'web-clipper')),
                                       ('cevrimdisi', dict(side_effect=socket.gaierror('offline')), ('hata', None))):
            with self.subTest(name=name), patch.object(socket, 'getaddrinfo', **answer):
                self.clip(name, SITE + '/' + name, self.TWEET)
                entry, _ = self.process(name)
                self.assertEqual((entry['durum'], entry.get('yontem')), expected)
        self.assertEqual(self.asked, [])



ARTICLE = 'Synthetic article text with no external data. ' * 8
FALLBACK = 'Synthetic standard-library fallback text. ' * 8
TOOLS = dict(NO_TOOLS, npx='synthetic-npx')
QUESTION = 'Onay veriyor musunuz?'


class WebApprovalTest(unittest.TestCase):
    """#717: the first Defuddle run asks at a terminal; the saved consent then works headlessly."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-web-approval-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault, self.state = root / 'Örnek Beyin', root / 'state'
        self.vault.mkdir()
        self.found = dict(TOOLS)
        self.approval = yakala._defuddle_approval_path(self.state)
        for patcher in (
                clean_environ(HOME=str(root / 'home'), USERPROFILE=str(root / 'home'),
                              XDG_STATE_HOME=str(root / 'xdg')),
                patch.object(yakala, 'tools', return_value=self.found),
                patch.object(yakala, '_HelperNetwork', side_effect=nullcontext),
                patch.object(yakala, '_fetch_html', return_value=None),
                patch.object(yakala, 'via_stdlib', return_value=FALLBACK),
                patch.object(socket, 'getaddrinfo', return_value=[
                    (socket.AF_INET, socket.SOCK_STREAM, 6, '', (PUBLIC, 443))]),
                patch.object(socket, 'create_connection', side_effect=AssertionError('offline fixture'))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def process(self, name, reply):
        card = yakala.capture(self.vault, url='https://example.com/' + name, state=self.state)
        err = io.StringIO()
        with patch('sys.stdin', TerminalInput(reply)), patch('sys.stderr', err), \
                patch.object(yakala, '_run', return_value=(0, json.dumps({'content': ARTICLE}), '')) as run:
            entry = yakala.process(self.vault, [card['id']], state=self.state)['kartlar'][0]
        return entry, run, err.getvalue()

    def test_process_web_denial_and_eof_never_run_defuddle(self):
        for name, reply in (('denied', 'hayir\n'), ('eof', '')):
            with self.subTest(reply=reply):
                entry, run, err = self.process(name, reply)
                run.assert_not_called()
                self.assertIn(QUESTION, err)
                self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'http'))
                self.assertIn(FALLBACK.strip(), (self.vault / entry['ham']).read_text(encoding='utf-8'))
                self.assertFalse(self.approval.exists())

    def test_process_web_approval_is_persisted_and_reused(self):
        entry, run, err = self.process('approved', 'e\n')
        self.assertEqual(entry['yontem'], 'defuddle')
        self.assertIn(QUESTION, err)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][-2:], ['--', 'https://example.com/approved'])
        self.assertEqual(json.loads(self.approval.read_text(encoding='utf-8')),
                         {'schema': 1, 'approved': True, 'version': yakala.DEFUDDLE})
        before = (self.approval.read_bytes(), self.approval.stat().st_mtime_ns)
        again, run, err = self.process('reused', '')
        self.assertEqual(again['yontem'], 'defuddle')
        run.assert_called_once()
        self.assertNotIn(QUESTION, err)
        self.assertEqual((self.approval.read_bytes(), self.approval.stat().st_mtime_ns), before)
        self.assertFalse(list(self.vault.rglob('defuddle-approval.json')))

    def test_process_web_changed_version_requires_approval_again(self):
        self.approval.parent.mkdir(parents=True)
        self.approval.write_text(json.dumps({'schema': 1, 'approved': True, 'version': 'defuddle@0.0.0'}))
        before = self.approval.read_bytes()
        entry, run, err = self.process('new-version', 'no\n')
        run.assert_not_called()
        self.assertIn(QUESTION, err)
        self.assertEqual(entry['yontem'], 'http')
        self.assertEqual(self.approval.read_bytes(), before)

    def test_library_process_without_state_keeps_http_fallback_without_npx(self):
        card = yakala.capture(self.vault, url='https://example.com/no-state', state=self.state)
        with patch('sys.stdin', TerminalInput('yes\n')), patch.object(yakala, '_run') as run:
            entry = yakala.process(self.vault, [card['id']])['kartlar'][0]
        run.assert_not_called()
        self.assertEqual(entry['yontem'], 'http')
        self.assertIn('state', entry['not'])
        self.assertFalse(self.approval.exists())

    def test_missing_npx_and_web_clipper_do_not_prompt(self):
        with patch.object(yakala, '_prompt_defuddle_approval', side_effect=AssertionError('no helper needed')):
            self.found['npx'] = None
            entry, run, err = self.process('no-npx', '')
            run.assert_not_called()
            self.assertEqual((entry['yontem'], err), ('http', ''))
            card = dict(meta={'url': 'https://example.com/clipped', 'kaynak_turu': 'web'},
                        body='## Icerik\n' + ARTICLE)
            self.assertEqual(yakala.extract(self.vault, card, TOOLS, state=self.state),
                             (ARTICLE.strip(), 'web-clipper', None))
        self.assertFalse(self.approval.exists())


# Replaces only helper and network calls: the installed entry, its state folder, real cards, the question and the
# saved answer are exercised. A child process loads it as sitecustomize.
OFFLINE_HELPERS = '''
import json, os, socket, sys
from contextlib import nullcontext
sys.path.insert(0, os.environ['YAKALA_TEST_SCRIPTS'])
import beyin_v3_yakala as y

def helper(command, **kwargs):
    with open(os.environ['YAKALA_TEST_CALLS'], 'a', encoding='utf-8') as log:
        log.write(json.dumps(command) + '\\n')
    return 0, json.dumps({'content': %r}), ''

def no_network(*args, **kwargs):
    raise AssertionError('offline fixture')

socket.create_connection = no_network
socket.getaddrinfo = lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', port))]
y.tools = lambda: %r
y._run, y._HelperNetwork, y._fetch_html = helper, lambda: nullcontext(), lambda *a, **kw: None
y.via_stdlib = lambda url, info=None: %r
''' % (ARTICLE, TOOLS, FALLBACK)


class InstalledWebApprovalTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-web-approval-installed-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault, self.state, fixtures = root / 'Örnek Beyin', root / 'state', root / 'fixtures'
        self.vault.mkdir()
        fixtures.mkdir()
        self.calls = fixtures / 'calls.jsonl'
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                 HOME=str(root / 'home'), USERPROFILE=str(root / 'home'),
                                 XDG_STATE_HOME=str(root / 'xdg'))
        result = run_installer(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        (fixtures / 'sitecustomize.py').write_text(OFFLINE_HELPERS, encoding='utf-8')
        self.env.update(YAKALA_TEST_SCRIPTS=str(self.vault / '.claude/scripts'), YAKALA_TEST_CALLS=str(self.calls))
        self.child_env = dict(self.env, PYTHONPATH=str(fixtures))
        self.command = [sys.executable, str(self.vault / 'beyin.py'), 'yakala', 'isle', '--ses-yok']

    def add(self, name):
        result = beyin_here(self.vault, self.env, 'yakala', 'ekle', 'https://example.com/' + name)
        self.assertEqual(result.returncode, 0, result.stderr)

    def isle(self, reply, terminal=True):
        """`isle` in this process with `reply` as its input: (how the card was read, was the question asked)."""
        def prepare():
            exec(OFFLINE_HELPERS, {})
            sys.stdin = TerminalInput(reply) if terminal else io.StringIO(reply)
        with patch.object(socket, 'getaddrinfo'), patch.object(socket, 'create_connection'):  # put back afterwards
            result = run_here(self.vault / 'beyin.py', self.command[2:], self.vault, self.env, prepare=prepare)
        return self.outcome(result.returncode, result.stdout.decode('utf-8'), result.stderr.decode('utf-8'))

    def outcome(self, code, out, err):
        self.assertEqual(code, 0, err)
        return json.loads(out)['kartlar'][0]['yontem'], QUESTION in err

    def read_with_defuddle(self):
        """The addresses the external helper was given."""
        lines = self.calls.read_text(encoding='utf-8').splitlines() if self.calls.exists() else []
        return [json.loads(line)[-1].rsplit('/', 1)[1] for line in lines]

    def test_installed_cli_web_denial_then_approval(self):
        for name, reply, terminal in (('denied', 'no\n', True), ('eof', '', True), ('piped-yes', 'yes\n', False)):
            with self.subTest(name=name):
                self.add(name)
                self.assertEqual(self.isle(reply, terminal), ('http', terminal))
                self.assertEqual(self.read_with_defuddle(), [], 'the external helper must not run')
                self.assertFalse(yakala._defuddle_approval_path(self.state).exists())
        self.add('approved')
        self.assertEqual(self.isle('yes\n'), ('defuddle', True))
        self.add('reused')  # headless, in a process of its own
        result = subprocess.run(self.command, input='', env=self.child_env, cwd=self.vault, capture_output=True,
                                text=True, encoding='utf-8', timeout=60)
        self.assertEqual(self.outcome(result.returncode, result.stdout, result.stderr), ('defuddle', False))
        self.assertEqual(self.read_with_defuddle(), ['approved', 'reused'])
        self.assertTrue(yakala._defuddle_approval_granted(self.state))

    @unittest.skipUnless(os.name == 'posix', 'a POSIX terminal')
    def test_installed_cli_asks_at_a_real_terminal(self):
        import pty
        self.add('real-terminal')
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        child = subprocess.Popen(self.command, stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 env=self.child_env, cwd=self.vault, text=True, encoding='utf-8')
        try:
            os.write(master, b'yes\n')
            out, err = child.communicate(timeout=60)
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=10)
        self.assertEqual(self.outcome(child.returncode, out, err), ('defuddle', True))
        self.assertTrue(yakala._defuddle_approval_granted(self.state))
        self.assertEqual(self.read_with_defuddle(), ['real-terminal'])


if __name__ == '__main__':
    unittest.main()
