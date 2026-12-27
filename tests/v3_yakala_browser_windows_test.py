"""Windows browser readers: which address the page in front really has, and which link is under the pointer.

Noninteractive MSAA, UI Automation and Win32 models. No browser, profile, clipboard or desktop is touched.
"""
import contextlib
import ctypes as C
import io
import json
import os
from pathlib import Path
import sys
import threading
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as y

PAGE = 'http://example.com/current'
LINK = 'https://example.org/link'
DOCUMENT = {'value': PAGE, 'name': 'Current page'}
SIGHT = (PAGE, 'Current page', (-60, 0, 800, 600))  # one read of the selected document
TITLE = 'Current page \u2014 Mozilla Firefox'


@contextlib.contextmanager
def reader(result, hung=0, **options):
    """A responding browser window whose isolated reader process answers `result`."""
    user = types.SimpleNamespace(IsHungAppWindow=Mock(return_value=hung))
    with patch.object(C, 'windll', types.SimpleNamespace(user32=user), create=True), \
            patch.object(y, '_windows_read', return_value=result, **options) as read:
        yield read


class TreeModel:
    def __init__(self, nodes=None, point='text'):
        self.nodes = nodes or {
            'root': {'role': 10, 'children': ['toolbar', 'tab']},
            'toolbar': {'role': 42, 'value': 'https://uncommitted.example/'},
            'tab': {'role': 15, 'value': PAGE, 'name': 'Current page', 'children': ['link', 'iframe'],
                    'rect': (-60, 0, 800, 600)},
            'link': {'role': 30, 'value': LINK, 'name': ' A\n link ', 'parent': 'tab', 'rect': (-40, 0, 100, 80)},
            'text': {'role': 42, 'parent': 'link'},
            'iframe': {'role': 15, 'value': 'https://iframe.example/', 'parent': 'tab'},
        }
        self.point = point
        self.visited, self.reads = [], []
        self.close = Mock()

    def identity(self, node):
        return node

    def root(self, window):
        return 'root'

    def integer(self, node, slot):
        value = self.nodes[node].get('role' if slot == 13 else 'state', 0)
        if value is None:
            raise OSError('missing property')
        return value

    def text(self, node, slot):
        self.reads.append((node, slot))
        return self.nodes[node].get('value' if slot == 11 else 'name', '')

    def children(self, node, remaining):
        self.visited.append(node)
        children = self.nodes[node].get('children', [])
        if len(children) > remaining:
            raise ValueError('limit')
        return children

    def at_point(self, at):
        return self.point

    def parent(self, node):
        return self.nodes[node]['parent']

    def rectangle(self, node):
        return self.nodes[node].get('rect', (0, 0, 0, 0))


class Firefox162Model(TreeModel):
    """Every walk, hit test and parent call hands out a new object: (node, serial), never the same identity (#1667)."""
    def __init__(self, nodes=None, point='text'):
        super().__init__(nodes, point)
        self.serial = 0

    def fresh(self, name):
        self.serial += 1
        return name, self.serial

    def root(self, window):
        return self.fresh('root')

    def integer(self, node, slot):
        return super().integer(node[0], slot)

    def text(self, node, slot):
        return super().text(node[0], slot)

    def children(self, node, remaining):
        return [self.fresh(child) for child in super().children(node[0], remaining)]

    def at_point(self, at):
        return self.fresh(self.point)

    def parent(self, node):
        return self.fresh(super().parent(node[0]))

    def rectangle(self, node):
        return super().rectangle(node[0])


class GeckoDocumentTest(unittest.TestCase):
    def test_native_chrome_shell_application_role_is_traversed_without_reading_its_url(self):
        model = TreeModel()
        model.nodes['root'].update(role=14, value='chrome://browser/content/browser.xhtml')
        self.assertEqual(y._gecko_document(model, 'root'), ('tab', SIGHT))
        self.assertNotIn(('root', 11), model.reads)

    def test_committed_document_ignores_address_drafts_and_never_enters_iframes(self):
        model = TreeModel()
        self.assertEqual(y._gecko_document(model, 'root'), ('tab', SIGHT))
        self.assertNotIn('tab', model.visited)
        self.assertNotIn('iframe', model.visited)
        self.assertNotIn(('toolbar', 11), model.reads)

    def test_two_visible_documents_are_ambiguous_even_with_the_same_url(self):
        for second_url in (PAGE, 'https://second.example/', 'about:blank'):
            model = TreeModel()
            model.nodes['other'] = {'role': 15, 'value': second_url}
            model.nodes['root']['children'].append('other')
            with self.subTest(second_url=second_url):
                self.assertIsNone(y._gecko_document(model, 'root'))

    def test_invisible_and_offscreen_tab_subtrees_are_pruned(self):
        for state in (0x8000, 0x10000, 0x18000):
            model = TreeModel()
            model.nodes['hidden'] = {'role': 10, 'state': state, 'children': ['iframe']}
            model.nodes['root']['children'].append('hidden')
            with self.subTest(state=state):
                self.assertEqual(y._gecko_document(model, 'root'), ('tab', SIGHT))
                self.assertNotIn('hidden', model.visited)

    def test_busy_or_internal_document_is_not_replaced_with_an_iframe(self):
        for options in ({'state': 0x800}, {'value': 'about:blank'}, {'value': 'file:///private'},
                        {'value': 'example.com/'}, {'value': 'https://user:pass@example.com/'},
                        {'value': 'http://127.0.0.1/'}, {'value': 'https://[broken/'},
                        {'value': 'https://example.org/path\x00hidden'}):
            model = TreeModel()
            model.nodes['tab'].update(options)
            with self.subTest(options=options):
                self.assertIsNone(y._gecko_document(model, 'root'))
                self.assertNotIn('tab', model.visited)

    def test_missing_state_fails_instead_of_assuming_visibility(self):
        model = TreeModel()
        model.nodes['tab']['state'] = None
        with self.assertRaises(OSError):
            y._gecko_document(model, 'root')

    def test_ui_tree_cycle_is_rejected(self):
        model = TreeModel()
        model.nodes['root']['children'].append('root')
        self.assertIsNone(y._gecko_document(model, 'root'))

    def test_ui_tree_count_cannot_be_truncated_to_first_document(self):
        model = TreeModel()
        with self.assertRaises(ValueError):
            y._gecko_document(model, 'root', limit=2)

    def test_deep_tree_fails_at_limit(self):
        nodes = {str(i): {'role': 10, 'children': [str(i + 1)]} for i in range(40)}
        nodes['40'] = {'role': 15, 'value': PAGE}
        self.assertIsNone(y._gecko_document(TreeModel(nodes), '0'))

    def test_no_web_document_yields_nothing(self):
        model = TreeModel()
        model.nodes['root']['children'] = ['toolbar']
        self.assertIsNone(y._gecko_document(model, 'root'))


