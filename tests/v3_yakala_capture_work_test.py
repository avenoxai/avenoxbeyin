"""A capture reads the inbox once and picks the same card as before."""
import unittest
from unittest.mock import patch

from v3_yakala_helpers import YakalaCase, yakala as y


class CaptureWorkTest(YakalaCase):
    def test_named_lookup_opens_only_the_matching_card(self):
        folder = self.vault / y.DEFAULT_INBOX
        folder.mkdir(parents=True)
        for name in ('not.md', 'not.md.md', 'önce.md', 'sonra.md'):
            (folder / name).write_text('---\ntur: yakala\n---\n\n' + name, encoding='utf-8')
        with patch.object(y, 'read_card', wraps=y.read_card) as read:
            self.assertEqual(y.find_card(self.vault, 'not.md', self.state)['body'], 'not.md')
            with self.assertRaises(ValueError):
                y.find_card(self.vault, '../not', self.state)
        read.assert_called_once_with(folder / 'not.md')

    def test_repeated_link_and_delivery_id_share_one_inbox_scan(self):
        page = 'https://example.org/yazi'
        first = y.capture(self.vault, url=page, why='İlk', state=self.state)
        y.capture(self.vault, text='Başka kart', state=self.state)
        with patch.object(y, 'read_card', wraps=y.read_card) as read:
            again = y.capture(self.vault, url=page + '/', why='İkinci', state=self.state, capture_id='a' * 32)
        self.assertEqual(again['id'], first['id'])
        self.assertLessEqual(read.call_count, 2)

    def test_the_card_with_the_exact_address_wins_over_an_earlier_spelling(self):
        url = 'https://example.org/yazi'
        folder = self.vault / y.DEFAULT_INBOX
        folder.mkdir(parents=True)
        for name, address in (('a', url + '/'), ('b', url), ('c', url)):
            y.write_card(folder / (name + '.md'), {'tur': 'yakala', 'url': address}, 'Özgün not')
        self.assertEqual(y.capture(self.vault, url=url, why='yine', state=self.state)['id'], 'b')


if __name__ == '__main__':
    unittest.main()
