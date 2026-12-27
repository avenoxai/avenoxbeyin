"""Portable COM/D3D and Win32 models of the Windows capture; actual WGC is an explicit desktop acceptance test."""
import contextlib
import ctypes as C
import os
from pathlib import Path
import subprocess
import sys
import threading
import types
import unittest
import uuid
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as y


class NativeModel:
    """Each native out-pointer is a distinct owned reference, even on partial failure."""
    def __init__(self, fail=None, init=0, supported=True, empty=False, invalid=False):
        self.fail, self.init, self.supported, self.empty, self.invalid = fail, init, supported, empty, invalid
        self.refs, self.roles, self.closed, self.events, self.strings = set(), {}, [], [], {}
        self.next = 100
        self.mapped = self.unmapped = self.uninitialized = 0
        # Two BGRA pixels, followed by driver row padding, for each row.
        self.pixels = b'\x10\x20\x30\xff\x40\x50\x60\xff' * 2
        self.buffer = C.create_string_buffer(self.pixels[:8] + b'PAD!' + self.pixels[8:] + b'PAD!')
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
        self.assertEqual(y.png_info(made[0])[:2], (2, 2))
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
        for stage in stages:
            with self.subTest(stage=stage):
                model = NativeModel(fail=stage)
                with self.assertRaises(OSError), model.install(), y._WGCSession(42) as session:
                    session.capture(.1)
                self.assert_disposed(model)

    def test_close_failures_do_not_skip_remaining_releases(self):
        for stage in ('close:frame', 'close:session', 'close:pool', 'close:rtdevice'):
            with self.subTest(stage=stage):
                model = NativeModel(fail=stage)
                with model.install(), y._WGCSession(42) as session:
                    self.assertIsNotNone(session.capture(.1))
                self.assert_disposed(model)

    def test_s_false_is_balanced_but_failed_roinit_is_not_uninitialized(self):
        for code in (1, -2147417850):
            with self.subTest(code=code):
                model = NativeModel(init=code)
                with model.install():
                    if code < 0:
                        with self.assertRaises(OSError):
                            with y._WGCSession(42):
                                pass
                    else:
                        with y._WGCSession(42):
                            pass
                self.assert_disposed(model, code >= 0)

    def test_unsupported_and_empty_frames_are_bounded_clean_failures(self):
        model = NativeModel(supported=False)
        with self.assertRaises(OSError), model.install(), y._WGCSession(42):
            pass
        self.assert_disposed(model)
        model = NativeModel(empty=True)
        with model.install(), y._WGCSession(42) as session:
            self.assertIsNone(session.capture(.02))
        self.assert_disposed(model)

    def test_malformed_surface_is_not_mapped(self):
        model = NativeModel(invalid=True)
        with model.install(), y._WGCSession(42) as session:
            self.assertIsNone(session.capture(.1))
        self.assert_disposed(model)
        self.assertNotIn('context:14', model.events)

    def test_cpu_copy_failure_still_unmaps_and_disposes(self):
        model = NativeModel()
        with self.assertRaises(ValueError), model.install(), \
                patch.object(y, '_mapped_rows', side_effect=ValueError('pitch')), y._WGCSession(42) as session:
            session.capture(.1)
        self.assert_disposed(model)
        self.assertEqual(model.unmapped, 1)


