"""Windows document readers: noninteractive MSAA/Win32 models, no browser or desktop access."""
import contextlib
import ctypes as C
from pathlib import Path
import sys
import threading
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as y
from v3_yakala_window_helpers import read_packet

PAGE = 'http://example.com/current'
LINK = 'https://example.org/link'
DOCUMENT = {'value': PAGE, 'name': 'Current page'}
SIGHT = (PAGE, 'Current page', (-60, 0, 800, 600))  # one read of the selected document
TITLE = 'Current page \u2014 Mozilla Firefox'


class TreeModel:
    def __init__(self, nodes=None, point='text', **changes):
        """`changes`: node name -> the properties it has instead (a new name adds a node)."""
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
    serial = 0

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
        model = TreeModel(root={'role': 14, 'value': 'chrome://browser/content/browser.xhtml'})
        self.assertEqual(y._gecko_document(model, 'root'), ('tab', SIGHT))
        self.assertNotIn(('root', 11), model.reads)

    def test_committed_document_ignores_address_drafts_and_never_enters_iframes(self):
        model = TreeModel()
        self.assertEqual(y._gecko_document(model, 'root'), ('tab', SIGHT))
        self.assertNotIn('tab', model.visited)
        self.assertNotIn('iframe', model.visited)
        self.assertNotIn(('toolbar', 11), model.reads)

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

    def test_missing_state_fails_instead_of_assuming_visibility(self):
        with self.assertRaises(OSError):
            y._gecko_document(TreeModel(tab={'state': None}), 'root')

    def test_tree_over_the_node_or_depth_limit_yields_no_first_document(self):
        with self.assertRaises(ValueError):
            y._gecko_document(TreeModel(), 'root', limit=2)
        nodes = {str(i): {'role': 10, 'children': [str(i + 1)]} for i in range(40)}
        nodes['40'] = {'role': 15, 'value': PAGE}
        self.assertIsNone(y._gecko_document(TreeModel(nodes), '0'))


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
        model = TreeModel(link={'parent': 'iframe'})
        self.assertEqual(y._gecko_hover(model, SIGHT, (-10, 20))['value'], LINK)
        self.assertEqual(y._gecko_document(model, 'root')[1], SIGHT)

    def test_no_point_does_not_query_global_accessibility(self):
        model = TreeModel()
        with patch.object(model, 'at_point') as hit:
            self.assertFalse(y._gecko_hover(model, SIGHT, None))
        hit.assert_not_called()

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
            with self.subTest(changes=changes):
                self.assertFalse(y._gecko_hover(TreeModel(**changes), SIGHT, (-10, 20)))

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
            with self.subTest(rect=rect), self.installed(TreeModel(tab={'rect': rect})):
                self.assertEqual(y._gecko_snapshot(42, 'firefox'), {})

    def test_changed_or_unreadable_hover_keeps_only_the_stable_document(self):
        for hover in ([{'value': LINK, 'name': 'A'}, {}], OSError('provider')):
            with self.subTest(hover=hover), self.installed() as (model, _, _), \
                    patch.object(y, '_gecko_hover', side_effect=hover):
                self.assertEqual(y._gecko_snapshot(42, 'firefox'), DOCUMENT)
            model.close.assert_called_once()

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

    def test_provider_closed_even_when_document_enumeration_fails(self):
        with self.installed() as (model, _, _), patch.object(y, '_gecko_document', side_effect=OSError('provider')):
            with self.assertRaises(OSError):
                y._gecko_snapshot(42, 'firefox')
        model.close.assert_called_once()


class NativeMSAAModel:
    """The actual ctypes adapter runs against modeled SDK exports and COM slots."""
    def __init__(self, init=0, **changes):
        self.buffers, self.freed, self.released, self.variants, self.qi = {}, [], [], [], []
        self.child_values = [(9, 1002), (3, -7)]
        self.child_count, self.obtained, self.child_hr = 2, 2, 0
        self.root_hr, self.fail_slot, self.integer_vt = 0, None, 3
        self.point_child, self.point_vt = -7, 3
        vars(self).update(changes)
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
        """The real adapter on this model, closed again before the caller counts what was released."""
        with self.installed():
            provider = y._WindowsMSAA()
            try:
                yield provider
            finally:
                provider.close()