class GeckoHoverTest(unittest.TestCase):
    def test_hit_text_reaches_one_link_inside_selected_document(self):
        self.assertEqual(y._gecko_hover(TreeModel(), SIGHT, (-10, 20)),
                         {'value': LINK, 'name': 'A link', '_place': (-40, 0, 100, 80)})

    def test_link_is_found_when_every_node_is_a_new_com_object(self):
        model = Firefox162Model()
        self.assertEqual(y._gecko_hover(model, SIGHT, (-10, 20))['value'], LINK)
        self.assertEqual(y._gecko_hover(model, SIGHT, (-10, 20)), y._gecko_hover(model, SIGHT, (-10, 20)))

    def test_ancestor_document_must_match_the_selected_one_in_address_name_and_place(self):
        for changed in ({'value': PAGE + '/other'}, {'name': 'Other page'}, {'rect': (-60, 0, 800, 599)}, {'role': 10}):
            model = Firefox162Model()
            model.nodes['stranger'] = dict(model.nodes['tab'], parent='stranger', **changed)
            model.nodes['link']['parent'] = 'stranger'
            with self.subTest(changed=changed):
                self.assertFalse(y._gecko_hover(model, SIGHT, (-10, 20)))

    def test_iframe_link_may_be_hovered_but_cannot_replace_top_level_document(self):
        model = TreeModel()
        model.nodes['link']['parent'] = 'iframe'
        self.assertEqual(y._gecko_hover(model, SIGHT, (-10, 20))['value'], LINK)
        self.assertEqual(y._gecko_document(model, 'root')[1], SIGHT)

    def test_foreign_document_or_browser_toolbar_cannot_supply_hover_link(self):
        for point in ('toolbar', 'foreign'):
            model = TreeModel(point=point)
            model.nodes['foreign'] = {'role': 30, 'value': LINK, 'rect': (-40, 0, 100, 80), 'parent': 'foreign'}
            model.nodes['toolbar']['parent'] = 'toolbar'
            with self.subTest(point=point):
                self.assertFalse(y._gecko_hover(model, SIGHT, (-10, 20)))

    def test_no_point_does_not_query_global_accessibility(self):
        model = TreeModel()
        with patch.object(model, 'at_point') as hit:
            self.assertFalse(y._gecko_hover(model, SIGHT, None))
        hit.assert_not_called()

    def test_link_must_be_visible_complete_and_under_the_physical_point(self):
        for changed in ({'state': 0x8000}, {'state': 0x10000},
                        {'rect': (0, 0, 10, 10)}, {'rect': (-40, 0, 0, 80)}, {'rect': (-40, 0, 100, 0)},
                        {'rect': (-40, 0, 30, 80)},
                        {'value': 'example.org/link'}, {'value': 'javascript:alert(1)'},  # no scheme is invented
                        {'value': 'http://192.168.0.1/'}, {'value': 'https://a:b@example.org/'}):
            model = TreeModel()
            model.nodes['link'].update(changed)
            with self.subTest(changed=changed):
                self.assertFalse(y._gecko_hover(model, SIGHT, (-10, 20)))

    def test_busy_link_or_iframe_ancestor_cannot_supply_hover(self):
        for busy in ('link', 'iframe'):
            model = TreeModel()
            model.nodes['link']['parent'] = 'iframe'
            model.nodes[busy]['state'] = 0x800
            with self.subTest(busy=busy):
                self.assertFalse(y._gecko_hover(model, SIGHT, (-10, 20)))

    def test_multiple_link_ancestors_are_ambiguous_even_with_same_value(self):
        model = TreeModel()
        model.nodes['outer'] = dict(model.nodes['link'])
        model.nodes['link']['parent'] = 'outer'
        self.assertFalse(y._gecko_hover(model, SIGHT, (-10, 20)))

    def test_hit_on_plain_document_keeps_only_page(self):
        self.assertFalse(y._gecko_hover(TreeModel(point='tab'), SIGHT, (-10, 20)))

    def test_parent_walk_has_finite_budget(self):
        for depth, reached in ((63, True), (64, False)):  # the document itself is one of the 64 steps
            nodes = {str(i): {'role': 10, 'parent': str(i + 1)} for i in range(depth)}
            nodes['0'].update(role=30, value=LINK, rect=(0, 0, 10, 10))
            nodes[str(depth)] = {'role': 15, 'value': PAGE, 'rect': (0, 0, 800, 600)}
            for model in (TreeModel(nodes, point='0'), Firefox162Model(nodes, point='0')):
                with self.subTest(depth=depth, model=type(model).__name__):
                    self.assertEqual(bool(y._gecko_hover(model, (PAGE, '', (0, 0, 800, 600)), (1, 1))), reached)


class GeckoSnapshotTest(unittest.TestCase):
    @contextlib.contextmanager
    def installed(self, model=None, title=TITLE):
        model = model or TreeModel()
        with patch.object(y, '_WindowsMSAA', return_value=model), \
                patch.object(y, '_win_document_identity', return_value=(42, 100, 'MozillaWindowClass', 'firefox')) as identity, \
                patch.object(y, '_win_title', return_value=title), \
                patch.object(y, '_win_pointer_in_window', return_value=(-10, 20)) as point:
            yield model, identity, point

    def test_page_and_hover_are_collected_in_same_owned_snapshot(self):
        with self.installed() as (model, identity, point):
            result = y._gecko_snapshot(42, 'firefox', [-10, 20])
        self.assertEqual(result, dict(DOCUMENT, hover_value=LINK, hover_name='A link'))
        self.assertEqual(identity.call_count, 2)
        self.assertEqual(point.call_count, 2)
        model.close.assert_called_once()

    def test_foreground_identity_change_discards_all_urls(self):
        with self.installed() as (model, identity, _):
            identity.side_effect = [(42, 100), (42, 101)]
            self.assertFalse(y._gecko_snapshot(42, 'firefox'))
        model.close.assert_called_once()

    def test_page_and_hover_are_read_when_firefox_returns_a_new_com_object_per_walk(self):
        with self.installed(Firefox162Model()) as (model, _, _):
            self.assertNotEqual(model.identity(model.root(42)), model.identity(model.root(42)))
            self.assertEqual(y._gecko_snapshot(42, 'firefox', [-10, 20]),
                             dict(DOCUMENT, hover_value=LINK, hover_name='A link'))
        model.close.assert_called_once()

    def replaced(self, node, **changed):
        """The snapshot when the selected document becomes `node` between the two walks."""
        model = Firefox162Model()
        model.nodes['next'] = dict(model.nodes['tab'], **node)
        walk, walks = y._gecko_document, []

        def navigate(provider, root):
            if walks:
                model.nodes['tab'].update(changed)
                model.nodes['root']['children'] = ['toolbar', 'next']
            walks.append(root)
            return walk(provider, root)
        with self.installed(model), patch.object(y, '_gecko_document', side_effect=navigate):
            result = y._gecko_snapshot(42, 'firefox')
        self.assertEqual(len(walks), 2)
        model.close.assert_called_once()
        return result

    def test_another_document_between_the_reads_is_rejected(self):
        for node in ({'value': PAGE + '/next'}, {'name': 'New title'}, {'rect': (-60, 40, 800, 560)},
                     {'rect': (0, 0, 0, 0)}, {'state': 0x800}):
            with self.subTest(node=node):
                self.assertEqual(self.replaced(node), {})

    def test_same_address_title_and_place_is_rejected_once_the_first_document_is_left(self):
        self.assertEqual(self.replaced({})['value'], PAGE)  # both still there: nothing tells the two apart
        for state in (0x8000, 0x10000, 0x800):  # tab switched away, hidden, or loading again
            with self.subTest(state=state):
                self.assertEqual(self.replaced({}, state=state), {})
        for changed in ({'value': 'https://example.com/elsewhere'}, {'name': 'Elsewhere'}, {'rect': (0, 0, 0, 0)},
                        {'role': 10}):
            with self.subTest(changed=changed):
                self.assertEqual(self.replaced({}, **changed), {})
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
                self.assertEqual(y._gecko_snapshot(42, 'firefox'), {})
                self.assertEqual(len(set(seen)), 2)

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
            model = TreeModel()
            model.nodes['tab']['rect'] = rect
            with self.subTest(rect=rect), self.installed(model):
                self.assertEqual(y._gecko_snapshot(42, 'firefox'), {})

    def test_document_change_or_disappearance_is_rejected(self):
        for changed in ((PAGE + '/next', *SIGHT[1:]), (PAGE, 'New title', SIGHT[2]),
                        (*SIGHT[:2], (0, 0, 800, 600)), None):
            second = changed and ('tab', changed)
            with self.subTest(changed=changed), self.installed(), \
                    patch.object(y, '_gecko_document', side_effect=[('tab', SIGHT), second]):
                self.assertFalse(y._gecko_snapshot(42, 'firefox'))

    def test_changed_hover_keeps_only_stable_document(self):
        with self.installed(), patch.object(y, '_gecko_hover', side_effect=[{'value': LINK, 'name': 'A'}, {}]):
            self.assertEqual(y._gecko_snapshot(42, 'firefox'), DOCUMENT)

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

    def test_pointer_ownership_change_discards_hover(self):
        with self.installed() as (_, _, point):
            point.side_effect = [(-10, 20), None]
            self.assertEqual(y._gecko_snapshot(42, 'firefox'), DOCUMENT)

    def test_hit_test_failure_preserves_stable_document_and_closes_provider(self):
        with self.installed() as (model, _, _), patch.object(y, '_gecko_hover', side_effect=OSError('provider')):
            self.assertEqual(y._gecko_snapshot(42, 'firefox'), DOCUMENT)
        model.close.assert_called_once()

    def test_provider_closed_even_when_document_enumeration_fails(self):
        with self.installed() as (model, _, _), patch.object(y, '_gecko_document', side_effect=OSError('provider')):
            with self.assertRaises(OSError):
                y._gecko_snapshot(42, 'firefox')
        model.close.assert_called_once()


