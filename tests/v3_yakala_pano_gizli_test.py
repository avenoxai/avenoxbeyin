"""Dialog arguments reveal no clipboard data. Respect password managers' clipboard markers."""
import contextlib
import ctypes
import os
import struct
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from v3_yakala_helpers import YakalaCase, yakala
from v3_yakala_pano_test import native_clipboard, read_windows_clipboard
from v3_yakala_window_helpers import window_model

SECRET = 'Pw-7fK2-GIZLI-hunter2-Q9'
TOKEN_URL = 'https://ornek.com/sifre-sifirla?token=URLTOKEN-GIZLI-55aa'

class LinuxDialogArgvTest(YakalaCase):
    def ask(self, context, answer=(1, ''), tool='kdialog'):
        with patch.dict(sys.modules, {'tkinter': None}), patch.object(yakala.sys, 'platform', 'linux'), \
                patch.object(yakala, '_which', lambda *names: next(('/usr/bin/' + n for n in names if n == tool), None)), \
                patch.object(yakala, '_try', return_value=answer) as dialog, \
                patch.object(yakala, '_WindowsCommitLock', lambda _vault: contextlib.nullcontext()):
            result = yakala.popup(self.vault, dict(context), self.state)
        self.assertEqual(dialog.call_count, 1)
        return result, dialog.call_args[0][0]

    def assert_hidden(self, command, *values):
        for value in values:
            self.assertNotIn(value, ' '.join(command))

    def test_dialog_summarizes_clipboard_without_exposing_it(self):
        files = [str(self.file(name, 'x')) for name in ('banka-sifreleri.txt', 'kimlik.pdf')]
        hostile = '--password\x00 <b>kalin</b> a_b C:\\new\\tab\n--geticon ' + 'x' * 300
        for context, label, hidden in (
                ({'metin': hostile}, f'{len(hostile)} karakter', ('--password', '<b>', '--geticon', '\x00', 'x' * 20)),
                ({'metin': SECRET}, f'{len(SECRET)} karakter', (SECRET, 'hunter2', 'GIZLI')),
                (dict(url=TOKEN_URL, metin='baska metin', uygulama='Firefox'), 'ornek.com',
                 (TOKEN_URL, 'URLTOKEN', 'sifre-sifirla', 'token=', 'baska metin')),
                ({'dosyalar': files}, '2 dosya', ('banka-sifreleri', 'kimlik'))):
            for tool in ('kdialog', 'zenity'):
                with self.subTest(tool=tool, label=label):
                    result, command = self.ask(context, tool=tool)
                    self.assert_hidden(command, *hidden)
                    self.assertIn(label, ' '.join(command))
                    self.assertEqual(result['status'], 'vazgecildi')
        self.assertEqual(yakala.cards(self.vault), [])

    def test_the_whole_text_is_still_what_gets_saved(self):
        text = '--password\x00 <b>kalin</b>\n--geticon ' + 'x' * 300
        result, command = self.ask({'metin': text}, answer=(0, 'tek satir neden\n'))
        self.assert_hidden(command, '--password', '--geticon')
        body = yakala.find_card(self.vault, result['id'])['body']
        self.assertIn('x' * 300, body)
        self.assertIn('tek satir neden', body)

    def test_dialog_cancels_and_accepts_explicit_input_only(self):
        for answer in ((1, ''), (5, ''), (None, '')):
            self.assertEqual(self.ask({'metin': SECRET}, answer)[0]['status'], 'vazgecildi')
        self.assertEqual(self.ask({}, (0, '\n'))[0]['status'], 'vazgecildi')
        with self.assertRaises(ValueError):
            self.ask({'metin': SECRET}, tool=None)
        self.assertFalse(yakala.cards(self.vault))
        saved, _ = self.ask({}, (0, 'yalnız yazılan not\n'))
        self.assertIn('yalnız yazılan not', yakala.find_card(self.vault, saved['id'])['body'])

def clipboard_root():
    return Mock(**{'clipboard_get.return_value': SECRET})

def linux_clipboard(clip, call=yakala.gather_context, wayland=True, missing=(), targets=None, code=0):
    commands = []

    def run(command, **options):
        commands.append(command)
        listing = '--list-types' in command or command[-1] == 'TARGETS'
        data = targets if listing and targets is not None else clip
        return subprocess.CompletedProcess(command, code, data if isinstance(data, bytes) else data.encode(), b'')

    def which(*names):
        return next(('/usr/bin/' + name for name in names if name not in missing), None)

    with patch.object(sys, 'platform', 'linux'), patch.dict(os.environ, WAYLAND_DISPLAY='wayland-0'), \
            patch.object(yakala, 'linux_browser_context', return_value={}), patch.object(yakala, '_which', which), \
            patch.object(subprocess, 'run', run):
        if not wayland:
            del os.environ['WAYLAND_DISPLAY']
        return call(), commands

