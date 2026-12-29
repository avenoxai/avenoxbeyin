import contextlib
import ctypes
import io
import json
import os
import re
import types
from unittest.mock import Mock, patch

from v3_yakala_helpers import YakalaCase, yakala

class AddItemsTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.root = self.root.resolve()
        self.source = self.file('fiş 1.txt', 'Kira 45.000 TL')

    def add(self, *items):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(yakala.main(['ekle', *map(str, items)], vault=self.vault, state=self.state), 0)
        return yakala.find_card(self.vault, json.loads(out.getvalue())['id'])

    def refuse(self, message, *items):
        self.assertRaisesRegex(ValueError, message, self.add, *items)
        self.assertEqual(yakala.cards(self.vault), [])  # nothing is reported as captured

    def test_further_links_join_the_card_as_links(self):
        first, second, third = ('https://youtu.be/aaaaaaaaaaa', 'https://youtu.be/bbbbbbbbbbb', 'https://example.org/yazi')
        card = self.add(first, second, 'Karşılaştır', third, second)
        self.assertEqual((card['meta']['url'], card['meta']['ek_urller']), (first, [second, third]))
        self.assertEqual(yakala._section(card['body'], 'Secim'), '> Karşılaştır')
        self.assertEqual(len(yakala.cards(self.vault)), 1)

    def test_another_address_of_the_same_page_stays_on_the_card(self):
        video, sheet = 'https://youtu.be/aaaaaaaaaaa', 'https://docs.google.com/spreadsheets/d/x/edit'
        for items in ((video + '?t=60', video + '?t=900'), ('https://example.org/belge#kira', 'https://example.org/belge#depozito'),
                      (sheet + '#gid=0', sheet + '#gid=77', 'iki sekmeyi karsilastir'),
                      ('https://example.org/yazi', 'http://10.0.0.1/x#bir', 'http://10.0.0.1/x#iki')):
            with self.subTest(items=items):
                body = self.add(*items)['body']
                for item in items:
                    self.assertEqual(len(re.findall(r'(?m)^(?:- |> )?' + re.escape(item) + '$', body)), 1, body)

    def test_another_address_added_to_an_existing_card_stays_too(self):
        page, video = 'https://example.org/yazi', 'https://youtu.be/aaaaaaaaaaa'
        first = self.add(video)
        for items in ((video, video + '?t=1500'), (video + '?t=1600', video), (video + '?t=1700',)):
            with self.subTest(items=items):
                again = self.add(*items)
                self.assertEqual(again['id'], first['id'])
                for item in items:
                    self.assertIn(item + '\n', again['body'] + '\n')
        self.add(page, video + '?t=1')
        card = self.add(page, video + '?t=2')
        self.assertEqual(card['meta']['ek_urller'], [video + '?t=1'])
        self.assertIn('- ' + video + '?t=2', card['body'])
        card = self.add(page, video + '?t=1')  # nothing new to say about addresses
        self.assertEqual(card['body'].count(video + '?t=1'), 1)

        card = self.add(page, 'https://example.org/ucuncu')
        self.assertEqual(card['meta']['ek_urller'], [video + '?t=1', 'https://example.org/ucuncu'])
        self.assertIn('- ' + video + '?t=2\n', card['body'])

    def test_an_item_next_to_metin_is_not_dropped(self):
        self.assertEqual(yakala._section(self.add('birinci', '--metin', 'ikinci')['body'], 'Secim'), '> ikinci\n> birinci')

    def test_a_folder_or_a_missing_path_is_refused_not_stored_as_text(self):
        folder = self.root / 'Tez'
        folder.mkdir()
        with patch.dict(os.environ, {'HOME': str(self.root), 'USERPROFILE': str(self.root)}):
            for message, *items in (('Klasor yakalanmaz.*Tez', folder), ('Klasor yakalanmaz.*Tez', self.source, folder),
                                    ('Klasor yakalanmaz', self.root.as_uri()),
                                    ('bulunamadi.*yok.pdf', self.root / 'Belgelerim' / 'yok.pdf'),
                                    ('bulunamadi.*yok.pdf', '~/yok.pdf'), ('bulunamadi.*yok.pdf', (self.root / 'yok.pdf').as_uri()),
                                    # no extension to go by, but its place is there
                                    ('Dosya ya da klasor bulunamadi.*Tezz', self.root / 'Tezz'),
                                    ('Dosya ya da klasor bulunamadi.*Tezz', '~/Tezz')):
                with self.subTest(items=items):
                    self.refuse(message, *items)

    def test_a_file_or_its_address_is_copied(self):
        for item in (self.source, self.source.as_uri()):
            with self.subTest(item=item):
                meta = self.add(item)['meta']
                self.assertEqual(meta['kaynak_turu'], 'dosya')
                self.assertEqual((self.vault / meta['ekli_dosyalar'][0]).read_text(encoding='utf-8'), 'Kira 45.000 TL')

    def test_browser_file_url_copies_the_file_not_the_page_fragment(self):
        pdf = self.file('bütçe 2026.pdf', b'%PDF-sample')
        card = self.add(pdf.as_uri() + '#page=8')
        self.assertEqual(card['meta']['kaynak_turu'], 'dosya')
        copied, = card['meta']['ekli_dosyalar']
        self.assertEqual((self.vault / copied).read_bytes(), pdf.read_bytes())

    def test_missing_explicit_file_uri_never_becomes_a_text_capture(self):
        missing = self.root / 'taslak rapor'
        self.refuse('bulunamadi', self.source, missing.as_uri())
        self.refuse('bulunamadi', (missing / 'sunum').as_uri())

    def test_encoded_hash_is_a_filename_character_and_plain_paths_keep_it_too(self):
        source = self.file('fatura #2.txt', 'İkinci örnek')
        uri = source.as_uri().replace('file:///', 'file://localhost/')
        for item in (source, uri + '?view=source#section'):
            with self.subTest(item=item):
                copied, = self.add(item)['meta']['ekli_dosyalar']
                self.assertEqual((self.vault / copied).read_bytes(), source.read_bytes())

    def test_text_stays_text_whatever_it_looks_like(self):
        for text in ('kelime ' * 200, '~50 kişi geldi', '~yok-boyle-biri/not', '/compact komutunu dene', 'rapor.pdf geldi mi',
                     '/model v1.5', 've/veya', 'http hatası', '/plan yap/boz', 'file:// adresi nedir', '~/ klasörünü temizle', 'https adresi değil', '/clear ile başla\nsonra README.md', 'bugün/yarın'):
            with self.subTest(text=text[:30]):
                card = self.add(text)
                self.assertEqual(card['meta']['kaynak_turu'], 'metin')
                self.assertEqual(yakala._section(card['body'], 'Secim'), yakala._quote(text))
        note = str(self.root) + '/notlar klasörünü temizle'  # a sentence that starts with a real place
        self.assertEqual(yakala._section(self.add(note)['body'], 'Secim'), '> ' + note)
        self.assertRaisesRegex(ValueError, 'Yakalanacak bir sey yok', self.add, '')

    def test_text_starting_with_url_stays_text_and_uppercase_or_padded_links_capture(self):
        # Negative control: a single-token local or invalid URL is still refused as a URL.
        self.refuse('yerel IP', 'HTTPS://127.0.0.1/gizli')
        for note in ('https://example.org/yazi buradaki fikri not et', 'https://example.org/yazi\nikinci satir'):
            with self.subTest(note=note):
                card = self.add(note)
                self.assertEqual(card['meta']['kaynak_turu'], 'metin')
                self.assertEqual(yakala._section(card['body'], 'Secim'), yakala._quote(note))
        card = self.add('  HTTPS://example.org/ilk  ', '  HTTP://example.org/ikinci  ')
        self.assertEqual(card['meta']['kaynak_turu'], 'makale')
        self.assertEqual(card['meta']['url'], 'HTTPS://example.org/ilk')
        self.assertEqual(card['meta']['ek_urller'], ['HTTP://example.org/ikinci'])
        card = self.add('https://example.org/yazi bunu oku', 'https://example.org/iki')
        self.assertEqual((card['meta']['url'], yakala._section(card['body'], 'Secim')),
                         ('https://example.org/iki', '> https://example.org/yazi bunu oku'))

    def test_send_to_shows_the_refusal_because_pythonw_has_no_console(self):
        folder = self.root / 'Tez'
        folder.mkdir()
        box = Mock()
        with patch.object(yakala, 'os', types.SimpleNamespace(**{**vars(os), 'name': 'nt'})), \
                patch.object(ctypes, 'windll', Mock(user32=Mock(MessageBoxW=box)), create=True):
            self.refuse('Klasor yakalanmaz', '--arac', 'gonder-menusu', folder)
            self.assertIn('Tez', box.call_args.args[1])
            box.reset_mock()
            with patch.object(yakala, 'capture', side_effect=PermissionError('dosya kilitli')), \
                    self.assertRaises(PermissionError):
                self.add('--arac', 'gonder-menusu', self.source)
            self.assertIn('dosya kilitli', box.call_args.args[1])
            box.reset_mock()
            self.refuse('Klasor yakalanmaz', folder)  # an agent or a terminal reads the error itself
            box.assert_not_called()