class NativeMSAATest(unittest.TestCase):
    def test_abi_guid_variant_and_point_match_windows_layout(self):
        T = y._win_msaa_types()
        self.assertEqual(C.sizeof(y._uia_types()[0]), 16)
        self.assertEqual(C.sizeof(T.POINT), 8)
        self.assertEqual(T.VARIANT.v1.offset, 8)
        self.assertEqual(C.sizeof(T.VARIANT), 8 + 2 * C.sizeof(C.c_void_p))
        self.assertEqual(C.alignment(T.VARIANT), C.alignment(C.c_uint64))
        for pointer, expected in ((C.c_uint32, 16), (C.c_uint64, 24)):
            variant = y._win_msaa_types(pointer).VARIANT
            self.assertEqual(C.sizeof(variant), expected)
            self.assertEqual(C.alignment(variant), C.alignment(C.c_uint64))
            self.assertEqual(variant.v1.offset, 8)

    def test_partial_accessible_object_output_is_released_on_failure(self):
        model = NativeMSAAModel(root_hr=-1)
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
        with model.provider() as provider:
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
            model = NativeMSAAModel(child_hr=hr, obtained=obtained)
            with self.subTest(hr=hr, obtained=obtained), model.provider() as provider, self.assertRaises(OSError):
                provider.children(provider.root(42), 20)
            self.assertIn((9, 1002), model.variants)
            self.assertEqual(len(model.variants), 2)
            self.assertEqual(model.qi, [])

    def test_child_count_limit_rejects_before_allocation_or_enumeration(self):
        for count in (-1, 513):
            model = NativeMSAAModel(child_count=count)
            with self.subTest(count=count), model.provider() as provider, self.assertRaises(ValueError):
                provider.children(provider.root(42), 512)
            model.access.AccessibleChildren.assert_not_called()

    def test_failed_dispatch_query_cleans_up_its_partial_reference_and_all_variants(self):
        model = NativeMSAAModel(fail_slot=0)
        with model.provider() as provider, self.assertRaises(OSError):
            provider.children(provider.root(42), 20)
        self.assertEqual(model.released, [2, 1])
        self.assertEqual(len(model.variants), 2)

    def test_simple_child_never_enumerates_parent_as_its_children(self):
        model = NativeMSAAModel()
        with model.provider() as provider:
            self.assertEqual(provider.children((C.c_void_p(1), -7), 20), [])
        model.access.AccessibleChildren.assert_not_called()

    def test_property_that_fails_or_has_the_wrong_type_is_cleaned_up(self):
        for slot, changes in ((13, {'fail_slot': 13}), (14, {'fail_slot': 14}), (13, {'integer_vt': 11}),
                              (10, {'fail_slot': 10}), (11, {'fail_slot': 11})):
            model = NativeMSAAModel(**changes)
            with self.subTest(slot=slot, **changes), model.provider() as provider, self.assertRaises(OSError):
                (provider.integer if slot in (13, 14) else provider.text)((C.c_void_p(1), 0), slot)
            self.assertEqual(len(model.variants), int(slot in (13, 14)))
            self.assertEqual(model.freed, list(model.buffers))

    def test_bstr_length_is_bounded_before_copying(self):
        model = NativeMSAAModel()
        model.auto.SysStringLen = Mock(return_value=32769)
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