class EscapeHookTest(unittest.TestCase):
    @contextlib.contextmanager
    def hooks(self):
        user = types.SimpleNamespace(**{name: Mock() for name in (
            'SetWindowsHookExW', 'CallNextHookEx', 'UnhookWindowsHookEx', 'GetForegroundWindow',
            'SetWinEventHook', 'UnhookWinEvent', 'GetAsyncKeyState')})
        user.GetForegroundWindow.return_value = 42
        user.GetAsyncKeyState.return_value = 0
        user.SetWindowsHookExW.return_value = 100
        user.CallNextHookEx.return_value = 7
        kernel = types.SimpleNamespace(GetModuleHandleW=Mock(return_value=200))
        root, dismiss = Mock(), Mock()
        with patch.object(C, 'WinDLL', side_effect=lambda name, **_: user if name == 'user32' else kernel, create=True), \
                patch.object(C, 'WINFUNCTYPE', getattr(C, 'WINFUNCTYPE', C.CFUNCTYPE), create=True):
            stop = y._win_escape_guard(root, 99, 42, dismiss)
            try:
                yield user, root, dismiss, stop
            finally:
                stop()

    def test_escape_is_consumed_once_and_the_hook_is_released(self):
        with self.hooks() as (user, root, dismiss, stop):
            callback = user.SetWindowsHookExW.call_args.args[1]
            key = (C.c_uint32 * 6)(27, 0, 0, 0, 0, 0)
            self.assertEqual(callback(0, 0x100, C.addressof(key)), 1)
            check = root.after.call_args.args[1]
            check()
            check()
            dismiss.assert_called_once_with()
            user.UnhookWindowsHookEx.assert_called_once_with(100)

    def test_keys_outside_the_captured_page_pass_through(self):
        for front, code, number, dismissed in ((77, 0, 27, True),  # another window was clicked: close only
                                               (99, 0, 27, False),  # the popup's own Tk binding handles it
                                               (42, 0, 65, False), (42, -1, 27, False)):
            with self.subTest(front=front, code=code, number=number), self.hooks() as (user, root, dismiss, stop):
                callback = user.SetWindowsHookExW.call_args.args[1]
                user.GetForegroundWindow.return_value = front
                key = (C.c_uint32 * 6)(number, 0, 0, 0, 0, 0)
                self.assertEqual(callback(code, 0x100, C.addressof(key)), 7)
                root.after.call_args.args[1]()
                self.assertEqual(dismiss.call_count, int(dismissed))

    def test_scope_follows_the_foreground_while_the_popup_is_open(self):
        for front, page, expected in ((42, 42, 'consume'), (50, 42, 'pass'), (50, 0, 'pass'),
                                      (99, 42, None), (None, 42, None)):
            self.assertEqual(y._escape_scope(front, page, 99), expected, (front, page))
        for front, expected in ((77, None), (50, 'pass'), (42, 'consume')):  # 77: the large image preview
            self.assertEqual(y._escape_scope(front, 42, 99, own={77}), expected, front)


