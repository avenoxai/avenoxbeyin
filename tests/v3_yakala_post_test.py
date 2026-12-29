import contextlib
import ctypes as C
import types
import unittest
from unittest.mock import Mock, patch
from v3_yakala_helpers import yakala as y
from v3_yakala_window_helpers import read_packet
import threading
from v3_yakala_window_helpers import read_packet, y
import copy
from pathlib import Path
import subprocess
from v3_yakala_window_helpers import dialog_prompt, read_packet, y
import os
import json
import manual_browser_capture as probe
import ctypes
import io
import tempfile
from unittest.mock import MagicMock, patch
from urllib.parse import quote
from v3_yakala_helpers import yakala
import sys
from v3_yakala_helpers import SCRIPTS, YakalaCase, yakala
from v3_yakala_window_helpers import dialog_prompt
from contextlib import redirect_stdout
from unittest.mock import patch
from types import SimpleNamespace
from v3_yakala_helpers import YakalaCase, yakala
from v3_yakala_window_helpers import escape_guard
from v3_yakala_window_helpers import y
import v3_yakala_pano_test as pano
from v3_yakala_helpers import NO_TOOLS, YakalaCase, fake_dns, helper_starts, yakala

# --- from v3_yakala_post_test.py ---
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

# --- from v3_yakala_browser_windows_test.py ---
WIN_PAGE = 'http://example.com/current'

WIN_LINK = 'https://example.org/link'

WIN_DOCUMENT = {'value': WIN_PAGE, 'name': 'Current page'}

SIGHT = (WIN_PAGE, 'Current page', (-60, 0, 800, 600))  # one read of the selected document

TITLE = 'Current page \u2014 Mozilla Firefox'

class TreeModel:
    def __init__(self, nodes=None, point='text', **changes):
        self.nodes = nodes or {
            'root': {'role': 10, 'children': ['toolbar', 'tab']},
            'toolbar': {'role': 42, 'value': 'https://uncommitted.example/'},
            'tab': {'role': 15, 'value': WIN_PAGE, 'name': 'Current page', 'children': ['link', 'iframe'],
                    'rect': (-60, 0, 800, 600)},
            'link': {'role': 30, 'value': WIN_LINK, 'name': ' A\n link ', 'parent': 'tab', 'rect': (-40, 0, 100, 80)},
            'text': {'role': 42, 'parent': 'link'},
            'iframe': {'role': 15, 'value': 'https://iframe.example/', 'parent': 'tab'},
        }
        for node, properties in changes.items():
            self.nodes.setdefault(node, {}).update(properties)
        self.point = point
        self.visited, self.reads = [], []
        self.close = Mock()

    def identity(self, node):
        return node

    def handle(self, key):
        return key

    def root(self, window):
        return self.handle('root')

    def properties(self, node):
        return self.nodes[node[0] if isinstance(node, tuple) else node]

    def integer(self, node, slot):
        value = self.properties(node).get('role' if slot == 13 else 'state', 0)
        if value is None:
            raise OSError('missing property')
        return value

    def text(self, node, slot):
        self.reads.append((node, slot))
        return self.properties(node).get('value' if slot == 11 else 'name', '')

    def children(self, node, remaining):
        self.visited.append(node)
        children = self.properties(node).get('children', [])
        if len(children) > remaining:
            raise ValueError('limit')
        return [self.handle(c) for c in children]

    def at_point(self, at):
        return self.handle(self.point)

    def parent(self, node):
        return self.handle(self.properties(node)['parent'])

    def rectangle(self, node):
        return self.properties(node).get('rect', (0, 0, 0, 0))

class Firefox162Model(TreeModel):
    """Firefox 162 gives each lookup of the same node a new COM identity (#1667)."""
    serial = 0

    def handle(self, key):
        self.serial += 1
        return key, self.serial

class GeckoDocumentTest(unittest.TestCase):
    def test_ambiguous_busy_internal_or_missing_document_yields_nothing(self):
        both = {'children': ['toolbar', 'tab', 'other']}
        for changes in (*(dict(root=both, other={'role': 15, 'value': url})  # two are ambiguous, even with one URL
                          for url in (WIN_PAGE, 'https://second.example/', 'about:blank')),
                        *(dict(tab=tab) for tab in (  # and none of these is replaced with the iframe
                            {'state': 0x800}, {'value': 'about:blank'}, {'value': 'file:///private'},
                            {'value': 'example.com/'}, {'value': 'https://user:pass@example.com/'},
                            {'value': 'http://127.0.0.1/'}, {'value': 'https://[broken/'},
                            {'value': 'https://example.org/path\x00hidden'})),
                        dict(root={'children': ['toolbar', 'tab', 'root']}),  # a cycle
                        dict(root={'children': ['toolbar']})):
            model = TreeModel(**changes)
            with self.subTest(changes=changes):
                self.assertIsNone(y._gecko_document(model, 'root'))
                self.assertNotIn('tab', model.visited)

    def test_invisible_and_offscreen_tab_subtrees_are_pruned(self):
        for state in (0x8000, 0x10000, 0x18000):
            model = TreeModel(root={'children': ['toolbar', 'tab', 'hidden']},
                              hidden={'role': 10, 'state': state, 'children': ['iframe']})
            with self.subTest(state=state):
                self.assertEqual(y._gecko_document(model, 'root'), ('tab', SIGHT))
                self.assertNotIn('hidden', model.visited)

class GeckoHoverTest(unittest.TestCase):
    def test_ancestor_document_must_match_the_selected_one_in_address_name_and_place(self):
        for changed in ({'value': WIN_PAGE + '/other'}, {'name': 'Other page'}, {'rect': (-60, 0, 800, 599)}, {'role': 10}):
            model = Firefox162Model()
            model.nodes['stranger'] = dict(model.nodes['tab'], parent='stranger', **changed)
            model.nodes['link']['parent'] = 'stranger'
            with self.subTest(changed=changed):
                self.assertFalse(y._gecko_hover(model, SIGHT, (-10, 20)))

    def test_anything_but_one_visible_safe_link_of_the_document_is_discarded(self):
        link = {'role': 30, 'value': WIN_LINK, 'rect': (-40, 0, 100, 80)}
        for changes in (dict(point='tab'), dict(point='toolbar', toolbar={'parent': 'toolbar'}),
                        dict(point='foreign', foreign=dict(link, parent='foreign')),
                        dict(link={'parent': 'outer'}, outer=dict(link, parent='tab')),  # two links, one address
                        dict(link={'state': 0x8000}), dict(link={'state': 0x10000}),  # invisible, offscreen
                        dict(link={'parent': 'iframe', 'state': 0x800}),  # busy
                        dict(link={'parent': 'iframe'}, iframe={'state': 0x800}),
                        *(dict(link={'rect': rect}) for rect in (  # none contains the physical point
                            (0, 0, 10, 10), (-40, 0, 0, 80), (-40, 0, 100, 0), (-40, 0, 30, 80))),
                        *(dict(link={'value': value}) for value in (  # no scheme is ever invented
                            'example.org/link', 'javascript:alert(1)', 'http://192.168.0.1/', 'https://a:b@example.org/'))):
            self.assertFalse(y._gecko_hover(TreeModel(**changes), SIGHT, (-10, 20)), changes)

class GeckoSnapshotTest(unittest.TestCase):
    @contextlib.contextmanager
    def installed(self, model=None, title=TITLE):
        model = model or TreeModel()
        with patch.object(y, '_WindowsMSAA', return_value=model), \
                patch.object(y, '_win_document_identity', return_value=(42, 100, 'MozillaWindowClass', 'firefox')) as identity, \
                patch.object(y, '_win_title', return_value=title), \
                patch.object(y, '_win_pointer_in_window', return_value=(-10, 20)) as point:
            yield model, identity, point

    def test_page_and_hover_share_a_snapshot_even_with_fresh_com_objects(self):
        for model in (TreeModel(), Firefox162Model(), TreeModel(link={'parent': 'iframe'})):
            with self.subTest(provider=type(model)), self.installed(model) as (_, identity, point):
                self.assertEqual(y._gecko_snapshot(42, 'firefox', [-10, 20]),
                                 dict(WIN_DOCUMENT, hover_value=WIN_LINK, hover_name='A link'))
                self.assertEqual((identity.call_count, point.call_count), (2, 2))
                model.close.assert_called_once()

    def test_foreground_identity_change_discards_all_urls(self):
        with self.installed() as (model, identity, _):
            identity.side_effect = [(42, 100), (42, 101)]
            self.assertFalse(y._gecko_snapshot(42, 'firefox'))
        model.close.assert_called_once()

    def replaced(self, node, **changed):
        model = Firefox162Model()
        model.nodes['next'] = dict(model.nodes['tab'], **node)
        roots = iter([model.root(42), model.root(42)])
        def navigate(window):
            if model.visited:
                model.nodes['tab'].update(changed)
                model.nodes['root']['children'] = ['toolbar', 'next']
            return next(roots)
        with self.installed(model), patch.object(model, 'root', side_effect=navigate):
            return y._gecko_snapshot(42, 'firefox')

    def test_same_address_title_and_place_is_rejected_once_the_first_document_is_left(self):
        self.assertEqual(self.replaced({})['value'], WIN_PAGE)  # both still there: nothing tells the two apart
        for state in (0x8000, 0x10000, 0x800):  # tab switched away, hidden, or loading again
            self.assertEqual(self.replaced({}, state=state), {}, state)
        for changed in ({'value': 'https://example.com/elsewhere'}, {'name': 'Elsewhere'}, {'rect': (0, 0, 0, 0)},
                        {'role': 10}):
            self.assertEqual(self.replaced({}, **changed), {}, changed)
        with self.assertRaises(OSError):  # a closed document answers no property: the helper reports no address
            self.replaced({}, state=None)

    def test_address_and_title_come_from_the_same_reads_that_are_compared(self):
        # Between two pages with one title and place, every single address read may see either of them.
        for reads in ((WIN_PAGE, 'b', WIN_PAGE, 'b', 'b'), (WIN_PAGE, 'b', 'b'), ('b', WIN_PAGE, WIN_PAGE), (WIN_PAGE, WIN_PAGE, 'b')):
            model = Firefox162Model()
            left, text, seen = list(reads), model.text, []
            def flicker(node, slot):
                if node[0] != 'tab' or slot != 11:
                    return text(node, slot)
                value = left.pop(0) if left else reads[-1]
                seen.append(WIN_PAGE if value == WIN_PAGE else 'https://b.example/')
                return seen[-1]
            with self.subTest(reads=reads), self.installed(model) as (_, _, point), \
                    patch.object(model, 'text', side_effect=flicker):
                point.return_value = None  # the pointer is elsewhere: only the page itself is read
                self.assertEqual((y._gecko_snapshot(42, 'firefox'), len(set(seen))), ({}, 2))

    def test_link_of_a_page_shown_only_during_the_hover_reads_is_discarded(self):
        model, walks = Firefox162Model(), []
        root = model.root
        def leave(*_args):
            model.nodes['tab']['value'] = 'https://b.example/'
            return -10, 20
        def walk(window):  # back on the page before the second walk
            walks.append(window)
            model.nodes['tab']['value'] = WIN_PAGE
            return root(window)
        with self.installed(model) as (_, _, point), patch.object(model, 'root', side_effect=walk):
            point.side_effect = leave
            self.assertEqual(y._gecko_snapshot(42, 'firefox', [-10, 20]), WIN_DOCUMENT)
        self.assertEqual(len(walks), 2)
        self.assertTrue(point.called)

    def test_private_or_unrecognised_window_is_never_read(self):
        # Firefox names a private window "<brand> Private Browsing" in the user's language, after the page title.
        for app, title in (('firefox', 'Current page \u2014 Mozilla Firefox Private Browsing'),
                           ('firefox', 'Current page \u2014 Mozilla Firefox Gizli Gezinti'),
                           ('firefox', 'Mozilla Firefox Gizli Gezinti'),  # a new tab, or titles hidden in private windows
                           ('firefox', 'Sayfa \u2014 \u0130\u015f \u2014 Mozilla Firefox Gizli Gezinti'),  # with a profile name
                           ('firefox', 'Seite \u2014 Mozilla Firefox Privater Modus'),
                           ('firefox', 'Page \u2014 Navigation priv\u00e9e de Mozilla Firefox'),
                           ('firefox', 'Page - Mozilla Firefox (Private Browsing)'),
                           ('firefox', 'About \u2014 Mozilla Firefox \u2014 Mozilla Firefox Private Browsing'),
                           ('firefox', 'Page \u2014 Firefox Developer Edition Private Browsing'),
                           ('firefox', 'Page \u2014 Tor Browser'),  # firefox.exe too, and always private
                           ('firefox', 'Page \u2014 Zen Browser'), ('firefox', 'Page'), ('firefox', ''),
                           ('zen', 'Page \u2014 Zen Browser Gizli Gezinti'), ('zen', 'Page \u2014 Mozilla Firefox')):
            with self.subTest(app=app, title=title), self.installed(title=title) as (model, _, _):
                self.assertEqual(y._gecko_snapshot(42, app, [-10, 20]), {})
                self.assertEqual((model.reads, model.visited), ([], []))

    def test_ordinary_window_is_read_whatever_the_page_calls_itself(self):
        for app, title in (('firefox', TITLE), ('firefox', 'Mozilla Firefox'), ('firefox', 'Current page - Mozilla Firefox'),
                           ('firefox', 'Sayfa \u2014 \u0130\u015f \u2014 Mozilla Firefox'),
                           ('firefox', 'Gizli Gezinti \u2014 Private Browsing \u2014 Mozilla Firefox'),
                           ('firefox', '\u2068\u0635\u0641\u062d\u0629\u2069 \u2014 \u200fMozilla Firefox\u200f'),
                           ('firefox', 'Page \u2014 Firefox Developer Edition'), ('firefox', 'Page \u2014 Firefox Nightly'),
                           ('firefox', 'Page \u2014 Nightly'),
                           ('zen', 'Page \u2014 Zen Browser'), ('zen', 'Page \u2014 Zen Twilight'), ('zen', 'Page - Zen')):
            with self.subTest(app=app, title=title), self.installed(title=title):
                self.assertEqual(y._gecko_snapshot(42, app)['value'], WIN_PAGE)

    def test_document_without_a_place_on_screen_is_rejected(self):
        for rect in ((0, 0, 0, 0), (0, 0, 800, 0), (0, 0, 0, 600), (0, 0, -1, -1)):
            with self.subTest(rect=rect), self.installed(TreeModel(tab={'rect': rect})):
                self.assertEqual(y._gecko_snapshot(42, 'firefox'), {})

    def test_moved_link_with_identical_url_and_name_is_discarded(self):
        model, hits = Firefox162Model(), []
        hit = model.at_point
        def scrolled(at):
            hits.append(at)
            if len(hits) == 2:
                model.nodes['link']['rect'] = (-40, 10, 100, 80)
            return hit(at)
        with self.installed(model), patch.object(model, 'at_point', side_effect=scrolled):
            self.assertEqual(y._gecko_snapshot(42, 'firefox'), WIN_DOCUMENT)
        self.assertEqual(len(hits), 2)

