import contextlib
import ctypes as C
import threading
import types
import unittest
from unittest.mock import Mock, patch

from v3_yakala_window_helpers import read_packet, y

PAGE = 'http://example.com/current'
LINK = 'https://example.org/link'
DOCUMENT = {'value': PAGE, 'name': 'Current page'}
SIGHT = (PAGE, 'Current page', (-60, 0, 800, 600))  # one read of the selected document
TITLE = 'Current page \u2014 Mozilla Firefox'

class TreeModel:
    def __init__(self, nodes=None, point='text', **changes):
        self.nodes = nodes or {
            'root': {'role': 10, 'children': ['toolbar', 'tab']},
            'toolbar': {'role': 42, 'value': 'https://uncommitted.example/'},
            'tab': {'role': 15, 'value': PAGE, 'name': 'Current page', 'children': ['link', 'iframe'],
                    'rect': (-60, 0, 800, 600)},
            'link': {'role': 30, 'value': LINK, 'name': ' A\n link ', 'parent': 'tab', 'rect': (-40, 0, 100, 80)},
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
                          for url in (PAGE, 'https://second.example/', 'about:blank')),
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
        for changed in ({'value': PAGE + '/other'}, {'name': 'Other page'}, {'rect': (-60, 0, 800, 599)}, {'role': 10}):
            model = Firefox162Model()
            model.nodes['stranger'] = dict(model.nodes['tab'], parent='stranger', **changed)
            model.nodes['link']['parent'] = 'stranger'
            with self.subTest(changed=changed):
                self.assertFalse(y._gecko_hover(model, SIGHT, (-10, 20)))

    def test_anything_but_one_visible_safe_link_of_the_document_is_discarded(self):
        link = {'role': 30, 'value': LINK, 'rect': (-40, 0, 100, 80)}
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
                                 dict(DOCUMENT, hover_value=LINK, hover_name='A link'))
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
        self.assertEqual(self.replaced({})['value'], PAGE)  # both still there: nothing tells the two apart
        for state in (0x8000, 0x10000, 0x800):  # tab switched away, hidden, or loading again
            self.assertEqual(self.replaced({}, state=state), {}, state)
        for changed in ({'value': 'https://example.com/elsewhere'}, {'name': 'Elsewhere'}, {'rect': (0, 0, 0, 0)},
                        {'role': 10}):
            self.assertEqual(self.replaced({}, **changed), {}, changed)
        with self.assertRaises(OSError):  # a closed document answers no property: the helper reports no address
            self.replaced({}, state=None)

    def test_address_and_title_come_from_the_same_reads_that_are_compared(self):
        # Between two pages with one title and place, every single address read may see either of them.
        for reads in ((PAGE, 'b', PAGE, 'b', 'b'), (PAGE, 'b', 'b'), ('b', PAGE, PAGE), (PAGE, PAGE, 'b')):
            model = Firefox162Model()
            left, text, seen = list(reads), model.text, []
            def flicker(node, slot):
                if node[0] != 'tab' or slot != 11:
                    return text(node, slot)
                value = left.pop(0) if left else reads[-1]
                seen.append(PAGE if value == PAGE else 'https://b.example/')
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
            model.nodes['tab']['value'] = PAGE
            return root(window)
        with self.installed(model) as (_, _, point), patch.object(model, 'root', side_effect=walk):
            point.side_effect = leave
            self.assertEqual(y._gecko_snapshot(42, 'firefox', [-10, 20]), DOCUMENT)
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
                self.assertEqual(y._gecko_snapshot(42, app)['value'], PAGE)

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
            self.assertEqual(y._gecko_snapshot(42, 'firefox'), DOCUMENT)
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
            with self.subTest(app=app), self.reader(dict(DOCUMENT, hover_value=LINK, hover_name=' A\n link ')) as read, \
                    patch.object(y, '_win_foreground', return_value=42), patch.object(y, '_win_title', return_value=context['pencere']):
                result = y.windows_enrich(context, cancel)
            self.assertEqual({key: result[key] for key in ('url', 'url_imlec', 'baslik', 'baslik_imlec', 'url_yontem')},
                             dict(url=PAGE, url_imlec=LINK, baslik='Current page', baslik_imlec='A link',
                                  url_yontem='windows-msaa-' + method))
            read.assert_called_once()
            self.assertEqual(read.call_args.args[0], 'opera' if app == 'opera' else 'browser_document')
            self.assertEqual(read.call_args.args[1]['at'], [-10, 20])
            self.assertIs(read.call_args.args[3], cancel)
            self.assertEqual(context, given)

    def test_failed_snapshot_or_late_tab_switch_leaves_no_link_in_the_context(self):
        stale = {'url': PAGE, 'url_imlec': LINK, 'baslik': 'Old', 'baslik_imlec': 'Old link', 'url_alinti': LINK + '/quote'}
        for app in ('firefox', 'opera'):
            context = {'hwnd': 42, 'uygulama': app, 'pencere': 'Current page'}
            for given, result in ((dict(context, **stale), {'error': 'timeout'}), (context, dict(DOCUMENT, hover_value=LINK))):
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
        for text, doc in ((shown, PAGE), ('example.com', 'http://example.com/'),
                          ('example.com:8080/a', 'http://www.example.com:8080/a'),
                          ('youtube.com/watch?v=QTb6NxSSrM4', 'https://www.youtube.com/watch?v=QTb6NxSSrM4')):
            self.assertEqual(self.committed(text, text, document={'value': doc})[0], doc)
        for doc in (shown, 'http://127.0.0.1/', PAGE + '?q=1', 'https://www.example.com/different',
                    'https://www.www.example.com/current', 'https://m.example.com/current',
                    'https://wwwexample.com/current', 'https://www.other.example/current'):
            self.assertIsNone(self.committed(shown, shown, document={'value': doc})[0], doc)

    def test_focus_address_or_window_change_after_the_read_discards_the_url(self):
        shown = 'example.com/current'
        for second in (None, 'example.com/other'):
            self.assertIsNone(self.committed(shown, second, document=DOCUMENT)[0], second)
        for value in (PAGE, shown):
            self.assertIsNone(self.committed(value, value, document=DOCUMENT, foreground=(42, 0))[0], value)

