"""Regression checks for reconstructed Windows capture fixes; no Win32 GUI required."""
import sys
import os
import re
import types
import tempfile
import unittest
import struct
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_yakala as yakala


class RebuildRegressionTest(unittest.TestCase):
    def test_domain_boundary(self):
        self.assertNotEqual(yakala.canonical('https://notyoutube.com/watch?v=abcdEF1234'),
                            yakala.canonical('https://youtube.com/watch?v=abcdEF1234'))

    def test_youtube_alias(self):
        self.assertEqual(yakala.canonical('https://youtu.be/abcdEF1234?t=30'),
                         yakala.canonical('https://www.youtube.com/watch?v=abcdEF1234&feature=youtu.be'))

    def test_youtube_short(self):
        self.assertEqual(yakala.canonical('https://www.youtube.com/shorts/abcdEF1234'),
                         yakala.canonical('https://www.youtube.com/watch?v=abcdEF1234'))

    def test_port(self):
        self.assertNotEqual(yakala.canonical('https://example.org:444/path'),
                            yakala.canonical('https://example.org:445/path'))

    def test_routing_fragment(self):
        self.assertNotEqual(yakala.canonical('https://example.org/x#/one'),
                            yakala.canonical('https://example.org/x#/two'))

    def test_tracking_parameters_do_not_split_one_page(self):
        page = 'https://example.org/yazi'
        for tracked in ('?utm_source=chatgpt.com', '?utm_source=a&utm_medium=b', '?fbclid=IwAR0', '?gclid=x'):
            self.assertEqual(yakala.canonical(page + tracked), yakala.canonical(page), tracked)
        self.assertEqual(yakala.canonical(page + '?id=5&utm_source=a'), yakala.canonical(page + '?id=5'))
        for other in ('?id=5', '?utm=5', '?xutm_source=a', '?q=utm_source', '?gclid_page=2'):
            self.assertNotEqual(yakala.canonical(page + other), yakala.canonical(page), other)
        self.assertNotEqual(yakala.canonical(page + '?id=5&utm_source=a'), yakala.canonical(page + '?id=6'))

    def test_parameters_that_only_look_like_trackers_still_choose_the_page(self):
        page = 'https://example.org/harita?'
        for one, two in (('utm_zone=35', 'utm_zone=36'), ('utm_source=x;id=5', 'utm_source=x;id=6')):
            self.assertNotEqual(yakala.canonical(page + one), yakala.canonical(page + two), one)

    def test_the_card_with_this_very_address_gets_the_new_note(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder)
            page = 'https://example.org/yazi'
            tracked = yakala.capture(vault, url=page + '?utm_source=x')
            box = (vault / tracked['path']).parent
            for name, url, status in (('a', page + '?utm_source=x', 'islendi'), ('b', page, 'bekliyor')):
                yakala.write_card(box / (name + '.md'), {'tur': 'yakala', 'durum': status, 'url': url}, '# kart')
            (vault / tracked['path']).unlink()
            again = yakala.capture(vault, url=page, why='not')
            self.assertEqual((again['id'], again['durum']), ('b', 'bekliyor'))

    def test_documented_trackers_are_the_ignored_ones(self):
        text = (Path(__file__).resolve().parents[1] / 'docs/v3/YAKALA.md').read_text(encoding='utf-8')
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
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'card.md'
            system = types.SimpleNamespace(**{**vars(os), 'name': 'nt'})
            with patch.object(yakala, 'os', system), patch.object(system, 'replace', side_effect=PermissionError('locked')):
                with self.assertRaises(PermissionError):
                    yakala.write_card(path, {'tur': 'yakala'}, 'PRIVATE')
            self.assertEqual(list(Path(temp).iterdir()), [])


if __name__ == '__main__':
    unittest.main()