class DocumentIdentityTest(unittest.TestCase):
    def setUp(self):
        self.user, self.kernel = Mock(), Mock()
        self.user.GetForegroundWindow.return_value = 42
        self.user.IsHungAppWindow.return_value = 0
        self.user.GetWindowThreadProcessId.side_effect = self.pid
        self.kernel.OpenProcess.return_value = 555
        dlls = {'user32': self.user, 'kernel32': self.kernel}
        self.enterContext(patch.object(C, 'WinDLL', side_effect=dlls.__getitem__, create=True))

    def pid(self, window, pointer):
        pointer._obj.value = 100
        return 10

    def identify(self, app='firefox', path=r'C:\Apps\firefox.exe', name='MozillaWindowClass'):
        def title(window, buffer, size):
            buffer.value = name
            return len(name)
        def image(process, flags, buffer, size):
            buffer.value = path
            return 1
        self.user.GetClassNameW.side_effect = title
        self.kernel.QueryFullProcessImageNameW.side_effect = image
        return y._win_document_identity(42, app)

    def test_executable_and_window_must_identify_the_browser(self):
        self.assertIsNone(self.identify(path=r'C:\Apps\notfirefox.exe'))
        self.assertIsNone(self.identify(name='MozillaWindowClass2'))
        for path, expected in ((r'C:\Program Files\YandexBrowser\Application\browser.exe', True),
                               (r'C:\Another App\browser.exe', False),
                               (r'C:\YandexBrowser2\Application\browser.exe', False)):
            self.assertEqual(bool(self.identify('browser', path, 'Chrome_WidgetWin_1')), expected, path)

    def test_only_a_live_foreground_window_with_a_readable_pid_is_eligible(self):
        for method, value in (('GetForegroundWindow', 99), ('IsWindow', 0), ('IsHungAppWindow', 1),
                              ('GetWindowThreadProcessId', 0)):
            with patch.object(self.user, method, return_value=value):
                self.assertIsNone(self.identify(), method)
        self.kernel.OpenProcess.assert_not_called()
        self.kernel.OpenProcess.return_value = 0
        self.assertIsNone(self.identify())
        self.kernel.QueryFullProcessImageNameW.assert_not_called()

    def test_physical_point_is_bound_to_browser_root(self):
        user = types.SimpleNamespace(GetPhysicalCursorPos=Mock(), WindowFromPhysicalPoint=Mock(return_value=55),
                                     GetAncestor=Mock(return_value=42))
        with patch.object(C, 'WinDLL', return_value=user, create=True):
            self.assertEqual(y._win_pointer_in_window(42, (-200, 150)), (-200, 150))
            user.GetAncestor.return_value = 99
            self.assertIsNone(y._win_pointer_in_window(42, (-200, 150)))
        user.GetPhysicalCursorPos.assert_not_called()

class BrowserDocumentPublicPathTest(unittest.TestCase):
    @contextlib.contextmanager
    def reader(self, result):
        user = types.SimpleNamespace(IsHungAppWindow=Mock(return_value=0))
        with patch.object(C, 'windll', types.SimpleNamespace(user32=user), create=True), \
                patch.object(y, '_windows_read', return_value=result) as read:
            yield read

    def test_error_private_or_schemeless_helper_output_cannot_become_a_url(self):
        for result in ({}, {'error': 'timeout'}, {'value': None}, {'value': 'example.com/', 'hover_value': 'example.com/a'},
                       {'value': 'about:blank'}, {'value': 'chrome://settings'}, {'value': 'http://127.0.0.1:8080/panel'},
                       {'value': 'http://localhost/', 'hover_value': 'javascript:alert(1)'}):
            for app in ('firefox', 'opera', 'chrome'):
                with self.subTest(result=result, app=app), self.reader(result), \
                        patch.object(y, '_win_foreground', return_value=42):
                    self.assertIsNone(y.windows_browser_url(42, app))
                    self.assertEqual(y.windows_hovered_link(42, app), (None, None))
                    context = y.windows_enrich({'hwnd': 42, 'uygulama': app})
                    self.assertFalse(context.get('url') or context.get('url_imlec'))

    def test_enrichment_replaces_stale_urls_with_one_combined_snapshot(self):
        cancel = threading.Event()
        for app, brand, method in (('firefox', 'Mozilla Firefox', 'gecko'), ('zen', 'Zen', 'gecko'),
                                   ('browser', 'Yandex', 'renderer'), ('opera', 'Opera Air', 'renderer')):
            context = {'hwnd': 42, 'uygulama': app, 'pencere': 'Current page - ' + brand,
                       'imlec': [-10, 20], 'url': 'https://stale.example/', 'url_imlec': 'https://stale.example/a'}
            given = dict(context)
            with self.subTest(app=app), self.reader(dict(WIN_DOCUMENT, hover_value=WIN_LINK, hover_name=' A\n link ')) as read, \
                    patch.object(y, '_win_foreground', return_value=42), patch.object(y, '_win_title', return_value=context['pencere']):
                result = y.windows_enrich(context, cancel)
            self.assertEqual({key: result[key] for key in ('url', 'url_imlec', 'baslik', 'baslik_imlec', 'url_yontem')},
                             dict(url=WIN_PAGE, url_imlec=WIN_LINK, baslik='Current page', baslik_imlec='A link',
                                  url_yontem='windows-msaa-' + method))
            read.assert_called_once()
            self.assertEqual(read.call_args.args[0], 'opera' if app == 'opera' else 'browser_document')
            self.assertEqual(read.call_args.args[1]['at'], [-10, 20])
            self.assertIs(read.call_args.args[3], cancel)
            self.assertEqual(context, given)

    def test_failed_snapshot_or_late_tab_switch_leaves_no_link_in_the_context(self):
        stale = {'url': WIN_PAGE, 'url_imlec': WIN_LINK, 'baslik': 'Old', 'baslik_imlec': 'Old link', 'url_alinti': WIN_LINK + '/quote'}
        for app in ('firefox', 'opera'):
            context = {'hwnd': 42, 'uygulama': app, 'pencere': 'Current page'}
            for given, result in ((dict(context, **stale), {'error': 'timeout'}), (context, dict(WIN_DOCUMENT, hover_value=WIN_LINK))):
                with self.subTest(app=app, result=result), self.reader(result), patch.object(y, '_win_foreground', return_value=42), \
                        patch.object(y, '_win_title', return_value='Other tab'):
                    enriched = y.windows_enrich(given)
                self.assertFalse(any(enriched.get(key) for key in stale))

    def test_protocol_rejects_invalid_hwnd_app_and_coordinates_before_native_calls(self):
        reads = [('browser_document', {'hwnd': 42, **request}) for request in (
            {'app': 'arc'}, {'app': ['firefox']}, {})]
        for kind, app in (('browser_document', {'app': 'firefox'}), ('opera', {})):
            reads += [(kind, dict(app, hwnd=hwnd)) for hwnd in (True, 0, -1, '42')]
            reads += [(kind, dict(app, hwnd=42, at=at)) for at in (
                [1], [True, 1], [1.5, 2], [0, 2 ** 31], [-2 ** 31 - 1, 0], '1,2', '0,1')]
        for kind, request in reads:
            with self.subTest(kind=kind, request=request), patch.object(y, '_document_browser_snapshot') as document, \
                    patch.object(y, '_opera_snapshot') as opera:
                self.assertEqual(read_packet(y._windows_reader_main, kind, request), {'error': 'ValueError'})
                document.assert_not_called()
                opera.assert_not_called()

class ChromiumCommittedURLTest(unittest.TestCase):
    def committed(self, *addresses, document=None, foreground=(42, 42)):
        with patch.object(y, '_win_foreground', side_effect=foreground), \
                patch.object(y, '_uia_address_bar', side_effect=addresses) as address, \
                patch.object(y, '_opera_snapshot', return_value=document) as renderer:
            return y._chromium_committed_url(42, 'OmniboxViewViews'), address, renderer

    def test_the_omnibox_alone_decides_unless_only_the_scheme_is_missing(self):
        for value in ('http://example.com/page', 'https://example.com/page', None, '',
                      'search words', 'chrome://settings', 'file:///private', 'about:blank',
                      'javascript:example.com', 'https://user:pass@example.com/', 'http://127.0.0.1/',
                      'example.com:bad/path', 'example.com:0/path', 'user:pass@example.com', r'example.com\path'):
            with self.subTest(value=value):
                url, address, renderer = self.committed(value)
                self.assertEqual(url, value if (value or '').endswith('example.com/page') else None)
                address.assert_called_once_with(42, 'OmniboxViewViews')
                renderer.assert_not_called()

    def test_elided_scheme_and_www_require_matching_committed_document(self):
        shown = 'example.com/current'
        for text, doc in ((shown, WIN_PAGE), ('example.com', 'http://example.com/'),
                          ('example.com:8080/a', 'http://www.example.com:8080/a'),
                          ('youtube.com/watch?v=QTb6NxSSrM4', 'https://www.youtube.com/watch?v=QTb6NxSSrM4')):
            self.assertEqual(self.committed(text, text, document={'value': doc})[0], doc)
        for doc in (shown, 'http://127.0.0.1/', WIN_PAGE + '?q=1', 'https://www.example.com/different',
                    'https://www.www.example.com/current', 'https://m.example.com/current',
                    'https://wwwexample.com/current', 'https://www.other.example/current'):
            self.assertIsNone(self.committed(shown, shown, document={'value': doc})[0], doc)

    def test_focus_address_or_window_change_after_the_read_discards_the_url(self):
        shown = 'example.com/current'
        for second in (None, 'example.com/other'):
            self.assertIsNone(self.committed(shown, second, document=WIN_DOCUMENT)[0], second)
        for value in (WIN_PAGE, shown):
            self.assertIsNone(self.committed(value, value, document=WIN_DOCUMENT, foreground=(42, 0))[0], value)

class NativeDocumentTest(unittest.TestCase):
    def test_reader_preserves_point_and_rechecks_yandex_identity(self):
        point = [-10, 20]
        with patch.object(y, '_process_packet', return_value=WIN_DOCUMENT) as run:
            self.assertEqual(y._windows_document_snapshot(42, 'browser', point), WIN_DOCUMENT)
            argv, request, timeout, _ = run.call_args.args
            self.assertEqual((argv[-2:], request, timeout),
                             (['_win-read', 'browser_document'], dict(hwnd=42, app='browser', at=point), y.OPERA_TIMEOUT))
        with patch.object(y, '_win_document_identity', side_effect=[1, 1, 1, 2]), \
                patch.object(y, '_opera_snapshot', return_value=WIN_DOCUMENT):
            self.assertEqual(y._document_browser_snapshot(42, 'browser', point), WIN_DOCUMENT)
            self.assertEqual(y._document_browser_snapshot(42, 'browser', point), {})

    def test_msaa_negative_child_and_owned_results(self):
        ole, auto, access = Mock(), Mock(), Mock()
        ole.CoInitializeEx.return_value = 0
        text = C.create_unicode_buffer(WIN_PAGE)
        auto.SysStringLen.return_value = len(WIN_PAGE)

        def root(window, kind, iid, out):
            out._obj.value = 1
            return 0

        def hit(point, obj, child):
            obj._obj.value = 2
            child._obj.vt, child._obj.v1 = 3, 0xfffffff9
            return 0

        def children(obj, start, count, values, obtained):
            obtained._obj.value = obtained_count
            values[0].vt, values[0].v1 = 9, 1002
            return 0

        obtained_count = 1
        released = []
        def call(obj, slot, *args, **options):
            if slot == 2:
                released.append(obj.value)
            elif slot == 7:
                args[-1]._obj.value = 1001  # parent IDispatch, not an IAccessible
            elif slot == 13:
                args[-1]._obj.vt, args[-1]._obj.v1 = 3, 15
            elif slot == 22:
                self.assertEqual((args[-1].vt, args[-1].v1), (3, 0xfffffff9))
                for out, value in zip(args, (-40, 0, 100, 80)):
                    out._obj.value = value
            else:
                args[-1]._obj.value = {0: obj.value % 1000, 8: 1, 11: C.addressof(text)}[slot]
            return 0

        access.AccessibleObjectFromWindow.side_effect = root
        access.AccessibleObjectFromPoint.side_effect = hit
        access.AccessibleChildren.side_effect = children
        with patch.object(C, 'WinDLL', side_effect=[ole, auto, access], create=True), \
                patch.object(y, '_com_call', side_effect=call):
            api = y._WindowsMSAA()
            window = api.root(42)
            doc, = api.children(window, 1)
            obtained_count = 0
            self.assertRaises(OSError, api.children, window, 1)
            link = api.at_point((-10, 20))
            self.assertEqual(link[1], -7)
            self.assertEqual(api.identity(api.parent(link)), api.identity(doc))
            self.assertEqual(api.parent(doc)[0].value, window[0].value)
            self.assertEqual(api.integer(doc, 13), 15)
            self.assertEqual(api.text(doc, 11), WIN_PAGE)
            self.assertEqual(api.rectangle(link), (-40, 0, 100, 80))
            api.close()
        self.assertCountEqual(released, [1, 2, 2, 2, 1001, 1])
        auto.SysFreeString.assert_called_once()
        ole.CoUninitialize.assert_called_once()

