"""Offline processing of web pages, from loopback requests to saved records."""
from contextlib import nullcontext
import json
import re
import socket
import unittest
from unittest.mock import patch

from v3_yakala_helpers import NO_TOOLS, PageHandler, YakalaCase, dns_rows, internet, serve, source_text, yakala

SITE = 'http://ornek.example'
BODY = '<p>' + 'Duyurunun herkese açık metni. ' * 10 + '</p>'

class WebSourceTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.state.mkdir()
        self.pages, self.asked = {}, []
        self.missing = 404
        test = self

        class Handler(PageHandler):
            def do_GET(self):
                test.asked.append(self.path)
                content_type, body = test.pages.get(self.path, ('text/html', b''))
                self.answer(body, 200 if body else test.missing, content_type)
        self.found = dict(NO_TOOLS)
        self.start(*internet(serve(self, Handler)), patch('urllib.request.getproxies', return_value={}),
                   patch.object(yakala, 'tools', return_value=self.found))

    def page(self, path, html, content_type='text/html; charset=utf-8'):
        self.pages[path] = (content_type, html if isinstance(html, bytes) else html.encode('utf-8'))

    def process(self, card_id):
        entry, raw = super().isle(card_id, self.found, state=self.state)
        return entry, source_text(raw) if raw else None

    def from_url(self, url):
        return self.process(yakala.capture(self.vault, url=url, state=self.state)['id'])

    def test_an_address_with_turkish_letters_is_requested(self):
        for address, sent in (('/wiki/İstanbul', '/wiki/%C4%B0stanbul'), ('/ara?q=çay&n=1', '/ara?q=%C3%A7ay&n=1'),
                              ('/a%20b/%c5%9f|x?q=%2F&r=[1]', '/a%20b/%c5%9f|x?q=%2F&r=[1]')):
            with self.subTest(address=address):
                self.page(sent, '<html>' + BODY + '</html>')
                entry, text = self.from_url(SITE + address)
                self.assertEqual((entry['durum'], entry.get('yontem')), ('cikarildi', 'http'))
                self.assertIn('herkese açık metni', text)
                self.assertEqual(self.asked.pop(), sent)
                self.assertEqual(entry['url'], SITE + address)  # the card keeps the address as it was captured

    TEXT = 'Türkiye’nin “büyük” dönüşümü… Bilet 100 € – öğrenciye yarı fiyat.'
    LATIN = 'L’été “à Paris”… 100 € – déjà vu.'

    def test_quotes_dashes_and_the_euro_sign_survive(self):
        cases = (('iso-8859-9', 'cp1254', self.TEXT), ('ISO_8859-9', 'cp1254', self.TEXT), ('latin5', 'cp1254', self.TEXT),
                 ('windows-1254', 'cp1254', self.TEXT), ('iso-8859-1', 'cp1252', self.LATIN), ('us-ascii', 'cp1252', self.LATIN),
                 ('utf8mb4', 'utf-8', self.TEXT))
        for name, codec, text in cases:
            for header in (True, False):
                path = f'/{name}/{header}'
                mime = 'text/html' + ('; charset=' + name if header else '')
                meta = '' if header else f'<meta charset="{name}">'
                body = f'<html><head>{meta}</head><p>{text}</p><p>{"Yazi metni. " * 24}</p></html>'.encode(codec)
                self.page(path, body, mime)
                entry, stored = self.from_url(SITE + path)
                self.assertEqual(entry.get('yontem'), 'http', path)
                self.assertIn(text, stored, path)
                page = dict(url=SITE, body=body, bytes=len(body), sha256='0' * 64, content_type=mime)
                with patch.object(yakala, '_agent_public_get', return_value=page):
                    self.assertIn(text, yakala._agent_fetch_source(SITE)['text'], path)

    def test_a_link_to_a_file_says_to_capture_the_file(self):
        self.page('/pdf/2401.12345', b'%PDF-1.4 fixture', 'application/pdf')
        self.page('/tez', b'PK fixture', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')
        self.page('/kabuk', '<html><div id="root"></div></html>')
        for path in ('/pdf/2401.12345', '/tez', '/silinmis.pdf', '/kabuk', '/yok'):
            entry, _ = self.from_url(SITE + path)
            self.assertEqual(entry['durum'], 'hata')
            file_link = path not in ('/kabuk', '/yok')
            self.assertEqual('dosya olarak yakala' in entry['not'], file_link)
            self.assertEqual('Web Clipper' in entry['not'], not file_link)

    def defuddle(self, url, **answer):
        with patch.dict(self.found, npx='synthetic-npx'), patch.object(yakala, '_HelperNetwork', lambda: nullcontext()), \
                patch.object(yakala, '_defuddle_approval_granted', return_value=True), \
                patch.object(yakala, '_run', return_value=(0, json.dumps(answer), '')):
            return self.from_url(url)

    def test_only_a_real_post_can_be_short(self):
        for i, (content, site, author, keep) in enumerate([
                ('Tamam.', 'X (Twitter)', '@ornek', True), ('k' * 81, 'X (Twitter)', '@ornek', True),
                ('Something went wrong. Try again.', 'X (formerly Twitter)', '', False),
                ('Please enable JavaScript.', 'Ornek', '@ornek', False), ('', 'X (Twitter)', '@ornek', False)]):
            entry, text = self.defuddle(SITE + f'/ornek/status/{i}', content=content, site=site, author=author)
            self.assertEqual((entry['durum'], text), ('cikarildi', content) if keep else ('hata', None))

    TWEET = 'Ajana iş verirken önce **bitiş ölçütünü** yaz, sonra [işi anlat](https://ornek.example/is); tersi hep dağılıyor.'
    LOGIN = '<html><h1>Giriş yap</h1>' + '<p>Bu içeriği görmek için hesabınla giriş yap.</p>' * 8 + '</html>'

    def clip(self, name, url=None, content=TWEET):
        template = yakala.clipper_template(yakala.find_inbox(self.vault, self.state))
        values = dict(title='Sayfa', url=url or SITE + '/' + name, content=content, selection='')

        def fill(text):
            return re.sub(r'\{\{(.*?)\}\}', lambda match: values.get(match.group(1), '2026-12-24T10:00:00+03:00'), text)
        head = ''.join(p['name'] + ': ' + json.dumps(fill(p['value']), ensure_ascii=False) + '\n' for p in template['properties'])
        path = self.vault / template['path'] / (name + '.md')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('---\n' + head + '---\n' + fill(template['noteContentFormat']), encoding='utf-8', newline='\n')
        return path

    def retry(self):
        return yakala.process(self.vault, retry=True, state=self.state)['kartlar']

    def warning(self, name):
        return yakala.find_card(self.vault, name, self.state)['meta'].get('uyari')

    def test_unavailable_page_preserves_the_clip_even_on_retry(self):
        self.page('/ornek/status/1', '<html><div id="react-root"></div></html>')
        path = self.clip('tweet', 'http://x.example/ornek/status/1', self.TWEET)
        entry, text = self.process('tweet')
        self.assertEqual((entry['yontem'], text), ('web-clipper', self.TWEET))
        self.assertTrue(self.warning('tweet'))
        before = path.read_bytes()
        self.assertIn(self.TWEET.encode(), before)
        self.assertEqual(self.process('tweet'), (entry, self.TWEET))
        self.assertEqual(path.read_bytes(), before)
        yakala.finish(self.vault, 'tweet', summary='kalıcı ders yok', state=self.state)
        self.assertEqual(self.retry(), [])

    def test_a_clip_of_a_file_link_says_to_capture_the_file(self):
        self.page('/rapor.pdf', b'%PDF-1.4 fixture', 'application/pdf')
        path = self.clip('pdf', SITE + '/rapor.pdf', self.TWEET)
        for _ in range(2):  # the second run adds nothing
            entry, text = self.process('pdf')
            self.assertEqual((entry['durum'], text), ('cikarildi', self.TWEET))
            self.assertEqual(entry['not'].count('dosyayi indirip dosya olarak yakala'), 1)
            self.assertNotIn('--tekrar', path.read_text(encoding='utf-8'))
        self.assertEqual(self.retry(), [])  # a file stays a file

    def test_the_page_is_fetched_once_the_site_is_back(self):
        page = '<html><article><h1>Uzun yazı</h1><p>Ajana iş verirken önce bitiş ölçütünü yaz, sonra işi anlat; tersi hep ' \
               'dağılıyor.</p>' + BODY * 3 + '</article></html>'
        for name, status, outage, ids in (('bakim', 503, nullcontext(), None), ('yok', 404, nullcontext(), None),
                                         ('kapali', 404, patch.object(socket, 'create_connection', side_effect=TimeoutError), ['kapali'])):
            with self.subTest(name=name):
                self.missing = status
                path = self.clip(name)
                with outage:
                    entry, text = self.process(name)
                self.assertEqual((entry['durum'], entry.get('yontem'), text), ('cikarildi', 'web-clipper', self.TWEET))
                self.page('/' + name, page)
                result = yakala.process(self.vault, ids, retry=not ids, state=self.state)['kartlar']
                self.assertEqual([(card['id'], card['durum'], card.get('yontem'), card.get('not')) for card in result],
                                 [(name, 'cikarildi', 'http', None)])
                raw = (self.vault / result[0]['ham']).read_text(encoding='utf-8')
                self.assertIn('herkese açık metni', raw)
                self.assertIsNone(self.warning(name))
                self.assertIn(self.TWEET, path.read_text(encoding='utf-8'))
                self.assertEqual(self.retry(), [])  # nothing left to try

    def test_the_users_own_warning_stays_and_a_longer_text_ends_the_retries(self):
        for name in ('sayfa', 'uzun'):
            path = self.clip(name)
            path.write_text(path.read_text(encoding='utf-8').replace('---\n', '---\nuyari: Kaynağı Ayşe’ye sor.\n', 1), encoding='utf-8')
            for _ in range(2):  # a second failure does not repeat the text
                self.process(name)
                self.assertRegex(self.warning(name), r'^Kaynağı Ayşe’ye sor\. Sayfa alinamadi; [^;]*$')
        self.page('/sayfa', '<html>' + BODY + '</html>')
        path.write_text(path.read_text(encoding='utf-8').replace(self.TWEET, self.TWEET + ' Devamı.' * 30), encoding='utf-8')
        entries = self.retry()
        self.assertEqual({entry['id']: entry.get('yontem') for entry in entries}, {'sayfa': 'http', 'uzun': 'web-clipper'})
        for name in ('sayfa', 'uzun'):
            self.assertEqual(self.warning(name), 'Kaynağı Ayşe’ye sor.')
        self.assertEqual(self.retry(), [])

    def test_the_clip_survives_a_login_page_and_an_offline_retry(self):
        path = self.clip('uye')
        self.process('uye')
        with patch.object(socket, 'getaddrinfo', side_effect=socket.gaierror('offline')):
            entry, text = self.process('uye')  # the record is there already: being offline does not make it an error
        self.assertEqual((entry['durum'], entry.get('yontem'), text), ('cikarildi', 'web-clipper', self.TWEET))
        self.page('/uye', self.LOGIN)
        for _ in range(2):
            entry, text = self.process('uye')
            self.assertEqual((entry['durum'], entry.get('yontem')), ('cikarildi', 'http'))
            self.assertIn('giris sayfasi olabilir', entry['not'])
            self.assertLess(text.index(self.TWEET), text.index('hesabınla giriş yap'))
        self.assertIn(self.TWEET, path.read_text(encoding='utf-8'))

    def test_the_clip_of_a_mail_is_used_without_a_request(self):
        mail = 'Toplantı 5 Ocak 14:00’e alındı. Taslağı o güne kadar gönderir misin?'
        url = 'https://mail.google.com/mail/u/0/#inbox/x'
        self.clip('mail', url, mail)
        entry, text = self.process('mail')
        self.assertEqual((entry['durum'], entry.get('yontem'), text), ('cikarildi', 'web-clipper', mail))
        self.assertNotIn('uyari', yakala.find_card(self.vault, 'mail', self.state)['meta'])  # there is no page to miss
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

    def test_a_fetched_page_that_holds_the_clip_is_the_text(self):
        self.page('/acik', '<html><p>Ajana iş verirken önce <b>bitiş ölçütünü</b> yaz, sonra <a href="/is">işi anlat</a>; '
                           'tersi hep dağılıyor.</p>' + BODY + '</html>')
        self.clip('acik')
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
        for name, answer, expected in (('ozel', dict(return_value=dns_rows('10.0.0.5')), ('cikarildi', 'web-clipper')),
                                       ('cevrimdisi', dict(side_effect=socket.gaierror('offline')), ('hata', None))):
            with self.subTest(name=name), patch.object(socket, 'getaddrinfo', **answer):
                self.clip(name)
                entry, _ = self.process(name)
                self.assertEqual((entry['durum'], entry.get('yontem')), expected)
        self.assertEqual(self.asked, [])

class PageShapeTest(unittest.TestCase):
    STATE = '<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="x">'  # every ASP.NET WebForms page has it
    PRIVACY = '<p>Devam ederek Kullanım Koşulları’nı ve Aydınlatma Metni’ni okuduğunu kabul edersin.</p>' * 5

    def text(self, html):
        with patch.object(yakala, '_fetch_html', return_value='<html><body>' + html + '</body></html>'):
            return yakala.via_stdlib(SITE)

    def test_articles_survive_forms_and_headers_without_their_controls(self):
        search = '<form action="/ara"><label>Sitede ara</label><input name="q">'
        comment = '<form><p>Yorum yaz</p><input type="email">' + self.PRIVACY + '</form>'
        asp = '<form id="aspnetForm">' + self.STATE
        menu = '<header>Site menüsü</header>'
        lead = '<header><h1>Köprü açıldı</h1></header>'
        article = '<article>' + lead + BODY + '</article>'
        brands = '<label><input type="checkbox">Marka</label> ' * 60
        login = '<form><label>Parola</label><input type=PASSWORD>' + self.PRIVACY
        boxes = ('<input type="email" name="ctl00$txtBulten" placeholder="E-posta adresiniz">',
                 '<input type="text" name="ctl00$ucFooter$txtMail">', '<input name="txtAd"><input name="txtEposta"><textarea></textarea>',
                 '<input name="txtEposta"><TEXTAREA></TEXTAREA><div data-sitekey="x"></div>')
        pages = [asp + BODY + box + '<button>Gönder</button></form>' for box in boxes]
        pages += [search + '<button>Bul</button></form>' + login + '</form>' + BODY + comment,
                  asp + '<select><option>Adana ili</option></select>' + BODY + '</form>',
                  asp + search + '</form>' + BODY + '</form>', asp + BODY + '<footer><input type="email"></footer></form>',
                  '<form action="/kaydet">' + article + '</form>', search + BODY + comment,
                  article + comment, '<form>' + brands + '</form>' + article,
                  menu + article + menu, menu + '<main>' + lead + BODY + '</main>',
                  '<header>Site menüsü<article></header>' + lead + BODY]
        for html in pages:
            with self.subTest(page=html[:60]):
                text = self.text(html)
                self.assertIn('herkese açık metni', text)
                if lead in html:
                    self.assertIn('Köprü açıldı', text)
                self.assertNotRegex(text, 'Adana ili|Yorum yaz|Aydınlatma|Marka|Site menüsü|Parola')
                if '<button>Bul' in html:
                    self.assertNotRegex(text, 'Sitede ara|Bul')

    def test_login_consent_and_captcha_pages_are_not_sources(self):
        button, mail = '<button>Gönder</button>', '<input name="txtEposta" placeholder="E-posta">'
        contact = self.PRIVACY + '<input name="txtAd"><textarea></textarea>' + button
        fields = ('<input type="email" name="u">', '<input type=TEL>', '<input name="email">', '<input autocomplete="one-time-code">',
                  '<input type="text" name="ctl00$Icerik$txtGiris" placeholder="Kullanıcı adı">', '<input type="text" name="ctl00$txtTCNo">',
                  '<input type="text" name="txtSifre">', '<input type="text" name="uyeNo">', '<div data-sitekey="x"></div>')
        cases = ['<form action="/giris">' + state + '<h1>Giriş yap</h1>' + field + self.PRIVACY + button + tail
                 for field in fields for state, tail in (('', '</form>'), (self.STATE, '</form>'), ('', ''))]
        cases += ['<form>' + self.STATE + '<h1>Giriş yap</h1>' + fields + '</form>' for fields in (
            mail + button + contact, '<input type="password">' + contact, mail + button + self.PRIVACY + '<input type=email>' + button,
            mail + '<textarea readonly>Koşullar</textarea>' + button + self.PRIVACY,
            '<input name="txtKod" placeholder="Doğrulama kodu">' + button + self.PRIVACY,
            '<input name="txtSmsKod">' + button + self.PRIVACY, '<button data-sitekey="x">Devam</button>' + self.PRIVACY)]
        cases += ['<form class="consent"><h1>Devam etmeden önce</h1>' + self.PRIVACY + '<button>Tümünü kabul et</button></form>',
                  '<form id="challenge-form"><h1>Robot olmadığını doğrula</h1>' + self.PRIVACY + '</form>',
                  '<div id="root"></div><form><h3>Bize yaz</h3>' + self.PRIVACY + '</form>']
        for html in cases:
            self.assertIsNone(self.text(html), html[:150])

    def test_template_iframe_and_noscript_title_do_not_leak(self):
        html = ('<html><head><noscript><title>JavaScript Gerekli</title></noscript>'
                '<title>Gercek Baslik</title></head><body><main>'
                + BODY +
                '<template><p>Gizli sablon metni gorunmemeli.</p></template>'
                '<iframe>Tarayici iframe desteklemiyor.</iframe>'
                '</main></body></html>')
        with patch.object(yakala, '_fetch_html', return_value=html):
            text = yakala.via_stdlib(SITE)
        self.assertTrue(text.startswith('# Gercek Baslik\n\n'))
        self.assertIn('herkese açık metni', text)
        for hidden in ('JavaScript Gerekli', 'Gizli sablon metni', 'iframe desteklemiyor'):
            self.assertNotIn(hidden, text)

        with patch.object(yakala, '_agent_public_get', return_value={
            'url': SITE, 'content_type': 'text/html; charset=utf-8', 'body': html.encode('utf-8'),
        }):
            fetched = yakala._agent_fetch_source(SITE)
        self.assertEqual(fetched['title'], 'Gercek Baslik')
        self.assertIn('herkese açık metni', fetched['text'])
        for hidden in ('JavaScript Gerekli', 'Gizli sablon metni', 'iframe desteklemiyor'):
            self.assertNotIn(hidden, fetched['text'])

    def test_a_page_drawn_from_shadow_roots_keeps_its_text(self):
        html = ('<html><title>Blog</title><my-app><template shadowrootmode="open"><main>' + BODY
                + '</main></template></my-app></html>')
        with patch.object(yakala, '_fetch_html', return_value=html):
            self.assertIn('herkese açık metni', yakala.via_stdlib(SITE))
        with patch.object(yakala, '_agent_public_get', return_value={
            'url': SITE, 'content_type': 'text/html; charset=utf-8', 'body': html.encode('utf-8'),
        }):
            self.assertIn('herkese açık metni', yakala._agent_fetch_source(SITE)['text'])


if __name__ == '__main__':
    unittest.main()