class NativeMSAAModel:
    """The actual ctypes adapter runs against modeled SDK exports and COM slots."""
    def __init__(self, init=0):
        self.buffers, self.freed, self.released, self.variants, self.qi = {}, [], [], [], []
        self.child_values = [(9, 1002), (3, -7)]
        self.child_count, self.obtained, self.child_hr = 2, 2, 0
        self.root_hr, self.fail_slot, self.integer_vt = 0, None, 3
        self.point_child, self.point_vt = -7, 3
        self.ole = types.SimpleNamespace(CoInitializeEx=Mock(return_value=init), CoUninitialize=Mock())
        self.auto = types.SimpleNamespace(VariantClear=Mock(side_effect=self.clear), SysFreeString=Mock(side_effect=self.free),
                                         SysStringLen=Mock(side_effect=lambda p: self.buffers[p.value][1]))
        self.access = types.SimpleNamespace(AccessibleObjectFromWindow=Mock(side_effect=self.root),
                                           AccessibleChildren=Mock(side_effect=self.children),
                                           AccessibleObjectFromPoint=Mock(side_effect=self.at_point))

    def root(self, window, ident, iid, pointer):
        assert window == 42 and ident == 0xfffffffc
        pointer._obj.value = 1
        return self.root_hr

    def children(self, obj, start, count, values, obtained):
        for value, (vt, pointer) in zip(values, self.child_values):
            value.vt, value.v1 = vt, pointer & 0xffffffff
        obtained._obj.value = self.obtained
        return self.child_hr

    def at_point(self, point, obj, child):
        assert (point.x, point.y) == (-10, 20)
        obj._obj.value = 2
        child._obj.vt, child._obj.v1 = self.point_vt, self.point_child & 0xffffffff
        return 0

    def clear(self, value):
        value = value._obj
        self.variants.append((value.vt, value.v1))
        value.vt, value.v1 = 0, None
        return 0

    def free(self, pointer):
        self.freed.append(pointer.value)

    def call(self, obj, slot, *args, **kwargs):
        pointer = obj.value
        if slot == 2:
            assert kwargs['restype'] is C.c_uint32
            self.released.append(pointer)
            return 0
        if slot == 0:
            iid = args[0]._obj
            unknown = iid.a == 0
            self.qi.append((pointer, unknown))
            args[-1]._obj.value = (pointer % 1000) + (2000 if unknown else 0)
        elif slot == 8:
            assert C.sizeof(kwargs['argtypes'][0]._type_) == 4
            args[-1]._obj.value = self.child_count
        elif slot in (13, 14):
            args[-1]._obj.vt = self.integer_vt
            args[-1]._obj.v1 = 15 if slot == 13 else 0
        elif slot in (10, 11):
            text = PAGE if slot == 11 else 'Current page'
            buffer = C.create_unicode_buffer(text)
            address = C.addressof(buffer)
            self.buffers[address] = (buffer, len(text))
            args[-1]._obj.value = address
        elif slot == 7:
            args[-1]._obj.value = 1001
        elif slot == 22:
            for pointer, value in zip(args, (-40, 0, 100, 80)):
                pointer._obj.value = value
            self.assert_location_child = args[-1].v1
            assert all(C.sizeof(t._type_) == 4 for t in kwargs['argtypes'][:4])
        else:
            raise AssertionError(slot)
        if self.fail_slot == slot:
            raise OSError('partial output')
        return 0

    @contextlib.contextmanager
    def installed(self):
        libraries = {'ole32': self.ole, 'oleaut32': self.auto, 'oleacc': self.access}
        with patch.object(C, 'WinDLL', side_effect=libraries.__getitem__, create=True), \
                patch.object(y, '_com_call', side_effect=self.call):
            yield self

    @contextlib.contextmanager
    def provider(self):
        with self.installed():
            provider = y._WindowsMSAA()
            try:
                yield provider
            finally:
                provider.close()


class NativeMSAATest(unittest.TestCase):
    def test_abi_guid_variant_and_point_match_windows_layout(self):
        T = y._win_msaa_types()
        self.assertEqual(C.sizeof(T.GUID), 16)
        self.assertEqual(C.sizeof(T.POINT), 8)
        self.assertEqual(C.sizeof(T.LONG), 4)
        self.assertEqual(T.VARIANT.v1.offset, 8)
        self.assertEqual(C.sizeof(T.VARIANT), 8 + 2 * C.sizeof(C.c_void_p))
        self.assertEqual(C.alignment(T.VARIANT), C.alignment(C.c_uint64))
        for pointer, expected in ((C.c_uint32, 16), (C.c_uint64, 24)):
            variant = y._win_msaa_types(pointer).VARIANT
            self.assertEqual(C.sizeof(variant), expected)
            self.assertEqual(C.alignment(variant), C.alignment(C.c_uint64))
            self.assertEqual(variant.v1.offset, 8)

    def test_partial_accessible_object_output_is_released_on_failure(self):
        model = NativeMSAAModel()
        model.root_hr = -1
        with model.provider() as provider, self.assertRaises(OSError):
            provider.root(42)
        self.assertEqual(model.released, [1])
        model.ole.CoUninitialize.assert_called_once()

    def test_com_init_failure_never_uninitializes_or_acquires(self):
        model = NativeMSAAModel(init=-1)
        with model.installed(), self.assertRaises(OSError):
            y._WindowsMSAA()
        model.ole.CoUninitialize.assert_not_called()
        model.access.AccessibleObjectFromWindow.assert_not_called()

    def test_s_false_init_is_balanced_and_close_is_idempotent(self):
        model = NativeMSAAModel(init=1)
        with model.installed():
            provider = y._WindowsMSAA()
            provider.close()
            provider.close()
        model.ole.CoUninitialize.assert_called_once()

    def test_children_dispatch_requires_query_interface_and_balanced_variant_clear(self):
        model = NativeMSAAModel()
        with model.provider() as provider:
            children = provider.children(provider.root(42), 20)
            self.assertEqual([(p.value, child) for p, child in children], [(2, 0), (1, -7)])
            self.assertEqual(provider.identity(children[0]), (2002, 0))
        self.assertEqual(model.qi, [(1002, False), (2, True)])
        self.assertIn((9, 1002), model.variants)
        self.assertEqual(model.released, [2002, 2, 1])

    def test_partial_children_enumeration_releases_every_output_and_returns_no_prefix(self):
        for hr, obtained in ((1, 1), (0, 1), (-1, 2), (0, 3)):
            model = NativeMSAAModel()
            model.child_hr, model.obtained = hr, obtained
            with self.subTest(hr=hr, obtained=obtained), model.provider() as provider, self.assertRaises(OSError):
                provider.children(provider.root(42), 20)
            self.assertIn((9, 1002), model.variants)
            self.assertEqual(len(model.variants), 2)
            self.assertEqual(model.qi, [])

    def test_child_count_limit_rejects_before_allocation_or_enumeration(self):
        for count in (-1, 513):
            model = NativeMSAAModel()
            model.child_count = count
            with self.subTest(count=count), model.provider() as provider, self.assertRaises(ValueError):
                provider.children(provider.root(42), 512)
            model.access.AccessibleChildren.assert_not_called()

    def test_failed_dispatch_query_cleans_up_its_partial_reference_and_all_variants(self):
        model = NativeMSAAModel()
        model.fail_slot = 0
        with model.provider() as provider, self.assertRaises(OSError):
            provider.children(provider.root(42), 20)
        self.assertEqual(model.released, [2, 1])
        self.assertEqual(len(model.variants), 2)

    def test_simple_child_never_enumerates_parent_as_its_children(self):
        model = NativeMSAAModel()
        with model.provider() as provider:
            self.assertEqual(provider.children((C.c_void_p(1), -7), 20), [])
        model.access.AccessibleChildren.assert_not_called()

    def test_integer_and_bstr_cleanup_after_partial_property_failure(self):
        for slot in (13, 14, 10, 11):
            model = NativeMSAAModel()
            model.fail_slot = slot
            with self.subTest(slot=slot), model.provider() as provider, self.assertRaises(OSError):
                (provider.integer if slot in (13, 14) else provider.text)((C.c_void_p(1), 0), slot)
            if slot in (13, 14):
                self.assertEqual(len(model.variants), 1)
            else:
                self.assertEqual(model.freed, list(model.buffers))

    def test_wrong_variant_tag_is_not_interpreted_as_integer(self):
        model = NativeMSAAModel()
        model.integer_vt = 11
        with model.provider() as provider, self.assertRaises(OSError):
            provider.integer((C.c_void_p(1), 0), 13)
        self.assertEqual(len(model.variants), 1)

    def test_bstr_length_is_bounded_before_copying(self):
        model = NativeMSAAModel()
        model.auto.SysStringLen.side_effect = None
        model.auto.SysStringLen.return_value = 32769
        with model.provider() as provider, self.assertRaises(ValueError):
            provider.text((C.c_void_p(1), 0), 11)
        self.assertEqual(model.freed, list(model.buffers))

    def test_point_and_parent_preserve_negative_child_ids_without_unsafe_cast(self):
        model = NativeMSAAModel()
        with model.provider() as provider:
            node = provider.at_point((-10, 20))
            self.assertEqual((node[0].value, node[1]), (2, -7))
            parent = provider.parent(node)
            self.assertEqual((parent[0].value, parent[1]), (2, 0))
            next_parent = provider.parent(parent)
            self.assertEqual((next_parent[0].value, next_parent[1]), (1, 0))
            self.assertEqual(provider.rectangle(node), (-40, 0, 100, 80))
        self.assertEqual(model.assert_location_child, (-7) & 0xffffffff)
        self.assertEqual(model.released, [1, 1001, 2])