# --- from v3_yakala_browser_mac_test.py ---
MAC_FRONT = {'bundle': 'org.mozilla.firefox', 'uygulama': 'Firefox', 'pid': 41,
         'mac_window': 77, 'mac_bounds': [0, 0, 800, 600], 'imlec': [40, 125]}

MAC_PAGE = 'https://example.com/page?x=1#part'

MAC_LINK = 'https://example.com/link'

class FakeAX:
    def __init__(self):
        self.trusted, self.app, self.closed, self.hit_value = True, 'app', False, 'text'
        self.graph = {
            'app': {'AXFocusedWindow': 'window'},
            'window': {'AXRole': 'AXWindow', 'children': ['toolbar', 'web'], 'bounds': [0, 0, 800, 600], 'pid': 41},
            'toolbar': {'AXRole': 'AXTextField', 'AXValue': 'https://draft.example/', 'children': []},
            'web': {'AXRole': 'AXWebArea', 'AXURL': MAC_PAGE, 'AXTitle': 'Page', 'AXParent': 'window',
                    'children': ['link', 'frame'], 'bounds': [0, 100, 800, 500], 'AXLoaded': True},
            'link': {'AXRole': 'AXLink', 'AXURL': MAC_LINK, 'AXTitle': 'Read link', 'AXParent': 'web',
                     'children': ['text'], 'bounds': [20, 120, 160, 30]},
            'text': {'AXRole': 'AXStaticText', 'AXParent': 'link'},
            'frame': {'AXRole': 'AXWebArea', 'AXURL': 'https://example.net/frame', 'AXParent': 'web',
                      'bounds': [200, 100, 300, 200]},
        }
        self.sequences = {}

    def value(self, element, name, default=None):
        sequence = self.sequences.get((element, name))
        if sequence:
            return sequence.pop(0) if len(sequence) > 1 else sequence[0]
        return self.graph.get(element, {}).get(name, default)

    text = flag = number = element = value

    def children(self, element):
        return self.value(element, 'children', [])

    def bounds(self, element):
        return self.value(element, 'bounds')

    def pid(self, element):
        return self.value(element, 'pid')

    def equal(self, first, second):
        return bool(first and second and first == second)

    def hit(self, at):
        return self.hit_value

    def has_sheets(self, window):
        return self.value(window, 'sheets', False)

    def close(self):
        self.closed = True

class MacAXProvenanceTest(unittest.TestCase):
    def setUp(self):
        self.ax = FakeAX()
        self.front = copy.deepcopy(MAC_FRONT)

    def snapshot(self, fronts=None):
        with patch.object(y, '_MacAX', return_value=self.ax), \
                patch.object(y, 'mac_frontmost', side_effect=fronts, return_value=self.front):
            result = y._mac_ax_snapshot(self.front)
        self.assertTrue(self.ax.closed)
        return result

    def assert_ambiguous(self):
        self.assertEqual(self.snapshot(), {'status': 'ambiguous'})

    def assert_page_only(self, fronts=None):
        result = self.snapshot(fronts)
        self.assertEqual(result['url'], MAC_PAGE)
        self.assertNotIn('url_imlec', result)

    def on_second_hit(self, element, changes):
        def hit(_at):
            hits.append(1)
            if len(hits) == 2:
                self.ax.graph[element].update(changes)
            return 'text'
        hits, self.ax.hit = [], hit

    def test_visible_document_and_nested_hover_ignore_toolbar_draft(self):
        for bundle in y.MAC_AX_BROWSERS:
            with self.subTest(bundle=bundle):
                self.front['bundle'] = bundle
                result = self.snapshot()
                self.assertEqual((result['url'], result['url_imlec'], result['url_yontem']), (MAC_PAGE, MAC_LINK, 'mac-ax'))
        self.ax.graph['link']['AXParent'] = 'frame'
        self.assertEqual(self.snapshot()['url_imlec'], MAC_LINK)

    def test_split_view_even_equal_or_missing_urls_is_ambiguous(self):
        for other_url in (MAC_PAGE, '', 'about:blank', None, 'https://elsewhere.example/'):
            with self.subTest(other_url=other_url):
                self.ax.graph['web2'] = dict(self.ax.graph['web'], AXURL=other_url)
                self.ax.graph['window']['children'] = ['toolbar', 'web', 'web2']
                self.assert_ambiguous()

    def test_document_or_window_in_doubt_yields_nothing(self):
        cases = [('web', {'AXURL': url}) for url in ('', 'about:blank', 'https://example.com/\n', 'https://u:p@example.com/')]
        cases += [('web', {'AXLoadingProgress': progress})
                  for progress in (0, 0.5, -1, 1.01, float('nan'), float('inf'), float('-inf'), True, '1')]
        cases += [('web', {'AXLoaded': False, 'AXLoadingProgress': progress}) for progress in (None, 1, 1.0)]
        cases += [('web', {'AXRole': role}) for role in (None, '', 'AXUnknown')]  # its frame is not promoted
        cases += [('web', {'bounds': None}), ('toolbar', {'children': ['toolbar']})]
        cases += [('window', change) for change in ({'pid': 88}, {'AXMinimized': True}, {'sheets': True},
                                                    {'bounds': [10, 0, 800, 600]}, {'AXRole': 'AXDialog'})]
        for element, change in cases:
            with self.subTest(element=element, change=change):
                self.ax = FakeAX()
                self.ax.graph[element].update(change)
                self.assert_ambiguous()
        self.ax = FakeAX()
        with patch.object(y, 'MAC_AX_NODES', 1):
            self.assert_ambiguous()

    def test_change_between_the_two_reads_rejects_page_and_hover(self):
        cases = [('web', 'AXLoadingProgress', values) for values in ([1.0, 0.5], [1.0, 0.0], [1.0, None], [None, 1.0])]
        cases += [('web', 'AXURL', [MAC_PAGE, 'https://example.com/new']), ('window', 'children', [['web'], ['web2']]),
                  ('app', 'AXFocusedWindow', ['window', 'other-window'])]
        for element, name, values in cases:
            with self.subTest(element=element, name=name, values=values):
                self.ax = FakeAX()
                self.ax.graph['web2'] = dict(self.ax.graph['web'])
                self.ax.sequences[(element, name)] = values
                self.assert_ambiguous()

    def test_foreground_pid_window_or_window_bounds_change(self):
        for key, value in (('pid', 42), ('mac_window', 78), ('mac_bounds', [10, 0, 800, 600]),
                           ('bundle', 'com.apple.finder')):
            changed = dict(self.front, **{key: value})
            self.assertEqual(self.snapshot([self.front, changed]), {'status': 'ambiguous'})

    def test_hover_needs_a_hit_in_the_stable_document(self):
        self.assert_page_only([self.front, dict(self.front, imlec=[41, 125])])
        for hit in ('toolbar', 'frame', 'window', None):
            self.ax.hit_value = hit
            self.assert_page_only()
        for change in ({'AXURL': '/relative'}, {'bounds': [500, 500, 20, 20]}, {'AXParent': 'toolbar'},
                       {'AXHidden': True}, {'AXParent': 'link'}, {'AXRole': 'AXButton'}):
            self.ax = FakeAX()
            self.ax.graph['link'].update(change)
            self.assert_page_only()

    def test_page_or_window_change_during_second_hit_is_rejected(self):
        for element, changes in (('web', {'AXURL': 'https://example.com/navigated'}), ('window', {'sheets': True}),
                                 ('window', {'AXMinimized': True}), ('window', {'bounds': [20, 0, 800, 600]}),
                                 ('window', {'pid': 42}), ('window', {'AXRole': 'AXDialog'})):
            with self.subTest(changes=changes):
                self.ax = FakeAX()
                self.on_second_hit(element, changes)
                self.assert_ambiguous()

    def test_no_permission_returns_unavailable_without_querying_tree(self):
        self.ax.trusted = False
        self.ax.element = Mock(side_effect=AssertionError('AX read without permission'))
        self.assertEqual(self.snapshot(), {'status': 'unavailable'})

class MacScriptAndDeadlineTest(unittest.TestCase):
    def setUp(self):
        self.front = dict(MAC_FRONT, bundle='com.apple.Safari')
        self.output = '0,0,800,600\n' + MAC_PAGE + '\n' + MAC_PAGE + '\nA title\n'

    def context(self, packet=None, fronts=None, script=None):
        with patch.object(y, 'mac_frontmost', side_effect=fronts, return_value=self.front), \
                patch.object(y, '_process_packet', return_value=packet or {'status': 'unavailable'}) as child, \
                patch.object(y, '_osascript', return_value=self.output if script is None else script) as runner:
            result = y.mac_context(self.front)
        return result, child, runner

    def test_native_permission_timeout_and_ambiguity(self):
        result, child, runner = self.context({'status': 'ok', 'url': MAC_PAGE, 'url_imlec': MAC_LINK, 'baslik': 'Page'})
        self.assertEqual(result['url_imlec'], MAC_LINK)
        command, request, timeout = child.call_args.args
        self.assertEqual((command[-2:], request['front']['pid']), (['_mac-read', 'browser'], 41))
        self.assertLessEqual(timeout, y.MAC_AX_TIMEOUT)
        runner.assert_not_called()
        for packet in (None, {'error': 'timeout'}):
            result, _, runner = self.context(packet)
            self.assertEqual((result['url'], result['url_yontem']), (MAC_PAGE, 'mac-applescript'))
            self.assertTrue(runner.call_args.kwargs['exact'])
            self.assertLessEqual(runner.call_args.kwargs['timeout'], y.MAC_BROWSER_TIMEOUT)

    def test_ambiguity_and_unsupported_browsers_block_automation(self):
        for bundle in ('com.apple.Safari', 'unknown.browser', 'company.thebrowser.Browser', 'org.mozilla.firefox', 'app.zen-browser.zen'):
            self.front['bundle'] = bundle
            result, _, runner = self.context({'status': 'ambiguous'} if bundle == 'com.apple.Safari' else None)
            self.assertNotIn('url', result)
            runner.assert_not_called()

    def test_missing_identity_does_not_start_readers(self):
        for key in ('pid', 'mac_window'):
            original = self.front.pop(key)
            result, child, runner = self.context()
            self.assertNotIn('url', result)
            child.assert_not_called()
            runner.assert_not_called()
            self.front[key] = original

    def test_changed_foreground_discards_both_page_and_hover(self):
        changed = dict(self.front, mac_window=999)
        result, _, _ = self.context({'status': 'ok', 'url': MAC_PAGE, 'url_imlec': MAC_LINK}, [self.front, changed])
        self.assertNotIn('url', result)
        self.assertNotIn('url_imlec', result)

    def test_script_rejects_changed_url_or_window(self):
        for line in ('1,2,801,602', '0,0,80,60', 'nan,0,800,600', '0,0,inf,600', '0,0,800'):
            self.assertNotIn('url', self.context(script=self.output.replace('0,0,800,600', line))[0])
        self.assertNotIn('url', self.context(script=self.output.replace(MAC_PAGE, MAC_PAGE.upper(), 1))[0])

    def test_full_exact_urls_only_and_no_credential_or_private_urls(self):
        for good in ('https://example.com/', 'HTTP://EXAMPLE.COM/a?q=x%20y#here', MAC_PAGE):
            self.assertEqual(y._mac_url(good), good)
        for bad in ('example.com', '//example.com', '/foo', 'https://example.com/ ', 'https://example.com/\n',
                    'https://u:p@example.com/', 'file:///private/tmp/x', 'http://127.0.0.1/',
                    'http://localhost/', 'https://example.com:99999/', 'https://example.com/\\evil', None):
            self.assertIsNone(y._mac_url(bad), repr(bad))
        self.assertEqual(y._mac_script_result('0,0,800,600\n' + MAC_PAGE + ' \n' + MAC_PAGE + ' \nTitle', self.front), {})

class MacNativeFallbackTest(unittest.TestCase):
    def invoke(self, context, answer=b'\n', code=0, error=None):
        result = subprocess.CompletedProcess([], code, answer, b'')
        with patch.object(y.sys, 'platform', 'darwin'), \
                patch.object(y.subprocess, 'run', return_value=result, side_effect=error) as run, \
                patch.object(y, 'capture', return_value={'status': 'yakalandi'}) as save:
            done = y._popup_fallback(Path('/tmp/mac-native-fallback-unused'), context)
        return done, run, save

    def dialog(self, run):
        self.assertEqual(run.call_args.args[0], ['/usr/bin/osascript', '-'])
        prompt, rest = dialog_prompt(run.call_args.kwargs['input'].decode('utf-8'))
        self.assertEqual(rest, '"}\n' + y._MAC_FALLBACK_SCRIPT)
        return prompt

    def test_cancel_timeout_and_dialog_error_never_capture(self):
        context = {'url': MAC_PAGE, 'url_imlec': MAC_LINK, 'baslik': 'Page'}
        for code, error in ((1, None), (5, None),
                            (0, subprocess.TimeoutExpired(['/usr/bin/osascript'], 300)),
                            (0, PermissionError('denied')), (0, FileNotFoundError('missing'))):
            with self.subTest(code=code, error=type(error).__name__):
                done, run, save = self.invoke(context, code=code, error=error)
                self.assertEqual((done, run.call_args.kwargs['timeout']), ({'status': 'vazgecildi'}, 300))
                save.assert_not_called()

    def test_empty_confirmation_saves_the_displayed_page_not_the_hover(self):
        done, run, save = self.invoke({'url': MAC_PAGE, 'url_imlec': MAC_LINK, 'baslik': 'Page', 'baslik_imlec': 'Hover'})
        self.assertEqual(done, {'status': 'yakalandi'})
        prompt = self.dialog(run)
        displayed = prompt.splitlines()[1]
        self.assertEqual((displayed, save.call_args.kwargs['url']), (MAC_PAGE, displayed))
        self.assertEqual((save.call_args.kwargs['title'], save.call_args.kwargs['why']), ('Page', ''))
        self.assertNotIn(MAC_LINK, prompt)
        self.assertFalse(run.call_args.kwargs.get('shell', False))

    def test_script_and_argument_boundaries_are_fixed_for_hostile_data(self):
        quoted_url = 'https://example.com/";error-128?a=$(id)&b=`id`'
        hostile = '--help\x00"\nend run\ndo shell script "id"\n--url'
        for context in ({'url': quoted_url}, {'metin': hostile}):
            with self.subTest(context=context):
                done, run, save = self.invoke(context, answer=b'bir neden\n')
                prompt = self.dialog(run)
                self.assertNotIn('do shell script', y._MAC_FALLBACK_SCRIPT)
                self.assertNotIn('\x00', prompt)
                self.assertNotIn('stdin', run.call_args.kwargs)
                self.assertEqual((done, save.call_args.kwargs['why']), ({'status': 'yakalandi'}, 'bir neden'))
                if 'url' in context:
                    self.assertEqual(prompt.splitlines()[1], save.call_args.kwargs['url'])
                else:
                    self.assertIn('--help " end run do shell script "id" --url', prompt)
                    self.assertEqual(save.call_args.kwargs['text'], hostile)

    def test_unsafe_or_changed_display_url_is_never_confirmed(self):
        for url in (' https://example.com/page', 'https://example.com/page\n', 'example.com',
                    'https://example.com/\x00', 'file:///private/tmp/x', 'http://localhost/', 12):
            with self.subTest(url=url):
                done, run, save = self.invoke({'url': url})
                self.assertEqual(done, {'status': 'vazgecildi'})
                run.assert_not_called()
                save.assert_not_called()

    def test_script_argv_data_is_not_parsed_as_options(self):
        result = subprocess.CompletedProcess([], 0, b'\n', b'')
        with patch.object(y.subprocess, 'run', return_value=result) as run:
            self.assertEqual(y._osascript('fixed', args=('--help', '-e', 'end run', 'a"}\\')), '')
            # Data is never on argv (ps shows it to every local account): it is a string literal on stdin.
            self.assertEqual(run.call_args.args[0], ['/usr/bin/osascript', '-'])
            self.assertEqual(run.call_args.kwargs['input'].decode('utf-8'),
                             'set argv to {"--help", "-e", "end run", "a\\"}\\\\"}\nfixed')
        for args in ('split string', [None], ['nul\x00text'], ['lone \ud800 surrogate']):
            with self.subTest(args=args), patch.object(y.subprocess, 'run') as run:
                self.assertIsNone(y._osascript('fixed', args=args))
                run.assert_not_called()