class WindowsCaptureModelTest(unittest.TestCase):

    def test_printwindow_and_both_gdi_selections_are_checked(self):
        for selection, copied, foreground, expected in (([4, 3], 1, [42, 42], True),
                ([0], 1, [42], False), ([4, 0], 1, [42], False),
                ([4, C.c_void_p(-1).value], 1, [42], False),
                ([4, 3], 0, [42], False), ([4, 3], 1, [42, 7], False)):
            user, gdi = Mock(), Mock()
            user.GetForegroundWindow.side_effect = foreground
            user.IsIconic.return_value = 0
            user.GetDC.return_value = 1

            def rect(_hwnd, pointer):
                pointer._obj.left, pointer._obj.top = -100, 0
                pointer._obj.right, pointer._obj.bottom = -98, 2
                return 1
            user.GetWindowRect.side_effect = rect
            user.PrintWindow.return_value = copied
            gdi.CreateCompatibleDC.return_value, gdi.CreateCompatibleBitmap.return_value = 2, 3
            gdi.SelectObject.side_effect = selection
            gdi.GetDIBits.return_value = 2
            cleanup = []
            gdi.DeleteDC.side_effect = lambda _h: cleanup.append('dc')
            gdi.DeleteObject.side_effect = lambda _h: cleanup.append('bitmap')
            with self.subTest(selection=selection, copied=copied), \
                    patch.object(C, 'WinDLL', side_effect=lambda name: user if name == 'user32' else gdi, create=True), \
                    patch.object(y, 'dib_to_png', return_value=(b'png', 2, 2)):
                self.assertEqual(bool(y._win_window_png(42)), expected)
            self.assertEqual(cleanup, ['dc', 'bitmap'])
            gdi.BitBlt.assert_not_called()
            if expected:
                user.PrintWindow.assert_called_once_with(42, 2, 2)

    def test_foreground_switch_prevents_window_capture(self):
        with patch.object(y, '_win_foreground', return_value=0), patch.object(y, '_windows_read') as capture:
            self.assertIsNone(y.window_image({'hwnd': 42}))
        capture.assert_not_called()  # no capture process for a window that is no longer in front

    def test_focus_does_not_attach_input_queues(self):
        user = Mock()
        user.GetForegroundWindow.return_value = 99
        with patch.object(C, 'WinDLL', return_value=user, create=True):
            self.assertTrue(y._win_focus(99))
        user.AttachThreadInput.assert_not_called()
        user.SetForegroundWindow.assert_called_once_with(99)

    def test_popup_position_uses_negative_monitor_work_area(self):
        self.assertEqual(y._popup_position((-1920, 0, 0, 1040), 640, 400), (-1280, 228))
        self.assertEqual(y._popup_position((0, -1080, 1920, -40), 640, 400), (640, -852))

    def test_monitor_uses_source_window_and_work_area(self):
        user = Mock()
        user.MonitorFromWindow.return_value = 55

        def info(_handle, pointer):
            work = pointer._obj.work
            work.left, work.top, work.right, work.bottom = -1920, 0, 0, 1040
            return 1
        user.GetMonitorInfoW.side_effect = info
        with patch.object(C, 'WinDLL', return_value=user, create=True):
            self.assertEqual(y._win_monitor(42), (-1920, 0, 0, 1040))
        user.MonitorFromWindow.assert_called_once_with(42, 2)

    def test_window_thread_lets_windows_scale_the_layout(self):
        # The popup lays out in fixed pixels while Tk sizes fonts in points. On a per-monitor-aware
        # thread at 200% the pixels stay raw and the fonts double, so text overflowed every card.
        # GDI scaling keeps the layout at 96 DPI and has Windows draw text and lines at the real DPI.
        for returned, expected in ((1, [-5]), (None, [-5, -1])):
            user = Mock()
            user.SetThreadDpiAwarenessContext.return_value = returned
            with self.subTest(returned=returned), patch.object(C, 'WinDLL', return_value=user, create=True):
                y._win_dpi()
                requested = [call.args[0].value for call in user.SetThreadDpiAwarenessContext.call_args_list]
                # never -4: before Windows 10 1809 it stays unaware, not raw pixels
                self.assertEqual(requested, [C.c_void_p(value).value for value in expected])

    @unittest.skipUnless(os.name == 'nt', 'Windows DPI contexts')
    def test_window_thread_sees_the_dpi_its_layout_is_written_for(self):
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest('tkinter yok')
        seen = {}

        def build():  # own thread: the context is per thread and must not leak into the test runner
            y._win_dpi()
            try:
                root = tk.Tk()
            except tk.TclError as exc:
                seen['skip'] = str(exc)
                return
            try:
                root.withdraw()
                seen['scaling'] = float(root.tk.call('tk', 'scaling'))
            finally:
                root.destroy()
        worker = threading.Thread(target=build, daemon=True)  # a stuck Tk must not hold the interpreter open
        worker.start()
        worker.join(30)
        self.assertFalse(worker.is_alive(), 'Tk did not open within 30 seconds')
        if 'skip' in seen:
            self.skipTest('Tk acilamadi: ' + seen['skip'])
        # 96 DPI in points: 12 pt is 16 px at every display scale, as the pixel layout assumes.
        # Tk derives it from the screen width rounded to whole millimetres (1366 px: 1.3349), so allow
        # that; the smallest real inflation, 125%, is 1.667.
        self.assertAlmostEqual(seen['scaling'], 96 / 72, delta=0.01)

    def test_each_clipboard_read_is_a_killable_reader_of_its_own(self):
        with patch.object(y, '_windows_read', side_effect=[{'error': 'timeout'}, {'text': 'new'}]) as read:
            self.assertEqual(y._windows_clipboard(), {'error': 'timeout'})
            self.assertEqual(y._windows_clipboard(), {'text': 'new'})
        self.assertEqual([call.args for call in read.call_args_list],
                         [('clipboard', {'snapshot': True}, 1.0, None)] * 2)

    def test_stop_timeout_and_failed_signal_are_errors(self):
        kernel = Mock()
        kernel.OpenEventW.return_value = 42
        kernel.SetEvent.return_value = 1
        with patch.object(y, '_win32', return_value=(Mock(), kernel)):
            with self.assertRaises(TimeoutError):
                y._windows_stop_listener(timeout=0)
            kernel.SetEvent.return_value = 0
            with self.assertRaises(OSError):
                y._windows_stop_listener(timeout=0)

    def test_job_assignment_precedes_resume_and_timeout_closes_job(self):
        kernel, process = Mock(), Mock()
        process._handle, process.pid = 12, 123
        process.wait.side_effect = [subprocess.TimeoutExpired('helper', 1), None]
        process.poll.return_value = None
        events = []
        kernel.AssignProcessToJobObject.side_effect = lambda *_: events.append('assign') or True
        kernel.CloseHandle.side_effect = lambda *_: events.append('close')
        with patch.object(y, '_windows_job', return_value=(kernel, 42)), \
                patch.object(y, '_windows_resume', side_effect=lambda _pid: events.append('resume')), \
                patch.object(y.subprocess, 'Popen', return_value=process) as popen:
            with self.assertRaises(subprocess.TimeoutExpired):
                y._windows_run(['helper'], 1, None, {})
        self.assertEqual(events, ['assign', 'resume', 'close'])
        self.assertTrue(popen.call_args.kwargs['creationflags'] & 4)
        process.kill.assert_called_once()
        with patch.object(y, '_windows_job', side_effect=OSError('job refused')), \
                patch.object(y.subprocess, 'Popen') as popen, self.assertRaises(OSError):
            y._windows_run(['helper'], 1, None, {})
        popen.assert_not_called()  # no job, no helper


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


if __name__ == '__main__':
    unittest.main()
