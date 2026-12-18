"""Capture window and clipboard privacy: a copied secret never reaches a dialog's argv or a card unasked.

1. Linux without tkinter asks through kdialog or zenity, which take their label only as an argument.
   Every local account can read another process's argv, so the label is a fixed description (what kind
   of thing, how long, which host, how many files), never the clipboard text, the URL or a file name.
2. Password managers (and Hatirla's own copy of a private passage) mark a copied secret "do not
   capture": Windows `ExcludeClipboardContentFromMonitorProcessing` (or `CanIncludeInClipboardHistory`
   = 0), macOS `org.nspasteboard.ConcealedType` / `TransientType`, KDE `x-kde-passwordManagerHint`.
   Yakala reads the clipboard like any monitor: such a clipboard is never offered, so it is neither
   preselected nor turned into a card's file name, title or body.

Every test runs on every OS against stand-ins; the real pasteboard/clipboard round trips run only where
that system exists (a private named macOS pasteboard; the Windows clipboard on CI or BEYIN_TEST_PANO=1).
"""
import contextlib
import ctypes
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import isolate_user_state

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_yakala as yakala  # noqa: E402
isolate_user_state(yakala)

SECRET = 'Pw-7fK2-GIZLI-hunter2-Q9'
TOKEN_URL = 'https://ornek.com/sifre-sifirla?token=URLTOKEN-GIZLI-55aa'


