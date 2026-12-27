"""A post under the pointer (X, Instagram) is named by its own permalink, never by a guess."""
import contextlib
import ctypes as C
import types
import unittest
from unittest.mock import Mock, patch

from v3_yakala_helpers import yakala as y
from v3_yakala_window_helpers import read_packet

POST = 'https://x.com/Avenoxai/status/2111140017993310368'
QUOTE = 'https://x.com/thsottiaux/status/2111244596131111253'

class PostPermalinkTest(unittest.TestCase):
    def test_post_links_and_their_subpages(self):
        for invalid in ('https://[broken/', 'https://x.com.example.org/'):
            self.assertFalse(y._post_site(invalid))
        ig = 'https://www.instagram.com/'
        for href in (POST, POST + '/photo/1', POST + '/analytics', POST + '?s=20',
                     POST.replace('x.com', 'twitter.com'), POST.replace('x.com', 'mobile.x.com') + '/video/1'):
            self.assertEqual(y._post_permalink(href), POST)
        for path in ('someone/reel/AudioClip1/?igsh=1', 'reels/AudioClip1/'):
            self.assertEqual(y._post_permalink(ig + path), ig + 'reel/AudioClip1/')
        self.assertEqual(y._post_permalink(ig + 'p/DechiHuBrrb/'), ig + 'p/DechiHuBrrb/')
        for href in (ig + 'reels/audio/123/', ig + 'reel/audio/', ig + 'reels/', ig + 'profile/',
                     'https://x.com/home', 'https://example.org/x.com/a/status/1', 'http://x.com/a/status/1', None):
            self.assertIsNone(y._post_permalink(href), href)

class QuotedPostTest(unittest.TestCase):
    def test_quote_needs_a_post(self):
        for url, expected in ((None, {}), (POST, {'quote': QUOTE})):
            extra = {}
            with patch.object(y, '_windows_read', return_value=dict(value=url, name='Post', quote=QUOTE)):
                self.assertEqual(y.windows_hovered_link(42, 'chrome', extra=extra)[0], url)
            self.assertEqual(extra, expected)

    def test_opera_snapshot_quote_reaches_the_context(self):
        snapshot = {'value': 'https://x.com/home', 'hover_value': POST, 'hover_name': 'Avenox', 'hover_quote': QUOTE}
        with patch.object(y, '_windows_document_snapshot', return_value=snapshot), \
                patch.object(y, '_win_foreground', return_value=42):
            context = y.windows_enrich({'hwnd': 42, 'uygulama': 'opera'})
        self.assertEqual((context['url_imlec'], context['baslik_imlec'], context['url_alinti']), (POST, 'Avenox', QUOTE))

class UIAModel:
    """A tweet inside the article under the pointer, with no direct link hit."""

    POINT = [500, 400]

    def __init__(self):
        self.rects = {201: (0, 2000, 100, 20), 301: (0, 0, 1000, 1000)}  # link elsewhere, article here
        self.strings = {(202, 30045): 'https://x.com/someone/status/123', (202, 30005): '17 Eki',
                        (201, 30045): 'https://x.com/someone/status/123', (201, 30005): 'tweet',
                        (301, 30005): 'Haber metni'}
        self.arrays = {103: [201], 105: [301], 106: [202]}
        self.buffers, self.conditions = [], []
        self.roots, self.released = [], []
        self.user = Mock()
        self.user.WindowFromPoint.return_value = 42
        self.user.GetAncestor.return_value = 42
        self.ole = types.SimpleNamespace(CoInitializeEx=Mock(return_value=0), CoUninitialize=Mock(),
                                         CoCreateInstance=Mock(side_effect=lambda *a: setattr(a[-1]._obj, 'value', 100) or 0))
        self.auto = types.SimpleNamespace(VariantClear=Mock(return_value=0), SysAllocString=Mock(return_value=7),
                                          SafeArrayGetUBound=Mock(side_effect=self.bound),
                                          SafeArrayAccessData=Mock(side_effect=self.access),
                                          SafeArrayUnaccessData=Mock(return_value=0))

    def bound(self, array, dimension, upper):
        upper._obj.value = 3
        return 0

    def access(self, array, data):
        buffer = (C.c_double * 4)(*self.rects[array])
        self.buffers.append(buffer)
        data._obj.value = C.addressof(buffer)
        return 0

    def call(self, obj, slot, *args, **_):
        handle = obj.value
        if slot == 2:
            self.released.append(handle)
            return 0
        if handle == 100 and slot == 6:  # ElementFromHandle
            self.roots.append(args[0].value)
            args[-1]._obj.value = 101
        elif handle == 100 and slot == 23:  # CreatePropertyCondition: hyperlink 102, article 104
            self.conditions.append(args[0])
            args[-1]._obj.value = 102 if args[0] == 30003 else 104
        elif handle == 101 and slot == 6:  # FindAll on the page
            args[-1]._obj.value = 103 if args[1].value == 102 else 105
        elif handle == 301 and slot == 6:  # FindAll links inside the article
            args[-1]._obj.value = 106
        elif handle in self.arrays and slot == 3:
            args[0]._obj.value = len(self.arrays[handle])
        elif handle in self.arrays and slot == 4:
            args[1]._obj.value = self.arrays[handle][args[0]]
        elif slot == 10:  # GetCurrentPropertyValue
            variant = args[1]._obj
            if args[0] == 30001:
                if handle in self.rects:
                    variant.vt, variant.v1 = 0x2005, handle
            elif (handle, args[0]) in self.strings:
                buffer = C.create_unicode_buffer(self.strings[(handle, args[0])])
                self.buffers.append(buffer)
                variant.vt, variant.v1 = 8, C.addressof(buffer)
        else:
            raise AssertionError((handle, slot))
        return 0

    @contextlib.contextmanager
    def install(self):
        with patch.object(C, 'WinDLL', return_value=self.user, create=True), \
                patch.object(C, 'windll', types.SimpleNamespace(ole32=self.ole, oleaut32=self.auto), create=True), \
                patch.object(C, 'oledll', types.SimpleNamespace(ole32=self.ole), create=True), \
                patch.object(y, '_com_call', side_effect=self.call):
            yield self

