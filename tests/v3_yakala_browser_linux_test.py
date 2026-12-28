import ctypes as C
import os
import unittest
from unittest.mock import Mock, patch

from v3_yakala_window_helpers import read_packet, y

PAGE = 'https://example.com/page'
LINK = 'https://example.com/target'
FRAME_RECT = (10, 20, 800, 600)
DOC_RECT = (10, 100, 800, 520)
POINT = (70, 150)
IDENTITY = (210, '/opt/firefox/firefox', 12345, 1, 90)
FRONT = (52, IDENTITY, FRAME_RECT)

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
            4: node(95, [5], 3, document=True, uri=PAGE, name='Example', hit=5),
            5: node(88, [6], 4, link=LINK, name='Target', hit=6, rect=(40, 120, 120, 50)),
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
        self.x11.foreground.return_value = FRONT
        self.x11.pointer.return_value = POINT

    def read(self):
        with patch.object(y, '_linux_x11_session', return_value=True), \
                patch.object(y, '_LinuxAtspi', return_value=self.api), \
                patch.object(y, '_LinuxX11', return_value=self.x11):
            return y._linux_browser_snapshot()

    def assert_page_only(self):
        result = self.read()
        self.assertEqual(result['url'], PAGE)
        self.assertNotIn('url_imlec', result)

    def test_firefox_and_chrome_read_the_committed_page_and_link(self):
        for exe, app, attribute in (('/opt/firefox/firefox', 'Mozilla Firefox', 'DocURL'),
                                    ('/opt/google/chrome/chrome', 'Google Chrome', 'URI')):
            self.api = FakeAtspi()
            self.x11.foreground.return_value = (52, (210, exe, 12345, 1, 90), FRAME_RECT)
            self.assertEqual(self.read(), {'uygulama': app, 'url': PAGE, 'baslik': 'Example',
                                          'url_yontem': 'linux-atspi-x11', 'url_imlec': LINK, 'baslik_imlec': 'Target'})
            self.assertIn(('uri', 4, attribute), self.api.reads)
            self.assertTrue(self.api.closed)

    def test_second_visible_pane_is_ambiguous_even_if_invalid_busy_stale_or_unreadable(self):
        for options in ({'uri': PAGE}, {'uri': 'about:blank'}, {'uri': ''}, {'uri': 'http://127.0.0.1/'}, {'document': False},
                        {'states': {25, 30, 3}}, {'states': {25, 30, 27}}, {'states': {6}}):
            with self.subTest(**options):
                self.api = FakeAtspi()
                self.api.nodes[3]['children'].append(7)
                self.api.nodes[7] = node(95, [], 3, **{'document': True, 'uri': PAGE, **options})
                self.assertEqual(self.read(), {})

    def test_hidden_tab_and_iframe_are_not_read_as_the_active_page(self):
        for change, expected in (({}, PAGE), ({'uri': 'about:blank'}, None), ({'document': False}, None)):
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
        for answers in ([FRONT, other], [FRONT, FRONT, other], [FRONT, FRONT, reused_pid], [FRONT, FRONT, resized]):
            with self.subTest(answers=answers):
                self.x11.foreground.side_effect = answers
                self.assertEqual(self.read(), {})

    def test_pointer_moves_or_is_over_another_window_keeps_page_only(self):
        with patch.object(self.api, 'uri', side_effect=[PAGE, PAGE + '/next']):
            self.assertEqual(self.read(), {})
        with patch.object(self.api, 'link', side_effect=[LINK, LINK + '/next']):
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
    value = {'uygulama': 'Mozilla Firefox', 'url': PAGE, 'url_yontem': 'linux-atspi-x11',
             'url_imlec': LINK, 'baslik': '  Test\n title ', 'baslik_imlec': 'Target'}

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
            self.assertEqual(result['url'], PAGE)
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
            self.assertEqual(api.foreground(), FRONT)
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