class IdentityModel:
    def __init__(self, path=r'C:\Program Files\Mozilla Firefox\firefox.exe', name='MozillaWindowClass'):
        self.path, self.name = path, name
        self.user = types.SimpleNamespace(GetForegroundWindow=Mock(return_value=42), IsWindow=Mock(return_value=1),
                                         IsHungAppWindow=Mock(return_value=0), GetClassNameW=Mock(side_effect=self.class_name),
                                         GetWindowThreadProcessId=Mock(side_effect=self.pid))
        self.kernel = types.SimpleNamespace(OpenProcess=Mock(return_value=555), QueryFullProcessImageNameW=Mock(side_effect=self.image),
                                           CloseHandle=Mock(return_value=1))

    def class_name(self, window, buffer, size):
        buffer.value = self.name
        return len(self.name)

    def pid(self, window, pointer):
        pointer._obj.value = 100
        return 10

    def image(self, process, flags, buffer, size):
        buffer.value = self.path
        return 1

    @contextlib.contextmanager
    def installed(self):
        with patch.object(C, 'WinDLL', side_effect={'user32': self.user, 'kernel32': self.kernel}.__getitem__, create=True):
            yield self


class DocumentIdentityTest(unittest.TestCase):
    def test_exact_firefox_and_zen_processes_require_mozilla_window_class(self):
        for app in ('firefox', 'zen'):
            model = IdentityModel(path='C:\\Apps\\' + app + '.exe')
            with self.subTest(app=app), model.installed():
                self.assertEqual(y._win_document_identity(42, app), (42, 100, 'MozillaWindowClass', model.path.lower()))
            model.kernel.CloseHandle.assert_called_once_with(555)

    def test_unknown_process_prefix_and_non_mozilla_window_are_rejected(self):
        for path, name in ((r'C:\Apps\notfirefox.exe', 'MozillaWindowClass'),
                           (r'C:\Apps\firefox-test.exe', 'MozillaWindowClass'),
                           (r'C:\Apps\firefox.exe', 'MozillaWindowClass2')):
            model = IdentityModel(path, name)
            with self.subTest(path=path, name=name), model.installed():
                self.assertIsNone(y._win_document_identity(42, 'firefox'))

    def test_yandex_generic_binary_requires_official_product_path(self):
        for path, expected in ((r'C:\Users\Name\AppData\Local\Yandex\YandexBrowser\Application\browser.exe', True),
                               (r'C:\Program Files\YandexBrowser\Application\browser.exe', True),
                               (r'C:\Another App\browser.exe', False),
                               (r'C:\YandexBrowser2\Application\browser.exe', False),
                               (r'C:\YandexBrowser\Application\notbrowser.exe', False)):
            model = IdentityModel(path, 'Chrome_WidgetWin_1')
            with self.subTest(path=path), model.installed():
                self.assertEqual(bool(y._win_document_identity(42, 'browser')), expected)

    def test_live_pid_lookup_foreground_and_hung_window_gates(self):
        for method, value in (('GetForegroundWindow', 99), ('IsWindow', 0), ('IsHungAppWindow', 1),
                              ('GetWindowThreadProcessId', 0)):
            model = IdentityModel()
            method_mock = getattr(model.user, method)
            method_mock.side_effect, method_mock.return_value = None, value
            with self.subTest(method=method), model.installed():
                self.assertIsNone(y._win_document_identity(42, 'firefox'))
            model.kernel.OpenProcess.assert_not_called()

    def test_foreground_switch_during_identity_read_is_rejected_and_handle_closed(self):
        model = IdentityModel()
        model.user.GetForegroundWindow.side_effect = [42, 99]
        with model.installed():
            self.assertIsNone(y._win_document_identity(42, 'firefox'))
        model.kernel.CloseHandle.assert_called_once_with(555)

    def test_process_access_denied_is_no_url(self):
        model = IdentityModel()
        model.kernel.OpenProcess.return_value = 0
        with model.installed():
            self.assertIsNone(y._win_document_identity(42, 'firefox'))
        model.kernel.QueryFullProcessImageNameW.assert_not_called()

    def test_physical_point_is_bound_to_browser_root(self):
        user = types.SimpleNamespace(GetPhysicalCursorPos=Mock(), WindowFromPhysicalPoint=Mock(return_value=55),
                                     GetAncestor=Mock(return_value=42))
        with patch.object(C, 'WinDLL', return_value=user, create=True):
            self.assertEqual(y._win_pointer_in_window(42, (-200, 150)), (-200, 150))
            user.GetAncestor.return_value = 99
            self.assertIsNone(y._win_pointer_in_window(42, (-200, 150)))
        user.GetPhysicalCursorPos.assert_not_called()


