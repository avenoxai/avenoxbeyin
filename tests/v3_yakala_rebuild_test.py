"""Regression checks for reconstructed Windows capture fixes; no Win32 GUI required."""
import os
import struct
import types
import unittest
from unittest.mock import patch

from v3_yakala_helpers import YakalaCase, yakala

class RebuildRegressionTest(YakalaCase):
    def test_the_card_with_this_very_address_gets_the_new_note(self):
        page = 'https://example.org/yazi'
        tracked = self.vault / yakala.capture(self.vault, url=page + '?utm_source=x')['path']
        for name, url, status in (('a', page + '?utm_source=x', 'islendi'), ('b', page, 'bekliyor')):
            yakala.write_card(tracked.with_name(name + '.md'), {'tur': 'yakala', 'durum': status, 'url': url}, '# kart')
        tracked.unlink()
        again = yakala.capture(self.vault, url=page, why='not')
        self.assertEqual((again['id'], again['durum']), ('b', 'bekliyor'))

    def test_png_dimension_limit(self):
        head = struct.pack('>IIBBBBB', 100000, 100000, 8, 2, 0, 0, 0)
        data = yakala.PNG_MAGIC + yakala._png_chunk(b'IHDR', head) + yakala._png_chunk(b'IDAT', b'x') + yakala._png_chunk(b'IEND', b'')
        self.assertIsNone(yakala.png_info(data))

    def test_write_card_cleans_failed_replace(self):
        system = types.SimpleNamespace(**{**vars(os), 'name': 'nt'})
        with patch.object(yakala, 'os', system), patch.object(system, 'replace', side_effect=PermissionError('locked')):
            with self.assertRaises(PermissionError):
                yakala.write_card(self.vault / 'card.md', {'tur': 'yakala'}, 'PRIVATE')
        self.assertEqual(list(self.vault.iterdir()), [])

if __name__ == '__main__':
    unittest.main()
