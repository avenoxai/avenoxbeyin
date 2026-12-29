import base64
from functools import partial
import ctypes
import errno
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from v3_in_process import run_here
from v3_package_helpers import ScratchDirectory, inherited_env, snapshot
from v3_yakala_window_helpers import listen, read_packet, seen
from v3_yakala_helpers import SCRIPTS, WINDOWS, InstalledCase, YakalaCase, yakala
from unittest.mock import patch
from v3_package_helpers import inherited_env
from v3_yakala_helpers import YakalaCase
from v3_yakala_window_helpers import listen, seen
from v3_yakala_helpers import SCRIPTS, yakala
import queue
import types
from v3_yakala_window_helpers import listen

# --- from v3_yakala_windows_test.py ---
MODULE = SCRIPTS / 'beyin_v3_yakala.py'

y = yakala
INBOX = '📥 000-Inbox/Yakala'

KEY = 'ctrl+alt+shift+f9'  # unlikely to be taken on a developer machine or a CI runner

def wait_until(check, seconds=30.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return bool(check())

class ConsoleOutputTest(InstalledCase):
    def _entry_here(self, *args):
        res = run_here(self.vault / 'beyin.py', ['yakala', *args], self.vault, self.env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        return json.loads(res.stdout.decode('utf-8'))

    def test_installed_json_round_trip_on_legacy_and_utf8_streams(self):
        note = 'Şifre ve Müşteri Arşiv notu, Iğdır'
        self.env['PYTHONIOENCODING'] = 'cp1254'
        self.assertEqual(self._entry_here('kur', '--kisayol-yok')['klasor'], INBOX)
        added = self._entry_here('ekle', '--metin', note)
        self.assertTrue((self.vault / added['path']).is_file())
        # Inspect bytes before decoding. A failed response after a successful save risks a duplicate.
        for encoding in ('cp1252', 'utf-8'):
            result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'yakala', 'liste'],
                                    capture_output=True, env=dict(self.env, PYTHONIOENCODING=encoding),
                                    cwd=self.vault, timeout=60, check=True)
            self.assertEqual(result.stdout.isascii(), encoding != 'utf-8')
            listing = json.loads(result.stdout)
            self.assertEqual(listing['bekleyen'], 1)
            self.assertEqual([row['baslik'] for row in listing['kartlar']], [note])
        row, = self._entry_here('isle', '--ses-yok')['kartlar']
        self.assertEqual((row['id'], row['durum']), (added['id'], 'cikarildi'))
        self.assertTrue(row['ham'].startswith(INBOX + '/.ham/'))
        before = snapshot(self.vault), snapshot(self.state)
        self.assertEqual(self._entry_here('durum')['klasor'], INBOX)
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

class TerminalTest(YakalaCase):
    @unittest.skipIf(WINDOWS, 'POSIX pseudo terminal')
    def test_human_text_survives_a_legacy_terminal(self):
        import pty
        master, slave = pty.openpty()
        with os.fdopen(master, 'rb', buffering=0) as screen, os.fdopen(slave, 'wb') as terminal:
            result = subprocess.run([sys.executable, str(MODULE),
                                     '--vault', str(self.vault), 'ekle', '--metin', 'Müşteri notu'],
                                    stdin=subprocess.DEVNULL, stdout=terminal, stderr=subprocess.PIPE,
                                    cwd=self.vault, env=inherited_env(PYTHONIOENCODING='cp1254', HOME=str(self.root)), timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            import select
            self.assertTrue(select.select([master], [], [], 1)[0])
            self.assertIn(b'? 000-Inbox/Yakala/', screen.read(4096))
        self.assertEqual(len(list((self.vault / INBOX).glob('*.md'))), 1)

    def test_stream_encodings(self):
        value = {'klasor': INBOX, 'baslik': 'Şifre ve Iğdır'}
        for name in ('utf-8', 'utf8', 'UTF8', 'cp65001', 'utf_8', 'cp1254', 'cp1252', 'cp857', 'ascii', 'latin-1'):
            with self.subTest(encoding=name), io.TextIOWrapper(io.BytesIO(), encoding=name) as stream:
                with patch.object(sys, 'stdout', stream):
                    self.assertEqual(yakala.main(['sablon'], vault=self.vault, state=self.state), 0)
                stream.flush()
                data = stream.buffer.getvalue()
                self.assertEqual(json.loads(data)['path'], INBOX)
                self.assertEqual(data.isascii(), name in ('cp1254', 'cp1252', 'cp857', 'ascii', 'latin-1'))
        for stream in (object(), io.StringIO(), Mock(encoding='utf-8', closed=True), Mock(encoding='bad', closed=False)):
            self.assertTrue(yakala._json_text(value, stream).isascii())
        value['ad'] = 'x\udcff'
        self.assertEqual(json.loads(yakala._json_text(value, Mock(encoding='utf-8', closed=False)).encode()), value)

@unittest.skipUnless(WINDOWS, 'the waiting window is a real Windows process')
class WarmWindowTest(unittest.TestCase):
    def top_level_windows(self, pid):
        user32 = ctypes.windll.user32
        found = []
        callback = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def each(hwnd, _param):
            owner = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(owner))
            if owner.value == pid:
                found.append(hwnd)
            return True
        user32.EnumWindows(callback(each), None)
        return found

    def assert_windows_answer(self, child):
        # #1399. Retry WM_NULL on busy runners but require every window to respond in one pass.
        send = ctypes.WinDLL('user32').SendMessageTimeoutW
        send.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t,
                         ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_size_t))
        send.restype = ctypes.c_ssize_t

        def responsive():
            self.assertIsNone(child.poll())
            windows = self.top_level_windows(child.pid)
            return windows and all(send(w, 0, 0, 0, 2, 2000, ctypes.byref(ctypes.c_size_t())) for w in windows)

        self.assertTrue(wait_until(responsive, 20))

    def test_idle_window_answers_messages_and_exits_on_eof_or_stop(self):
        for stop in (False, True):
            with self.subTest(stop=stop), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as vault:
                instance = 'a' * 32
                command = [sys.executable, str(MODULE), 'pencere', '--vault', vault, '--hazir', '--instance', instance]
                with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, env=inherited_env()) as child:
                    try:
                        watchdog = threading.Timer(120, child.kill)
                        watchdog.start()
                        self.assertEqual(json.loads(child.stdout.readline())['type'], 'READY')
                        self.assert_windows_answer(child)
                        if stop:
                            child.stdin.write(json.dumps(yakala._protocol_message('STOP', instance)).encode() + b'\n')
                            child.stdin.flush()
                        else:
                            child.stdin.close()
                        self.assertEqual(child.wait(15), 0)
                        self.assertNotIn(b'_enter_buffered_busy', child.stderr.read())
                    finally:
                        watchdog.cancel()
                        if child.poll() is None:
                            child.kill()

class BrowserUrlTest(unittest.TestCase):
    def test_only_public_http_addresses_are_tab_urls(self):
        for url in ('https://github.com/avenoxai', 'https://8.8.8.8/path', 'https://example.xn--p1ai/'):
            self.assertEqual(yakala.tab_url(url), url)
        for value in ('youtube.com/watch?v=abc\r\n', 'github.com/avenoxai', 'chrome://settings', 'yarim kalmis arama',
                      'http://127.0.0.1:8080/x', 'http://localhost:3000', 'http://10.0.0.1/', 'http://192.168.1.20', 'https://örnek.com',
                      'file:///C:/secret', 'https://user:pass@example.com/', 'https://[broken/', 'https://example.com:bad/', '', None):
            self.assertIsNone(yakala.tab_url(value), value)

    @unittest.skipUnless(WINDOWS, 'IsHungAppWindow is Windows only')
    def test_a_hung_window_is_not_asked_at_all(self):
        with patch.object(ctypes.windll.user32, 'IsHungAppWindow', return_value=1), \
                patch.object(yakala, '_windows_read') as read:
            self.assertIsNone(yakala.windows_browser_url(42, 'chrome'))
        read.assert_not_called()  # the isolated reader process is never started

    @unittest.skipUnless(WINDOWS, 'UI Automation is Windows only')
    def test_real_ui_automation_with_a_dead_window_gives_nothing_and_releases_com(self):
        # The real COM path end to end: ElementFromHandle fails on a closed handle and nothing escapes.
        self.assertIsNone(yakala.windows_browser_url(0, 'chrome'))
        seen = {}

        def run():
            with self.assertRaises(OSError):
                yakala._uia_address_bar(0, 'OmniboxViewViews')
            # Balanced: COM is not left initialised on the thread, so this is a fresh S_OK, not S_FALSE.
            seen['again'] = ctypes.windll.ole32.CoInitializeEx(None, 2)
            ctypes.windll.ole32.CoUninitialize()
        worker = threading.Thread(target=run)
        worker.start()
        worker.join(10)
        self.assertEqual(seen.get('again'), 0)