class OperaSnapshotTest(unittest.TestCase):
    @contextlib.contextmanager
    def snapshot(self, documents=None, renderers=None, foreground=42, hover=None):
        user = Mock()
        user.GetForegroundWindow.return_value = foreground
        with patch.object(C, 'WinDLL', return_value=user, create=True), \
                patch.object(y, '_opera_renderer', side_effect=renderers, return_value=(55, 100)) as renderer, \
                patch.object(y, '_msaa_document', side_effect=documents, return_value=dict(DOCUMENT)) as document, \
                patch.object(y, '_uia_link_at_cursor', return_value=hover) as hovered, \
                patch.object(y, '_uia_touch', return_value=True) as self.touch:
            yield user, renderer, document, hovered

    def test_stable_document_and_hover_use_renderer_but_guard_browser_window(self):
        with self.snapshot(hover={'value': LINK, 'name': 'Video'}) as (_, renderer, document, hover):
            result = y._opera_snapshot(42, [10, 20])
        self.touch.assert_not_called()  # accessibility already on: nothing extra is asked
        self.assertEqual(result.get('value'), PAGE)
        self.assertEqual(result.get('hover_value'), LINK)
        self.assertEqual(result.get('hover_name'), 'Video')
        self.assertGreaterEqual(document.call_count, 2)
        self.assertTrue(all(call.args == (55,) for call in document.call_args_list))
        self.assertTrue(all(call.args == (42,) for call in renderer.call_args_list))
        self.assertEqual(hover.call_args.args[0], 42)
        self.assertEqual(hover.call_args.kwargs.get('root'), 55)

    def test_url_title_or_renderer_change_discards_every_link(self):
        changes = (
            {'documents': [DOCUMENT, dict(DOCUMENT, value=PAGE + '/feed')]},
            {'documents': [DOCUMENT, dict(DOCUMENT, name='Other tab')]},
            {'renderers': [(55, 100), (56, 100)]},
            {'renderers': [(55, 100), (55, 101)]},
            {'renderers': [(55, 100), None]},
        )
        for options in changes:
            with self.subTest(options=options), self.snapshot(hover={'value': LINK}, **options):
                self.assertFalse(y._opera_snapshot(42, [10, 20]))

    def test_no_document_never_returns_unverified_hover(self):
        with patch.object(y, 'OPERA_WARMUP', 0), \
                self.snapshot(documents=[{}], hover={'value': LINK}) as (_, _, _, hovered):
            self.assertFalse(y._opera_snapshot(42, [10, 20]))
        hovered.assert_not_called()

    def test_placeholder_first_read_waits_for_the_accessibility_tree(self):
        # Accessibility was off: the first reads see Chromium's placeholder, then the document.
        documents = [{}, {}, DOCUMENT, DOCUMENT]
        with patch.object(y.time, 'sleep'), \
                self.snapshot(documents=documents, hover={'value': LINK, 'name': 'Post'}) as (_, _, document, _):
            result = y._opera_snapshot(42, [10, 20])
        self.assertEqual(result.get('value'), PAGE)
        self.assertEqual(result.get('hover_value'), LINK)
        self.assertEqual(document.call_count, 4)
        # MSAA alone never turns Chromium accessibility on; one UIA request on the renderer does.
        self.touch.assert_called_once_with(55)

    def test_warmup_gives_up_when_the_renderer_changes(self):
        with patch.object(y.time, 'sleep'), \
                self.snapshot(documents=[{}, DOCUMENT, DOCUMENT], renderers=[(55, 100), (56, 100)]):
            self.assertFalse(y._opera_snapshot(42, [10, 20]))

    def test_invalid_hover_keeps_verified_document(self):
        for value in ('youtube.com/watch?v=video', 'javascript:alert(1)', 'http://127.0.0.1/', ''):
            with self.subTest(value=value), self.snapshot(hover={'value': value, 'name': 'Unsafe'}):
                result = y._opera_snapshot(42, [10, 20])
                self.assertEqual(result.get('value'), PAGE)
                self.assertFalse(result.get('hover_value'))

    def test_unreadable_hover_keeps_stable_verified_document(self):
        with self.snapshot() as (_, _, _, hover):
            hover.side_effect = OSError('provider unavailable')
            self.assertEqual(y._opera_snapshot(42, [10, 20]), DOCUMENT)

    def test_hover_changes_are_not_attached_to_the_stable_page(self):
        with self.snapshot() as (_, _, _, hover):
            hover.side_effect = [{'value': LINK, 'name': 'Video'}, {'value': LINK + '2', 'name': 'Other'}]
            result = y._opera_snapshot(42, [10, 20])
        self.assertEqual(result.get('value'), PAGE)
        self.assertFalse(result.get('hover_value'))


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


class RendererMSAAModel:
    def __init__(self, init=0, role=15, state=0, url=PAGE, fail=None, role_vt=3, state_vt=3, access_hr=0):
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
    def test_document_url_and_title_have_balanced_mta_variant_and_bstr_lifetimes(self):
        for init in (0, 1):
            model = RendererMSAAModel(init=init)
            with self.subTest(init=init), model.install():
                self.assertEqual(y._msaa_document(55), {'value': PAGE, 'name': 'YouTube title'})
            model.ole.CoInitializeEx.assert_called_once_with(None, 0)
            model.ole.CoUninitialize.assert_called_once()
            self.assertEqual(model.released, [100])
            self.assertEqual(len(model.cleared), 2)
            self.assertEqual(model.freed, [C.addressof(b) for b in model.buffers])

    def test_non_document_hidden_offscreen_and_untyped_values_are_not_pages(self):
        for options in ({'role': 42}, {'state': 0x8000}, {'state': 0x10000}, {'state': 0x18000},
                        {'role_vt': 0}, {'state_vt': 0}):
            model = RendererMSAAModel(**options)
            with self.subTest(options=options), model.install():
                self.assertFalse(y._msaa_document(55))
            self.assertEqual(model.buffers, [])
            self.assertEqual(model.released, [100])
            model.ole.CoUninitialize.assert_called_once()

    def test_only_explicit_safe_http_document_urls_are_accepted(self):
        for url in ('youtube.com/', 'opera://startpage', 'file:///C:/secret', 'javascript:alert(1)',
                    'http://127.0.0.1/', 'http://192.168.1.2/', 'https://user:pass@example.org/',
                    'https://[broken/', 'https://example.org:bad/', ''):
            model = RendererMSAAModel(url=url)
            with self.subTest(url=url), model.install():
                self.assertFalse(y._msaa_document(55))
            self.assertEqual(model.freed, [C.addressof(b) for b in model.buffers])
            self.assertEqual(model.released, [100])

    def test_partial_property_failures_free_every_returned_allocation(self):
        for slot in (13, 14, 11, 10):
            model = RendererMSAAModel(fail=slot)
            with self.subTest(slot=slot), self.assertRaises(OSError), model.install():
                y._msaa_document(55)
            self.assertEqual(model.freed, [C.addressof(b) for b in model.buffers])
            self.assertGreaterEqual(len(model.cleared), 1)
            self.assertEqual(model.released, [100])
            model.ole.CoUninitialize.assert_called_once()

    def test_failed_com_init_does_not_acquire_or_uninitialize(self):
        model = RendererMSAAModel(init=-2147417850)
        with model.install():
            self.assertFalse(y._msaa_document(55))
        model.access.AccessibleObjectFromWindow.assert_not_called()
        model.ole.CoUninitialize.assert_not_called()

    def test_failed_accessible_object_acquisition_releases_partial_reference(self):
        model = RendererMSAAModel(access_hr=-2147467259)
        with model.install():
            self.assertFalse(y._msaa_document(55))
        self.assertEqual(model.released, [100])
        model.ole.CoUninitialize.assert_called_once()


class OperaUIARootTest(unittest.TestCase):
    def test_hover_search_uses_renderer_root_but_pointer_guard_uses_top_window(self):
        user = Mock()
        user.WindowFromPoint.return_value = 55
        user.GetAncestor.return_value = 42
        ole = types.SimpleNamespace(CoInitializeEx=Mock(return_value=0), CoUninitialize=Mock(),
                                    CoCreateInstance=Mock(side_effect=lambda *a: setattr(a[-1]._obj, 'value', 100) or 0))
        auto = Mock()
        auto.SysAllocString.return_value = 0
        roots, released, conditions, searches = [], [], iter((102, 104)), iter((103, 105))

        def call(obj, slot, *args, **_):
            if slot == 2:
                released.append(obj.value)
            elif obj.value == 100 and slot == 6:
                roots.append(args[0].value)
                args[-1]._obj.value = 101
            elif obj.value == 100 and slot == 23:  # hyperlink, then article-role condition
                args[-1]._obj.value = next(conditions)
            elif obj.value == 101 and slot == 6:  # links, then articles: none under the pointer
                args[-1]._obj.value = next(searches)
            elif obj.value in (103, 105) and slot == 3:
                args[-1]._obj.value = 0
            else:
                raise AssertionError((obj.value, slot))
            return 0

        with patch.object(C, 'WinDLL', return_value=user, create=True), \
                patch.object(C, 'windll', types.SimpleNamespace(ole32=ole, oleaut32=auto), create=True), \
                patch.object(C, 'oledll', types.SimpleNamespace(ole32=ole), create=True), \
                patch.object(y, '_com_call', side_effect=call):
            self.assertIsNone(y._uia_link_at_cursor(42, [-100, 50], root=55, posts=True))
        user.GetAncestor.assert_called_once_with(55, 2)
        self.assertEqual(roots, [55])
        self.assertEqual(released, [105, 104, 103, 102, 101, 100])
        ole.CoUninitialize.assert_called_once()

    def test_pointer_on_another_window_is_rejected_before_provider_access(self):
        user = Mock()
        user.WindowFromPoint.return_value = 55
        user.GetAncestor.return_value = 99
        with patch.object(C, 'WinDLL', return_value=user, create=True), patch.object(y, '_com_call') as com:
            self.assertIsNone(y._uia_link_at_cursor(42, [10, 20], root=55))
        com.assert_not_called()