class BrowserDocumentPublicPathTest(unittest.TestCase):
    @contextlib.contextmanager
    def reader(self, result):
        user = types.SimpleNamespace(IsHungAppWindow=Mock(return_value=0))
        with patch.object(C, 'windll', types.SimpleNamespace(user32=user), create=True), \
                patch.object(y, '_windows_read', return_value=result) as read:
            yield read

    def test_document_browsers_route_through_one_bounded_protocol(self):
        cancel = threading.Event()
        for app, kind, budget in (('firefox', 'browser_document', y.ADDRESS_TIMEOUT), ('zen', 'browser_document', y.ADDRESS_TIMEOUT),
                                  ('browser', 'browser_document', y.OPERA_TIMEOUT), ('opera', 'opera', y.OPERA_TIMEOUT)):
            request = {'hwnd': 42} if app == 'opera' else {'hwnd': 42, 'app': app}
            with self.subTest(app=app), self.reader(dict(DOCUMENT, hover_value=LINK, hover_name='A link')) as read:
                self.assertEqual(y.windows_browser_url(42, app, cancel), PAGE)
                self.assertEqual(y._windows_document_snapshot(42, app, [-10, 20], cancel)['hover_value'], LINK)
            self.assertEqual([c.args for c in read.call_args_list],
                             [(kind, request, budget, cancel), (kind, dict(request, at=[-10, 20]), budget, cancel)])

    def test_chromium_browsers_are_asked_for_their_own_omnibox_within_the_warmup_budget(self):
        for app, omnibox in (('chrome', 'OmniboxViewViews'), ('msedge', 'OmniboxViewViews'), ('Brave', 'BraveOmniboxViewViews')):
            with self.subTest(app=app), self.reader(DOCUMENT) as read:
                self.assertEqual(y.windows_browser_url(42, app), PAGE)
                self.assertEqual(y.windows_hovered_link(42, app, [-10, 20]), (PAGE, 'Current page'))
            self.assertEqual([c.args[:3] for c in read.call_args_list],
                             [('uia', {'hwnd': 42, 'class': omnibox}, y.OPERA_TIMEOUT),
                              ('uia_link', {'hwnd': 42, 'at': [-10, 20]}, y.ADDRESS_TIMEOUT)])

    def test_a_missing_hung_check_does_not_stop_the_read(self):
        with self.reader(DOCUMENT), patch.object(C, 'windll', types.SimpleNamespace(), create=True):
            self.assertEqual(y.windows_browser_url(42, 'opera'), PAGE)

    def test_unsupported_families_and_unmeasured_arc_are_not_assumed_chromium(self):
        for app in ('arc', 'samsung', 'firefox-beta', 'zen_test', 'notbrowser', 'browser-test'):
            with self.subTest(app=app), self.reader(DOCUMENT) as read:
                self.assertIsNone(y.windows_browser_url(42, app))
                self.assertEqual(y.windows_hovered_link(42, app), (None, None))
            read.assert_not_called()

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

    def test_yandex_uses_existing_renderer_contract_and_rechecks_identity(self):
        with patch.object(y, '_win_document_identity', side_effect=[(42, 100), (42, 100)]), \
                patch.object(y, '_opera_snapshot', return_value=DOCUMENT) as opera:
            self.assertEqual(y._document_browser_snapshot(42, 'browser', [-10, 20]), DOCUMENT)
        opera.assert_called_once_with(42, [-10, 20])
        with patch.object(y, '_win_document_identity', side_effect=[(42, 100), None]), \
                patch.object(y, '_opera_snapshot', return_value=DOCUMENT):
            self.assertFalse(y._document_browser_snapshot(42, 'browser', [-10, 20]))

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

    def test_protocol_preserves_negative_physical_point(self):
        for kind, reader, app in (('browser_document', '_document_browser_snapshot', ['zen']), ('opera', '_opera_snapshot', [])):
            request = {'hwnd': 42, 'at': [-10, 20], **{'app': name for name in app}}
            with self.subTest(kind=kind), patch.object(y, reader, return_value=DOCUMENT) as snapshot:
                self.assertEqual(read_packet(y._windows_reader_main, kind, request), DOCUMENT)
            snapshot.assert_called_once_with(42, *app, [-10, 20])

    def test_cancel_and_deadline_reach_the_existing_process_packet_runner(self):
        cancel = threading.Event()
        cancel.set()
        for app, kind, request, budget in (
                ('firefox', 'browser_document', {'hwnd': 42, 'app': 'firefox', 'at': [-10, 20]}, y.ADDRESS_TIMEOUT),
                ('opera', 'opera', {'hwnd': 42, 'at': [-10, 20]}, y.OPERA_TIMEOUT)):
            with self.subTest(app=app), patch.object(y, '_windows_python', return_value='pythonw'), \
                    patch.object(y, '_process_packet', return_value={}) as packet:
                self.assertEqual(y._windows_document_snapshot(42, app, [-10, 20], cancel), {})
            self.assertEqual(packet.call_args.args[0][-2:], ['_win-read', kind])
            self.assertEqual(packet.call_args.args[1:], (request, budget, cancel))