class WindowsCaptureModelTest(unittest.TestCase):
    def test_legacy_context_must_match_foreground_title(self):
        self.assertEqual(yakala._win_page_title('Video - YouTube - Opera Air', 'opera'), 'Video - YouTube')
        user = Mock()
        user.GetForegroundWindow.return_value = 42
        user.GetWindowTextW.side_effect = lambda _h, buffer, _n: setattr(buffer, 'value', 'Current') or 7
        with patch.object(ctypes, 'WinDLL', return_value=user, create=True):
            self.assertEqual(yakala._win_foreground({'pencere': 'Current'}), 42)
            self.assertEqual(yakala._win_foreground({'pencere': 'Previous'}), 0)
            self.assertEqual(yakala._win_foreground({'hwnd': 7, 'pencere': 'Current'}), 0)
            self.assertEqual(yakala._win_foreground({}), 0)
        with patch.object(yakala, '_win_foreground', return_value=0), \
                patch.object(yakala, 'windows_browser_url') as uia:
            context = yakala.windows_enrich({'url': 'https://example.com', 'uygulama': 'opera'})
            self.assertNotIn('url', context)
            uia.assert_not_called()

    def test_printwindow_and_both_gdi_selections_are_checked(self):
        for selection, copied, foreground, expected in (([4, 3], 1, [42, 42], True),
                ([0], 1, [42], False), ([4, 0], 1, [42], False),
                ([4, ctypes.c_void_p(-1).value], 1, [42], False),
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
                    patch.object(ctypes, 'WinDLL', side_effect=lambda name: user if name == 'user32' else gdi, create=True), \
                    patch.object(yakala, 'dib_to_png', return_value=(b'png', 2, 2)):
                self.assertEqual(bool(yakala._win_window_png(42)), expected)
            self.assertEqual(cleanup, ['dc', 'bitmap'])
            gdi.BitBlt.assert_not_called()
            if expected:
                user.PrintWindow.assert_called_once_with(42, 2, 2)

    def test_foreground_switch_prevents_window_capture(self):
        with patch.object(yakala, '_win_foreground', return_value=0), patch.object(yakala, '_windows_read') as capture:
            self.assertIsNone(yakala.window_image({'hwnd': 42}))
        capture.assert_not_called()  # no capture process for a window that is no longer in front

    def test_monitor_uses_source_window_and_work_area(self):
        user = Mock()
        user.MonitorFromWindow.return_value = 55
        user.GetForegroundWindow.return_value = 42
        user.SetThreadDpiAwarenessContext.side_effect = [0, 1]

        def info(_handle, pointer):
            work = pointer._obj.work
            work.left, work.top, work.right, work.bottom = -1920, 0, 0, 1040
            return 1
        user.GetMonitorInfoW.side_effect = info
        with patch.object(ctypes, 'WinDLL', return_value=user, create=True):
            self.assertEqual(yakala._win_monitor(42), (-1920, 0, 0, 1040))
            self.assertTrue(yakala._win_focus(42))
            user.AttachThreadInput.assert_not_called()
            yakala._win_dpi()
            self.assertEqual(user.SetThreadDpiAwarenessContext.call_count, 2)
        user.MonitorFromWindow.assert_called_once_with(42, 2)
        with patch.object(ctypes, 'WinDLL', side_effect=OSError('no dwmapi'), create=True):
            yakala._win_dwm(42)  # styling is optional

    def test_escape_follows_focus(self):
        for front, expected in [(42, 'consume'), (50, 'pass'), (99, None), (None, None)]:
            self.assertEqual(yakala._escape_scope(front, 42, 99), expected)

    @unittest.skipUnless(WINDOWS, 'Windows DPI contexts')
    def test_window_thread_sees_the_dpi_its_layout_is_written_for(self):
        # Tk and the DPI context must stay on a separate thread.
        def build():
            try:
                import tkinter as tk
            except ImportError:
                return
            yakala._win_dpi()
            try:
                root = tk.Tk()
            except tk.TclError:
                return
            try:
                values.append(float(root.tk.call('tk', 'scaling')))
            finally:
                root.destroy()
        values = []
        thread = threading.Thread(target=build, daemon=True)
        thread.start()
        thread.join(30)
        self.assertFalse(thread.is_alive())
        if not values:
            self.skipTest('Tk unavailable')
        self.assertAlmostEqual(values[0], 96 / 72, delta=0.01)

    def test_stop_timeout_and_failed_signal_are_errors(self):
        kernel = Mock()
        kernel.OpenEventW.return_value = 42
        kernel.SetEvent.return_value = 1
        with patch.object(yakala, '_win32', return_value=(Mock(), kernel)):
            with self.assertRaises(TimeoutError):
                yakala._windows_stop_listener(timeout=0)
            kernel.SetEvent.return_value = 0
            with self.assertRaises(OSError):
                yakala._windows_stop_listener(timeout=0)

    def test_job_assignment_precedes_resume_and_timeout_closes_job(self):
        kernel, process = Mock(), Mock()
        process._handle, process.pid = 12, 123
        process.wait.side_effect = [subprocess.TimeoutExpired('helper', 1), None]
        process.poll.return_value = None
        events = []
        kernel.AssignProcessToJobObject.side_effect = lambda *_: events.append('assign') or True
        kernel.CloseHandle.side_effect = lambda *_: events.append('close')
        with patch.object(yakala.os, 'name', 'nt'), patch.object(yakala.sys, 'platform', 'win32'), \
                patch.object(yakala, '_windows_job', return_value=(kernel, 42)), \
                patch.object(yakala, '_windows_resume', side_effect=lambda _pid: events.append('resume')), \
                patch.object(yakala.subprocess, 'Popen', return_value=process) as popen:
            with self.assertRaises(subprocess.TimeoutExpired):
                yakala._run_to_files(['helper'], 1, None, {}, None)
        self.assertEqual(events, ['assign', 'resume', 'close'])
        self.assertTrue(popen.call_args.kwargs['creationflags'] & 4)
        process.kill.assert_called_once()

    def test_clipboard_uses_a_reader_process(self):
        with patch.object(yakala, '_windows_read', return_value={'sequence': 3}) as read:
            self.assertEqual(yakala._windows_clipboard(), {'sequence': 3})
            self.assertEqual(read.call_args.args[0], 'clipboard')
        with patch.object(yakala, '_win_clipboard_payload', return_value={'text': 'copied', 'sequence': 3}):
            self.assertEqual(read_packet(yakala._windows_reader_main, 'clipboard', {}), {'text': 'copied', 'sequence': 3})

    def test_job_creation_failure_does_not_start_a_helper(self):
        with patch.object(yakala.os, 'name', 'nt'), patch.object(yakala.sys, 'platform', 'win32'), \
                patch.object(yakala, '_windows_job', side_effect=OSError('job refused')), \
                patch.object(yakala.subprocess, 'Popen') as popen:
            with self.assertRaises(OSError):
                yakala._run_to_files(['helper'], 1, None, {}, None)
        popen.assert_not_called()

@unittest.skipUnless(WINDOWS, 'Windows Job Objects; no desktop or clipboard access')
class WindowsJobTest(unittest.TestCase):
    def test_timeout_terminates_helper_and_grandchild(self):
        # The killed processes release their working folder a moment after they report exit.
        with ScratchDirectory(ignore_cleanup_errors=True) as directory:
            pid_file = Path(directory) / 'child.pid'
            script = ('import subprocess, sys, time; from pathlib import Path; '
                      'p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], '
                      'creationflags=subprocess.CREATE_NO_WINDOW); '
                      'Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(60)')
            with self.assertRaises(subprocess.TimeoutExpired):
                yakala._run_to_files([sys.executable, '-c', script, str(pid_file)], 3, directory, dict(os.environ), None)
            self.assertTrue(pid_file.exists(), 'helper must start before the timeout')
            kernel = ctypes.WinDLL('kernel32')
            kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32], ctypes.c_void_p
            kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = kernel.OpenProcess(0x1000, False, int(pid_file.read_text()))
            if handle:
                try:
                    code = ctypes.c_uint32()
                    def stopped():
                        return kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259
                    self.assertTrue(wait_until(stopped, 3), 'grandchild survived the closed job')
                finally:
                    kernel.CloseHandle(handle)

    def start_listener_in_job(self, allow_breakaway):
        """An agent's shell tool: the installing command runs in a kill job that closes when it returns."""
        script = ('import sys, beyin_v3_yakala as yakala; '
                  'print(yakala._windows_start_listener([sys.executable, "-c", "import time; time.sleep(60)"], None).pid)')
        owned = yakala._OwnedProcess([sys.executable, '-c', script], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     env=dict(os.environ, PYTHONPATH=str(MODULE.parent)), allow_breakaway=allow_breakaway)
        with owned.process.stdout as output:
            pid = int(output.readline())
        kernel = ctypes.WinDLL('kernel32')
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        handle = kernel.OpenProcess(0x100001, False, pid)  # SYNCHRONIZE, PROCESS_TERMINATE
        self.assertTrue(handle)
        self.addCleanup(kernel.CloseHandle, handle)
        self.addCleanup(kernel.TerminateProcess, handle, 1)
        owned.close()
        return kernel.WaitForSingleObject(handle, 2000) == 0x102  # WAIT_TIMEOUT: still running

    def test_the_listener_outlives_the_job_of_the_command_that_started_it(self):
        self.assertTrue(self.start_listener_in_job(allow_breakaway=True))

    def test_the_listener_still_starts_in_a_job_that_cannot_be_left(self):
        self.assertFalse(self.start_listener_in_job(allow_breakaway=False))