class UIAModel:
    def __init__(self, init=0, focused=False, changed=False, fail=None):
        self.init, self.focused, self.changed, self.fail = init, focused, changed, fail
        self.buffers, self.released, self.cleared, self.reads = [], [], [], 0
        self.ole32 = types.SimpleNamespace(CoInitializeEx=Mock(return_value=init), CoUninitialize=Mock(),
                                          CoCreateInstance=Mock(side_effect=self.create))
        self.oleaut = types.SimpleNamespace(SysAllocString=Mock(side_effect=self.bstr),
                                           VariantClear=Mock(side_effect=self.clear))

    def bstr(self, text):
        value = C.create_unicode_buffer(text)
        self.buffers.append(value)
        return C.addressof(value)

    def create(self, *args):
        args[-1]._obj.value = 100
        return 0

    def clear(self, arg):
        self.cleared.append((arg._obj.vt, arg._obj.v1))
        arg._obj.vt, arg._obj.v1 = 0, None
        return 0

    def call(self, obj, slot, *args, **_):
        value = obj.value if hasattr(obj, 'value') else obj
        if slot == 2:
            self.released.append(value)
            return 0
        if value == 100 and slot == 6:
            args[-1]._obj.value = 101
        elif value == 100 and slot == 23:
            assert args[0] == 30012  # ClassName, not arbitrary Edit elements.
            args[-1]._obj.value = 102
        elif value == 101 and slot == 5:
            args[-1]._obj.value = 103
        elif value == 103 and slot == 10:
            variant = args[-1]._obj
            if args[0] == 30008:
                variant.vt, variant.v1 = 11, 0xffff if self.focused else 0
            elif args[0] == 30045:
                self.reads += 1
                variant.vt = 8
                variant.v1 = self.bstr('https://example.org/' + ('changed' if self.changed and self.reads > 1 else 'page'))
            else:
                raise AssertionError(args[0])
            if self.fail == args[0]:
                raise OSError('partial property failure')
        else:
            raise AssertionError((value, slot))
        return 0

    @contextlib.contextmanager
    def install(self):
        windll = types.SimpleNamespace(ole32=self.ole32, oleaut32=self.oleaut)
        with patch.object(C, 'windll', windll, create=True), \
                patch.object(C, 'oledll', types.SimpleNamespace(ole32=self.ole32), create=True), \
                patch.object(y, '_com_call', side_effect=self.call):
            yield self


class UIALifecycleTest(unittest.TestCase):
    def test_stable_unfocused_value_and_mta_lifetime(self):
        for code in (0, 1):
            model = UIAModel(init=code)
            with model.install():
                self.assertEqual(y._uia_address_bar(42, 'OmniboxViewViews'), 'https://example.org/page')
            model.ole32.CoInitializeEx.assert_called_once_with(None, 0)
            model.ole32.CoUninitialize.assert_called_once()
            self.assertEqual(model.released, [103, 102, 101, 100])
            self.assertEqual(len(model.cleared), 4)

    def test_failed_initialization_never_creates_or_uninitializes(self):
        model = UIAModel(init=-2147417850)
        with model.install():
            self.assertIsNone(y._uia_address_bar(42, 'OmniboxViewViews'))
        model.ole32.CoCreateInstance.assert_not_called()
        model.ole32.CoUninitialize.assert_not_called()

    def test_focused_draft_and_changed_value_are_not_page_addresses(self):
        for options in ({'focused': True}, {'changed': True}):
            model = UIAModel(**options)
            with model.install():
                self.assertIsNone(y._uia_address_bar(42, 'OmniboxViewViews'))
            self.assertEqual(model.released, [103, 102, 101, 100])
            model.ole32.CoUninitialize.assert_called_once()

    def test_partially_filled_properties_are_cleared_on_error(self):
        for property_id in (30045, 30008):
            model = UIAModel(fail=property_id)
            with self.assertRaises(OSError), model.install():
                y._uia_address_bar(42, 'OmniboxViewViews')
            self.assertEqual(model.released, [103, 102, 101, 100])
            self.assertGreaterEqual(len(model.cleared), 2)
            model.ole32.CoUninitialize.assert_called_once()

    @unittest.skipUnless(os.name == 'nt', 'UI Automation is Windows only')
    def test_real_ui_automation_with_a_dead_window_gives_nothing_and_releases_com(self):
        # The real COM path end to end: ElementFromHandle fails on a closed handle and nothing escapes.
        self.assertIsNone(y.windows_browser_url(0, 'chrome'))
        seen = {}

        def run():
            with self.assertRaises(OSError):
                y._uia_address_bar(0, 'OmniboxViewViews')
            # Balanced: COM is not left initialised on the thread, so this is a fresh S_OK, not S_FALSE.
            seen['again'] = C.windll.ole32.CoInitializeEx(None, 2)
            C.windll.ole32.CoUninitialize()
        worker = threading.Thread(target=run)
        worker.start()
        worker.join(10)
        self.assertEqual(seen.get('again'), 0)


class ChromiumCommittedURLTest(unittest.TestCase):
    def setUp(self):
        foreground = patch.object(y, '_win_foreground', return_value=42)
        self.foreground = foreground.start()
        self.addCleanup(foreground.stop)

    @contextlib.contextmanager
    def window(self, address, document=None):
        """The omnibox shows `address` (a list: one value per read), the renderer holds `document`."""
        several = {'side_effect': address} if isinstance(address, list) else {'return_value': address}
        with patch.object(y, '_uia_address_bar', **several) as omnibox, \
                patch.object(y, '_opera_snapshot', return_value=document) as renderer:
            yield omnibox, renderer

    def test_explicit_http_and_https_values_are_preserved_without_renderer_work(self):
        for value in ('http://example.com/page', 'https://example.com/page'):
            with self.subTest(value=value), self.window(value) as (address, renderer):
                self.assertEqual(y._chromium_committed_url(42, 'OmniboxViewViews'), value)
            address.assert_called_once_with(42, 'OmniboxViewViews')
            renderer.assert_not_called()

    def test_unreadable_focused_invalid_or_internal_omnibox_is_not_replaced_with_the_document(self):
        for value in (None, '', 'search words', 'chrome://settings', 'file:///private', 'about:blank',
                      'javascript:example.com', 'https://user:pass@example.com/', 'http://127.0.0.1/',
                      'example.com:bad/path', 'example.com:0/path', 'user:pass@example.com', r'example.com\path'):
            with self.subTest(value=value), self.window(value) as (_, renderer):
                self.assertIsNone(y._chromium_committed_url(42, 'OmniboxViewViews'))
            renderer.assert_not_called()

    def test_missing_scheme_and_elided_www_resolve_to_the_document_url(self):
        # Brave 158 shows youtube.com/watch?v=... while the document is https://www.youtube.com/watch?v=...
        for value, url in (('example.com/current', PAGE), ('example.com', 'http://example.com/'),
                           ('example.com:8080/a', 'http://example.com:8080/a'),
                           ('example.com/current', 'https://example.com/current'),
                           ('youtube.com/watch?v=QTb6NxSSrM4', 'https://www.youtube.com/watch?v=QTb6NxSSrM4'),
                           ('example.com/current', 'http://www.example.com/current'),
                           ('example.com', 'https://www.example.com/'),
                           ('example.com/', 'https://www.example.com/'),
                           ('example.com:8080/a', 'http://www.example.com:8080/a')):
            with self.subTest(value=value, url=url), self.window(value, {'value': url}) as (address, renderer):
                self.assertEqual(y._chromium_committed_url(42, 'BraveOmniboxViewViews'), url)
            self.assertEqual(address.call_count, 2)
            renderer.assert_called_once_with(42)

    def test_a_document_that_is_not_the_shown_address_is_rejected(self):
        for value, url in (('www.example.com/current', 'http://example.com/current'),
                           ('example.com/current', 'http://www.www.example.com/current'),
                           ('example.com/current', 'http://m.example.com/current'),
                           ('example.com/current', 'http://wwwexample.com/current'),
                           ('example.com/current', 'http://www.other.example/current'),
                           ('example.com/current', 'http://www.example.com/different'),
                           ('example.com/current?a=1', 'https://www.example.com/current?a=2'),
                           ('com', 'https://www.com/'),
                           ('example.com/current', 'https://other.example/current'),
                           ('example.com/current', 'http://example.com/current?new=1'),
                           ('example.com/current', 'http://example.com/different'),
                           ('example.com/current', 'example.com/current'),
                           ('example.com/current', 'http://127.0.0.1/')):
            with self.subTest(value=value, url=url), self.window(value, {'value': url}):
                self.assertIsNone(y._chromium_committed_url(42, 'OmniboxViewViews'))
        for result in ({}, {'error': 'timeout'}):
            with self.subTest(result=result), self.window('example.com/current', result):
                self.assertIsNone(y._chromium_committed_url(42, 'OmniboxViewViews'))

    def test_focus_or_address_change_after_document_read_discards_url(self):
        for second in (None, 'example.com/other'):
            with self.subTest(second=second), self.window(['example.com/current', second], DOCUMENT):
                self.assertIsNone(y._chromium_committed_url(42, 'OmniboxViewViews'))

    def test_non_foreground_window_does_not_read_an_address(self):
        self.foreground.return_value = 0
        with self.window(PAGE, DOCUMENT) as (address, renderer):
            self.assertIsNone(y._chromium_committed_url(42, 'OmniboxViewViews'))
        address.assert_not_called()
        renderer.assert_not_called()

    def test_foreground_change_during_last_uia_read_discards_explicit_and_resolved_urls(self):
        for value in (PAGE, 'example.com/current'):
            self.foreground.side_effect = [42, 0]
            with self.subTest(value=value), self.window(value, DOCUMENT):
                self.assertIsNone(y._chromium_committed_url(42, 'OmniboxViewViews'))