class MacReaderPacketTest(unittest.TestCase):
    def invoke(self, request, platform='darwin', kind='browser'):
        with patch.object(y, '_mac_ax_snapshot', return_value={'status': 'ok'}) as read:
            return read_packet(y._mac_reader_main, kind, request, 'posix', platform), read

    def test_bad_platform_kind_request_or_identity_never_reaches_native_provider(self):
        valid = {'front': MAC_FRONT}
        cases = [(valid, 'linux', 'browser'), (valid, 'darwin', 'other')]
        cases += [(raw, 'darwin', 'browser') for raw in (b'null', b'[]', b'{', b'x' * (y.WIN_MESSAGE_LIMIT + 1))]
        cases += [({'front': dict(MAC_FRONT, **changes)}, 'darwin', 'browser') for changes in (
            {'pid': True}, {'pid': 0}, {'mac_window': False}, {'bundle': 'com.apple.finder'},
            {'imlec': [float('nan'), 1]}, {'imlec': [1, float('inf')]}, {'imlec': [True, 2]},
            {'mac_bounds': [0, 0, 0, 400]}, {'mac_bounds': [0, 0, 800, float('nan')]})]
        for request, platform, kind in cases:
            with self.subTest(request=str(request)[:200], platform=platform, kind=kind):
                result, read = self.invoke(request, platform, kind)
                self.assertEqual(set(result), {'error'})
                read.assert_not_called()

class NativeAXTest(unittest.TestCase):
    def test_typed_document_and_ownership(self):
        import ctypes as C
        native, cf = Mock(), Mock()
        native.AXUIElementCreateApplication.return_value = 41
        native.AXUIElementCreateSystemWide.return_value = 42
        with patch.object(C, 'CDLL', side_effect=[native, cf]):
            ax = y._MacAX(41)

        # A page URL owns its string, and the copied array owns its child.
        def output(value):
            def copy(*args):
                args[-1]._obj.value = value
                return 0
            return copy

        cf.CFGetTypeID.side_effect = {1: 11, 2: 12, 3: 13, 4: 14, 5: 15}.__getitem__
        cf.CFURLGetTypeID.return_value, cf.CFStringGetTypeID.return_value = 11, 12
        cf.CFURLGetString.return_value, cf.CFStringGetLength.return_value = 2, len(MAC_PAGE)
        cf.CFStringGetCString.side_effect = lambda _, buf, *_args: setattr(buf, 'value', MAC_PAGE.encode()) or True
        native.AXUIElementCopyAttributeValue.side_effect = output(1)
        self.assertEqual(ax.text(41, 'AXURL'), MAC_PAGE)
        self.assertIsNone(ax.element(41, 'AXURL'))
        self.assertIsNone(ax.flag(41, 'AXURL'))
        cf.CFNumberGetTypeID.return_value = 13
        native.AXUIElementCopyAttributeValue.side_effect = output(3)
        cf.CFNumberGetValue.side_effect = lambda _, kind, out: setattr(out._obj, 'value', 0.5) or True
        self.assertEqual(ax.number(41, 'AXLoadingProgress'), 0.5)
        self.assertEqual(cf.CFNumberGetValue.call_args.args[1], 13)  # kCFNumberDoubleType
        cf.CFArrayGetTypeID.return_value, native.AXUIElementGetTypeID.return_value = 14, 15
        native.AXUIElementGetAttributeValueCount.side_effect = output(1)
        native.AXUIElementCopyAttributeValues.side_effect = output(4)
        cf.CFArrayGetCount.return_value, cf.CFArrayGetValueAtIndex.return_value = 1, 5
        self.assertEqual(ax.children(41), [5])
        native.AXUIElementCopyAttributeValue.side_effect = output(1)
        self.assertIsNone(ax.bounds(41))
        ax.close()
        released = [call.args[0] for call in cf.CFRelease.call_args_list]
        self.assertIn(1, released)
        self.assertIn(4, released)
        self.assertNotIn(2, released)
        self.assertNotIn(5, released)

# --- from v3_yakala_browser_linux_test.py ---
LIN_PAGE = 'https://example.com/page'

LIN_LINK = 'https://example.com/target'

FRAME_RECT = (10, 20, 800, 600)

DOC_RECT = (10, 100, 800, 520)

POINT = (70, 150)

IDENTITY = (210, '/opt/firefox/firefox', 12345, 1, 90)

LIN_FRONT = (52, IDENTITY, FRAME_RECT)

def node(role=39, children=(), parent=None, **options):
    result = {'role': role, 'children': list(children), 'parent': parent, 'pid': 210,
              'states': {25, 30}, 'name': '', 'rect': DOC_RECT, 'hit': None}
    result.update(options)
    return result

class FakeAtspi:
    desktop = 1

    def __init__(self):
        self.nodes = {
            1: node(14, [2]),
            2: node(75, [3], 1),
            3: node(23, [4], 2, states={1, 25, 30}, rect=FRAME_RECT, hit=4),
            4: node(95, [5], 3, document=True, uri=LIN_PAGE, name='Example', hit=5),
            5: node(88, [6], 4, link=LIN_LINK, name='Target', hit=6, rect=(40, 120, 120, 50)),
            6: node(29, [], 5, rect=(40, 120, 120, 50)),
        }
        self.closed, self.reads = False, []

    def children(self, value, limit=128):
        self.reads.append(('children', value))
        result = self.nodes[value]['children']
        if len(result) > limit:
            raise ValueError('limit')
        return result

    def uncache(self, value):
        self.reads.append(('uncache', value))

    def __getattr__(self, field):
        if field in ('role', 'pid', 'states', 'rect', 'hit', 'parent', 'link'):
            return lambda value, *args: self.nodes[value].get(field)
        raise AttributeError(field)

    def name(self, value):
        self.reads.append(('name', value))
        return self.nodes[value]['name']

    def document(self, value):
        return value if self.nodes[value].get('document') else None

    def uri(self, value, attribute):
        self.reads.append(('uri', value, attribute))
        return self.nodes[value]['uri']

    def close(self):
        self.closed = True

class LinuxBrowserSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.api = FakeAtspi()
        self.x11 = Mock()
        self.x11.foreground.return_value = LIN_FRONT
        self.x11.pointer.return_value = POINT

    def read(self):
        with patch.object(y, '_linux_x11_session', return_value=True), \
                patch.object(y, '_LinuxAtspi', return_value=self.api), \
                patch.object(y, '_LinuxX11', return_value=self.x11):
            return y._linux_browser_snapshot()

    def assert_page_only(self):
        result = self.read()
        self.assertEqual(result['url'], LIN_PAGE)
        self.assertNotIn('url_imlec', result)

    def test_firefox_and_chrome_read_the_committed_page_and_link(self):
        for exe, app, attribute in (('/opt/firefox/firefox', 'Mozilla Firefox', 'DocURL'),
                                    ('/opt/google/chrome/chrome', 'Google Chrome', 'URI')):
            self.api = FakeAtspi()
            self.x11.foreground.return_value = (52, (210, exe, 12345, 1, 90), FRAME_RECT)
            self.assertEqual(self.read(), {'uygulama': app, 'url': LIN_PAGE, 'baslik': 'Example',
                                          'url_yontem': 'linux-atspi-x11', 'url_imlec': LIN_LINK, 'baslik_imlec': 'Target'})
            self.assertIn(('uri', 4, attribute), self.api.reads)
            self.assertTrue(self.api.closed)

    def test_second_visible_pane_is_ambiguous_even_if_invalid_busy_stale_or_unreadable(self):
        for options in ({'uri': LIN_PAGE}, {'uri': 'about:blank'}, {'uri': ''}, {'uri': 'http://127.0.0.1/'}, {'document': False},
                        {'states': {25, 30, 3}}, {'states': {25, 30, 27}}, {'states': {6}}):
            with self.subTest(**options):
                self.api = FakeAtspi()
                self.api.nodes[3]['children'].append(7)
                self.api.nodes[7] = node(95, [], 3, **{'document': True, 'uri': LIN_PAGE, **options})
                self.assertEqual(self.read(), {})

    def test_hidden_tab_and_iframe_are_not_read_as_the_active_page(self):
        for change, expected in (({}, LIN_PAGE), ({'uri': 'about:blank'}, None), ({'document': False}, None)):
            self.api = FakeAtspi()
            nodes = self.api.nodes
            nodes[3]['children'].append(7)
            nodes[7] = node(95, [], 3, document=True, uri='https://private.example/hidden', states={30})
            nodes[4].update(change, children=[8])
            nodes[8] = node(95, [], 4, document=True, uri='https://iframe.example/')
            self.assertEqual(self.read().get('url'), expected, change)
            self.assertNotIn(('children', 4), self.api.reads)
            self.assertFalse(any(entry[1] == 7 for entry in self.api.reads if entry[0] in ('name', 'uri', 'children')))

    def test_draft_entry_is_not_a_document(self):
        self.api.nodes[4].update(role=79, uri='https://draft.example/', document=False)
        self.assertEqual(self.read(), {})
        self.assertFalse(any(entry[0] == 'uri' for entry in self.api.reads))

    def test_foreground_process_or_geometry_change_is_empty(self):
        other = (53, IDENTITY, FRAME_RECT)
        reused_pid = (52, (210, '/opt/firefox/firefox', 99999, 1, 90), FRAME_RECT)
        resized = (52, IDENTITY, (10, 20, 700, 600))
        for answers in ([LIN_FRONT, other], [LIN_FRONT, LIN_FRONT, other], [LIN_FRONT, LIN_FRONT, reused_pid], [LIN_FRONT, LIN_FRONT, resized]):
            with self.subTest(answers=answers):
                self.x11.foreground.side_effect = answers
                self.assertEqual(self.read(), {})

    def test_pointer_moves_or_is_over_another_window_keeps_page_only(self):
        with patch.object(self.api, 'uri', side_effect=[LIN_PAGE, LIN_PAGE + '/next']):
            self.assertEqual(self.read(), {})
        with patch.object(self.api, 'link', side_effect=[LIN_LINK, LIN_LINK + '/next']):
            self.assert_page_only()
        self.x11.pointer.side_effect = [POINT, (71, 150)]
        self.assert_page_only()
        self.x11.pointer.side_effect = None
        self.x11.pointer.return_value = None
        with patch.object(y, '_linux_link_at_point') as hit:
            self.assert_page_only()
            hit.assert_not_called()

    def test_only_a_valid_uncovered_link_of_the_document_is_a_hover(self):
        cases = [({5: {'link': target}}) for target in (
            'javascript:alert(1)', '//example.com/', 'example.com', 'https://example.com/a b', 'file:///tmp/foo',
            'http://localhost/', 'https://user:pass@example.com/')]
        cases += [{5: {'parent': 2}},  # outside the document
                  {3: {'hit': 7}},  # a browser overlay covers the link
                  {6: {'hit': 5}}, {5: {'parent': 6}},  # hit cycle, parent cycle
                  {5: {'rect': (70, 150, 0, 50)}},
                  {5: {'role': 27}}]  # an image may implement the embedded Hyperlink, but is not a LINK
        for changes in cases:
            with self.subTest(changes=changes):
                self.api = FakeAtspi()
                self.api.nodes[7] = node(39, [], 3, name='Overlay')
                for value, change in changes.items():
                    self.api.nodes[value].update(change)
                self.assert_page_only()

    def test_busy_defunct_stale_minimized_or_unshown_page_is_empty(self):
        for states in ({25, 30, 3}, {25, 30, 6}, {25, 30, 15}, {25, 30, 27}, {25}, {30}):
            self.api.nodes[4]['states'] = states
            self.assertEqual(self.read(), {})

class LinuxBrowserBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.api = FakeAtspi()

    def test_other_app_only_identity_is_read(self):
        self.api.nodes[1]['children'].append(10)
        self.api.nodes[10] = node(75, [11], 1, pid=999, name='Secret Editor')
        self.assertEqual(y._linux_active_frame(self.api, 210, FRAME_RECT), 3)
        self.assertNotIn(('children', 10), self.api.reads)
        self.assertNotIn(('name', 10), self.api.reads)

    def test_ambiguous_browser_frame(self):
        for parent, extra in [(1, node(75, [3], 1)), (2, node(23, [], 2, states={1, 25, 30}))]:
            self.api = FakeAtspi()
            self.api.nodes[parent]['children'].append(10)
            self.api.nodes[10] = extra
            self.assertIsNone(y._linux_active_frame(self.api, 210, FRAME_RECT))

    def test_only_local_x11_sessions_are_supported(self):
        for display, session, wayland, ok in ((':0', 'x11', '', True), (':0.1', 'x11', '', True),
                                              (':0', '', '', False), (':0', 'wayland', '', False),
                                              (':0', 'x11', 'wayland-0', False), ('host:0', 'x11', '', False),
                                              ('localhost:10.0', 'x11', '', False), ('', 'x11', '', False)):
            env = dict(DISPLAY=display, XDG_SESSION_TYPE=session, WAYLAND_DISPLAY=wayland)
            with patch.dict(os.environ, {k: v for k, v in env.items() if v}, clear=True), patch.object(y.sys, 'platform', 'linux'):
                self.assertEqual(y._linux_x11_session(), ok, env)

    def test_browser_identity_includes_start_time(self):
        from unittest.mock import mock_open
        record = '210 (fire fox) S ' + '0 ' * 18 + '12345 0'
        with patch.object(os, 'readlink', return_value=IDENTITY[1]), \
                patch.object(os, 'stat', return_value=Mock(st_dev=1, st_ino=90)), \
                patch('builtins.open', mock_open(read_data=record)):
            self.assertEqual(y._linux_process_identity(210), IDENTITY)

    def test_spoofed_name_and_invalid_pid_cannot_select_browser(self):
        with patch.object(y.os, 'readlink', return_value='/usr/bin/terminal'), patch('builtins.open') as opened:
            self.assertIsNone(y._linux_process_identity(210))
            opened.assert_not_called()
        for value in (True, 0, -1, '210', None, 2 ** 31):
            with patch.object(y.os, 'readlink') as readlink:
                self.assertIsNone(y._linux_process_identity(value))
                readlink.assert_not_called()

class LinuxReaderProtocolTest(unittest.TestCase):
    value = {'uygulama': 'Mozilla Firefox', 'url': LIN_PAGE, 'url_yontem': 'linux-atspi-x11',
             'url_imlec': LIN_LINK, 'baslik': '  Test\n title ', 'baslik_imlec': 'Target'}

    def test_unavailable_wayland_never_starts_child(self):
        with patch.object(y, '_linux_x11_session', return_value=False), patch.object(y, '_process_packet') as packet:
            self.assertEqual((y.linux_browser_context(), y._linux_browser_snapshot()), ({}, {}))
            packet.assert_not_called()

    def test_malformed_or_error_packet_cannot_leak_a_page(self):
        for result in ({}, {'error': 'timeout'}, dict(self.value, error='bad'),
                       dict(self.value, url='http://127.0.0.1/'), dict(self.value, uygulama='secret-editor'),
                       dict(self.value, uygulama=[]), dict(self.value, url_yontem='clipboard'),
                       dict(self.value, error='')):
            with patch.object(y, '_linux_x11_session', return_value=True), \
                    patch.object(y, '_process_packet', return_value=result):
                self.assertEqual(y.linux_browser_context(), {})

    def test_invalid_hover_is_omitted_without_its_title(self):
        with patch.object(y, '_linux_x11_session', return_value=True), \
                patch.object(y, '_process_packet', return_value=dict(self.value, url_imlec='//example.com/')):
            result = y.linux_browser_context()
        self.assertNotIn('url_imlec', result)
        self.assertNotIn('baslik_imlec', result)

    def run_endpoint(self, raw, kind='browser', platform='linux', failure=None):
        with patch.object(y, '_linux_browser_snapshot', side_effect=failure, return_value=self.value) as snapshot:
            return read_packet(lambda kind: y.main(['_linux-read', kind]), kind, raw, os.name, platform), snapshot

    def test_endpoint_request_validation(self):
        for raw, kind, platform in [(b'[]', 'browser', 'linux'), (b'{"path":"/private"}', 'browser', 'linux'),
                                    (b'{', 'browser', 'linux'), (b'{}', 'bad-kind', 'linux'),
                                    (b'{}', 'browser', 'darwin'), (b' ' * (y.WIN_MESSAGE_LIMIT + 1), 'browser', 'linux')]:
            result, snapshot = self.run_endpoint(raw, kind, platform)
            self.assertIn('error', result)
            snapshot.assert_not_called()

    def test_endpoint_reports_only_exception_class(self):
        result, _ = self.run_endpoint(b'{}', failure=OSError('private.example/password'))
        self.assertEqual(result, {'error': 'OSError'})

    def test_context_retains_clipboard_fallback_and_copied_text(self):
        for copied in ({'url': 'https://copied.example/'}, {'metin': 'Copied text'}, {}):
            with patch.object(y, 'linux_browser_context', return_value={}), \
                    patch.object(y, '_linux_clipboard_context', return_value=copied):
                self.assertEqual(y.linux_context(), copied)
            with patch.object(y, 'linux_browser_context', return_value=dict(self.value)), \
                    patch.object(y, '_linux_clipboard_context', return_value=copied):
                result = y.linux_context()
            self.assertEqual(result['url'], LIN_PAGE)
            if 'metin' in copied:
                self.assertEqual(result['metin'], copied['metin'])

    def test_copied_files_replace_browser_context_including_hover_and_titles(self):
        copied = {'dosyalar': ['/tmp/document.txt', '/tmp/other.pdf']}
        for browser in ({}, self.value):
            with self.subTest(browser=browser), \
                    patch.object(y, 'linux_browser_context', return_value=dict(browser)), \
                    patch.object(y, '_linux_clipboard_context', return_value=copied):
                self.assertEqual(y.linux_context(), copied)

class LinuxNativeAbiTest(unittest.TestCase):
    def x11(self):
        with patch.object(C, 'CDLL') as load:
            lib = load.return_value
            lib.XOpenDisplay.return_value = 100
            lib.XDefaultRootWindow.return_value = 1
            return y._LinuxX11(), lib

    def test_invalid_hyperlink_or_several_anchors_are_not_guessed(self):
        lib = Mock()
        lib.atspi_init.return_value = 0
        lib.atspi_get_desktop_count.return_value = 1
        lib.atspi_get_desktop.return_value = 100
        with patch.object(C, 'CDLL', side_effect=[lib, Mock(), Mock()]):
            api = y._LinuxAtspi()
        lib.atspi_accessible_get_hyperlink.return_value = 501
        for anchors, valid in ((0, 1), (2, 1), (100, 1), (1, 0)):
            with self.subTest(anchors=anchors, valid=valid):
                lib.atspi_hyperlink_get_n_anchors.return_value, lib.atspi_hyperlink_is_valid.return_value = anchors, valid
                self.assertIsNone(api.link(500))
        lib.atspi_hyperlink_get_uri.assert_not_called()
        api.close()

    def test_x11_active_property_must_match_real_input_focus_ancestry(self):
        api, lib = self.x11()
        def input_focus(display, output, revert):
            C.cast(output, C.POINTER(C.c_ulong))[0] = 900
            return 1

        lib.XGetInputFocus.side_effect = input_focus
        api.property = Mock(side_effect=[52, 210, 52, 210])
        api.parent = Mock(side_effect=[52, 1])
        api.rect = Mock(return_value=FRAME_RECT)
        with patch.object(y, '_linux_process_identity', return_value=IDENTITY):
            self.assertEqual(api.foreground(), LIN_FRONT)
            self.assertIsNone(api.foreground())
        api.rect.assert_called_once_with(52)
        api.close()

    def test_x11_pointer_chain_excludes_covering_windows_and_cycles(self):
        api, lib = self.x11()
        chain = {1: 100, 100: 52, 52: 900, 900: 0}
        def pointer(display, window, root, child, x, z, local_x, local_y, mask):
            C.cast(root, C.POINTER(C.c_ulong))[0] = 1
            C.cast(child, C.POINTER(C.c_ulong))[0] = chain[window]
            C.cast(x, C.POINTER(C.c_int))[0] = POINT[0]
            C.cast(z, C.POINTER(C.c_int))[0] = POINT[1]
            return 1

        lib.XQueryPointer.side_effect = pointer
        self.assertEqual(api.pointer(52), POINT)
        self.assertIsNone(api.pointer(99))
        chain[52] = 100
        self.assertIsNone(api.pointer(52))
        api.close()

    def test_x11_property_checks_type_and_frees_the_buffer(self):
        api, lib = self.x11()
        data = C.c_ulong(0xfedcba98)
        def read(*args):
            for out, value in zip(args[7:], (33, 32, 1, 0, C.addressof(data))):
                out._obj.value = value
            return 0
        lib.XGetWindowProperty.side_effect = read
        self.assertEqual(api.property(1, b'_NET_ACTIVE_WINDOW', 33), data.value)
        self.assertIsNone(api.property(1, b'_NET_WM_PID', 6))
        self.assertEqual([c.args[0].value for c in lib.XFree.call_args_list], [C.addressof(data)] * 2)
        api.close()

    def test_atspi_releases_names_and_rejects_partial_outputs(self):
        lib, glib, objects = Mock(), Mock(), Mock()
        lib.atspi_init.return_value, lib.atspi_get_desktop_count.return_value = 0, 1
        with patch.object(C, 'CDLL', side_effect=[lib, glib, objects]):
            api = y._LinuxAtspi()
        name = C.create_string_buffer('İzmir'.encode())
        lib.atspi_accessible_get_name.return_value = C.addressof(name)
        self.assertEqual(api.name(1), 'İzmir')
        glib.g_free.assert_called_once_with(C.addressof(name))

        def fail(*args):
            args[-1]._obj.value = 12
            return 13
        for read, function in ((api.pid, lib.atspi_accessible_get_process_id),
                               (api.rect, lib.atspi_component_get_extents),
                               (api.parent, lib.atspi_accessible_get_parent)):
            function.side_effect = fail
            self.assertRaisesRegex(ValueError, 'atspi-call', read, 1)
        self.assertEqual(glib.g_error_free.call_count, 3)
        glib.g_free.assert_called_with(13)
        objects.g_object_unref.assert_called_with(13)
        api.close()

# --- from v3_yakala_browser_probe_test.py ---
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

# --- from v3_yakala_opera_test.py ---
OPERA_PAGE = 'https://www.youtube.com/'

OPERA_LINK = 'https://www.youtube.com/watch?v=video'

OPERA_DOCUMENT = {'value': OPERA_PAGE, 'name': 'YouTube'}

class OperaSnapshotTest(unittest.TestCase):
    @contextlib.contextmanager
    def snapshot(self, documents=None, renderers=None, foreground=42, hover=None):
        user = Mock()
        user.GetForegroundWindow.return_value = foreground
        with patch.object(C, 'WinDLL', return_value=user, create=True), \
                patch.object(y, '_opera_renderer', side_effect=renderers, return_value=(55, 100)) as renderer, \
                patch.object(y, '_msaa_document', side_effect=documents, return_value=dict(OPERA_DOCUMENT)) as document, \
                patch.object(y, '_uia_link_at_cursor', return_value=hover) as hovered, \
                patch.object(y, '_uia_touch', return_value=True) as self.touch:
            yield user, renderer, document, hovered

    def test_hover_uses_the_renderer_of_the_verified_document(self):
        for site, posts in ((OPERA_PAGE, False), ('https://www.instagram.com/', True), ('https://mobile.twitter.com/a', True)):
            documents = [dict(OPERA_DOCUMENT, value=site)] * 2
            with self.snapshot(documents=documents, hover={'value': OPERA_LINK, 'name': 'Video'}) as (_, _, doc, hover):
                result = y._opera_snapshot(42, [10, 20])
            self.assertEqual((result['value'], result['hover_value'], result['hover_name']), (site, OPERA_LINK, 'Video'))
            self.assertTrue(all(c.args == (55,) for c in doc.call_args_list))
            self.assertEqual((hover.call_args.args[0], hover.call_args.kwargs['root'], hover.call_args.kwargs['posts']),
                             (42, 55, posts))
            self.touch.assert_not_called()

    def test_url_title_or_renderer_change_discards_every_link(self):
        changes = (
            {'documents': [OPERA_DOCUMENT, dict(OPERA_DOCUMENT, value=OPERA_PAGE + 'feed')]},
            {'documents': [{}, OPERA_DOCUMENT, OPERA_DOCUMENT], 'renderers': [(55, 100), (56, 100)]},
            {'documents': [OPERA_DOCUMENT, dict(OPERA_DOCUMENT, name='Other tab')]},
            {'renderers': [(55, 100), (56, 100)]},
            {'renderers': [(55, 100), (55, 101)]},
            {'renderers': [(55, 100), None]},
        )
        for options in changes:
            with self.subTest(options=options), patch.object(y.time, 'sleep'), self.snapshot(hover={'value': OPERA_LINK}, **options):
                self.assertFalse(y._opera_snapshot(42, [10, 20]))

    def test_no_document_never_returns_unverified_hover(self):
        with patch.object(y, 'OPERA_WARMUP', 0), \
                self.snapshot(documents=[{}], hover={'value': OPERA_LINK}) as (_, _, _, hovered):
            self.assertFalse(y._opera_snapshot(42, [10, 20]))
        hovered.assert_not_called()

    def test_placeholder_first_read_waits_for_the_accessibility_tree(self):
        documents = [{}, {}, OPERA_DOCUMENT, OPERA_DOCUMENT]
        with patch.object(y.time, 'sleep'), \
                self.snapshot(documents=documents, hover={'value': OPERA_LINK, 'name': 'Post'}) as (_, _, document, _):
            result = y._opera_snapshot(42, [10, 20])
        self.assertEqual(result.get('value'), OPERA_PAGE)
        self.assertEqual(result.get('hover_value'), OPERA_LINK)
        self.touch.assert_called_once_with(55)

    def test_unverified_hover_keeps_only_the_page(self):
        bad = ('youtube.com/watch?v=video', 'javascript:alert(1)', 'http://127.0.0.1/', '')
        for result in (OSError(), [{'value': OPERA_LINK}, {'value': OPERA_LINK + '2'}], *([{'value': url}] * 2 for url in bad)):
            with self.subTest(result=result), self.snapshot() as (_, _, _, hover):
                hover.side_effect = result
                self.assertEqual(y._opera_snapshot(42, [10, 20]), OPERA_DOCUMENT)