class FakeSession:
    """Shared by listener, broker and venv tests. Model one logon session with per-thread queues."""

    def __init__(self):
        self.changed = threading.Condition()
        self.objects, self.handles, self.hotkeys, self.queues = {}, {}, {}, {}
        self.calls, self.fail_wait, self.thread = [], False, threading.local()
        self.CreateEventW = lambda security, manual, initial, name: self._create('event', name, initial)
        self.CreateMutexW = lambda security, owner, name: self._create('mutex', name)
        self.OpenMutexW = partial(self._open, 'mutex')
        self.OpenEventW = partial(self._open, 'event')

    def install(self, test):
        test.enterContext(patch.object(yakala, '_WIN32', (self, self)))
        test.enterContext(patch.object(ctypes, 'get_last_error', lambda: getattr(self.thread, 'error', 0), create=True))
        test.enterContext(patch.object(ctypes, 'set_last_error', self.set_error, create=True))

    def set_error(self, value):
        self.thread.error = value

    def _handle(self, name):
        handle = max(self.handles, default=0x100) + 4
        self.handles[handle] = name
        return handle

    def _create(self, kind, name, signalled=False):
        with self.changed:
            self.set_error(183 if name in self.objects else 0)
            self.objects.setdefault(name, [kind, signalled])
            self.calls.append(('create-' + kind, name))
            return self._handle(name)

    def _open(self, kind, access, inherit, name):
        with self.changed:
            if name in self.objects and self.objects[name][0] == kind:
                return self._handle(name)
            self.set_error(2)

    def SetEvent(self, handle):
        with self.changed:
            self.objects[self.handles[handle]][1] = True
            self.changed.notify_all()
        return 1

    def CloseHandle(self, handle):
        with self.changed:
            name = self.handles.pop(handle)
            if name not in self.handles.values():
                del self.objects[name]
        return 1

    def RegisterHotKey(self, _window, _ident, modifiers, key):
        with self.changed:
            if (modifiers, key) in self.hotkeys:
                self.set_error(1409)
                return 0
            self.hotkeys[(modifiers, key)] = threading.get_ident()
            self.queues.setdefault(threading.get_ident(), [])
            self.calls.append(('register', (modifiers, key)))
        return 1

    def UnregisterHotKey(self, _window, _ident):
        with self.changed:
            for combination, owner in list(self.hotkeys.items()):
                if owner == threading.get_ident():
                    del self.hotkeys[combination]
        return 1

    def MsgWaitForMultipleObjects(self, count, handles, _all, _timeout, _mask):
        self.calls.append(('wait', None))
        if self.fail_wait:
            self.set_error(6)
            return 0xFFFFFFFF
        name = self.handles[handles[0]]
        with self.changed:
            queue = self.queues.setdefault(threading.get_ident(), [])
            if not self.changed.wait_for(lambda: self.objects[name][1] or queue, 60):
                return 0xFFFFFFFF
            return 0 if self.objects[name][1] else count

    def PeekMessageW(self, reference, _window, _low, _high, _remove):
        with self.changed:
            queue = self.queues.setdefault(threading.get_ident(), [])
            if not queue:
                return 0
            reference._obj.message = queue.pop(0)
        return 1

    def AllowSetForegroundWindow(self, pid):
        self.calls.append(('foreground', pid))
        return 1

    GetCurrentThreadId = staticmethod(threading.get_ident)

    def PostThreadMessageW(self, thread, message, _wparam, _lparam):
        with self.changed:
            self.queues.setdefault(thread, []).append(message)
            self.changed.notify_all()
        return 1

    def WaitForSingleObject(self, handle, _timeout):
        with self.changed:
            return 0 if self.objects[self.handles[handle]][1] else 0x102  # WAIT_TIMEOUT

    def press(self, modifiers, key):
        self.PostThreadMessageW(self.hotkeys[modifiers, key], 0x0312, 0, 0)

class ListenerFlowTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.other = self.root / 'Başka Beyin'
        self.other.mkdir()
        self.session = FakeSession()
        self.session.install(self)
        self.broker = Mock(error=None)
        self.broker.press.return_value = True
        self.broker_factory = self.enterContext(patch.object(yakala, '_WindowsPopupBroker', return_value=self.broker))
        self.listeners = []
        self.addCleanup(self.stop_all)

    def stop_all(self):
        yakala._windows_stop_listener(timeout=5)
        for thread, _result in self.listeners:
            thread.join(10)

    def listen(self, vault, spec='ctrl+alt+b', broker=False):
        """A listener on its own thread; with `broker`, one that already asked for its waiting window."""
        self.listeners.append(listen(vault, MODULE, spec, self.state))
        if broker:
            self.assertTrue(wait_until(lambda: self.broker_factory.called, 5))
        return self.listeners[-1]

    def test_registers_reports_opens_the_window_and_stops_by_name(self):
        thread, result = self.listen(self.vault, broker=True)
        self.assertEqual(list(self.session.hotkeys), [(0x4003, ord('B'))])
        self.assertTrue(yakala._windows_listener_running(self.vault))
        self.assertFalse(yakala._windows_listener_running(self.other))
        child = Mock(**{'poll.return_value': None})
        self.assertFalse(yakala._windows_listener_ok(self.vault, child, timeout=0))
        self.broker_factory.call_args.kwargs['on_ready']()
        self.assertTrue(yakala._windows_listener_ok(self.vault, child, timeout=0))
        child.poll.return_value = 1
        self.assertFalse(yakala._windows_listener_ok(self.vault, child, timeout=0))
        context = {'schema': 2, 'hwnd': 42, 'uygulama': 'chrome', 'pencere': 'Şifre & Müşteri'}
        with patch.object(yakala, 'windows_context', side_effect=[RuntimeError(), context, context, context]) as read:
            for _ in range(4):
                self.session.press(0x4003, ord('B'))
            self.assertTrue(wait_until(lambda: self.broker.press.call_count == 3, 5))
        self.assertTrue(all(call.kwargs == {'read_url': False} for call in read.call_args_list))
        self.assertEqual([call.args for call in self.broker.press.call_args_list], [(context,)] * 3)
        yakala._windows_stop_listener(self.other, timeout=1)
        self.assertTrue(thread.is_alive())
        self.broker.close.assert_not_called()
        yakala._windows_stop_listener(self.vault, timeout=5)
        thread.join(5)
        self.assertEqual(result, {'code': 0})
        self.broker.close.assert_called_once()
        self.assertEqual((self.session.hotkeys, self.session.objects, self.session.handles), ({}, {}, {}))

    def test_protocol_failure_stops_listener_instead_of_using_legacy_context(self):
        self.broker.error = 'IPC version mismatch'
        self.broker.press.return_value = False
        thread, result = self.listen(self.vault, broker=True)
        with patch.object(yakala, 'windows_context', return_value={'schema': 2, 'hwnd': 42}):
            self.session.press(0x4003, ord('B'))
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result['code'], 'IPC version mismatch')
        self.assertEqual(self.broker_factory.call_count, 1)

    def test_one_listener_per_session_and_install_moves_the_key(self):
        first, first_result = self.listen(self.vault)
        self.assertTrue(wait_until(lambda: yakala._windows_listener_running(self.vault), 10))
        again, again_result = self.listen(self.vault, 'ctrl+alt+k')
        again.join(10)
        self.assertEqual(again_result, {'code': 0})  # this vault's listener already runs
        second, second_result = self.listen(self.other, 'ctrl+alt+k')
        second.join(10)
        self.assertIsInstance(second_result['code'], str)
        self.assertEqual(list(self.session.hotkeys), [(0x4003, ord('B'))])

    def test_a_failed_wait_ends_the_listener_instead_of_spinning(self):
        self.session.fail_wait = True
        thread, result = self.listen(self.vault)
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertIsInstance(result['code'], str)
        self.assertEqual([name for name, _detail in self.session.calls].count('wait'), 1)
        self.assertEqual((self.session.hotkeys, self.session.objects), ({}, {}))