class BrowserPublicPathTest(unittest.TestCase):
    """windows_browser_url(), windows_hovered_link() and windows_enrich() over the isolated reader process."""

    def enrich(self, context, title=None, cancel=None):
        with patch.object(y, '_win_foreground', return_value=42), \
                patch.object(y, '_win_title', return_value=title or context.get('pencere')):
            return y.windows_enrich(context, cancel)

    def test_address_values(self):
        for url in ('https://github.com/avenoxai', 'https://8.8.8.8/path', 'https://example.xn--p1ai/'):
            self.assertEqual(y.tab_url(url), url)
        for value in ('youtube.com/watch?v=abc\r\n', 'http://127.0.0.1:8080/x', 'yarim kalmis arama',
                      'brave://settings', 'localhost', 'http://localhost:3000', 'http://10.0.0.1/',
                      'http://192.168.1.20',
                      'https://user:pass@example.com/', 'https://[broken/', 'https://example.com:bad/',
                      'https://örnek.com', 'file:///C:/secret', '', None):
            self.assertIsNone(y.tab_url(value), value)

    def test_title_suffixes_and_known_edge_profile(self):
        for title, app, profile, expected in (
                ('Video - YouTube - Opera Air', 'opera', None, 'Video - YouTube'),
                ('Sayfa — Mozilla Firefox', 'firefox', None, 'Sayfa'),
                ('Sayfa - İş - Microsoft Edge', 'msedge', 'İş', 'Sayfa'),
                ('Sayfa – Microsoft Edge – İş', 'msedge', None, 'Sayfa')):
            self.assertEqual(y._win_page_title(title, app, profile), expected)

    def test_each_chromium_is_asked_for_its_own_address_bar_class(self):
        for app, name in (('Brave', 'BraveOmniboxViewViews'), ('msedge', 'OmniboxViewViews'),
                          ('chrome', 'OmniboxViewViews')):
            with self.subTest(app=app), reader(dict(DOCUMENT)) as read:
                self.assertEqual(y.windows_browser_url(42, app), PAGE)
                self.assertEqual(y.windows_hovered_link(42, app, [10, 20]), (PAGE, 'Current page'))
            self.assertEqual([c.args[0] for c in read.call_args_list], ['uia', 'uia_link'])
            self.assertEqual(read.call_args_list[0].args[1]['class'], name)

    def test_opera_gecko_and_yandex_use_the_bounded_document_reader(self):
        cancel = threading.Event()
        for app, kind, named in (('opera', 'opera', {}), ('firefox', 'browser_document', {'app': 'firefox'}),
                                 ('zen', 'browser_document', {'app': 'zen'}),
                                 ('browser', 'browser_document', {'app': 'browser'})):
            with self.subTest(app=app), reader(dict(DOCUMENT, hover_value=LINK, hover_name=' A\n link ')) as read:
                self.assertEqual(y.windows_browser_url(42, app, .2, cancel), PAGE)
                self.assertEqual(y.windows_hovered_link(42, app, [-10, 20], .2, cancel), (LINK, 'A link'))
            self.assertEqual([c.args for c in read.call_args_list],
                             [(kind, {'hwnd': 42, **named}, .2, cancel),
                              (kind, {'hwnd': 42, **named, 'at': [-10, 20]}, .2, cancel)])

    def test_default_timeout_uses_opera_budget_for_warmup_readers_and_address_budget_for_others(self):
        with reader(dict(DOCUMENT, hover_value=LINK, hover_name='A link')) as read:
            for app in ('opera', 'browser', 'chrome', 'brave', 'firefox'):
                y.windows_browser_url(42, app)
            for app in ('opera', 'browser', 'zen', 'chrome'):
                y.windows_hovered_link(42, app, [-10, 20])
            y._windows_document_snapshot(42, 'browser')
            y._windows_opera_snapshot(42, timeout=None)
        self.assertEqual([c.args[2] for c in read.call_args_list],
                         [y.OPERA_TIMEOUT] * 4 + [y.ADDRESS_TIMEOUT] + [y.OPERA_TIMEOUT] * 2 + [y.ADDRESS_TIMEOUT] * 2 +
                         [y.OPERA_TIMEOUT] * 2)
        for app, brand, expected in (('browser', 'Yandex', y.OPERA_TIMEOUT),
                                     ('firefox', 'Mozilla Firefox', y.ADDRESS_TIMEOUT)):
            with self.subTest(app=app), reader(dict(DOCUMENT)) as read:
                self.enrich({'hwnd': 42, 'uygulama': app, 'pencere': 'Current page - ' + brand})
            self.assertEqual(read.call_args.args[2], expected)

    def test_a_timed_out_reader_is_not_reused(self):
        with reader(None, side_effect=[{'error': 'timeout'}, {'value': 'https://example.com/'}]) as read:
            self.assertIsNone(y.windows_browser_url(42, 'chrome', timeout=0.1))
            self.assertEqual(y.windows_browser_url(42, 'chrome', timeout=0.1), 'https://example.com/')
        self.assertEqual([c.args[2] for c in read.call_args_list], [0.1, 0.1])

    def test_unsupported_families_and_hung_windows_are_never_read(self):
        for app in ('arc', 'samsung', 'firefox-beta', 'zen_test', 'notbrowser', 'browser-test', 'not-a-browser'):
            with self.subTest(app=app), reader(DOCUMENT) as read:
                self.assertIsNone(y.windows_browser_url(42, app))
                self.assertEqual(y.windows_hovered_link(42, app), (None, None))
            read.assert_not_called()
        with reader(DOCUMENT, hung=1) as read:
            self.assertIsNone(y.windows_browser_url(42, 'chrome'))
        read.assert_not_called()
        with reader(DOCUMENT), patch.object(C, 'windll', None, create=True):  # nothing to ask: read it anyway
            self.assertEqual(y.windows_browser_url(42, 'chrome'), PAGE)

    def test_error_private_or_schemeless_reader_output_cannot_become_a_url(self):
        for app in ('chrome', 'opera', 'firefox'):
            for value, hovered in ((None, None), ('example.com/', 'example.com/a'), ('about:blank', None),
                                   ('chrome://settings', None), ('opera://startpage', 'http://localhost/'),
                                   ('http://127.0.0.1:8080/panel', None), ('http://localhost/', 'javascript:alert(1)')):
                with self.subTest(app=app, value=value), reader({'value': value, 'hover_value': hovered}):
                    self.assertIsNone(y.windows_browser_url(42, app))
                    self.assertEqual(y.windows_hovered_link(42, app), (None, None))
            for result in ({}, {'error': 'timeout'}):
                with self.subTest(app=app, result=result), reader(result):
                    self.assertIsNone(y.windows_browser_url(42, app))
                    self.assertEqual(y.windows_hovered_link(42, app), (None, None))

    def test_enrichment_replaces_stale_urls_with_one_combined_snapshot(self):
        cancel = threading.Event()
        for app, brand, kind, method in (('firefox', 'Mozilla Firefox', 'browser_document', 'windows-msaa-gecko'),
                                         ('zen', 'Zen', 'browser_document', 'windows-msaa-gecko'),
                                         ('browser', 'Yandex', 'browser_document', 'windows-msaa-renderer'),
                                         ('opera', 'Opera Air', 'opera', 'windows-msaa-renderer')):
            context = {'hwnd': 42, 'uygulama': app, 'pencere': 'Current page - ' + brand,
                       'imlec': [-10, 20], 'url': 'https://stale.example/', 'url_imlec': 'https://stale.example/a'}
            before = dict(context)
            with self.subTest(app=app), reader(dict(DOCUMENT, hover_value=LINK, hover_name='A link')) as read:
                result = self.enrich(context, cancel=cancel)
            self.assertEqual((result['url'], result['baslik']), (PAGE, 'Current page'))
            self.assertEqual((result['url_imlec'], result['baslik_imlec']), (LINK, 'A link'))
            self.assertEqual(result['url_yontem'], method)
            read.assert_called_once()
            self.assertEqual((read.call_args.args[0], read.call_args.args[1]['at']), (kind, [-10, 20]))
            self.assertIs(read.call_args.args[3], cancel)
            self.assertEqual(context, before)

    def test_failed_snapshot_or_late_tab_switch_leaves_no_address(self):
        stale = {'url': PAGE, 'url_imlec': LINK, 'baslik': 'Old', 'baslik_imlec': 'Old link',
                 'url_alinti': LINK + '/quote'}
        for app, brand in (('firefox', 'Mozilla Firefox'), ('opera', 'Opera Air')):
            context = {'hwnd': 42, 'uygulama': app, 'pencere': 'Current page - ' + brand}
            for result, start, title in (({'error': 'timeout'}, dict(context, **stale), context['pencere']),
                                         (dict(DOCUMENT, hover_value=LINK), context, 'Other tab - ' + brand)):
                with self.subTest(app=app, result=result), reader(result):
                    enriched = self.enrich(start, title)
                self.assertEqual([key for key in stale if enriched.get(key)], [])

    def test_legacy_context_must_match_foreground_title(self):
        user = Mock()
        user.GetForegroundWindow.return_value = 42
        user.GetWindowTextW.side_effect = lambda _h, buffer, _n: setattr(buffer, 'value', 'Current') or 7
        with patch.object(C, 'WinDLL', return_value=user, create=True):
            self.assertEqual(y._win_foreground({'pencere': 'Current'}), 42)
            self.assertEqual(y._win_foreground({'pencere': 'Previous'}), 0)
            self.assertEqual(y._win_foreground({'hwnd': 7, 'pencere': 'Current'}), 0)
            self.assertEqual(y._win_foreground({}), 0)
        with patch.object(y, '_win_foreground', return_value=0), patch.object(y, 'windows_browser_url') as uia:
            self.assertNotIn('url', y.windows_enrich({'url': 'https://example.com', 'uygulama': 'opera'}))
            uia.assert_not_called()

    def test_yandex_uses_existing_renderer_contract_and_rechecks_identity(self):
        with patch.object(y, '_win_document_identity', side_effect=[(42, 100), (42, 100)]), \
                patch.object(y, '_opera_snapshot', return_value=DOCUMENT) as opera:
            self.assertEqual(y._document_browser_snapshot(42, 'browser', [-10, 20]), DOCUMENT)
        opera.assert_called_once_with(42, [-10, 20])
        with patch.object(y, '_win_document_identity', side_effect=[(42, 100), None]), \
                patch.object(y, '_opera_snapshot', return_value=DOCUMENT):
            self.assertFalse(y._document_browser_snapshot(42, 'browser', [-10, 20]))