class ChromiumCommittedURLTest(unittest.TestCase):
    def committed(self, *addresses, document=None, foreground=(42, 42)):
        """The committed URL when the address bar reads `addresses` in turn -> (url, address bar, renderer) mocks."""
        with patch.object(y, '_win_foreground', side_effect=foreground), \
                patch.object(y, '_uia_address_bar', side_effect=addresses) as address, \
                patch.object(y, '_opera_snapshot', return_value=document) as renderer:
            return y._chromium_committed_url(42, 'OmniboxViewViews'), address, renderer

    def test_the_omnibox_alone_decides_unless_only_the_scheme_is_missing(self):
        # Kept as it is, unreadable or focused, and invalid or internal: the renderer never replaces any of these.
        for value in ('http://example.com/page', 'https://example.com/page', None, '',
                      'search words', 'chrome://settings', 'file:///private', 'about:blank',
                      'javascript:example.com', 'https://user:pass@example.com/', 'http://127.0.0.1/',
                      'example.com:bad/path', 'example.com:0/path', 'user:pass@example.com', r'example.com\path'):
            with self.subTest(value=value):
                url, address, renderer = self.committed(value)
                self.assertEqual(url, value if (value or '').endswith('example.com/page') else None)
                address.assert_called_once_with(42, 'OmniboxViewViews')
                renderer.assert_not_called()

    def test_missing_scheme_and_elided_www_resolve_to_the_document_url(self):
        # Measured on Brave 158.1.100.59 (Windows 11): the omnibox shows youtube.com/watch?v=...
        # while the committed document is https://www.youtube.com/watch?v=...
        for value, document in (('example.com/current', PAGE), ('example.com', 'http://example.com/'),
                                ('example.com:8080/a', 'http://example.com:8080/a'),
                                ('example.com/current', 'https://example.com/current'),
                                ('youtube.com/watch?v=QTb6NxSSrM4', 'https://www.youtube.com/watch?v=QTb6NxSSrM4'),
                                ('example.com/current', 'http://www.example.com/current'),
                                ('example.com', 'https://www.example.com/'), ('example.com/', 'https://www.example.com/'),
                                ('example.com:8080/a', 'http://www.example.com:8080/a')):
            with self.subTest(value=value, document=document):
                url, address, renderer = self.committed(value, value, document={'value': document})
                self.assertEqual(url, document)
                self.assertEqual(address.call_count, 2)
                renderer.assert_called_once_with(42)

    def test_a_document_that_does_not_match_the_omnibox_is_rejected(self):
        shown = 'example.com/current'
        for value, document in (('www.example.com/current', 'http://example.com/current'),
                                (shown, 'http://www.www.example.com/current'), (shown, 'http://m.example.com/current'),
                                (shown, 'http://wwwexample.com/current'), (shown, 'http://www.other.example/current'),
                                (shown, 'http://www.example.com/different'), ('com', 'https://www.com/'),
                                (shown + '?a=1', 'https://www.example.com/current?a=2'),
                                (shown, 'https://other.example/current'), (shown, 'http://example.com/current?new=1'),
                                (shown, 'http://example.com/different'), (shown, shown), (shown, 'http://127.0.0.1/')):
            with self.subTest(value=value, document=document):
                self.assertIsNone(self.committed(value, value, document={'value': document})[0])
        for document in ({}, {'error': 'timeout'}):
            with self.subTest(document=document):
                self.assertIsNone(self.committed(shown, shown, document=document)[0])

    def test_focus_address_or_window_change_after_the_read_discards_the_url(self):
        shown = 'example.com/current'
        for second in (None, 'example.com/other'):
            with self.subTest(second=second):
                self.assertIsNone(self.committed(shown, second, document=DOCUMENT)[0])
        for value in (PAGE, shown):
            with self.subTest(value=value):
                self.assertIsNone(self.committed(value, value, document=DOCUMENT, foreground=(42, 0))[0])

    def test_non_foreground_window_does_not_read_an_address(self):
        url, address, renderer = self.committed(foreground=(0,))
        self.assertIsNone(url)
        address.assert_not_called()
        renderer.assert_not_called()

    def test_uia_protocol_runs_combined_reader_inside_original_child(self):
        with patch.object(y, '_chromium_committed_url', return_value=PAGE) as snapshot:
            self.assertEqual(read_packet(y._windows_reader_main, 'uia', {'hwnd': 42, 'class': 'OmniboxViewViews'}), {'value': PAGE})
        snapshot.assert_called_once_with(42, 'OmniboxViewViews')

    def test_existing_child_budget_and_cancel_still_apply_to_all_chromium_work(self):
        cancel = threading.Event()
        user = types.SimpleNamespace(IsHungAppWindow=Mock(return_value=0))
        with patch.object(C, 'windll', types.SimpleNamespace(user32=user), create=True), \
                patch.object(y, '_windows_python', return_value='pythonw'), patch.object(y, '_process_packet', return_value={}) as packet:
            self.assertIsNone(y.windows_browser_url(42, 'chrome', cancel))
        packet.assert_called_once()
        self.assertEqual(packet.call_args.args[0][-2:], ['_win-read', 'uia'])
        self.assertEqual(packet.call_args.args[1:], ({'hwnd': 42, 'class': 'OmniboxViewViews'}, y.OPERA_TIMEOUT, cancel))


if __name__ == '__main__':
    unittest.main()