class LinuxConcealedClipboardTest(unittest.TestCase):
    def test_marked_text_is_neither_read_nor_offered(self):
        targets = 'text/plain\nUTF8_STRING'
        for wayland in (True, False):
            for call, hidden, visible in ((yakala.gather_context, {}, {'metin': SECRET}),
                                          (lambda: yakala._clipboard(clipboard_root()), '', SECRET)):
                with self.subTest(wayland=wayland, reader=call):
                    result, commands = linux_clipboard(SECRET, call, wayland, targets=targets + '\nx-kde-passwordManagerHint')
                    self.assertEqual(result, hidden)
                    self.assertEqual(len(commands), 1)  # only the list of types
                    self.assertEqual(linux_clipboard(SECRET, call, wayland, targets=targets)[0], visible)

    def test_tk_targets_without_clipboard_helpers(self):
        marked = 'TARGETS MULTIPLE TIMESTAMP text/plain UTF8_STRING STRING x-kde-passwordManagerHint'
        with patch.object(sys, 'platform', 'linux'), patch.object(yakala, '_which', return_value=None):
            for listed in (marked, tuple(marked.split()), 'TARGETS text/plain', ('UTF8_STRING', 'STRING'),
                           '', ValueError('TARGETS not defined')):
                root = Mock()
                root.clipboard_get.side_effect = [listed, SECRET]
                hidden = listed in (marked, tuple(marked.split()))
                self.assertEqual(yakala._clipboard(root), '' if hidden else SECRET, listed)
                calls = root.clipboard_get.call_args_list
                self.assertEqual(calls[0].kwargs['type'], 'TARGETS')
                self.assertEqual(len(calls), 1 if hidden else 2)

class MacConcealedClipboardTest(unittest.TestCase):

    def test_window_reader_skips_concealed_and_transient_types(self):
        for marker in ('org.nspasteboard.ConcealedType', 'org.nspasteboard.TransientType'):
            with patch.object(yakala.sys, 'platform', 'darwin'), \
                    patch.object(yakala, '_mac_pasteboard_types', return_value={'public.utf8-plain-text', marker}):
                self.assertEqual(yakala._clipboard(clipboard_root()), '', marker)
        with patch.object(yakala.sys, 'platform', 'darwin'), \
                patch.object(yakala, '_mac_pasteboard_types', return_value={'public.utf8-plain-text'}):
            self.assertEqual(yakala._clipboard(clipboard_root()), SECRET)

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

class WindowsConcealedClipboardTest(YakalaCase):
    def test_reader_never_takes_text_next_to_a_do_not_capture_marker(self):
        text = (SECRET + '\0').encode('utf-16-le')
        for marker in ({0xC010: b'\0'}, {0xC011: b'\0'}, {0xC012: struct.pack('<I', 0)}):
            payload, fake, _ = read_windows_clipboard(self, {13: text, **marker})
            self.assertTrue(payload.get('gizli'), marker)
            self.assertEqual(payload.get('text'), '', marker)
            self.assertNotIn(13, fake.asked, marker)  # the secret never leaves the clipboard owner
            self.assertFalse(payload.get('image'))
        for allowed in ({}, {0xC012: struct.pack('<I', 1)}):
            payload, _, _ = read_windows_clipboard(self, {13: text, **allowed})
            self.assertFalse(payload.get('gizli'), allowed)
            self.assertEqual(payload.get('text'), SECRET, allowed)

    def test_window_offers_nothing_from_a_concealed_clipboard(self):
        for hidden in (True, False):
            with window_model({}, SECRET, dict(gizli=hidden), windows=True, fresh=True):
                prepared = yakala._collect_windows({'uygulama': 'notepad', 'schema': 2}, self.vault, self.state)
            if hidden:
                self.assertEqual((prepared['sources'], prepared['clip']), ([], ''))
            else:
                self.assertEqual([(s['value'], s['on']) for s in prepared['sources']], [(SECRET, True)])

    @unittest.skipUnless(os.name == 'nt' and (os.environ.get('CI') or os.environ.get('BEYIN_TEST_PANO')),
                         'replaces the real Windows clipboard: CI runners, or BEYIN_TEST_PANO=1')
    def test_hatirla_private_copy_is_concealed_for_yakala(self):
        import beyin_v3_hatirla as hatirla
        self.addCleanup(hatirla._windows_set_clipboard, '')
        hatirla._windows_set_clipboard(SECRET)
        payload = native_clipboard()
        self.assertTrue(payload.get('gizli'))
        self.assertEqual(payload.get('text'), '')

if __name__ == '__main__':
    unittest.main()
