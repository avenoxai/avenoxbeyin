"""Portable COM/D3D lifecycle models; actual WGC is an explicit desktop acceptance test."""
import contextlib
import ctypes as C
import os
import types
import unittest
import uuid
from unittest.mock import Mock, patch

from v3_yakala_helpers import yakala as y
from v3_yakala_pano_test import decode_png
from v3_yakala_post_test import UIAModel

class NativeModel:
    """Each native out-pointer is a distinct owned reference, even on partial failure."""
    def __init__(self, fail=None, init=0, supported=True, empty=False, invalid=False):
        self.fail, self.init, self.supported, self.empty, self.invalid = fail, init, supported, empty, invalid
        self.refs, self.roles, self.closed, self.events, self.strings = set(), {}, [], [], {}
        self.next = 100
        self.mapped = self.unmapped = self.uninitialized = 0
        # Two BGRA pixels, followed by driver row padding, for each row.
        self.buffer = C.create_string_buffer(bytes(range(8)) + b'PAD!' + bytes(range(8, 16)) + b'PAD!')
        self.combase = types.SimpleNamespace(
            RoInitialize=Mock(side_effect=self.initialize), RoUninitialize=Mock(side_effect=self.uninitialize),
            WindowsCreateString=Mock(side_effect=self.create_string),
            WindowsDeleteString=Mock(side_effect=self.delete_string),
            RoGetActivationFactory=Mock(side_effect=self.factory))
        self.d3d = types.SimpleNamespace(D3D11CreateDevice=Mock(side_effect=self.device),
                                        CreateDirect3D11DeviceFromDXGIDevice=Mock(side_effect=self.rt_device))

    def initialize(self, mode):
        assert mode == 1
        return self.init

    def uninitialize(self):
        self.uninitialized += 1

    def alloc(self, role, output=None):
        self.next += 1
        value = self.next
        self.refs.add(value)
        self.roles[value] = role
        if output is not None:
            output._obj.value = value
        return C.c_void_p(value)

    def check(self, stage):
        self.events.append(stage)
        if self.fail == stage:
            raise OSError('injected:' + stage)

    def create_string(self, text, length, out):
        assert length == len(text)
        self.next += 1
        out._obj.value = self.next
        self.strings[self.next] = text
        self.check('string')
        return 0

    def delete_string(self, value):
        self.strings.pop(value.value)
        return 0

    def factory(self, string, iid, out):
        roles = {'IGraphicsCaptureSessionStatics': 'supported', 'IGraphicsCaptureItemInterop': 'interop',
                 'IDirect3D11CaptureFramePoolStatics2': 'factory'}
        key = str(uuid.UUID(bytes_le=bytes(iid._obj)))
        name = next(k for k, v in y.WGC_IIDS.items() if v == key)
        self.alloc(roles[name], out)
        self.check('factory:' + roles[name])
        return 0

    def device(self, adapter, driver, software, flags, levels, count, version, device, level, context):
        assert adapter is None and driver == 1 and software is None and flags == 0x20 and version == 7
        self.alloc('device', device)
        self.alloc('context', context)
        level._obj.value = 0xb000
        self.check('device')
        return 0

    def rt_device(self, dxgi, out):
        assert self.roles[dxgi.value] == 'dxgi'
        self.alloc('inspectable', out)
        self.check('rt-device')
        return 0

    def query(self, obj, iid):
        role = self.roles[obj.value]
        if iid == y.WGC_IIDS['IClosable']:
            return self.alloc('close:' + role)
        targets = {'IDXGIDevice': 'dxgi', 'IDirect3DDevice': 'rtdevice',
                   'IDirect3DDxgiInterfaceAccess': 'access'}
        name = next(k for k, v in y.WGC_IIDS.items() if v == iid)
        self.check('query:' + name)
        return self.alloc(targets[name])

    def call(self, obj, slot, types=(), args=(), result='hr'):
        pointer = obj.value if hasattr(obj, 'value') else obj
        role = self.roles[pointer]
        assert pointer in self.refs, ('use after release', role)
        if slot == 2:
            assert result == 'ulong'
            self.refs.remove(pointer)
            self.events.append('release:' + role)
            return 0
        if role.startswith('close:'):
            assert slot == 6
            self.closed.append(role[6:])
            self.check('close:' + role[6:])
            return 0
        if role == 'supported':
            assert slot == 6
            args[0]._obj.value = int(self.supported)
        elif role == 'interop':
            assert slot == 3 and args[0] == 42
            assert str(uuid.UUID(bytes_le=bytes(args[1]._obj))) == y.WGC_IIDS['IGraphicsCaptureItem']
            self.alloc('item', args[2])
        elif role == 'item':
            assert slot == 7
            args[0]._obj.width = args[0]._obj.height = 2
        elif role == 'factory':
            assert slot == 6 and args[1:3] == (87, 2)
            assert args[3].width == args[3].height == 2
            self.alloc('pool', args[4])
        elif role == 'pool' and slot == 10:
            self.alloc('session', args[1])
        elif role == 'pool' and slot == 7:
            if not self.empty:
                self.alloc('frame', args[0])
        elif role == 'session':
            assert slot == 6
        elif role == 'frame' and slot == 8:
            args[0]._obj.width = args[0]._obj.height = 2
        elif role == 'frame' and slot == 6:
            self.alloc('surface', args[0])
        elif role == 'access':
            assert slot == 3
            assert str(uuid.UUID(bytes_le=bytes(args[0]._obj))) == y.WGC_IIDS['ID3D11Texture2D']
            self.alloc('texture', args[1])
        elif role == 'texture':
            assert slot == 10 and result == 'void'
            desc = args[0]._obj
            desc.Width = desc.Height = 2
            desc.MipLevels = desc.ArraySize = desc.SampleDesc.Count = 1
            desc.Format = 10 if self.invalid else 87
        elif role == 'device':
            assert slot == 5
            desc = args[0]._obj
            assert desc.Usage == 3 and desc.BindFlags == 0 and desc.CPUAccessFlags == 0x20000
            self.alloc('staging', args[2])
        elif role == 'context' and slot == 47:
            assert result == 'void'
        elif role == 'context' and slot == 14:
            assert args[1:4] == (0, 1, 0)
            args[4]._obj.pData = C.addressof(self.buffer)
            args[4]._obj.RowPitch = 12
            args[4]._obj.DepthPitch = 24
            if self.fail != 'context:14':
                self.mapped += 1
        elif role == 'context' and slot == 15:
            assert result == 'void'
            self.unmapped += 1
        else:
            raise AssertionError((role, slot))
        self.check(role + ':' + str(slot))
        return 0

    @contextlib.contextmanager
    def install(self):
        def dll(name, **_):
            return {'combase': self.combase, 'd3d11': self.d3d}[name]
        with patch.object(C, 'WinDLL', side_effect=dll, create=True), \
                patch.object(y, '_abi_call', side_effect=self.call), \
                patch.object(y, '_abi_query', side_effect=self.query):
            yield self