class RendererModel:
    def __init__(self, children=None):
        self.children = children if children is not None else {55: {}}
        self.user = types.SimpleNamespace(
            GetForegroundWindow=Mock(return_value=42), IsWindow=Mock(return_value=1),
            IsHungAppWindow=Mock(return_value=0), IsWindowVisible=Mock(side_effect=lambda h: self.children[h].get('visible', 1)),
            IsChild=Mock(side_effect=lambda parent, h: self.children[h].get('child', 1)),
            GetAncestor=Mock(side_effect=lambda h, _: self.children[h].get('root', 42)),
            GetClassNameW=Mock(side_effect=self.class_name), GetWindowThreadProcessId=Mock(side_effect=self.pid),
            EnumChildWindows=Mock(side_effect=self.enumerate))

    def class_name(self, hwnd, buffer, _):
        buffer.value = self.children[hwnd].get('class', 'Chrome_RenderWidgetHostHWND')
        return len(buffer.value)

    def pid(self, hwnd, pointer):
        pointer._obj.value = 100 if hwnd == 42 else self.children[hwnd].get('pid', 100)
        return 1

    def enumerate(self, window, callback, param):
        for hwnd in self.children:
            callback(hwnd, param)
        return 1

    @contextlib.contextmanager
    def install(self):
        with patch.object(C, 'WinDLL', return_value=self.user, create=True), \
                patch.object(C, 'WINFUNCTYPE', C.CFUNCTYPE, create=True):
            yield self

class OperaRendererTest(unittest.TestCase):
    def test_only_one_visible_renderer_in_same_browser_process_and_root(self):
        model = RendererModel({55: {}, 56: {'visible': 0}, 57: {'class': 'ToolbarWindow32'}})
        with model.install():
            self.assertEqual(y._opera_renderer(42), (55, 100))

    def test_missing_hidden_ambiguous_and_foreign_renderers_fail_closed(self):
        for children in ({}, {55: {'visible': 0}}, {55: {}, 56: {}}, {55: {'child': 0}},
                         {55: {'root': 99}}, {55: {'pid': 101}}, {55: {}, 56: {'pid': 101}},
                         {55: {'class': 'Chrome_RenderWidgetHostHWND-extra'}}):
            with self.subTest(children=children), RendererModel(children).install():
                self.assertIsNone(y._opera_renderer(42))

    def test_invalid_hung_background_window_or_unknown_owner_does_not_enumerate(self):
        for method, value in (('IsWindow', 0), ('IsHungAppWindow', 1), ('GetForegroundWindow', 99),
                              ('GetWindowThreadProcessId', 0)):
            model = RendererModel()
            function = getattr(model.user, method)
            function.side_effect, function.return_value = None, value
            with self.subTest(method=method), model.install():
                self.assertIsNone(y._opera_renderer(42))
            model.user.EnumChildWindows.assert_not_called()

    def test_foreground_switch_during_enumeration_fails_closed(self):
        model = RendererModel()
        model.user.GetForegroundWindow.side_effect = [42, 99]
        with model.install():
            self.assertIsNone(y._opera_renderer(42))

class MSAAModel:
    def __init__(self, init=0, role=15, state=0, url=OPERA_PAGE, fail=None, role_vt=3, state_vt=3, access_hr=0):
        self.role, self.state, self.url, self.fail = role, state, url, fail
        self.role_vt, self.state_vt, self.access_hr = role_vt, state_vt, access_hr
        self.buffers, self.freed, self.cleared, self.released = [], [], [], []
        self.ole = types.SimpleNamespace(CoInitializeEx=Mock(return_value=init), CoUninitialize=Mock())
        self.auto = types.SimpleNamespace(VariantClear=Mock(side_effect=self.clear), SysFreeString=Mock(side_effect=self.free))
        self.access = types.SimpleNamespace(AccessibleObjectFromWindow=Mock(side_effect=self.acquire))

    def acquire(self, window, object_id, iid, pointer):
        assert window == 55
        assert object_id.value == 0xfffffffc
        pointer._obj.value = 100
        return self.access_hr

    def clear(self, pointer):
        self.cleared.append(pointer._obj.vt)
        pointer._obj.vt, pointer._obj.v1 = 0, None
        return 0

    def free(self, pointer):
        self.freed.append(pointer.value if hasattr(pointer, 'value') else pointer)

    def call(self, obj, slot, *args, **_):
        if slot == 2:
            self.released.append(obj.value)
            return 0
        assert args[0].vt == 3 and not args[0].v1  # CHILDID_SELF only, never a guessed descendant.
        if slot in (13, 14):
            variant = args[-1]._obj
            variant.vt = self.role_vt if slot == 13 else self.state_vt
            variant.v1 = self.role if slot == 13 else self.state
        elif slot in (10, 11):
            buffer = C.create_unicode_buffer(self.url if slot == 11 else '  YouTube\n title  ')
            self.buffers.append(buffer)
            args[-1]._obj.value = C.addressof(buffer)
        else:
            raise AssertionError(slot)
        if slot == self.fail:
            raise OSError('partial property failure')
        return 0

    @contextlib.contextmanager
    def install(self):
        with patch.object(C, 'windll', types.SimpleNamespace(ole32=self.ole, oleaut32=self.auto, oleacc=self.access), create=True), \
                patch.object(y, '_com_call', side_effect=self.call):
            yield self

class OperaMSAATest(unittest.TestCase):
    def test_document_and_provider_failures_release_every_allocation(self):
        invalid = [{'role': 42}, {'state': 0x8000}, {'state': 0x10000}, {'role_vt': 0}, {'state_vt': 0}]
        urls = ('youtube.com/', 'opera://startpage', 'file:///C:/secret', 'javascript:alert(1)',
                'http://127.0.0.1/', 'http://192.168.1.2/', 'https://user:pass@example.org/',
                'https://[broken/', 'https://example.org:bad/', '')
        cases = [dict(init=0), dict(init=1), *invalid, *(dict(url=url) for url in urls),
                 *(dict(fail=slot) for slot in (13, 14, 11, 10))]
        for options in cases:
            model = MSAAModel(**options)
            with self.subTest(options=options), model.install():
                if 'fail' in options:
                    with self.assertRaises(OSError):
                        y._msaa_document(55)
                    self.assertGreaterEqual(len(model.cleared), 1)
                elif 'init' in options:
                    self.assertEqual(y._msaa_document(55), {'value': OPERA_PAGE, 'name': 'YouTube title'})
                    self.assertEqual(len(model.cleared), 2)
                else:
                    self.assertFalse(y._msaa_document(55))
                    if options in invalid:
                        self.assertFalse(model.buffers)
                self.assertEqual(model.freed, [C.addressof(b) for b in model.buffers])
                self.assertEqual(model.released, [100])
                model.ole.CoInitializeEx.assert_called_once_with(None, 0)
                model.ole.CoUninitialize.assert_called_once()

    def test_failed_initialization_or_partial_acquisition(self):
        for options, refs in [(dict(init=-2147417850), []), (dict(access_hr=-2147467259), [100])]:
            model = MSAAModel(**options)
            with model.install():
                self.assertFalse(y._msaa_document(55))
            self.assertEqual(model.released, refs)
            self.assertEqual(model.ole.CoUninitialize.call_count, len(refs))

class OperaUIARootTest(unittest.TestCase):
    def test_hover_search_uses_renderer_root_but_pointer_guard_uses_top_window(self):
        with UIAModel().install() as model:
            model.user.WindowFromPoint.return_value = 55
            model.arrays = {103: [], 105: []}
            self.assertIsNone(y._uia_link_at_cursor(42, [-100, 50], root=55, posts=True))
        model.user.GetAncestor.assert_called_once_with(55, 2)
        self.assertEqual(model.roots, [55])
        self.assertEqual(model.released, [105, 104, 103, 102, 101, 100])
        model.ole.CoUninitialize.assert_called_once()

    def test_pointer_on_another_window_is_rejected_before_provider_access(self):
        user = Mock()
        user.WindowFromPoint.return_value = 55
        user.GetAncestor.return_value = 99
        with patch.object(C, 'WinDLL', return_value=user, create=True), patch.object(y, '_com_call') as com:
            self.assertIsNone(y._uia_link_at_cursor(42, [10, 20], root=55))
        com.assert_not_called()

# --- from v3_yakala_desktop_context_input_test.py ---
PLAIN_TYPES = ['TIMESTAMP', 'TARGETS', 'MULTIPLE', 'UTF8_STRING', 'COMPOUND_TEXT', 'TEXT', 'STRING',
               'text/plain;charset=utf-8', 'text/plain']

class FolderCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='yakala-ctx-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def make_vault(self):
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()

class LinuxClipboardFilesTest(FolderCase):
    def setUp(self):
        super().setUp()
        self.secret = self.root / 'environ'
        self.secret.write_text('API_KEY_CANARY=abc', encoding='utf-8')

    @staticmethod
    def linux_path(path):
        """`path` as a Linux file manager names it: POSIX separators, no drive letter.

        On Windows the drive-less path is rooted on the current drive, and context() runs from the
        temporary folder, so the reader's own existence check finds the same file on every host.
        """
        return path.as_posix()[len(path.drive):]

    def uri(self, path):
        """The file:// URI a Linux file manager writes. Path.as_uri() on Windows gives
        file:///C:/..., which no Linux desktop produces and the reader rightly does not resolve."""
        return 'file://' + quote(self.linux_path(path))

    def context(self, offers, wayland, browser=None):
        """gather_context() on Linux. `offers`: clipboard target -> bytes. -> (context, commands run)."""
        commands = []

        def run(command, **kwargs):
            commands.append(command)
            args = command[1:]
            if '--list-types' in args or args[-2:] == ['-t', 'TARGETS']:
                body = '\n'.join(PLAIN_TYPES + [kind for kind in offers if kind not in PLAIN_TYPES])
                return subprocess.CompletedProcess(command, 0, body.encode('utf-8'), b'')
            kind = args[args.index('--type') + 1] if '--type' in args else \
                args[args.index('-t') + 1] if '-t' in args else 'text'
            kind = 'text/plain' if kind == 'text' else kind
            if kind not in offers:
                return subprocess.CompletedProcess(command, 1, b'', b'not available')
            return subprocess.CompletedProcess(command, 0, offers[kind], b'')
        env = {'WAYLAND_DISPLAY': 'wayland-0'} if wayland else {}
        with contextlib.chdir(self.root), patch.object(yakala.sys, 'platform', 'linux'), patch.dict(yakala.os.environ, env), \
                patch.object(yakala, 'linux_browser_context', return_value=dict(browser or {})), \
                patch.object(yakala, '_which', lambda *names: '/usr/bin/' + names[0]), \
                patch.object(yakala.subprocess, 'run', run):
            if not wayland:
                yakala.os.environ.pop('WAYLAND_DISPLAY', None)
            return yakala.gather_context(), commands

    def test_plain_text_that_looks_like_a_file_list_stays_text(self):
        # What a page writes with navigator.clipboard.writeText() or a copy handler: plain text only.
        page_text = self.uri(self.secret)
        page = {'uygulama': 'Mozilla Firefox', 'url': 'https://example.com/article', 'baslik': 'Article',
                'url_yontem': 'linux-atspi-x11'}
        for wayland in (True, False):
            with self.subTest(wayland=wayland):
                context, _ = self.context({'text/plain': page_text.encode()}, wayland)
                self.assertNotIn('dosyalar', context)
                self.assertEqual(context, {'metin': page_text})
                context, _ = self.context({'text/plain': page_text.encode()}, wayland, page)
                self.assertNotIn('dosyalar', context)
                self.assertEqual(context['url'], page['url'])  # the attested page is not replaced

    def test_file_manager_list_is_read_from_its_own_target(self):
        other = self.root / 'Şifre ığ %50.pdf'
        other.write_text('x', encoding='utf-8')
        listing = '# kopyalanan\r\n' + self.uri(self.secret) + '\r\n' + self.uri(other) + '\r\n'
        for wayland in (True, False):
            for offers in ({'text/uri-list': listing.encode(), 'text/plain': listing.encode()},
                           {'x-special/gnome-copied-files': ('copy\n' + self.uri(self.secret) + '\n' +
                                                             self.uri(other)).encode(),
                            'text/plain': (self.linux_path(self.secret) + '\n' + self.linux_path(other)).encode()}):
                with self.subTest(wayland=wayland, offers=list(offers)):
                    context, _ = self.context(offers, wayland)
                    self.assertEqual(context, {'dosyalar': [self.linux_path(self.secret), self.linux_path(other)]})

    def test_folder_or_missing_file_list_is_not_text(self):
        listing = (self.uri(self.root) + '\n' + self.uri(self.root / 'yok.txt')).encode()
        context, _ = self.context({'text/uri-list': listing, 'text/plain': listing}, wayland=False)
        self.assertEqual(context, {})

    def test_list_split_only_on_line_ends(self):
        # A URI is percent-encoded; a raw Unicode line separator inside one makes the list not a file list.
        # Split on U+2028 (str.splitlines), the tail would be a URI of its own naming the secret file.
        broken = (self.uri(self.root / 'a') + ' ' + self.uri(self.secret)).encode()
        context, _ = self.context({'text/uri-list': broken, 'text/plain': b'x'}, wayland=True)
        self.assertNotIn('dosyalar', context)