class LinuxDialogArgvTest(unittest.TestCase):
    """popup() on Linux with no tkinter: what kdialog/zenity get on their command line."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-yakala-gizli-')
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'Beyin'
        self.vault.mkdir()
        self.state = Path(self.tmp.name) / 'state'

    def ask(self, context, answer=(1, ''), tool='kdialog'):
        """-> (popup result, the dialog's argv)."""
        lock = (patch.object(yakala, '_WindowsCommitLock', lambda _vault: contextlib.nullcontext())
                if os.name == 'nt' else contextlib.nullcontext())
        with patch.dict(sys.modules, {'tkinter': None}), patch.object(yakala.sys, 'platform', 'linux'), \
                patch.object(yakala, '_which', lambda *names: next(('/usr/bin/' + n for n in names if n == tool), None)), \
                patch.object(yakala, '_try', return_value=answer) as dialog, lock:
            result = yakala.popup(self.vault, dict(context), self.state)
        self.assertEqual(dialog.call_count, 1)
        return result, dialog.call_args[0][0]

    def assert_hidden(self, command, *values):
        for value in values:
            for part in command:
                self.assertNotIn(value, part)

    def test_clipboard_text_is_described_not_shown(self):
        for tool in ('kdialog', 'zenity'):
            result, command = self.ask({'metin': SECRET}, tool=tool)
            self.assertEqual(result, {'status': 'vazgecildi'})
            self.assert_hidden(command, SECRET, 'hunter2', 'GIZLI')
            self.assertIn('Panodaki metin (%d karakter)' % len(SECRET), command[4 if tool == 'kdialog' else 5])
        self.assertEqual(yakala.cards(self.vault), [])

    def test_page_url_shows_only_its_host(self):
        context = {'url': TOKEN_URL, 'metin': 'baska metin', 'uygulama': 'Firefox'}
        for tool in ('kdialog', 'zenity'):
            _, command = self.ask(context, tool=tool)
            self.assert_hidden(command, TOKEN_URL, 'URLTOKEN', 'sifre-sifirla', 'token=', 'baska metin')
            self.assertIn('Sayfa: ornek.com', command[4 if tool == 'kdialog' else 5])

    def test_copied_file_names_are_counted_not_listed(self):
        files = [str(Path(self.tmp.name) / name) for name in ('banka-sifreleri.txt', 'kimlik.pdf')]
        for path in files:
            Path(path).write_text('x', encoding='utf-8')
        _, command = self.ask({'dosyalar': files})
        self.assert_hidden(command, 'banka-sifreleri', 'kimlik')
        self.assertIn('2 dosya', command[4])

    def test_the_whole_text_is_still_what_gets_saved(self):
        result, command = self.ask({'metin': 'kopyalanan paragraf ' + 'x' * 300}, answer=(0, 'tek satir neden\n'))
        self.assert_hidden(command, 'kopyalanan paragraf')
        self.assertEqual(result['status'], 'yakalandi')
        body = yakala.cards(self.vault)[0]['body']
        self.assertIn('kopyalanan paragraf ' + 'x' * 300, body)
        self.assertIn('tek satir neden', body)


def completed(command, out, code=0):
    return subprocess.CompletedProcess(command, code, out.encode('utf-8'), b'')


class LinuxConcealedClipboardTest(unittest.TestCase):
    """A KDE password-manager hint on the clipboard: nothing is read from it, nothing is offered."""

    def run_linux(self, offered, call, wayland=True):
        commands = []

        def run(command, **_kwargs):
            commands.append(command)
            listing = '--list-types' in command or command[-1] == 'TARGETS'
            return completed(command, offered if listing else SECRET)
        environment = {'WAYLAND_DISPLAY': 'wayland-0'} if wayland else {}
        with patch.object(yakala.sys, 'platform', 'linux'), patch.dict(yakala.os.environ, environment), \
                patch.object(yakala, 'linux_browser_context', return_value={}), \
                patch.object(yakala, '_which', lambda *names: '/usr/bin/' + names[0]), \
                patch.object(yakala.subprocess, 'run', run):
            if not wayland:
                yakala.os.environ.pop('WAYLAND_DISPLAY', None)
            return call(), commands

    def test_gather_context_skips_a_concealed_clipboard(self):
        for wayland in (True, False):
            context, commands = self.run_linux('text/plain\nUTF8_STRING\nx-kde-passwordManagerHint',
                                               yakala.gather_context, wayland)
            self.assertEqual(context, {}, wayland)
            self.assertEqual(len(commands), 1, commands)  # the target list only; the secret is never read
            context, _ = self.run_linux('text/plain\nUTF8_STRING', yakala.gather_context, wayland)
            self.assertEqual(context, {'metin': SECRET}, wayland)

    def test_window_reader_skips_a_concealed_clipboard(self):
        class Root:
            def clipboard_get(self):
                return SECRET
        for wayland in (True, False):
            clip, _ = self.run_linux('text/plain\nx-kde-passwordManagerHint', lambda: yakala._clipboard(Root()), wayland)
            self.assertEqual(clip, '', wayland)
            clip, _ = self.run_linux('text/plain', lambda: yakala._clipboard(Root()), wayland)
            self.assertEqual(clip, SECRET, wayland)

    def test_window_asks_tk_for_the_targets_without_xclip(self):
        """X11 (or XWayland) with neither xclip nor wl-paste: the window reads the text through Tk, so Tk lists the targets."""
        class Root:
            def __init__(self, targets):
                self.targets, self.asked = targets, []

            def clipboard_get(self, **options):
                self.asked.append(options.get('type'))
                if options.get('type') == 'TARGETS':
                    if isinstance(self.targets, Exception):
                        raise self.targets
                    return self.targets
                return SECRET

        def read(root):
            environment = dict(yakala.os.environ)
            environment.pop('WAYLAND_DISPLAY', None)
            with patch.object(yakala.sys, 'platform', 'linux'), patch.dict(yakala.os.environ, environment, clear=True), \
                    patch.object(yakala, '_which', lambda *_names: None), \
                    patch.object(yakala.subprocess, 'run', side_effect=AssertionError('no clipboard tool exists')):
                return yakala._clipboard(root)
        marked = 'TARGETS MULTIPLE TIMESTAMP text/plain UTF8_STRING STRING x-kde-passwordManagerHint'
        for listed in (marked, tuple(marked.split())):
            root = Root(listed)
            self.assertEqual(read(root), '', listed)
            self.assertNotIn(None, root.asked)  # the secret itself is never read
        for listed in ('TARGETS text/plain UTF8_STRING STRING', ('UTF8_STRING', 'STRING'), '',
                       ValueError('CLIPBOARD selection doesn\'t exist or form "TARGETS" not defined')):
            self.assertEqual(read(Root(listed)), SECRET, listed)


class MacConcealedClipboardTest(unittest.TestCase):

    def test_window_reader_skips_concealed_and_transient_types(self):
        class Root:
            def clipboard_get(self):
                return SECRET
        for marker in ('org.nspasteboard.ConcealedType', 'org.nspasteboard.TransientType'):
            with patch.object(yakala.sys, 'platform', 'darwin'), \
                    patch.object(yakala, '_mac_pasteboard_types', return_value={'public.utf8-plain-text', marker}):
                self.assertEqual(yakala._clipboard(Root()), '', marker)
        with patch.object(yakala.sys, 'platform', 'darwin'), \
                patch.object(yakala, '_mac_pasteboard_types', return_value={'public.utf8-plain-text'}):
            self.assertEqual(yakala._clipboard(Root()), SECRET)

    @unittest.skipUnless(sys.platform == 'darwin', 'AppKit pasteboard')
    def test_pasteboard_types_are_read_from_appkit(self):
        objc, send = yakala._objc()

        def string(value):
            return send(objc.objc_getClass(b'NSString'), b'stringWithUTF8String:', ctypes.c_void_p,
                        ctypes.c_char_p(value.encode('utf-8')))
        # A private, uniquely named pasteboard: the user's own clipboard is never touched.
        board = send(objc.objc_getClass(b'NSPasteboard'), b'pasteboardWithUniqueName')
        if not board:
            self.skipTest('pasteboard sunucusuna ulasilamiyor')
        try:
            send(board, b'clearContents', ctypes.c_long)
            for kind in ('public.utf8-plain-text', 'org.nspasteboard.ConcealedType'):
                send(board, b'setString:forType:', ctypes.c_bool, ctypes.c_void_p(string('x')), ctypes.c_void_p(string(kind)))
            types = yakala._mac_pasteboard_types(board)
        finally:
            send(board, b'releaseGlobally', None)
        self.assertIn('org.nspasteboard.ConcealedType', types)
        self.assertIn('public.utf8-plain-text', types)


class FakeClipboard:
    """user32 + kernel32 stand-in: {format code: bytes}, registered names map to fixed codes."""
    NAMES = {'PNG': 0xC001, 'image/png': 0xC002, 'ExcludeClipboardContentFromMonitorProcessing': 0xC010,
             'Clipboard Viewer Ignore': 0xC011, 'CanIncludeInClipboardHistory': 0xC012}

    def __init__(self, formats):
        self.formats, self.asked, self.is_open, self.locked, self.buffers = dict(formats), [], False, set(), {}

    def OpenClipboard(self, _window):
        self.is_open = True
        return 1

    def CloseClipboard(self):
        assert not self.locked
        self.is_open = False
        return 1

    def RegisterClipboardFormatW(self, name):
        return self.NAMES[name]

    def IsClipboardFormatAvailable(self, code):
        assert self.is_open
        return int(code in self.formats)

    def GetClipboardData(self, code):
        assert self.is_open
        self.asked.append(code)
        return 0x7FF000000000 + code

    def GlobalSize(self, handle):
        return len(self.formats[handle - 0x7FF000000000])

    def GlobalLock(self, handle):
        code = handle - 0x7FF000000000
        self.locked.add(handle)
        self.buffers[code] = ctypes.create_string_buffer(self.formats[code], len(self.formats[code]))
        return ctypes.addressof(self.buffers[code])

    def GlobalUnlock(self, handle):
        self.locked.discard(handle)
        return 0

    def GetClipboardSequenceNumber(self):
        return 101


class _Function:
    def __init__(self, function):
        self.function = function

    def __call__(self, *args):
        return self.function(*args)


class _Library:
    def __init__(self, fake):
        for name in ('OpenClipboard', 'CloseClipboard', 'RegisterClipboardFormatW', 'IsClipboardFormatAvailable',
                     'GetClipboardData', 'GlobalSize', 'GlobalLock', 'GlobalUnlock', 'GetClipboardSequenceNumber'):
            setattr(self, name, _Function(getattr(fake, name)))


class WindowsConcealedClipboardTest(unittest.TestCase):

    def read(self, formats):
        fake = FakeClipboard(formats)
        library = _Library(fake)
        with patch.object(ctypes, 'WinDLL', lambda _name: library, create=True):
            payload = yakala._win_clipboard_payload(snapshot=True)
        self.assertFalse(fake.is_open)
        return payload, fake

    def test_reader_never_takes_text_next_to_a_do_not_capture_marker(self):
        text = (SECRET + '\0').encode('utf-16-le')
        for marker in ({0xC010: b'\0'}, {0xC011: b'\0'}, {0xC012: struct.pack('<I', 0)}):
            payload, fake = self.read({13: text, **marker})
            self.assertTrue(payload.get('gizli'), marker)
            self.assertEqual(payload.get('text'), '', marker)
            self.assertNotIn(13, fake.asked, marker)  # the secret never leaves the clipboard owner
            self.assertFalse(payload.get('image'))
        for allowed in ({}, {0xC012: struct.pack('<I', 1)}):
            payload, _ = self.read({13: text, **allowed})
            self.assertFalse(payload.get('gizli'), allowed)
            self.assertEqual(payload.get('text'), SECRET, allowed)

    def test_window_offers_nothing_from_a_concealed_clipboard(self):
        with tempfile.TemporaryDirectory(prefix='v3-yakala-gizli-') as tmp:
            vault = Path(tmp) / 'Beyin'
            vault.mkdir()
            payload = {'image': False, 'png': None, 'dib': None, 'text': SECRET, 'sequence': 101, 'gizli': True}
            with patch.object(yakala, '_windows_clipboard', return_value=payload), \
                    patch.object(yakala, 'clipboard_fresh', return_value=True), \
                    patch.object(yakala, 'windows_enrich', side_effect=lambda value, cancel=None: value), \
                    patch.object(yakala, 'window_image', return_value=None):
                prepared = yakala._collect_windows({'uygulama': 'notepad', 'schema': 2}, vault, Path(tmp) / 'state')
                self.assertEqual(prepared['sources'], [])
                self.assertEqual(prepared['clip'], '')
                payload['gizli'] = False
                prepared = yakala._collect_windows({'uygulama': 'notepad', 'schema': 2}, vault, Path(tmp) / 'state')
                self.assertEqual([(s['key'], s['value'], s['on']) for s in prepared['sources']], [('m', SECRET, True)])

    @unittest.skipUnless(os.name == 'nt' and (os.environ.get('CI') or os.environ.get('BEYIN_TEST_PANO')),
                         'replaces the real Windows clipboard: CI runners, or BEYIN_TEST_PANO=1')
    def test_hatirla_private_copy_is_concealed_for_yakala(self):
        import time
        import beyin_v3_hatirla as hatirla
        self.addCleanup(hatirla._windows_set_clipboard, '')
        hatirla._windows_set_clipboard(SECRET)
        for _ in range(20):
            payload = yakala._win_clipboard_payload(snapshot=True)
            if payload is not None:
                break
            time.sleep(0.1)
        else:
            self.skipTest('pano okunamadi; baska bir surec birakmiyor')
        self.assertTrue(payload.get('gizli'))
        self.assertEqual(payload.get('text'), '')


if __name__ == '__main__':
    unittest.main()