class WGCLifecycleTest(unittest.TestCase):
    def assert_disposed(self, model, initialized=True):
        self.assertEqual(model.refs, set(), model.roles)
        self.assertEqual(model.strings, {})
        self.assertEqual(model.uninitialized, int(initialized))
        self.assertEqual(model.mapped, model.unmapped)

    def test_frame_reads_padded_rows_and_closes_all_objects(self):
        model = NativeModel()
        with model.install(), y._WGCSession(42) as session:
            made = session.capture(.1)
        self.assertEqual(decode_png(made[0])[3], [[(2, 1, 0), (6, 5, 4)], [(10, 9, 8), (14, 13, 12)]])
        self.assert_disposed(model)
        self.assertEqual(model.closed, ['frame', 'session', 'pool', 'rtdevice'])
        self.assertLess(model.events.index('release:staging'), model.events.index('close:frame'))
        self.assertLess(model.events.index('close:session'), model.events.index('close:pool'))

    def test_partial_native_failures_release_every_registered_output(self):
        stages = ('string', 'factory:supported', 'supported:6', 'device', 'query:IDXGIDevice',
                  'rt-device', 'query:IDirect3DDevice', 'factory:interop', 'interop:3', 'item:7',
                  'factory:factory', 'factory:6', 'pool:10', 'session:6', 'pool:7', 'frame:8',
                  'frame:6', 'query:IDirect3DDxgiInterfaceAccess', 'access:3', 'texture:10',
                  'device:5', 'context:47', 'context:14')
        cases = [dict(fail=stage) for stage in stages] + [dict(init=-2147417850), dict(supported=False)]
        for options in cases:
            model = NativeModel(**options)
            with self.subTest(options=options):
                with self.assertRaises(OSError), model.install(), y._WGCSession(42) as session:
                    session.capture(.1)
                self.assert_disposed(model, model.init >= 0)

    def test_cleanup_even_after_empty_or_invalid_frame_and_failed_close(self):
        cases = [dict(fail='close:' + role) for role in ('frame', 'session', 'pool', 'rtdevice')]
        for options in cases + [dict(empty=True), dict(invalid=True), dict(init=1)]:
            model = NativeModel(**options)
            with self.subTest(options=options):
                with model.install(), y._WGCSession(42) as session:
                    self.assertEqual(session.capture(.02) is None, model.empty or model.invalid)
                self.assert_disposed(model)
                if model.invalid:
                    self.assertNotIn('context:14', model.events)

    def test_cpu_copy_failure_still_unmaps_and_disposes(self):
        model = NativeModel()
        with self.assertRaises(ValueError), model.install(), \
                patch.object(y, '_mapped_rows', side_effect=ValueError('pitch')), y._WGCSession(42) as session:
            session.capture(.1)
        self.assert_disposed(model)
        self.assertEqual(model.unmapped, 1)