class ReaderProtocolTest(unittest.TestCase):
    """The reader child checks its request before any native call and answers in one framed packet."""

    def run_reader(self, kind, native, request, answer=DOCUMENT):
        stdin = types.SimpleNamespace(buffer=io.BytesIO(json.dumps(request).encode('utf-8')))
        stdout = types.SimpleNamespace(buffer=io.BytesIO())
        with patch.object(y.sys, 'stdin', stdin), patch.object(y.sys, 'stdout', stdout), \
                patch.object(y.os, 'name', 'nt'), patch.object(y, native, return_value=answer) as snapshot:
            self.assertEqual(y._windows_reader_main(kind), 0)
        return y._parse_read_packet(stdout.buffer.getvalue()), snapshot

    def test_invalid_hwnd_app_and_coordinates_are_rejected_before_native_calls(self):
        opera = ({'hwnd': 0}, {'hwnd': -1}, {'hwnd': True}, {'hwnd': '42'},
                 {'hwnd': 42, 'at': [1]}, {'hwnd': 42, 'at': [True, 2]},
                 {'hwnd': 42, 'at': [1.5, 2]}, {'hwnd': 42, 'at': '1,2'})
        document = ({'hwnd': True, 'app': 'firefox'}, {'hwnd': 0, 'app': 'firefox'},
                    {'hwnd': 42, 'app': 'arc'}, {'hwnd': 42, 'app': ['firefox']}, {'hwnd': 42},
                    {'hwnd': 42, 'app': 'firefox', 'at': [True, 1]},
                    {'hwnd': 42, 'app': 'firefox', 'at': [0, 2 ** 31]},
                    {'hwnd': 42, 'app': 'firefox', 'at': [-2 ** 31 - 1, 0]},
                    {'hwnd': 42, 'app': 'firefox', 'at': '0,1'})
        for kind, native, requests in (('opera', '_opera_snapshot', opera),
                                       ('browser_document', '_document_browser_snapshot', document)):
            for request in requests:
                with self.subTest(kind=kind, request=request):
                    result, snapshot = self.run_reader(kind, native, request)
                    self.assertEqual(result, {'error': 'ValueError'})
                    snapshot.assert_not_called()

    def test_valid_request_reaches_the_native_reader_with_its_negative_point(self):
        for kind, native, request, answer, packet, arguments in (
                ('opera', '_opera_snapshot', {'hwnd': 42, 'at': [-100, 50]}, DOCUMENT, DOCUMENT, (42, [-100, 50])),
                ('browser_document', '_document_browser_snapshot', {'hwnd': 42, 'app': 'zen', 'at': [-10, 20]},
                 DOCUMENT, DOCUMENT, (42, 'zen', [-10, 20])),
                ('uia', '_chromium_committed_url', {'hwnd': 42, 'class': 'OmniboxViewViews'},
                 PAGE, {'value': PAGE}, (42, 'OmniboxViewViews'))):
            with self.subTest(kind=kind):
                result, snapshot = self.run_reader(kind, native, request, answer)
                self.assertEqual(result, packet)
                snapshot.assert_called_once_with(*arguments)

    def test_cancel_and_deadline_reach_the_process_packet_runner(self):
        cancel = threading.Event()
        cancel.set()
        user = types.SimpleNamespace(IsHungAppWindow=Mock(return_value=0))
        for kind, read, request in (
                ('opera', lambda: y._windows_opera_snapshot(42, [10, 20], .05, cancel), {'hwnd': 42, 'at': [10, 20]}),
                ('browser_document', lambda: y._windows_document_snapshot(42, 'firefox', [-10, 20], .05, cancel),
                 {'hwnd': 42, 'app': 'firefox', 'at': [-10, 20]}),
                ('uia', lambda: y.windows_browser_url(42, 'chrome', .05, cancel),
                 {'hwnd': 42, 'class': 'OmniboxViewViews'})):
            with self.subTest(kind=kind), patch.object(C, 'windll', types.SimpleNamespace(user32=user), create=True), \
                    patch.object(y, '_windows_python', return_value='pythonw'), \
                    patch.object(y, '_process_packet', return_value={}) as packet:
                self.assertFalse(read())
            packet.assert_called_once()
            self.assertEqual(packet.call_args.args[0][-2:], ['_win-read', kind])
            self.assertEqual(packet.call_args.args[1:], (request, .05, cancel))


if __name__ == '__main__':
    unittest.main()
