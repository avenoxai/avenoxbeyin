"""Typed characters Windows Tk delivers as '?' (#994), with no desktop: the key event is scripted."""
from pathlib import Path
import types
import unittest
from unittest.mock import patch

from v3_yakala_window_helpers import y
import v3_yakala_pano_test as pano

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

# Azerbaijani Latin under cp1254, as the reporter logged it; the last key is the real ?.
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