class AddressBar(UIAModel):
    def __init__(self, focused=False, changed=False, fail=None):
        super().__init__()
        self.focused, self.changed, self.fail = focused, changed, fail
        self.strings[103, 30045] = 'https://example.org/page'

    def call(self, obj, slot, *args, **kwargs):
        if obj.value == 101 and slot == 5:
            args[-1]._obj.value = 103
            return 0
        result = super().call(obj, slot, *args, **kwargs)
        if slot == 10:
            if args[0] == 30008:
                args[-1]._obj.vt, args[-1]._obj.v1 = 11, 0xffff if self.focused else 0
            elif self.changed:
                self.strings[103, 30045] = 'https://example.org/changed'
            if args[0] == self.fail:
                raise OSError('partial property failure')
        return result

class UIALifecycleTest(unittest.TestCase):
    def test_only_a_stable_unfocused_address_survives(self):
        for options in ({}, dict(focused=True), dict(changed=True), dict(fail=30045), dict(fail=30008)):
            model = AddressBar(**options)
            model.ole.CoInitializeEx.return_value = 1
            with self.subTest(options=options), model.install():
                if model.fail:
                    with self.assertRaises(OSError):
                        y._uia_address_bar(42, 'OmniboxViewViews')
                else:
                    self.assertEqual(y._uia_address_bar(42, 'OmniboxViewViews'), None if options else 'https://example.org/page')
                self.assertEqual(model.conditions, [30012])
                self.assertEqual(model.released, [103, 104, 101, 100])
                model.ole.CoInitializeEx.assert_called_once_with(None, 0)
                model.ole.CoUninitialize.assert_called_once()
                self.assertGreaterEqual(model.auto.VariantClear.call_count, 2 if options else 4)

    def test_failed_initialization_never_creates_or_uninitializes(self):
        model = AddressBar()
        model.ole.CoInitializeEx.return_value = -2147417850
        with model.install():
            self.assertIsNone(y._uia_address_bar(42, 'OmniboxViewViews'))
        model.ole.CoCreateInstance.assert_not_called()
        model.ole.CoUninitialize.assert_not_called()

@unittest.skipUnless(os.name == 'nt' and os.environ.get('BEYIN_TEST_WGC') == '1',
                     'Actual WGC needs an unlocked interactive Windows desktop; set BEYIN_TEST_WGC=1 explicitly')
class WGCDesktopTest(unittest.TestCase):
    def test_real_wgc_captures_our_foreground_test_window_without_fallback(self):
        import tkinter as tk
        root = tk.Tk()
        root.title('Beyin WGC acceptance - test pattern')
        root.geometry('420x260+100+100')
        canvas = tk.Canvas(root, bg='#2355aa', width=420, height=260)
        canvas.pack()
        canvas.create_rectangle(40, 40, 180, 160, fill='#eeee33')
        root.update()
        self.addCleanup(root.destroy)
        hwnd = y._win_hwnd(root)
        self.assertTrue(y._win_focus(hwnd), 'Test window did not receive foreground; do not count this as WGC success')
        root.update()
        result = y._windows_read('wgc', {'hwnd': hwnd}, 5)
        self.assertEqual(result.get('method'), 'WGC', result)
        self.assertEqual(y.png_info(result['png'])[:2], (result['width'], result['height']))
        self.assertGreater(result['width'], 350)
        self.assertGreater(result['height'], 200)
        # Visual/color acceptance for GPU games is still performed with the manual probe.

if __name__ == '__main__':
    unittest.main()