class FakeListenerProcess:
    started = []

    def __init__(self, command, **options):
        self.command, self.options = command, options
        vault, spec = (command[command.index(flag) + 1] for flag in ('--vault', '--tus'))
        self.thread, self.result = listen(vault, command[1], spec, None)
        self.started.append(self)

    def poll(self):
        return None if self.thread.is_alive() else self.result.get('code')

class InstallFlowTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory(prefix='v3-yakala-install-'))).resolve()
        self.session = FakeSession()
        FakeListenerProcess.started = []

        def shortcut(path, target, arguments):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(json.dumps({'target': str(target), 'arguments': arguments}), encoding='utf-8')
        self.session.install(self)
        for patcher in (patch.object(yakala, 'os', seen(os, name='nt')),
                        patch.object(yakala, 'sys', seen(sys, platform='win32')),
                        patch.object(yakala, '_windows_shortcut', shortcut),
                        patch.object(yakala.subprocess, 'Popen', FakeListenerProcess),
                        patch.object(yakala, '_WindowsPopupBroker', return_value=Mock(error=None)),
                        patch.object(yakala, '_windows_listener_ready', return_value=True),
                        patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': '', 'APPDATA': str(self.root / 'appdata'),
                                                'LOCALAPPDATA': str(self.root / 'localappdata')})):
            self.enterContext(patcher)
        self.addCleanup(self.stop_all)
        self.programs = self.root / 'appdata/Microsoft/Windows/Start Menu/Programs'
        self.shared = [self.programs / 'Beyne At.lnk', self.root / 'appdata/Microsoft/Windows/SendTo/Beyne At.lnk']

    def stop_all(self):
        yakala._windows_stop_listener(timeout=5)
        for process in FakeListenerProcess.started:
            process.thread.join(10)

    def vault(self, name):
        vault, state = self.root / name, self.root / ('state ' + name)
        vault.mkdir()
        # The listener finds its state through the vault, as an installed vault's does.
        (vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(state)}), encoding='utf-8')
        return vault, state

    def running(self, vault, state):
        return yakala.status(vault, state)['dinleyici_calisiyor']

    def test_the_key_moves_and_each_vault_removes_only_its_own(self):
        first, first_state = self.vault('Örnek Beyin')
        second, second_state = self.vault('Başka Beyin')

        installed = yakala.install(first, first_state)
        self.assertTrue(installed['kisayol_calisiyor'])
        link = yakala._windows_listener_link(first)
        runner = first_state / 'yakala' / MODULE.name
        self.assertTrue(link.exists() and runner.is_file() and all(p.is_file() for p in self.shared))
        process = FakeListenerProcess.started[-1]
        self.assertEqual(process.command[1:], [str(runner), 'dinle', '--vault', str(first), '--tus', 'ctrl+alt+b'])
        self.assertEqual((process.options['stdin'], process.options['stdout'], process.options['stderr']),
                         (subprocess.DEVNULL,) * 3)
        self.assertNotEqual(Path(process.options['cwd']), first)  # a listener inside the vault would lock the folder
        self.assertTrue(self.running(first, first_state))
        self.assertTrue(yakala.install(second, second_state, spec='ctrl+alt+k')['kisayol_calisiyor'])
        process.thread.join(10)
        self.assertEqual(process.poll(), 0)
        self.assertEqual(list(self.session.hotkeys), [(0x4003, ord('K'))])
        self.assertFalse(link.exists())
        other = yakala._windows_listener_link(second)
        yakala.uninstall(first, first_state)
        self.assertTrue(other.is_file() and all(p.is_file() for p in self.shared))
        self.assertTrue(self.running(second, second_state))
        yakala.uninstall(second, second_state)
        self.assertFalse(other.exists() or any(p.exists() for p in self.shared))
        self.assertEqual((self.session.hotkeys, self.session.objects, self.session.handles), ({}, {}, {}))

    def test_a_taken_key_is_reported_as_stopped(self):
        vault, state = self.vault('Örnek Beyin')
        self.session.hotkeys[(0x4003, ord('B'))] = -1  # another application owns the combination
        installed = yakala.install(vault, state)
        self.assertFalse(installed['kisayol_calisiyor'])
        self.assertIn('UYARI', yakala.human(installed, 'kur'))
        self.assertFalse(self.running(vault, state))
        self.assertIn('1409', (state / 'yakala/dinleyici.log').read_text(encoding='utf-8'))

    def test_a_3_9_0_install_keeps_state_without_an_owner(self):
        vault, state = self.vault('Örnek Beyin')
        for path in self.shared:  # what 3.9.0 wrote: the key lived in the Start menu entry's .Hotkey
            yakala._windows_shortcut(path, 'pythonw.exe', 'pencere')
        state.mkdir()
        (state / 'yakala.json').write_text(json.dumps({'schema': 1, 'kisayol': 'Ctrl+Alt+B', 'tus': 'ctrl+alt+b'}),
                                           encoding='utf-8')
        status = yakala.status(vault, state)
        self.assertEqual((status['kurulu'], status['dinleyici_calisiyor']), (True, None))
        self.assertNotIn('dinleyici', yakala.human(status, 'durum'))
        self.assertEqual(yakala.uninstall(vault, state)['kaldirilan'], ['Beyne At.lnk', 'Beyne At.lnk'])
        self.assertTrue((state / 'yakala.json').exists())

    def test_stop_timeout_aborts_install_before_any_writes(self):
        vault, state = self.vault('Örnek Beyin')
        before = snapshot(vault)
        with patch.object(yakala, '_windows_stop_listener', side_effect=TimeoutError('still running')), \
                patch.object(yakala, '_windows_shortcut') as shortcut:
            with self.assertRaises(TimeoutError):
                yakala.install(vault, state)
        shortcut.assert_not_called()
        self.assertEqual(snapshot(vault), before)
        self.assertFalse(state.exists())

class ShortcutWriterTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.link = self.root / 'kısayollar/Beyne At.lnk'

    def shell_save(self, command, **_options):
        text = base64.b64decode(command[-1]).decode('utf-16le')
        match = re.search(r"NameSpace\('([^']+)'\)\.ParseName\('([^']+)'\)", text)
        self.assertIsNotNone(match, text)
        self.script = text
        folder = Path(match.group(1).replace("''", "'"))
        self.assertEqual(folder.resolve(), Path(tempfile.gettempdir()).resolve())
        (folder / match.group(2).replace("''", "'")).write_bytes(b'shell-link')

    def test_unicode_link_is_staged_on_the_destination_drive_before_replacing(self):
        self.link.parent.mkdir()
        self.link.write_bytes(b'old-link')
        original_replace = os.replace

        def replace(source, destination):
            self.assertEqual(Path(source).parent, self.link.parent)
            self.assertEqual((Path(destination).read_bytes(), Path(source).read_bytes()), (b'old-link', b'shell-link'))
            return original_replace(source, destination)

        with patch.object(yakala.subprocess, 'run', side_effect=self.shell_save), \
                patch.object(yakala.os, 'replace', side_effect=replace) as replaced:
            yakala._windows_shortcut(self.link, 'pythonw.exe', 'dinle --vault "Şifre\'nin ’ 📥 kasası"')
        replaced.assert_called_once()
        text = self.script
        self.assertIn("'dinle --vault \"Şifre\'\'nin ’’ 📥 kasası\"'", text)
        self.assertEqual(self.link.read_bytes(), b'shell-link')
        self.assertEqual(list(self.link.parent.glob('.yakala-*')), [])

    def test_a_failed_or_empty_write_leaves_the_previous_link_or_none(self):
        for old in (None, b'old-link'):
            if old:
                self.link.parent.mkdir(exist_ok=True)
                self.link.write_bytes(old)
            for run, replace, error in (
                    (subprocess.CalledProcessError(1, ['powershell.exe']), os.replace, subprocess.CalledProcessError),
                    (subprocess.TimeoutExpired('powershell', 60), os.replace, subprocess.TimeoutExpired),
                    (OSError('COM failed'), os.replace, OSError), (None, os.replace, OSError),  # None: it wrote nothing
                    (self.shell_save, PermissionError(errno.EACCES, 'denied'), PermissionError)):
                with self.subTest(old=old, run=run), patch.object(yakala.subprocess, 'run', side_effect=run), \
                        patch.object(yakala.os, 'replace', side_effect=replace), self.assertRaises(error):
                    yakala._windows_shortcut(self.link, 'pythonw.exe', 'pencere')
                self.assertEqual(self.link.read_bytes() if self.link.exists() else None, old)
                self.assertEqual(list(self.link.parent.glob('.yakala-*')), [])

def shell_link(link, script):
    source = ("$ErrorActionPreference = 'Stop'\n"
              '$l = (New-Object -ComObject Shell.Application).NameSpace(' + yakala._ps_quote(link.parent) +
              ').ParseName(' + yakala._ps_quote(link.name) + ').GetLink\n' + script)
    encoded = base64.b64encode(source.encode('utf-16le')).decode('ascii')
    subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                   capture_output=True, timeout=120, check=True)

def read_shortcut(link, scratch):
    out = Path(scratch) / 'shortcut.json'
    shell_link(link, '$o = @{ target = $l.Path; arguments = $l.Arguments; hotkey = [int]$l.Hotkey }\n'
               '[IO.File]::WriteAllText(' + yakala._ps_quote(out) + ', (ConvertTo-Json $o), (New-Object Text.UTF8Encoding $false))')
    return json.loads(out.read_text(encoding='utf-8'))

