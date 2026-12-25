"""`yakala ekle ITEM...`: what each item is taken for. A source is stored as itself or refused, never as its path."""
import contextlib
import ctypes
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_yakala as yakala  # noqa: E402
from v3_package_helpers import isolate_user_state  # noqa: E402
isolate_user_state(yakala)  # card locks stay out of the real user state root


class AddItemsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='yakala-ekle-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.source = self.root / 'fiş 1.txt'
        self.source.write_text('Kira 45.000 TL', encoding='utf-8')

    def add(self, *items):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(yakala.main(['ekle', *map(str, items)], vault=self.vault, state=self.state), 0)
        return yakala.find_card(self.vault, json.loads(out.getvalue())['id'])

    def refuse(self, message, *items):
        with self.assertRaisesRegex(ValueError, message):
            self.add(*items)
        self.assertEqual(yakala.cards(self.vault), [])  # nothing is reported as captured

    def test_further_links_join_the_card_as_links(self):
        first, second, third = ('https://youtu.be/aaaaaaaaaaa', 'https://youtu.be/bbbbbbbbbbb', 'https://example.org/yazi')
        card = self.add(first, second, 'Karşılaştır', third, second)
        self.assertEqual((card['meta']['url'], card['meta']['ek_urller']), (first, [second, third]))
        self.assertEqual(yakala._section(card['body'], 'Secim'), '> Karşılaştır')
        self.assertEqual(len(yakala.cards(self.vault)), 1)

    def test_another_address_of_the_same_page_stays_on_the_card(self):
        """One page is one source, but its `#` part or a video's `t=` is what the user meant to keep."""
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

    def test_a_later_link_does_not_erase_the_noted_address(self):
        page, video = 'https://example.org/yazi', 'https://youtu.be/aaaaaaaaaaa'
        self.add(page)
        self.add(page, video + '?t=1', video + '?t=2')
        card = self.add(page, 'https://example.org/ucuncu')
        self.assertEqual(card['meta']['ek_urller'], [video + '?t=1', 'https://example.org/ucuncu'])
        self.assertIn('- ' + video + '?t=2\n', card['body'])

    def test_an_item_next_to_metin_is_not_dropped(self):
        self.assertEqual(yakala._section(self.add('birinci', '--metin', 'ikinci')['body'], 'Secim'), '> ikinci\n> birinci')

    def test_a_folder_is_refused_not_stored_as_its_path(self):
        folder = self.root / 'Tez'
        folder.mkdir()
        self.refuse('Klasor yakalanmaz.*Tez', folder)
        self.refuse('Klasor yakalanmaz.*Tez', self.source, folder)

    def test_a_missing_file_path_is_refused_not_stored_as_text(self):
        self.refuse('bulunamadi.*yok.pdf', self.root / 'Belgelerim' / 'yok.pdf')
        with patch.dict(os.environ, {'HOME': str(self.root), 'USERPROFILE': str(self.root)}):
            self.refuse('bulunamadi.*yok.pdf', '~/yok.pdf')

    def test_a_missing_folder_is_refused_too(self):
        self.refuse('Dosya ya da klasor bulunamadi.*Tezz', self.root / 'Tezz')  # no extension to go by, but its place is there
        with patch.dict(os.environ, {'HOME': str(self.root), 'USERPROFILE': str(self.root)}):
            self.refuse('Dosya ya da klasor bulunamadi.*Tezz', '~/Tezz')

    def test_a_file_address_names_the_file(self):
        card = self.add(self.source.as_uri())
        self.assertEqual((self.vault / card['meta']['ekli_dosyalar'][0]).read_text(encoding='utf-8'), 'Kira 45.000 TL')

    def test_a_missing_file_address_is_refused(self):
        self.refuse('bulunamadi.*yok.pdf', (self.root / 'yok.pdf').as_uri())
        self.refuse('Klasor yakalanmaz', self.root.as_uri())

    def test_a_file_is_still_copied(self):
        card = self.add(self.source)
        self.assertEqual(card['meta']['kaynak_turu'], 'dosya')
        self.assertEqual((self.vault / card['meta']['ekli_dosyalar'][0]).read_text(encoding='utf-8'), 'Kira 45.000 TL')

    def test_text_stays_text_whatever_it_looks_like(self):
        for text in ('kelime ' * 200, '~50 kişi geldi', '~yok-boyle-biri/not', '/compact komutunu dene', 'rapor.pdf geldi mi',
                     '/model v1.5', 've/veya', 'http hatası', '/plan yap/boz', 'file:// adresi nedir', '~/ klasörünü temizle', 'https adresi değil', '/clear ile başla\nsonra README.md', 'bugün/yarın'):
            with self.subTest(text=text[:30]):
                card = self.add(text)
                self.assertEqual(card['meta']['kaynak_turu'], 'metin')
                self.assertEqual(yakala._section(card['body'], 'Secim'), yakala._quote(text))
        note = str(self.root) + '/notlar klasörünü temizle'  # a sentence that starts with a real place
        self.assertEqual(yakala._section(self.add(note)['body'], 'Secim'), '> ' + note)
        with self.assertRaisesRegex(ValueError, 'Yakalanacak bir sey yok'):
            self.add('')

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


if __name__ == '__main__':
    unittest.main()
