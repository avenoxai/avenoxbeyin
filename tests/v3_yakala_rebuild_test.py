"""Regression checks for reconstructed Windows capture fixes; no Win32 GUI required."""
import os
import re
import struct
import types
import unittest
from unittest.mock import patch

from v3_yakala_helpers import ROOT, YakalaCase, yakala


class RebuildRegressionTest(YakalaCase):
    def test_the_card_with_this_very_address_gets_the_new_note(self):
        page = 'https://example.org/yazi'
        tracked = self.vault / yakala.capture(self.vault, url=page + '?utm_source=x')['path']
        for name, url, status in (('a', page + '?utm_source=x', 'islendi'), ('b', page, 'bekliyor')):
            yakala.write_card(tracked.with_name(name + '.md'), {'tur': 'yakala', 'durum': status, 'url': url}, '# kart')
        tracked.unlink()
        again = yakala.capture(self.vault, url=page, why='not')
        self.assertEqual((again['id'], again['durum']), ('b', 'bekliyor'))

    def test_documented_trackers_are_the_ignored_ones(self):
        text = (ROOT / 'docs/v3/YAKALA.md').read_text(encoding='utf-8')
        named = re.search(r'izleme parametreleri \(([^)]*)\)', text)
        self.assertIsNotNone(named)
        page = 'https://example.org/yazi?id=5'
        for name in re.findall(r'`(\w+)`', named.group(1)):
            self.assertEqual(yakala.canonical(page + '&' + name + '=x'), yakala.canonical(page), name)

    def test_chromium_hidden_scheme_is_not_invented(self):
        # Only a renderer's explicit URL can complete a hidden scheme; this string alone cannot.
        self.assertIsNone(yakala.tab_url('github.com/avenoxai'))
        self.assertIsNone(yakala.tab_url('chrome://settings'))
        self.assertEqual(yakala.tab_url('https://github.com/avenoxai'), 'https://github.com/avenoxai')

    def test_unsupported_browser_has_no_inferred_url(self):
        sources = yakala.windows_sources({'uygulama': 'opera'}, '', False)
        self.assertFalse(any(s['kind'] == 'url' for s in sources))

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