class ArticleScopeTest(unittest.TestCase):
    """A news page is one big article; a tweet it cites must not replace the page as the source."""

    def test_article_scope_from_browser_through_reader(self):
        context = dict(hwnd=42, uygulama='chrome', pencere='Haber - Google Chrome', imlec=UIAModel.POINT)
        def read(kind, request, *args, **kwargs):
            return read_packet(y._windows_reader_main, kind, request)
        for site in ('x.com', 'mobile.twitter.com', 'www.instagram.com', 'X.COM.', 'notx.com',
                     'example.org/x.com', 'x.com.example.org', 'www.bbc.com/news/1'):
            page = 'https://' + site
            with self.subTest(site=site), UIAModel().install() as model, \
                    patch.object(y, '_win_foreground', return_value=42), \
                    patch.object(y, '_win_title', return_value=context['pencere']), \
                    patch.object(y, 'windows_browser_url', return_value=page), patch.object(y, '_windows_read', read):
                result = y.windows_enrich(dict(context))
                if site in ('x.com', 'mobile.twitter.com', 'www.instagram.com', 'X.COM.'):
                    self.assertEqual(result.get('url_imlec'), 'https://x.com/someone/status/123')
                else:
                    self.assertNotIn('url_imlec', result)
                    self.assertEqual(model.conditions, [30003])

    def test_invalid_posts_flag_stops_before_reading(self):
        with patch.object(y, '_uia_link_at_cursor') as link:
            for value in (1, 'true', None):
                packet = read_packet(y._windows_reader_main, 'uia_link', {'hwnd': 42, 'posts': value})
                self.assertEqual(packet.get('error'), 'ValueError')
            link.assert_not_called()

class PostTitleTest(unittest.TestCase):
    def test_x_title_is_handle_and_text_after_the_time_link(self):
        for handle, article, time, text in (
                ('_mohansolo', 'Varun Mohan Verified account @_mohansolo 2 hours ago Lots of excitement   for Argon',
                 '2 hours ago', ': Lots of excitement for Argon'),
                ('_mohansolo', 'Varun Mohan Onaylanmış hesap @_mohansolo 2 saat Metin', '2 saat', ': Metin'),
                ('_mohansolo', 'Varun 2h', '2h', ''),
                # The time inside the handle or the display name is not the split.
                ('abc2h', 'Author @abc2h · 2h Actual post', '2h', ': Actual post'),
                ('normal', 'Channel 2h @normal · 2h Actual post', '2h', ': Actual post'),
                ('alice', 'Alice 2h Follow @alice', '2h', ': Follow @alice'),
                ('alice', 'Alice 2h Follow @alice back in 2h please', '2h', ': Follow @alice back in 2h please'),
                ('_mohansolo', 'Varun Mohan Onaylanmış hesap @_mohansolo 2 saat Metin', '', None),
                ('abc2h', '2h display name @abc2h Without a time link', '2h', None)):
            actual = y._post_title(f'https://x.com/{handle}/status/1', article, time)
            self.assertEqual(actual, article if text is None else '@' + handle + text, article)

    def test_instagram_keeps_text_and_titles_are_bounded(self):
        self.assertEqual(y._post_title('https://www.instagram.com/p/abcde/', 'Photo by VL STUDIO', 'x'), 'Photo by VL STUDIO')
        self.assertEqual(len(y._post_title('https://www.instagram.com/p/abcde/', 'a' * 500)), 200)

if __name__ == '__main__':
    unittest.main()
