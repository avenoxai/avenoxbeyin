"""`yakala ekle ITEM...`: what each item is taken for. A source is stored as itself or refused, never as its path."""
import contextlib
import ctypes
import io
import json
import os
from pathlib import Path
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

    def test_a_folder_is_refused_not_stored_as_its_path(self):
        folder = self.root / 'Tez'
        folder.mkdir()
        self.refuse('Klasor yakalanmaz.*Tez', folder)
        self.refuse('Klasor yakalanmaz.*Tez', self.source, folder)

    def test_a_missing_file_path_is_refused_not_stored_as_text(self):
        self.refuse('Dosya bulunamadi.*yok.pdf', self.root / 'Belgelerim' / 'yok.pdf')
        with patch.dict(os.environ, {'HOME': str(self.root), 'USERPROFILE': str(self.root)}):
            self.refuse('Dosya bulunamadi.*yok.pdf', '~/yok.pdf')

    def test_a_file_is_still_copied(self):
        card = self.add(self.source)
        self.assertEqual(card['meta']['kaynak_turu'], 'dosya')
        self.assertEqual((self.vault / card['meta']['ekli_dosyalar'][0]).read_text(encoding='utf-8'), 'Kira 45.000 TL')

    def test_text_stays_text_whatever_it_looks_like(self):
        for text in ('kelime ' * 200, '~50 kişi geldi', '~yok-boyle-biri/not', '/compact komutunu dene', 'rapor.pdf geldi mi',
                     '/model v1.5', 'https adresi değil', '/clear ile başla\nsonra README.md', 'bugün/yarın'):
            with self.subTest(text=text[:30]):
                card = self.add(text)
                self.assertEqual(card['meta']['kaynak_turu'], 'metin')
                self.assertEqual(yakala._section(card['body'], 'Secim'), yakala._quote(text))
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
            self.refuse('Klasor yakalanmaz', folder)  # an agent or a terminal reads the error itself
            box.assert_not_called()


if __name__ == '__main__':
    unittest.main()