def split_arguments(line):
    """The argument vector the Windows parser makes of a shortcut's argument string."""
    from ctypes import wintypes
    shell32 = ctypes.WinDLL('shell32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    shell32.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    count = ctypes.c_int()
    parsed = shell32.CommandLineToArgvW('program ' + line, ctypes.byref(count))
    try:
        return [parsed[index] for index in range(1, count.value)]
    finally:
        kernel32.LocalFree(parsed)

def hotkey_user32():
    from ctypes import wintypes
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.UnregisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.PostThreadMessageW.restype = wintypes.BOOL
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    return user32

def try_hotkey(spec):
    """(registered, error) for a combination taken and released on this thread."""
    user32 = hotkey_user32()
    modifiers, key = yakala._windows_hotkey_vk(spec)
    if not user32.RegisterHotKey(None, 77, modifiers, key):
        return False, ctypes.get_last_error()
    user32.UnregisterHotKey(None, 77)
    return True, 0

@unittest.skipUnless(WINDOWS, 'real Win32: RegisterHotKey, named mutex and event, shell link shortcuts')
class WindowsListenerTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory(prefix='v3-yakala-win-', ignore_cleanup_errors=True))).resolve()
        self.vault = self.root / "Örnek Beyin & Şifre'nin \u2019 📥 kasası"
        self.other = self.root / 'Başka Beyin'
        for number, vault in enumerate((self.vault, self.other)):
            vault.mkdir()
            state = self.root / ('state-' + str(number))
            (vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(state)}), encoding='utf-8')
        self.state = self.root / 'state-0'
        self.env = inherited_env(PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8', APPDATA=str(self.root / 'appdata'))
        self.enterContext(patch.dict(os.environ, {'APPDATA': self.env['APPDATA']}))
        self.processes = []
        self.addCleanup(self.stop_all)

    def stop_all(self):
        yakala._windows_stop_listener(timeout=10)
        for process in self.processes:
            if process.poll() is None:
                process.kill()  # by the handle this test owns, never by a process id
            process.wait(30)

    def need_hotkeys(self):
        registered, error = try_hotkey(KEY)
        if not registered:
            self.skipTest(f'{KEY} unavailable (Windows error {error})')

    def listener(self, vault, spec=KEY):
        process = subprocess.Popen([sys.executable, str(MODULE), 'dinle', '--vault', str(vault), '--tus', spec],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   env=self.env, creationflags=subprocess.CREATE_NO_WINDOW)
        self.processes.append(process)
        return process

    def test_a_taken_key_exits_once_with_a_reason(self):
        self.need_hotkeys()
        user32 = hotkey_user32()
        modifiers, key = yakala._windows_hotkey_vk(KEY)
        self.assertTrue(user32.RegisterHotKey(None, 78, modifiers, key))  # this test is the other application
        try:
            process = self.listener(self.vault)
            self.assertEqual(process.wait(60), 1)
            self.assertFalse(yakala._windows_listener_running(self.vault))
            self.assertFalse(yakala._windows_listener_ok(self.vault, process, timeout=30))
        finally:
            user32.UnregisterHotKey(None, 78)
        self.assertIn(KEY + ' (Windows hata 1409)', (self.state / 'yakala/dinleyici.log').read_text(encoding='utf-8'))
        process = self.listener(self.vault)
        self.assertTrue(wait_until(lambda: yakala._windows_listener_running(self.vault) or process.poll() is not None))
        self.assertTrue(yakala._windows_listener_running(self.vault))
        self.assertFalse(yakala._windows_listener_running(self.other))
        self.assertEqual(try_hotkey(KEY), (False, 1409))  # ERROR_HOTKEY_ALREADY_REGISTERED: the listener holds it
        self.assertEqual(self.listener(self.vault).wait(60), 0)  # this vault's listener already runs
        self.assertEqual(self.listener(self.other, 'ctrl+alt+shift+f8').wait(60), 1)  # one listener per session
        self.assertIn('Baska bir vault', (self.root / 'state-1/yakala/dinleyici.log').read_text(encoding='utf-8'))
        yakala._windows_stop_listener(self.other, timeout=2)  # another vault's uninstall
        self.assertIsNone(process.poll())
        yakala._windows_stop_listener(self.vault, timeout=30)
        self.assertEqual(process.wait(60), 0)
        self.assertFalse(yakala._windows_listener_running(self.vault))
        self.assertEqual(try_hotkey(KEY), (True, 0))  # and the key is free again

    def test_key_press_opens_the_window(self):
        self.need_hotkeys()
        broker = Mock(error=None)
        broker.press.return_value = True
        with patch.object(yakala, '_WindowsPopupBroker', return_value=broker) as factory:
            thread, result = listen(self.vault, MODULE, KEY, self.state)
            try:
                self.assertTrue(wait_until(lambda: factory.called, 10))
                self.assertTrue(hotkey_user32().PostThreadMessageW(thread.native_id, 0x0312, 1, 0))
                self.assertTrue(wait_until(lambda: broker.press.called, 10))
            finally:
                yakala._windows_stop_listener(self.vault, timeout=10)
                thread.join(10)
        self.assertEqual(result, {'code': 0})
        sent = broker.press.call_args.args[0]
        self.assertNotIn('url', sent)  # the hotkey thread never calls UIA
        broker.close.assert_called_once()

@unittest.skipUnless(WINDOWS, 'real Win32: `kur`, `durum` and `kaldir` with the listener')
class WindowsInstalledTest(InstalledCase):
    def entry(self, *args, reply=''):
        res = run_here(self.vault / 'beyin.py', ['yakala', *args], self.vault, self.env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        return json.loads(res.stdout.decode('utf-8'))

    def setUp(self):
        super().setUp()
        self.appdata = Path(self.env['APPDATA']).resolve()
        self.env['APPDATA'] = str(self.appdata)
        self.start(patch.dict(os.environ, APPDATA=str(self.appdata)))
        self.addCleanup(yakala._windows_stop_listener, timeout=10)

    def test_install_status_and_uninstall(self):
        programs = self.appdata / 'Microsoft/Windows/Start Menu/Programs'
        start, startup = programs / 'Beyne At.lnk', programs / 'Startup'
        sendto = self.appdata / 'Microsoft/Windows/SendTo/Beyne At.lnk'
        link = yakala._windows_listener_link(self.vault)
        self.assertEqual(link.parent, startup)
        # Rewrite a 3.9.0 shortcut that carried Ctrl+Alt+B inside the file itself.
        args = [str(self.vault / "Örnek Beyin & Şifre'nin ’ 📥"), '--tus', KEY]
        yakala._windows_shortcut(start, sys.executable, yakala._argline(args))
        shell_link(start, '$l.Hotkey = 0x0642\n$l.Save()')
        written = read_shortcut(start, self.root)
        self.assertTrue(written['hotkey'])
        self.assertEqual(split_arguments(written['arguments']), args)
        stale = [startup / 'Beyne At Dinleyici 00000000.lnk', startup / 'Beyne At Dinleyici.lnk']
        for path in stale:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'')
        self.assertIsNone(self.entry('durum')['dinleyici_calisiyor'])  # no listener of this vault: unknown, not "stopped"

        can_register, error = try_hotkey(KEY)
        installed = self.entry('kur', '--tus', KEY)
        self.assertEqual(installed['kisayol'], 'Ctrl+Alt+Shift+F9')
        if can_register:
            self.assertTrue(installed['kisayol_calisiyor'])
        self.assertTrue(link.is_file() and sendto.is_file())
        self.assertEqual([path.exists() for path in stale], [False, False])  # the key moved to this vault
        self.assertEqual(read_shortcut(start, self.root)['hotkey'], 0)  # the listener owns the key now
        written = read_shortcut(link, self.root)
        runner = self.state.resolve() / 'yakala' / MODULE.name
        self.assertEqual(split_arguments(written['arguments']),
                         [str(runner), 'dinle', '--vault', str(self.vault.resolve()), '--tus', KEY])
        self.assertIn(Path(written['target']).name.lower(), ('pythonw.exe', 'python.exe'))
        self.assertTrue(runner.is_file())

        before = (snapshot(self.vault), snapshot(self.state), snapshot(self.appdata))
        status = self.entry('durum')
        self.assertEqual((snapshot(self.vault), snapshot(self.state), snapshot(self.appdata)), before)  # read-only
        self.assertEqual(status['dinleyici_calisiyor'], installed['kisayol_calisiyor'])
        self.assertEqual(yakala._windows_listener_running(self.vault), installed['kisayol_calisiyor'])
        if can_register:
            self.assertEqual(try_hotkey(KEY), (False, 1409))

        removed = self.entry('kaldir')
        self.assertIn(link.name, removed['kaldirilan'])
        self.assertFalse(link.exists() or runner.exists() or sendto.exists() or start.exists())
        self.assertFalse(yakala._windows_listener_running(self.vault))
        if can_register:
            self.assertEqual(try_hotkey(KEY), (True, 0))
        self.assertIsNone(self.entry('durum')['dinleyici_calisiyor'])
        self.assertEqual(self.entry('kaldir')['kaldirilan'], [])  # twice is harmless

# --- from v3_yakala_windows_venv_test.py ---
class WindowsVenvCommandTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.venv, self.base = self.root / 'env/Scripts', self.root / 'base'
        for folder in (self.venv, self.base):
            folder.mkdir(parents=True)
            for name in ('python.exe', 'pythonw.exe'):
                (folder / name).touch()
        self.simulate()
        self.launch = self.enterContext(patch.object(y, '_OwnedProcess', side_effect=OSError))

    def simulate(self, platform='win32', venv=True, folder=None):
        fake = seen(sys, platform=platform, executable=str((folder or self.venv) / 'pythonw.exe'),
                    _base_executable=str(self.base / 'pythonw.exe'), base_prefix=str(self.base),
                    prefix=str(self.venv.parent if venv else self.base))
        self.start(patch.object(y, 'sys', fake))

    def check_launch(self, folder, redirect=False):
        args, kwargs = self.launch.call_args
        env = kwargs['env']
        self.assertEqual(args[0][0], str(folder / 'python.exe'))
        expected = str(self.venv / 'python.exe') if redirect else os.environ.get('__PYVENV_LAUNCHER__')
        self.assertEqual(env.get('__PYVENV_LAUNCHER__'), expected)
        self.assertEqual(env.get('PYTHONIOENCODING'), 'utf-8')
        return args[0], env

    def test_listener_starts_the_base_interpreter_with_the_venv_named(self):
        FakeSession().install(self)
        with patch.object(y, '_clipboard_sequence', return_value=10):
            thread, result = listen(self.vault, MODULE, 'ctrl+alt+b', self.state)
            try:
                thread.join(10)  # A failed popup must wake the listener without another key press.
                self.assertEqual(result, {'code': 'OSError'})
            finally:
                if thread.is_alive():
                    y._windows_stop_listener(self.vault, timeout=5)
                thread.join(10)
        self.assertFalse(thread.is_alive())
        command, env = self.check_launch(self.base, True)
        self.assertEqual(command[2:5], ['pencere', '--vault', str(self.vault.resolve())])
        self.assertIn('--hazir', command)
        self.assertTrue(env.get('TMP'))

    def test_only_a_windows_venv_with_a_usable_base_needs_a_redirect(self):
        for case, config, folder in [('venv', {}, self.base), ('plain', dict(venv=False, folder=self.base), self.base),
                                     ('packaged', dict(venv=False), self.venv), ('posix', dict(platform='linux'), self.venv),
                                     ('missing', {}, self.venv)]:
            with self.subTest(case=case):
                if case == 'missing':
                    for exe in self.base.glob('*.exe'):
                        exe.unlink()
                self.simulate(**config)
                self.launch.reset_mock()
                self.assertEqual(y._windows_read('clipboard', {}, 1.0), {'error': 'reader-failed'})
                command, _ = self.check_launch(folder, case == 'venv')
                self.assertEqual(command[2:], ['_win-read', 'clipboard'])

POPUP = '''
import json, os, sys
instance = sys.argv[sys.argv.index('--instance') + 1]
with open(os.environ['YAKALA_VENV_TEST_OUT'], 'w', encoding='utf-8') as out:
    json.dump({'pid': os.getpid(), 'prefix': sys.prefix}, out)
message = dict(type='READY', instance=instance, schema=%d, version=%r, hwnd=4242, pid=os.getpid())
sys.stdout.buffer.write(json.dumps(message).encode() + b'\\n')
sys.stdout.buffer.flush()
sys.stdin.buffer.readline()
'''

DRIVER = """
import json, queue, sys
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as y
ready = queue.Queue()
broker = y._WindowsPopupBroker(lambda *extra: [y._windows_python(), sys.argv[2], *extra], grant=lambda pid: True,
                               log=lambda text: None, validate_window=lambda hwnd, pid: True,
                               on_ready=lambda: ready.put(True), on_failure=lambda: ready.put(False))
try:
    if not ready.get(timeout=60) or broker.error:
        raise RuntimeError(broker.error)
    print(json.dumps(dict(started=broker.owned.process.pid, prefix=sys.prefix)))
finally:
    broker.close()
"""

@unittest.skipUnless(WINDOWS, 'the venv redirector exists only on Windows')
class RealWindowsVenvTest(YakalaCase):
    def test_popup_from_a_venv_is_accepted_and_keeps_the_venv(self):
        import venv
        root = self.root
        venv.EnvBuilder(with_pip=False, symlinks=False).create(root / 'env')
        popup = self.file('popup.py', POPUP % (y.WIN_CAPTURE_SCHEMA, y.WIN_CAPTURE_VERSION))
        out = root / 'popup.json'
        env = inherited_env(YAKALA_VENV_TEST_OUT=str(out), PYTHONDONTWRITEBYTECODE='1')
        env.pop('__PYVENV_LAUNCHER__', None)
        done = subprocess.run([str(root / 'env/Scripts/python.exe'), '-c', DRIVER, str(SCRIPTS), str(popup)],
                              env=env, capture_output=True, text=True, timeout=180)
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        child = json.loads(out.read_text(encoding='utf-8'))
        self.assertEqual(os.path.normcase(child['prefix']), os.path.normcase(result['prefix']))
        self.assertEqual(child['pid'], result['started'])

# --- from v3_yakala_pipe_test.py ---
CHILD = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as y
pipe = y._JsonPipe(sys.stdin.buffer, sys.stdout.buffer)
for part in (b'{"type":"REA', b'DY"}\n{"type":"ACTIVE"}\n'):
    time.sleep(0.08)
    sys.stdout.buffer.write(part)
    sys.stdout.buffer.flush()
while not pipe.failed.wait(0.01):
    message = pipe.receive()
    if message is not None:
        pipe.send({'echo': message})
pipe.finish()
"""

class RealPipeTest(unittest.TestCase):
    def test_delayed_split_packets_then_eof(self):
        owned = yakala._OwnedProcess([sys.executable, '-c', CHILD, str(SCRIPTS)], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=inherited_env())
        self.addCleanup(owned.close)
        child = owned.process
        pipe = yakala._JsonPipe(child.stdout, child.stdin)
        self.addCleanup(pipe.finish)

        def receive():
            end = time.monotonic() + 10
            while time.monotonic() < end:
                message = pipe.receive()
                if message is not None:
                    return message
                self.assertFalse(pipe.failed.wait(0.01), 'disconnected before EOF')
            self.fail('packet timed out')

        self.assertEqual([receive(), receive()], [{'type': 'READY'}, {'type': 'ACTIVE'}])
        for part in (b'{"type":"ACT', b'IVATE","capture_id":"', b'ab"}\n'):
            child.stdin.write(part)
            child.stdin.flush()
            self.assertFalse(pipe.failed.wait(0.05))
        self.assertEqual(receive(), {'echo': {'type': 'ACTIVATE', 'capture_id': 'ab'}})
        self.assertTrue(pipe.send({'type': 'STOP'}))
        self.assertEqual(receive(), {'echo': {'type': 'STOP'}})
        self.assertIsNone(child.poll())
        child.stdin.close()
        self.assertEqual(child.wait(timeout=10), 0)
        self.assertTrue(pipe.failed.wait(5))

# --- from v3_yakala_broker_test.py ---
RELEASED_3_12_0 = {'schema': 3, 'version': 'win-capture-2026.10.13-r2'}

CURRENT_MESSAGE, CURRENT_VALID = y._protocol_message, y._protocol_valid

LISTENER_KINDS = ('ACTIVATE', 'FOCUS', 'STOP')

def released_message(kind, instance, **fields):
    return dict(type=kind, instance=instance, schema=RELEASED_3_12_0['schema'],
                version=RELEASED_3_12_0['version'], **fields)

def released_valid(message, instance, kinds):
    return (isinstance(message, dict) and message.get('type') in kinds and message.get('instance') == instance
            and type(message.get('schema')) is int and message['schema'] == RELEASED_3_12_0['schema']
            and message.get('version') == RELEASED_3_12_0['version'])

class PopupModel:
    def __init__(self, test, instance, mode, pid):
        self.test, self.instance, self.mode = test, instance, mode
        self.failed, self.packets = threading.Event(), queue.Queue()
        self.ready_seen = self.eof_queued = self.done_seen = False
        self.exit_seen, self.reader_release = threading.Event(), threading.Event()
        self.sent = []
        self.message = released_message if mode == 'released_3_12_0' else CURRENT_MESSAGE
        self.process = types.SimpleNamespace(pid=pid, returncode=None, stdin=self, stdout=self)
        self.process.poll = self.poll
        self.read_thread = threading.Thread(target=self.read_final, daemon=True)
        self.read_thread.start()
        if mode != 'warm_timeout':
            self.packets.put(self.message('READY', instance, hwnd=111, pid=pid))

    def poll(self):
        if self.process.returncode is not None:
            self.exit_seen.set()
        return self.process.returncode

    def read_final(self):
        if self.mode not in ('exit_delayed_done', 'exit_stuck_reader'):
            return
        # The reader cannot queue DONE until the broker has observed process exit.
        if not self.exit_seen.wait(5):
            return
        if self.mode == 'exit_stuck_reader':
            self.reader_release.wait(10)
        else:
            time.sleep(0.02)
            self.packets.put(self.message('DONE', self.instance, capture_id=self.capture_id))
        self.failed.set()  # reader EOF, after its final packet has been queued

    def receive(self):
        try:
            message = self.packets.get_nowait()
        except queue.Empty:
            if (self.mode in ('eof_delayed_done', 'eof_delayed_active_done')
                    and hasattr(self, 'capture_id') and not self.eof_queued):
                # The reader queues its final packets after receive() saw an empty queue,
                # then publishes EOF before the broker checks the failed flag.
                self.eof_queued = True
                if self.mode == 'eof_delayed_active_done':
                    self.packets.put(self.message('ACTIVE', self.instance, capture_id=self.capture_id))
                self.packets.put(self.message('DONE', self.instance, capture_id=self.capture_id))
                self.failed.set()
            return None
        if message['type'] == 'READY':
            self.ready_seen = True
        if self.mode == 'exit_ready' and message['type'] == 'READY':
            self.process.returncode = 1
        if self.mode in ('exit_delayed_done', 'exit_stuck_reader') and message['type'] == 'ACTIVE':
            self.process.returncode = 1
        if message['type'] == 'DONE':
            self.done_seen = True
            if self.mode in ('eof_delayed_done', 'eof_delayed_active_done'):
                self.process.returncode = 0
        return message

    def send(self, message):
        self.sent.append(message)
        if message['type'] == 'ACTIVATE':
            self.capture_id = message['capture_id']
            if self.mode not in ('activation_timeout', 'eof_delayed_active_done'):
                self.packets.put(self.message('ACTIVE', self.instance, capture_id=message['capture_id']))
        if message['type'] == 'STOP':
            self.process.returncode = 0
        return True

    def close(self):
        if self.test.fail_cleanup:
            raise subprocess.TimeoutExpired('fake-popup', 2)
        self.process.returncode = 0
        self.test.events.append(('reaped', self.process.pid))

    def finish(self, timeout=0):
        pass

class BrokerRecoveryTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.session = FakeSession()
        self.owners, self.brokers, self.events, self.overlaps = [], [], [], []
        self.modes = []
        self.fail_cleanup = False
        self.listener = None
        broker_class = y._WindowsPopupBroker
        def make_broker(*args, **kwargs):
            broker = broker_class(*args, validate_window=lambda hwnd, pid: hwnd == 111, **kwargs)
            self.brokers.append(broker)
            return broker
        self.session.install(self)
        self.enterContext(patch.multiple(broker_class, WARM_TIMEOUT=0.08, ACTIVE_TIMEOUT=0.08, RETRY_DELAY=0.02))
        self.enterContext(patch.multiple(y, _clipboard_sequence=lambda: 10, windows_context=lambda read_url=True: {'schema': 2, 'hwnd': 42},
                                         _OwnedProcess=self.spawn, _JsonPipe=lambda reader, writer: reader,
                                         _WindowsPopupBroker=make_broker))
        self.addCleanup(self.stop)

    def spawn(self, command, **options):
        alive = [owner.process.pid for owner in self.owners if owner.process.poll() is None]
        if alive:
            self.overlaps.append(alive)
            raise AssertionError('replacement spawned before the previous owner died')
        mode = self.modes.pop(0) if self.modes else 'normal'
        instance = command[command.index('--instance') + 1]
        owner = PopupModel(self, instance, mode, 100 + len(self.owners))
        self.events.append(('spawn', owner.process.pid))
        self.owners.append(owner)
        return owner

    def start(self, *modes):
        self.modes = list(modes)
        self.listener, self.result = listen(self.vault, MODULE, 'ctrl+alt+b', self.state)
        self.assertTrue(wait_until(lambda: bool(self.brokers), 5))
        return self.brokers[0]

    def stop(self):
        for owner in self.owners:
            owner.reader_release.set()
        if self.listener:
            y._windows_stop_listener(self.vault, timeout=5)
            self.listener.join(5)
            self.assertFalse(self.listener.is_alive())
        self.fail_cleanup = False
        for broker in self.brokers:
            if not broker.thread.is_alive():
                broker._drop()

    def log(self):
        try:
            return (self.state / 'yakala/dinleyici.log').read_text(encoding='utf-8')
        except OSError:
            return ''

    def ready(self):
        handle = self.session.OpenEventW(0, False, y._windows_ready_event(self.vault))
        if not handle:
            return False
        try:
            return self.session.WaitForSingleObject(handle, 0) == 0
        finally:
            self.session.CloseHandle(handle)

    def assert_recovered(self, count=2):
        self.assertTrue(wait_until(lambda: len(self.owners) == count and self.owners[-1].ready_seen
                                   and self.ready(), 5), self.log())
        self.assertTrue(self.listener.is_alive())
        self.assertIsNone(self.brokers[0].error)
        self.assertEqual(list(self.session.hotkeys), [(0x4003, ord('B'))])
        self.assertEqual(self.overlaps, [])
        old, new = (owner.process.pid for owner in self.owners[-2:])
        self.assertLess(self.events.index(('reaped', old)), self.events.index(('spawn', new)))

    def press(self):
        self.session.press(0x4003, ord('B'))

    def test_activation_timeout_does_not_replay_capture_and_next_key_works(self):
        ready = threading.Event()
        spawn = self.spawn
        def delayed(*args, **kwargs):
            ready.wait(5)
            return spawn(*args, **kwargs)
        with patch.object(y, '_OwnedProcess', delayed):
            broker = self.start('activation_timeout', 'normal')
            broker.press({'schema': 2, 'hwnd': 42})
            broker.press({'schema': 2, 'hwnd': 99})
            ready.set()
        self.assert_recovered()
        self.assertEqual(self.owners[1].sent, [])
        self.assertIn('DONE olmadan', self.log())
        self.press()
        self.assertTrue(wait_until(lambda: bool(self.owners[1].sent), 5))
        before, after = self.owners[0].sent[0], self.owners[1].sent[0]
        self.assertEqual((before['type'], after['type']), ('ACTIVATE', 'ACTIVATE'))
        self.assertEqual(before['context']['hwnd'], 42)
        self.assertNotEqual(before['capture_id'], after['capture_id'])
        self.assertNotEqual(before['instance'], after['instance'])
        self.assertEqual(sum(m['type'] == 'ACTIVATE' for m in self.owners[0].sent), 1)

    def test_final_packets_before_eof_or_after_exit_do_not_replay_the_capture(self):
        self.start('exit_delayed_done', 'eof_delayed_done', 'eof_delayed_active_done', 'normal')
        for count in range(2, 5):
            self.press()
            self.assert_recovered(count)
            previous = self.owners[-2]
            self.assertTrue(previous.done_seen)
            self.assertEqual(sum(m['type'] == 'ACTIVATE' for m in previous.sent), 1)
            self.assertEqual(self.owners[-1].sent, [])
            self.assertNotIn('gecici hata', self.log())

    def test_stuck_reader_after_exit_has_bounded_wait_and_does_not_replay_capture(self):
        self.start('exit_stuck_reader', 'normal')
        self.press()
        self.assert_recovered()
        self.assertTrue(self.owners[0].read_thread.is_alive())
        self.assertFalse(self.owners[0].done_seen)
        self.assertEqual(self.owners[1].sent, [])
        self.assertIn('1/3 gecici hata', self.log())

    def test_third_recent_failure_wakes_listener_and_releases_hotkey(self):
        broker = self.start('warm_timeout', 'exit_ready', 'warm_timeout')
        self.listener.join(5)
        self.assertFalse(self.listener.is_alive())
        self.assertIn('3/3 gecici hata', broker.error)
        self.assertEqual((self.result['code'], self.session.hotkeys), (broker.error, {}))
        self.assertFalse(y._windows_listener_running(self.vault))
        self.assertEqual(len(self.owners), 3)
        self.assertTrue(all(owner.process.poll() is not None for owner in self.owners))
        self.assertEqual(self.overlaps, [])

    def test_cleanup_failure_is_terminal_and_keeps_ownership(self):
        self.fail_cleanup = True
        broker = self.start('warm_timeout')
        self.listener.join(5)
        self.assertFalse(self.listener.is_alive())
        self.assertEqual(broker.error, 'TimeoutExpired')
        self.assertIs(broker.owned, self.owners[0])
        self.assertEqual((len(self.owners), self.overlaps, self.session.hotkeys), (1, [], {}))

    def capture_round_trip(self, mode, valid):
        self.start(mode, mode)
        self.assertTrue(wait_until(lambda: self.owners and self.owners[0].ready_seen and self.ready(), 5))
        first = self.owners[0]
        self.press()
        self.assertTrue(wait_until(lambda: hasattr(first, 'capture_id'), 5))
        broker = self.brokers[0]
        for _ in range(3):
            self.assertTrue(broker.press(dict(schema=2, hwnd=99, pencere='other window')))
        self.assertTrue(wait_until(lambda: any(m['type'] == 'FOCUS' for m in first.sent), 5))
        self.assertEqual([m['type'] for m in first.sent].count('ACTIVATE'), 1)
        self.assertTrue(all(m['capture_id'] == first.capture_id for m in first.sent))
        first.packets.put(first.message('DONE', first.instance, capture_id=first.capture_id))
        first.process.returncode = 0
        self.assert_recovered()
        self.assertTrue(first.done_seen)
        self.assertNotIn('gecici hata', self.log())
        for message in first.sent:
            self.assertTrue(valid(message, first.instance, LISTENER_KINDS), message)

    def test_all_wire_kinds_remain_compatible_including_error_and_stop(self):
        instance = 'a' * 32
        for kind in ('READY', 'ACTIVE', 'DONE', 'ERROR', *LISTENER_KINDS):
            self.assertTrue(released_valid(CURRENT_MESSAGE(kind, instance), instance, (kind,)), kind)
            self.assertTrue(CURRENT_VALID(released_message(kind, instance), instance, (kind,)), kind)

    def test_old_listener_after_update(self):
        with patch.object(y, '_protocol_message', released_message), patch.object(y, '_protocol_valid', released_valid):
            self.capture_round_trip('normal', CURRENT_VALID)

    def test_old_popup_after_rollback(self):
        self.capture_round_trip('released_3_12_0', released_valid)

class JsonPipeDirectTest(unittest.TestCase):
    def test_malformed_message_is_terminal(self):
        pipe = y._JsonPipe(io.BytesIO(b'invalid\n{"type":"READY"}\n'), io.BytesIO())
        self.addCleanup(pipe.finish)
        self.assertTrue(pipe.failed.wait(1))
        self.assertIsNone(pipe.receive())

    def test_activation_reaches_the_reader_over_a_real_pipe(self):
        read, write = os.pipe()
        pipe = y._JsonPipe(os.fdopen(read, 'rb'), os.fdopen(write, 'wb'))
        self.addCleanup(pipe.finish)
        self.addCleanup(pipe.writer.close)
        message = released_message('ACTIVATE', 'a' * 32, context={'pencere': 'Şehir'})
        self.assertTrue(pipe.send(message))
        self.assertTrue(wait_until(lambda: pipe.receive() == message, 5))

if __name__ == '__main__':
    unittest.main()