@unittest.skipUnless(os.name == 'posix', 'Finder paths are POSIX paths')
class FinderSelectionTest(FolderCase):
    def setUp(self):
        super().setUp()
        self.private = self.root / 'Users/victim/Documents/private.txt'
        self.private.parent.mkdir(parents=True)
        self.private.write_text('not selected', encoding='utf-8')
        self.front = {'bundle': 'com.apple.finder', 'uygulama': 'Finder', 'pid': 1}

    def finder(self, *selected, output=None):
        """mac_context() for a Finder selection; the stub prints what the Finder script prints."""
        if output is None:
            output = str(len(selected)) + ''.join('\n' + item for item in selected) + '\n'
        with contextlib.chdir(self.root), patch.object(yakala, '_osascript', return_value=output):
            return yakala.mac_context(front=dict(self.front))

    def test_line_separator_in_a_selected_path_is_not_a_record_break(self):
        for separator in (' ', ' ', '\r', '\x85', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e'):
            with self.subTest(separator=ascii(separator)):
                folder = self.root / ('Rapor' + separator + 'Users') / 'victim' / 'Documents'
                folder.mkdir(parents=True, exist_ok=True)
                decoy = folder / 'private.txt'
                decoy.write_text('selected', encoding='utf-8')
                self.assertEqual(self.finder(str(decoy)).get('dosyalar'), [str(decoy)])

    def test_linefeed_in_a_selected_path_drops_the_selection(self):
        folder = self.root / 'Rapor\n' / self.private.parent.relative_to('/')
        folder.mkdir(parents=True)
        decoy = folder / 'private.txt'
        decoy.write_text('selected', encoding='utf-8')
        self.assertTrue(Path(str(decoy).split('\n', 1)[1]).is_file())  # the tail names a real file
        self.assertNotIn('dosyalar', self.finder(str(decoy)))

    def test_malformed_output_drops_the_selection(self):
        good = self.root / 'a.txt'
        good.write_text('x', encoding='utf-8')
        for output in ('', str(good) + '\n', '2\n' + str(good) + '\n', 'x\n' + str(good) + '\n',
                       '1\nUsers/victim/Documents/private.txt\n', '٣\n' + str(good) + '\n'):
            self.assertNotIn('dosyalar', self.finder(output=output), output)
        with contextlib.chdir(self.root), patch.object(yakala, '_osascript', return_value=None):
            self.assertNotIn('dosyalar', yakala.mac_context(front=dict(self.front)))

    def test_selection_keeps_files_and_skips_folders(self):
        first, second = self.root / 'a b.txt', self.root / 'Şifre ığ.pdf'
        for item in (first, second):
            item.write_text('x', encoding='utf-8')
        self.assertEqual(self.finder(str(first), str(self.root) + '/', str(second)).get('dosyalar'),
                         [str(first), str(second)])
        self.assertNotIn('dosyalar', self.finder())

class CaptureFilePathTest(FolderCase):
    def setUp(self):
        super().setUp()
        self.make_vault()
        (self.root / 'rel.txt').write_text('relative', encoding='utf-8')

    def test_relative_file_path_is_refused(self):
        with contextlib.chdir(self.root):
            self.assertRaises(ValueError, yakala.capture, self.vault, files=['rel.txt'], state=self.state)
        self.assertEqual((yakala.cards(self.vault, self.state), list(self.vault.rglob('rel.txt'))), ([], []))

    def test_cli_still_takes_a_path_relative_to_where_it_runs(self):
        out = io.StringIO()
        with contextlib.chdir(self.root), contextlib.redirect_stdout(out):
            code = yakala.main(['--json', 'ekle', 'rel.txt'], vault=self.vault, state=self.state)
        self.assertIn(code, (0, None))
        result = json.loads(out.getvalue())
        self.assertEqual(result['status'], 'yakalandi')
        stored = [p for p in self.vault.rglob('rel.txt')]
        self.assertEqual([p.read_text(encoding='utf-8') for p in stored], ['relative'])

class LoneSurrogateTest(FolderCase):
    def test_capture_writes_a_card_for_a_title_with_a_lone_surrogate(self):
        self.make_vault()
        result = yakala.capture(self.vault, url='https://example.com/haber', why='okunacak \udc80',
                                app='chrome\ud800', title='Haber \ud83d basligi 😀', state=self.state)
        self.assertEqual(result['status'], 'yakalandi')
        text = (self.vault / result['path']).read_text(encoding='utf-8')
        self.assertIn('Haber � basligi \U0001F600', text)
        self.assertIn('okunacak �', text)
        self.assertEqual(list(self.vault.rglob('.yakala-*')), [])
        again = yakala.capture(self.vault, text='Secim \udfff', title='T \udbff', state=self.state)
        self.assertEqual(again['status'], 'yakalandi')
        self.assertIn('Secim �', (self.vault / again['path']).read_text(encoding='utf-8'))

    def test_windows_context_cleans_the_window_title(self):
        title = 'Haber \ud83d basligi - Google Chrome'
        user32 = MagicMock()
        user32.GetForegroundWindow.return_value = 1234
        user32.GetPhysicalCursorPos.return_value = 0
        def text(window, buffer, size):
            buffer.value = title
            return len(title)
        user32.GetWindowTextW.side_effect = text
        try:
            probe = ctypes.create_unicode_buffer(8)
            probe.value = '\ud83d'
        except (TypeError, ValueError):
            self.skipTest('this ctypes cannot hold a lone surrogate')
        with patch.object(ctypes, 'WinDLL', return_value=user32, create=True), \
                patch.object(yakala, '_win_process_path', return_value=None), \
                patch.object(yakala, '_clipboard_sequence', return_value=None):
            context = yakala.windows_context(read_url=False)
        self.assertEqual(context.get('pencere'), 'Haber � basligi - Google Chrome')
        json.dumps(context, ensure_ascii=False).encode('utf-8')

# --- from v3_yakala_hotkey_context_test.py ---
SECRET = 'HOTKEYCANARY7731'

CONTEXT = {'uygulama': 'Safari', 'bundle': 'com.apple.Safari', 'schema': 2,
           'url': 'https://accounts.example.com/reset?token=' + SECRET,
           'baslik': 'Sifre sifirla ' + SECRET, 'dosyalar': ['/Users/kisi/Gizli/' + SECRET + '.pdf']}

class FakeProcess:
    def __init__(self):
        read, write = os.pipe()
        self.output, self.stdin = os.fdopen(read, 'rb'), os.fdopen(write, 'wb')

    def received(self):
        return self.output.read()

    def close(self):
        for stream in (self.stdin, self.output):
            stream.close()

class HotkeyContextTest(YakalaCase):
    def press(self):
        carbon, spawned = MagicMock(), []
        carbon.InstallEventHandler.return_value = carbon.RegisterEventHotKey.return_value = 0
        carbon.InstallEventHandler.side_effect = lambda target, callback, *rest: setattr(carbon, 'callback', callback) or 0
        carbon.RunApplicationEventLoop.side_effect = lambda: carbon.callback(None, None, None)
        def popen(argv, **options):
            process = FakeProcess()
            self.addCleanup(process.close)
            spawned.append((list(argv), options, process))
            return process
        threads = set(threading.enumerate())
        with patch.object(yakala, '_objc', side_effect=OSError('no AppKit in tests')), \
                patch.object(ctypes, 'CDLL', return_value=carbon), \
                patch.object(yakala, 'mac_context', return_value=dict(CONTEXT)), \
                patch.object(yakala.subprocess, 'Popen', side_effect=popen):
            yakala.listen_mac(self.vault, SCRIPTS / 'beyin_v3_yakala.py')
        for thread in set(threading.enumerate()) - threads:
            thread.join(10)
        self.assertEqual(len(spawned), 1, 'the hotkey did not start the window')
        return spawned[0]

    def open_window(self, argv, environ, stdin):
        seen = []
        with patch.dict(os.environ, environ), \
                patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(stdin))), \
                patch.object(yakala, 'popup', side_effect=lambda vault, context, state: seen.append(context) or {'ok': True}), \
                patch.object(yakala, 'gather_context', return_value={'okundu': 'pencerede'}), \
                patch.object(sys, 'stdout', io.StringIO()):
            yakala.main(argv, vault=self.vault, state=self.state)
        self.assertEqual(len(seen), 1)
        return seen[0]

    def test_context_never_reaches_the_window_argv(self):
        argv, options, process = self.press()
        self.assertEqual(argv[2:4], ['pencere', '--vault'])
        for part in argv:
            self.assertNotIn(SECRET, str(part))
        self.assertNotIn('--baglam', argv)
        self.assertIs(options.get('stdin'), subprocess.PIPE)
        sent = process.received()
        self.assertLessEqual(len(sent), yakala.WIN_MESSAGE_LIMIT)
        self.assertEqual(json.loads(sent), CONTEXT)
        environ = {key: value for key, value in (options.get('env') or {}).items() if key not in os.environ}
        self.assertEqual(self.open_window(argv[2:], environ, sent), CONTEXT)

    def test_window_still_accepts_a_listener_from_before_the_pipe(self):
        # The listener runs its own copy until the next `kur`; after an update it still sends --baglam.
        legacy = ['pencere', '--vault', str(self.vault), '--baglam', json.dumps(CONTEXT)]
        self.assertEqual(self.open_window(legacy, {}, b''), CONTEXT)

    def test_window_without_handed_context_reads_it_itself(self):
        plain = ['pencere', '--vault', str(self.vault)]
        self.assertEqual(self.open_window(plain, {}, json.dumps(CONTEXT).encode()), {'okundu': 'pencerede'})

    def test_bad_pipe_falls_back_to_reading_the_context(self):
        argv, options, _process = self.press()
        environ = {key: value for key, value in (options.get('env') or {}).items() if key not in os.environ}
        self.assertTrue(environ, 'the listener must mark the pipe for the window')
        for payload in (b'', b'not json', b'[1, 2]', b'{"url": "' + b'a' * (yakala.WIN_MESSAGE_LIMIT + 1) + b'"}'):
            with self.subTest(size=len(payload)):
                self.assertEqual(self.open_window(argv[2:], environ, payload), {'okundu': 'pencerede'})

class NoTkinterDialogTest(YakalaCase):
    def open_window(self, context, answer=b'', code=1):
        """The real `pencere`, started the way the listener starts it, on a Python without tkinter
        -> (the dialog's options, the prompt it shows, the capture mock)."""
        calls = []
        def run(argv, **options):
            calls.append((list(argv), options))
            return subprocess.CompletedProcess(argv, code, answer, b'')
        with patch.dict(os.environ, {yakala.WINDOW_CONTEXT_PIPE: '1'}), \
                patch.dict(sys.modules, {'tkinter': None}), \
                patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(json.dumps(context).encode()))), \
                patch.object(yakala.sys, 'platform', 'darwin'), \
                patch.object(yakala.subprocess, 'run', side_effect=run), \
                patch.object(yakala, 'capture', return_value={'status': 'yakalandi'}) as save, \
                patch.object(sys, 'stdout', io.StringIO()):
            yakala.main(['pencere', '--vault', str(self.vault)], vault=self.vault, state=self.state)
        dialogs = [call for call in calls if call[0][:1] == ['/usr/bin/osascript']]
        self.assertEqual(len(dialogs), 1, 'the no-tkinter window must ask through one dialog')
        argv, options = dialogs[0]
        self.assertEqual(argv, ['/usr/bin/osascript', '-'])  # so the page is not on it
        prompt, rest = dialog_prompt(options['input'].decode('utf-8'))
        self.assertEqual(rest, '"}\n' + yakala._MAC_FALLBACK_SCRIPT)
        return options, prompt, save

    def test_page_shown_by_the_dialog_is_not_on_its_argv(self):
        options, prompt, save = self.open_window(CONTEXT)
        self.assertEqual(options['timeout'], 300)
        self.assertEqual(prompt.splitlines()[:2], ['Kaydedilecek sayfa:', CONTEXT['url']])
        save.assert_not_called()  # Cancel still saves nothing

    def test_dialog_answer_still_saves_and_hostile_names_stay_inside_the_literal(self):
        hostile = '/Users/kisi/Belgeler/a"} & (do shell script "id") & {"\\b ' + SECRET + '.pdf'
        _, prompt, save = self.open_window({'uygulama': 'Finder', 'dosyalar': [hostile]}, b'bir neden\n', 0)
        self.assertEqual(prompt, 'Neden kaydediyorsun?\n' + Path(hostile).name)
        self.assertEqual((save.call_args.kwargs['files'], save.call_args.kwargs['why']), ([hostile], 'bir neden'))

# --- from v3_yakala_hotkey_opt_out_test.py ---
class HotkeyOptOut:
    def setUp(self):
        super().setUp()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.calls = []
        def record(name, args):
            self.calls.append([name, *map(str, args)])
            return SimpleNamespace(args=args, pid=1, poll=lambda: None, returncode=0, stdout=b'state = running', stderr=b'')
        self.start(
            patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home), APPDATA=str(self.home / 'AppData'),
                       XDG_DATA_HOME=str(self.home / 'data'), XDG_CURRENT_DESKTOP='KDE'),
            patch.object(sys, 'platform', self.platform),
            patch.multiple(yakala.subprocess, run=lambda args, **kw: record('run', args),
                           Popen=lambda args, **kw: record('Popen', args)),
            patch.multiple(yakala,
                           _launch_agent=lambda: self.home / 'LaunchAgents' / (yakala.LAUNCH_LABEL + '.plist'),
                           _launch_log=lambda: self.home / 'Logs/beyin-yakala.log',
                           _bootstrap_with_retry=lambda *args, **kw: record('bootstrap', args),
                           _listener_ok=lambda *a, **kw: True, mac_hotkey=lambda spec: (11, 0x1800, 'Ctrl+Alt+B'),
                           _linux_hotkey_install=self._linux_hotkey, _linux_window=lambda: 'tkinter',
                           _windows_stop_listener=lambda *a, **kw: None, _windows_listener_ok=lambda *a, **kw: True,
                           _windows_shortcut=self._windows_shortcut))
        self.linux_bound = True

    def _linux_hotkey(self, *args):
        self.calls.append(['linux-hotkey'] + [str(x) for x in args])
        return True if self.linux_bound else None  # None: a desktop the code cannot bind

    def _windows_shortcut(self, link, *args, **kwargs):
        self.calls.append(['shortcut', str(link)])
        Path(link).parent.mkdir(parents=True, exist_ok=True)
        Path(link).write_bytes(b'lnk')

    def kur(self, *flags):
        out = io.StringIO()
        with redirect_stdout(out):
            code = yakala.main(['kur', '--json', *flags], vault=str(self.vault), state=str(self.state))
        self.assertEqual(code, 0)
        return json.loads(out.getvalue())

    def registered(self):
        made, self.calls = self.calls, []
        return made

    def listener_files(self):
        found = []
        for path in (self.home / 'LaunchAgents' / (yakala.LAUNCH_LABEL + '.plist'), yakala._desktop_file()):
            if path.exists():
                found.append(path.name)
        startup = self.home / 'AppData/Microsoft/Windows/Start Menu/Programs/Startup'
        return found + sorted(p.name for p in startup.glob('*.lnk')) if startup.is_dir() else found

    def test_refresh_respects_opt_out_until_an_explicit_key(self):
        for flags in (('--kisayol-yok',), (), ('--klasor', 'Notlar/Yakala'), ()):
            result = self.kur(*flags)
            self.assertFalse(self.registered(), flags)
            self.assertIsNone(result['kisayol'])
            if not flags:
                self.assertIn('--kisayol-yok', result.get('ipucu', ''))
        self.assertFalse(self.listener_files())
        self.assertTrue((self.vault / result['web_clipper_sablonu']).is_file())
        self.assertTrue((self.vault / '.agents/skills/beyin-yakala/SKILL.md').is_file())
        for flags in (('--tus', 'ctrl+alt+b'), ()):
            self.assertTrue(self.kur(*flags)['kisayol'])
            self.assertTrue(self.registered())

    def test_fresh_install_registers_a_key(self):
        self.assertTrue(self.kur()['kisayol'])
        self.assertTrue(self.registered())