class NativeDocumentTest(unittest.TestCase):
    def test_reader_preserves_point_and_rechecks_yandex_identity(self):
        point = [-10, 20]
        with patch.object(y, '_process_packet', return_value=DOCUMENT) as run:
            self.assertEqual(y._windows_document_snapshot(42, 'browser', point), DOCUMENT)
            argv, request, timeout, _ = run.call_args.args
            self.assertEqual((argv[-2:], request, timeout),
                             (['_win-read', 'browser_document'], dict(hwnd=42, app='browser', at=point), y.OPERA_TIMEOUT))
        with patch.object(y, '_win_document_identity', side_effect=[1, 1, 1, 2]), \
                patch.object(y, '_opera_snapshot', return_value=DOCUMENT):
            self.assertEqual(y._document_browser_snapshot(42, 'browser', point), DOCUMENT)
            self.assertEqual(y._document_browser_snapshot(42, 'browser', point), {})

    def test_msaa_negative_child_and_owned_results(self):
        ole, auto, access = Mock(), Mock(), Mock()
        ole.CoInitializeEx.return_value = 0
        text = C.create_unicode_buffer(PAGE)
        auto.SysStringLen.return_value = len(PAGE)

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
            self.assertEqual(api.text(doc, 11), PAGE)
            self.assertEqual(api.rectangle(link), (-40, 0, 100, 80))
            api.close()
        self.assertCountEqual(released, [1, 2, 2, 2, 1001, 1])
        auto.SysFreeString.assert_called_once()
        ole.CoUninitialize.assert_called_once()
