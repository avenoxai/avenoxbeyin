import json
import unittest

import manual_browser_capture as probe

class BrowserProbeTest(unittest.TestCase):
    def test_urls_and_titles_are_not_logged_by_default(self):
        context = {'url': 'https://example.org/private?secret=123',
                   'url_imlec': 'https://example.org/other', 'baslik': 'Private title',
                   'uygulama': 'Firefox', 'url_yontem': 'windows-msaa-gecko'}
        result = probe.record(context, 0.125, expected_page=context['url'])
        self.assertNotIn('secret', json.dumps(result))
        self.assertNotIn('Private title', json.dumps(result))
        self.assertTrue(result['page_matches'])
        self.assertEqual(probe.record(context, 0, show_urls=True)['page'], context['url'])