@unittest.skipIf(os.name == 'nt', 'the macOS branch builds a POSIX launchd domain')
class MacHotkeyOptOutTest(HotkeyOptOut, YakalaCase):
    platform = 'darwin'

    def test_listener_left_by_an_earlier_opt_out_is_refreshed(self):
        # Before this fix `kur --kisayol-yok` left a running listener in place. The refresh keeps
        # updating what is installed instead of leaving an old copy running.
        self.kur()
        self.kur('--kisayol-yok')
        self.assertEqual(self.listener_files(), [yakala.LAUNCH_LABEL + '.plist'])
        self.registered()
        self.kur()
        self.assertTrue(self.registered())

    def test_another_vaults_listener_is_not_taken_over(self):
        other = self.root / 'other'
        other.mkdir()
        self.kur('--kisayol-yok')
        with redirect_stdout(io.StringIO()):
            yakala.main(['kur', '--json'], vault=str(other), state=str(self.root / 'other-state'))
        self.registered()
        self.kur()
        self.assertEqual(self.registered(), [])
        self.assertEqual(yakala._agent_vault(), str(other.resolve()))

class LinuxHotkeyOptOutTest(HotkeyOptOut, YakalaCase):
    platform = 'linux'

    def test_desktop_that_could_not_be_bound_keeps_its_launcher_fresh(self):
        # On a desktop the code cannot bind, a hotkey install saves no key but writes this vault's
        # launcher entry; the refresh must keep rewriting it.
        self.linux_bound = False
        first = self.kur()
        self.assertIsNone(first['kisayol'])
        self.assertTrue(yakala._desktop_file().is_file())
        self.registered()
        again = self.kur()
        self.assertTrue(self.registered())
        self.assertNotIn('--kisayol-yok', again.get('ipucu', ''))

@unittest.skipUnless(sys.platform == 'win32', 'the Windows branch runs only with the Windows path flavour')
class WindowsHotkeyOptOutTest(HotkeyOptOut, YakalaCase):
    platform = 'win32'

# --- from v3_yakala_escape_modifiers_test.py ---
class EscapeHookTest(unittest.TestCase):
    def test_modified_escape_passes_without_dismissing(self):
        combos = [(0x11, 0x10), (0x11,), (0x12,), (0xA2,), (0xA3,), (0xA0,), (0xA1,), (0x5B,), (0x5C,)]
        for keys in combos:
            with self.subTest(keys=keys), escape_guard() as (key, root, dismiss, user):
                for vk in keys:
                    self.assertEqual(key(vk, 0x104 if vk == 0x12 else 0x100), 73)
                self.assertEqual(key(0x1B), 73)
                root.after.call_args.args[1]()
                dismiss.assert_not_called()
                self.assertEqual(user.GetAsyncKeyState.call_count, 8, 'no asynchronous polling in the callback')

    def test_releasing_one_of_two_control_keys_keeps_escape_modified(self):
        with escape_guard() as (key, root, dismiss, _user):
            key(0xA2)
            key(0xA3)
            key(0xA2, 0x101)
            self.assertEqual(key(0x1B), 73)
            key(0xA3, 0x101)
            self.assertEqual(key(0x1B), 1)
            root.after.call_args.args[1]()
            dismiss.assert_called_once()

    def test_modifier_held_before_hook_is_respected_until_release(self):
        for vk in (0xA0, 0xA2, 0xA3, 0xA4, 0x5B):
            with self.subTest(vk=vk), escape_guard(held=(vk,)) as (key, root, dismiss, _user):
                self.assertEqual(key(0x1B), 73)
                key(vk, 0x105 if vk == 0xA4 else 0x101)
                self.assertEqual(key(0x1B), 1)
                root.after.call_args.args[1]()
                dismiss.assert_called_once()

    def test_alt_context_key_up_other_keys_and_negative_codes_are_passed(self):
        with escape_guard() as (key, root, dismiss, _user):
            self.assertEqual((key(27, 260, flags=32), key(27, 257, flags=128), key(27, code=-1)), (73, 73, 73))
            self.assertEqual(key(0x41), 73)
            root.after.call_args.args[1]()
            dismiss.assert_not_called()

    def test_plain_escape_dismisses_once_and_only_the_source_window_loses_the_key(self):
        for name, foreground, answer, dismissed in (('source page', 42, 1, 1), ('another window', 777, 73, 1),
                                                    ('the popup: Tk handles it', 99, 73, 0)):
            with self.subTest(name), escape_guard(foreground=foreground) as (key, root, dismiss, user):
                self.assertEqual(key(0x1B), answer)
                check = root.after.call_args.args[1]
                check()
                check()
                self.assertEqual(dismiss.call_args_list, [()] * dismissed)
            user.UnhookWindowsHookEx.assert_called_once_with(100)

# --- from v3_yakala_klavye_test.py ---
UNICODE = 0x1000000  # X11 keysym of a Unicode character: this offset plus its code point

class TypedCharTest(unittest.TestCase):
    def test_lost_letters_and_supplementary_characters(self):
        for char in 'əƏșțȘȚāŵŷýþðÐ😀𐍈𠮷':
            for key in (ord(char), UNICODE + ord(char)):
                self.assertEqual(y._typed_char('?', key, windows=True), char)
                self.assertIsNone(y._typed_char('?', key, windows=False))
        for char in 'ğəaŞıİ':
            self.assertIsNone(y._typed_char(char, 601, windows=True))

    def test_tk_names_controls_and_invalid_codes_are_never_inserted(self):
        for key in (0xFE00, 0xFE51, 0xFE52, 0xFE20, 0xFF08, 0xFF1B, 0xFFAA, 0xFFBE, 0xFFE1, 0xFFFF,
                    None, '??', '601', b'601', 601.0, True, False, -1, -601, -UNICODE - 601, 0x1008FF11, 2**64):
            self.assertIsNone(y._typed_char('?', key, windows=True), key)
        for key in (0xFF08, 0xFE52):  # unambiguous with X11 Unicode offset
            self.assertEqual(y._typed_char('?', key + UNICODE, windows=True), chr(key))
        for code in (*range(0xA1), 0xAD, 0x200B, 0x200E, 0x2028, 0x2029, 0xFEFF, 0xE000, 0xF8FF,
                     0xD800, 0xD83D, 0xDBFF, 0xDC00, 0xDE00, 0xDFFF, 0x110000):
            for key in (code, UNICODE + code):
                self.assertIsNone(y._typed_char('?', key, windows=True), key)

class KeyEntry(pano.Entry):
    def __init__(self, root, **options):
        super().__init__(root, **options)
        self.calls = []
        self.tk = types.SimpleNamespace(call=self.call)

    def call(self, *words):
        self.calls.append(words)
        if words[0] == '::tk::EntryInsert':
            self.insert('insert', words[2])

    def type(self, keys):
        for char, keysym, number in keys:
            event = types.SimpleNamespace(char=char, keysym=keysym, keysym_num=number, keycode=0, state=0)
            if self.handlers['<KeyPress>'](event) != 'break':
                self.insert('insert', char)  # bind Entry <Key> {tk::EntryInsert %W %A}

KEYS = [('?', '??', 601), ('?', '??', 399), (' ', 'space', 32), ('ğ', '??', 287), ('ı', '??', 305), ('?', 'question', 63)]

class PopupKeyTest(pano.ScreenshotFiles, unittest.TestCase):
    popup = pano.PopupWiringTest.popup

    def setUp(self):
        self.make_store('v3-yakala-klavye-')
        self.vault = Path(self.tmp.name) / 'Örnek Beyin'
        self.vault.mkdir()
        pano.Photo.opened = []

    def note(self, **platform):
        context = {'url': 'https://example.com/page'}
        with patch.object(pano, 'Entry', KeyEntry):
            result, root, _ = self.popup('', None, [('type', KEYS), ('look', None), ('key', '<Return>')],
                                         context, **platform)
        self.assertEqual(result['status'], 'yakalandi')
        return y.find_card(self.vault, result['id'])['body'], root

    def test_windows_note_keeps_the_letters_and_the_real_question_mark(self):
        body, root = self.note(windows=True)
        self.assertIn('## Neden\n\nəƏ ğı?', body)
        self.assertEqual(root.seen[0][0], 'əƏ ğı?')
        self.assertIsNone(root.seen[0][2])
        entry = root.entry
        self.assertEqual(entry.calls, [('::tk::CancelRepeat',), ('::tk::EntryInsert', str(entry), 'ə'),
                                       ('::tk::CancelRepeat',), ('::tk::EntryInsert', str(entry), 'Ə')])

    def test_linux_note_is_what_tk_delivered(self):
        body, root = self.note(platform='linux')
        self.assertIn('## Neden\n\n?? ğı?', body)
        self.assertEqual(root.entry.calls, [])

# --- from v3_yakala_live_stream_test.py ---
VIDEO = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'

SKIPPED = '[download] Canli Yayin does not pass filter (!is_live), skipping ..\n'

class Helpers:
    def __init__(self, info):
        self.info, self.calls = info, []

    def answer(self, argv, cwd, env):
        self.calls.append(argv)
        name = Path(argv[0]).name
        if name == 'whisper':
            folder = Path(argv[argv.index('--output_dir') + 1])
            (folder / 'ses.txt').write_text('Yaziya dokulen konusma metni.', encoding='utf-8')
            return 0, '', ''
        if '-J' in argv:
            return (0, json.dumps(self.info), '') if self.info is not None else (1, '', 'ERROR: istek basarisiz')
        if '--sub-langs' in argv:
            return 1, '', ''
        if 'bestaudio/best' in argv:
            live = self.info is None or self.info.get('is_live') or self.info.get('live_status') in ('is_live', 'is_upcoming')
            if live and '--match-filter' in argv:
                return 0, SKIPPED, ''
            template = argv[argv.index('-o') + 1]
            Path(template.replace('%(ext)s', 'm4a')).write_bytes(b'ses')
            return 0, '', ''
        return 1, '', ''

    def downloads(self):
        return [argv for argv in self.calls if 'bestaudio/best' in argv]

    def transcriptions(self):
        return [argv for argv in self.calls if Path(argv[0]).name == 'whisper']

class LiveStreamTest(YakalaCase):
    def process(self, info):
        helpers = Helpers(info)
        card = yakala.find_card(self.vault, yakala.capture(self.vault, url=VIDEO)['id'])
        found = dict(NO_TOOLS, yt_dlp=str(self.root / 'bin' / 'yt-dlp'), whisper=str(self.root / 'bin' / 'whisper'))
        with fake_dns(), patch('urllib.request.getproxies', return_value={}), helper_starts(helpers.answer):
            result = yakala.extract(self.vault, card, found, allow_audio=True, info={})
        return helpers, result

    def assert_refused(self, helpers, result):
        text, method, note = result
        self.assertEqual(helpers.transcriptions(), [], helpers.calls)
        self.assertIsNone(text)
        self.assertIsNone(method)
        self.assertIn('Canli ya da henuz baslamamis yayin; ses indirilmedi.', note or '')

    def test_a_live_or_upcoming_stream_is_not_downloaded(self):
        for live, status in (True, 'is_live'), (False, 'is_upcoming'):
            with self.subTest(status):
                helpers, result = self.process({'id': 'dQw4w9WgXcQ', 'is_live': live, 'live_status': status,
                                                'subtitles': {}, 'automatic_captions': {}})
                self.assertEqual(helpers.downloads(), [], helpers.calls)
                self.assert_refused(helpers, result)

    def test_without_metadata_yt_dlp_itself_skips_a_live_stream(self):
        helpers, result = self.process(None)
        downloads = helpers.downloads()
        self.assertEqual(len(downloads), 1, helpers.calls)
        argv = downloads[0]
        self.assertIn('--match-filter', argv)
        self.assertEqual(argv[argv.index('--match-filter') + 1], '!is_live & live_status!=?is_upcoming')
        self.assertLess(argv.index('--match-filter'), argv.index('--'))
        self.assert_refused(helpers, result)

    def test_an_ordinary_video_without_subtitles_is_still_transcribed(self):
        for live_status in ('not_live', 'was_live', None):
            with self.subTest(live_status=live_status):
                info = {'id': 'dQw4w9WgXcQ', 'subtitles': {}, 'automatic_captions': {}}
                if live_status:
                    info.update(is_live=False, live_status=live_status)
                helpers, (text, method, note) = self.process(info)
                self.assertEqual(len(helpers.downloads()), 1, helpers.calls)
                self.assertEqual(len(helpers.transcriptions()), 1, helpers.calls)
                self.assertEqual(method, 'ses-whisper')
                self.assertIn('Yaziya dokulen konusma metni.', text)
                self.assertNotIn('Canli', note or '')

if __name__ == '__main__':
    unittest.main()
