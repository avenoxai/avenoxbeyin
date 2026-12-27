"""#274. Synthetic screenshots and a scripted popup. Only Windows CI or opt-in replaces the clipboard."""
import ctypes
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch
import zlib

from v3_yakala_helpers import YakalaCase, yakala
from v3_yakala_window_helpers import fake_tkinter, seen, window_model

INBOX = '📥 000-Inbox/Yakala'

BYTE_OF = {0xFF: 0, 0xFF00: 1, 0xFF0000: 2, 0xFF000000: 3}
REPORTED = ('C:/Users/Özdemir/AppData/Local/Packages/MicrosoftWindows.Client.Core_cw5n1h2txyewy/'
            'TempState/ScreenClip/{4F1C2A6E-0B7D-4C55-9E21-7A3D5B8C9F10}.png')

def picture(width, height):
    """Top-down rows of distinct (red, green, blue) pixels."""
    return [[((10 + 40 * x + y) % 256, (20 + 3 * x + 50 * y) % 256, (200 - 7 * x - 11 * y) % 256) for x in range(width)]
            for y in range(height)]

def make_dib(pixels, bits=24, top_down=False, compression=0, masks=None, header=40, table=0, fourth=0,
             repeat_masks=False, slack=0):
    """Packed DIB as CF_DIB carries it; padding bytes are 0xEE so a reader that touches them shows up."""
    height, width, step = len(pixels), len(pixels[0]), bits // 8
    red, green, blue = [BYTE_OF[mask] for mask in masks] if masks else (2, 1, 0)
    stride = (width * bits + 31) // 32 * 4
    lines = []
    for row in pixels:
        line = bytearray(b'\xee' * stride)
        for x, (r, g, b) in enumerate(row):
            if step == 4:
                line[x * 4:x * 4 + 4] = bytes([fourth(x) if callable(fourth) else fourth]) * 4
            line[x * step + red], line[x * step + green], line[x * step + blue] = r, g, b
        lines.append(bytes(line))
    if not top_down:
        lines.reverse()
    head = bytearray(struct.pack('<IiiHHIIiiII', header, width, -height if top_down else height, 1, bits,
                                 compression, stride * height, 2835, 2835, table, 0) + bytes(header - 40))
    if masks and header == 40:
        head += struct.pack('<III', *masks)
    elif masks:
        head[40:52] = struct.pack('<III', *masks)
        if repeat_masks:
            head += struct.pack('<III', *masks)
    return bytes(head) + b'\x11' * (table * 4) + b''.join(lines) + bytes(slack)

def decode_png(data):
    """Strict reader for the PNGs under test: 8-bit RGB or RGBA, unfiltered rows, every CRC verified."""
    assert data[:8] == b'\x89PNG\r\n\x1a\n', data[:8]
    position, chunks = 8, []
    while position < len(data):
        length = struct.unpack('>I', data[position:position + 4])[0]
        kind, body = data[position + 4:position + 8], data[position + 8:position + 8 + length]
        assert zlib.crc32(kind + body) == struct.unpack('>I', data[position + 8 + length:position + 12 + length])[0], kind
        chunks.append((kind, body))
        position += 12 + length
    assert position == len(data) and chunks[0][0] == b'IHDR' and chunks[-1] == (b'IEND', b''), [kind for kind, _ in chunks]
    width, height, depth, colour, compression, filtering, interlace = struct.unpack('>IIBBBBB', chunks[0][1])
    assert (depth, compression, filtering, interlace) == (8, 0, 0, 0) and colour in (2, 6), chunks[0][1]
    channels = 3 if colour == 2 else 4
    raw = zlib.decompress(b''.join(body for kind, body in chunks if kind == b'IDAT'))
    stride = width * channels + 1
    assert len(raw) == height * stride, (len(raw), height, stride)
    rows = []
    for index in range(height):
        line = raw[index * stride:(index + 1) * stride]
        assert line[0] == 0, 'filtered row'
        rows.append([tuple(line[1 + at:1 + at + channels]) for at in range(0, width * channels, channels)])
    return width, height, channels, rows

def make_png(pixels, alpha=200):
    """An RGBA PNG written by the test itself: the kind of payload another app puts on the clipboard."""
    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))
    raw = b''.join(b'\x00' + b''.join(bytes(pixel) + bytes([alpha]) for pixel in row) for row in pixels)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', len(pixels[0]), len(pixels), 8, 6, 0, 0, 0))
            + chunk(b'tEXt', b'Software\x00test') + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))

class BitmapToPngTest(unittest.TestCase):
    def test_every_supported_layout_keeps_its_pixels(self):
        bgr, rgb, shifted = (0xFF0000, 0xFF00, 0xFF), (0xFF, 0xFF00, 0xFF0000), (0xFF000000, 0xFF0000, 0xFF00)
        cases = [((width, 3), {}) for width in (1, 2, 3, 4, 5)]  # strides 4 to 16: one to three padding bytes, or none
        cases += [((5, 4), dict(top_down=True)), ((3, 3), dict(table=2)),
                  ((3, 3), dict(bits=32, table=3, slack=13))]  # GlobalSize rounds up
        for top_down in (False, True):
            # 32-bit RGB is opaque whatever the fourth byte holds: all zero after a screen grab, garbage elsewhere.
            cases += [((4, 3), dict(bits=32, top_down=top_down, fourth=fourth))
                      for fourth in (0, 255, lambda x: (0, 77, 255, 1)[x])]
            cases += [((3, 2), dict(bits=32, compression=3, masks=masks, top_down=top_down)) for masks in (bgr, rgb, shifted)]
        for header in (108, 124):  # V4 and V5 keep the masks inside and tolerate a repeated copy
            cases += [((3, 2), dict(bits=32, header=header, **masks)) for masks in (
                {}, dict(compression=3, masks=bgr), dict(compression=3, masks=bgr, repeat_masks=True))]
        for size, options in cases:
            with self.subTest(size=size, **options):
                pixels = picture(*size)
                png, width, height = yakala.dib_to_png(make_dib(pixels, **options))
                self.assertEqual(decode_png(png), (*size, 3, pixels))
                self.assertEqual(yakala.png_info(png), (*size, len(png)))
                self.assertEqual((width, height), size)

    def test_other_layouts_are_refused_not_guessed(self):
        pixels = picture(3, 2)
        good = make_dib(pixels)
        refused = {
            'empty': b'', 'short header': good[:39], 'missing rows': good[:-1],
            'core header': struct.pack('<IHHHH', 12, 3, 2, 1, 24) + bytes(64),
            'bad masks': good[:14] + struct.pack('<HI', 32, 3) + good[20:40]
                         + struct.pack('<III', 0xFF, 0xFF, 0xFF00) + bytes(64),
        }
        for offset, fmt, values in [(14, 'H', [8, 16]), (16, 'I', [1, 3, 5]),
                                    (4, 'i', [0, -3, 70000]), (8, 'i', [0])]:
            for value in values:
                data = bytearray(good)
                struct.pack_into('<' + fmt, data, offset, value)
                refused[offset, value] = bytes(data)
        for name, data in refused.items():
            self.assertIsNone(yakala.dib_to_png(data), name)

    def test_png_info_checks_structure_and_every_crc(self):
        pixels = picture(4, 2)
        png = make_png(pixels)
        for valid in (png, png + bytes(40), bytearray(png)):  # allocation slack after IEND
            self.assertEqual(yakala.png_info(valid), (4, 2, len(png)))
        flipped = bytearray(png)
        flipped[len(png) // 2] ^= 1
        without_pixels = png[:33] + png[-12:]
        for name, data in {'empty': b'', 'bitmap': make_dib(pixels), 'cut': png[:-5], 'no end': png[:-12],
                           'flipped bit': bytes(flipped), 'no pixels': without_pixels, 'jpeg': b'\xff\xd8\xff\xe0' + bytes(64)}.items():
            self.assertIsNone(yakala.png_info(data), name)

    def test_only_a_packaged_app_temp_picture_path_matches(self):
        packages = 'd:/Users/a/AppData/Local/Packages/'
        for text in (REPORTED, '"' + REPORTED.replace('/', '\\') + '"', REPORTED.upper(),
                     packages + 'Microsoft.ScreenSketch_8wekyb3d8bbwe/TempState/Ekran görüntüsü 2026.jpg'):
            self.assertEqual(yakala.snip_path(text), text.strip('"'))
        for text in ('https://ornek.com/Packages/a/TempState/ScreenClip/a.png', 'C:/Users/a/Pictures/Screenshots/a.png',
                     'C:/Users/a/TempState/a.png', packages + 'Uygulama_x/LocalState/a.png', REPORTED + '\n' + REPORTED,
                     'bak: ' + REPORTED, REPORTED + ' buna bak', REPORTED[:-4] + '.json', REPORTED.replace('C:/', '/mnt/c/')):
            self.assertIsNone(yakala.snip_path(text), text)

class FakeWin32:
    """user32 and kernel32 in one: a clipboard of {format: bytes} that checks how the reader treats it."""

    def __init__(self, formats, busy=0, slack=0, unlockable=()):
        self.formats, self.busy, self.slack, self.unlockable = dict(formats), busy, slack, set(unlockable)
        self.is_open, self.locked, self.asked, self.closed, self.buffers = False, set(), [], 0, {}
        self.GetClipboardSequenceNumber = Mock(return_value=42)
        for name in ('OpenClipboard', 'CloseClipboard', 'IsClipboardFormatAvailable', 'RegisterClipboardFormatW',
                     'GetClipboardData', 'GlobalSize', 'GlobalLock', 'GlobalUnlock', 'DragQueryFileW'):
            setattr(self, name, Mock(side_effect=getattr(self, '_' + name)))

    def _OpenClipboard(self, _window):
        assert not self.is_open
        if self.busy:
            self.busy -= 1
            return 0
        self.is_open = True
        return 1

    def _CloseClipboard(self):
        assert self.is_open and not self.locked, 'closed while a payload was still locked'
        self.is_open, self.closed = False, self.closed + 1
        return 1

    def _RegisterClipboardFormatW(self, name):
        # The monitor opt-out markers are registered too; none of them is on these clipboards.
        return {'PNG': 0xC001, 'image/png': 0xC002, 'ExcludeClipboardContentFromMonitorProcessing': 0xC010,
                'Clipboard Viewer Ignore': 0xC011, 'CanIncludeInClipboardHistory': 0xC012}[name]

    def _IsClipboardFormatAvailable(self, code):
        assert self.is_open
        return int(code in self.formats)

    def _GetClipboardData(self, code):
        assert self.is_open
        self.asked.append(code)
        return None if self.formats[code] is None else 0x7FF000000000 + code  # None: listed, but the owner gives nothing

    def _GlobalSize(self, handle):
        data = self.formats[handle - 0x7FF000000000]
        if isinstance(data, Exception):
            raise data
        return len(data) + self.slack

    def _GlobalLock(self, handle):
        assert self.is_open and handle not in self.locked
        code = handle - 0x7FF000000000
        if code in self.unlockable:
            return None
        self.locked.add(handle)
        self.buffers[code] = ctypes.create_string_buffer(self.formats[code] + bytes(self.slack), len(self.formats[code]) + self.slack)
        return ctypes.addressof(self.buffers[code])

    def _GlobalUnlock(self, handle):
        self.locked.remove(handle)
        return 0

    def _DragQueryFileW(self, handle, index, buffer, size):
        data = self.formats[handle - 0x7FF000000000]
        paths = data[20:].decode('utf-16-le').rstrip('\0').split('\0')
        if index == 0xFFFFFFFF:
            return len(paths)
        if buffer is not None:
            buffer.value = paths[index][:size - 1]
        return len(paths[index])

def read_windows_clipboard(test, formats, limit=None, **options):
    fake = FakeWin32(formats, **options)
    with patch.object(ctypes, 'WinDLL', lambda _name: fake, create=True), patch.object(time, 'sleep') as sleep, \
            patch.object(yakala, 'IMAGE_LIMIT', limit or yakala.IMAGE_LIMIT):
        payload = yakala._win_clipboard_payload()
    test.assertFalse(fake.is_open)
    test.assertEqual(fake.locked, set())
    if payload:
        test.assertEqual(payload.pop('sequence'), 42)
    return payload, fake, sleep

class WindowsReaderFlowTest(unittest.TestCase):
    read = read_windows_clipboard

    def test_valid_png_is_enough_and_a_broken_one_falls_back_to_the_bitmap(self):
        png, dib = make_png(picture(3, 2)), make_dib(picture(3, 2))
        for code in (0xC001, 0xC002):  # 'PNG' and 'image/png'
            payload, fake, _ = self.read({code: png, 8: dib}, slack=3)
            self.assertEqual(fake.asked, [code])
            self.check_image(payload, png)
        payload, fake, _ = self.read({0xC001: png[:-2], 8: dib}, slack=1)
        self.assertEqual(fake.asked, [0xC001, 8])
        self.check_image(payload, None)

    def check_image(self, payload, png):
        image = yakala.clipboard_image('', {}, payload=payload)
        self.addCleanup(yakala._image_done, image)
        data = Path(image['path']).read_bytes()
        self.assertEqual(decode_png(data)[3] if not png else data, png or picture(3, 2))

    def test_busy_clipboard_is_retried_a_bounded_number_of_times(self):
        dib = make_dib(picture(2, 2))
        payload, fake, sleep = self.read({8: dib}, busy=3)
        self.assertEqual((payload['dib'], sleep.call_count, fake.closed), (dib, 3, 1))
        payload, fake, sleep = self.read({8: dib}, busy=99)
        self.assertIsNone(payload)
        self.assertEqual((sleep.call_count, fake.closed, fake.asked), (5, 0, []))
        self.assertLess(sum(call.args[0] for call in sleep.call_args_list), 0.5)

    def test_oversized_missing_and_unlockable_payloads_are_skipped_not_fatal(self):
        dib = make_dib(picture(4, 4))
        empty = {'image': True, 'png': None, 'dib': None, 'text': ''}
        payload, fake, _ = self.read({8: dib}, limit=len(dib) - 1)
        self.assertEqual((payload, fake.buffers), (empty, {}))  # never locked, never copied
        self.assertEqual(self.read({8: dib}, limit=len(dib))[0]['dib'], dib)
        for value, locked in ((None, []), (b'', []), (dib, [8])):
            self.assertEqual(self.read({8: value}, unlockable=locked)[0], empty)
        self.assertEqual(self.read({13: b'm\0e\0t\0i\0n\0\0\0'})[0], {**empty, 'image': False, 'text': 'metin'})
        self.assertEqual(self.read({})[0], {**empty, 'image': False})

    def test_error_inside_the_reader_still_closes_the_clipboard(self):
        fake = FakeWin32({8: OSError('exception: access violation reading 0x0000000000000000')})
        with patch.object(ctypes, 'WinDLL', lambda _name: fake, create=True):
            with patch.object(yakala, '_clipboard_payload', yakala._win_clipboard_payload):
                self.assertIsNone(yakala.clipboard_image('', {}))  # the popup sees "no picture", not the error
        self.assertEqual((fake.closed, fake.is_open), (1, False))

    def test_file_drop_above_the_limit_reports_how_many_stay_out(self):
        with tempfile.NamedTemporaryFile(suffix='.txt') as tmp:
            for count, left in ((20, None), (21, 1), (30, 10)):
                payload, _, _ = self.read({15: file_drop(*[tmp.name] * count)})
                self.assertEqual((len(payload['dosyalar']), payload.get('dosyalar_disinda')), (20, left))

class Widget:
    def bind(self, sequence, handler, add=None):
        vars(self).setdefault("handlers", {})[sequence] = handler

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return lambda *args, **options: None

class Root(Widget):
    def __init__(self, script):
        self.script, self.bound, self.timers, self.seen, self.alive = script, {}, [], [], True
        self.handlers = self.bound

    def after(self, _delay, handler, *args):
        self.timers.append((handler, args))

    def winfo_screenwidth(self):
        return 1440

    def winfo_screenheight(self):
        return 900

    def geometry(self, value):
        self.size = value

    def destroy(self):
        self.alive = False

    def mainloop(self):
        for action, value in self.script:
            if action in ('key', 'root-key'):
                if value.startswith(('<Alt-', '<Option-')) and value not in self.bound:
                    modifier, key = value[1:-1].split('-', 1)
                    event = types.SimpleNamespace(keysym=key, keycode=ord(key.upper()), state=0x20000, char=key)
                    handlers = self.bound if action == 'root-key' else self.entry.handlers
                    handlers['<' + modifier + '-KeyPress>'](event)
                else:
                    self.bound[value](None)
            elif action == 'alt':
                self.entry.handlers['<Alt-KeyPress>'](types.SimpleNamespace(**value))
            elif action == 'event':  # a root binding with real event fields, e.g. a modified Esc
                sequence, fields = value
                self.bound[sequence](types.SimpleNamespace(**fields))
            elif action == 'type':
                self.entry.type(value)
            elif action == 'edit':
                value(self.entry)
            else:
                hint = self.entry.hint
                self.seen.append((self.entry.get(), self.canvas.texts(), hint.text if hint.visible else None))
        for _ in range(400):
            if not (self.alive and self.timers):
                break
            handler, args = self.timers.pop(0)
            handler(*args)

class StringVar:
    def __init__(self, master):
        self.value, self.callback = '', None

    def get(self):
        return self.value

    def set(self, value):
        self.value = value
        if self.callback:
            self.callback()

    def trace_add(self, _mode, callback):
        self.callback = callback

class Label(Widget):
    def __init__(self, entry, *, text, **_options):
        self.text, self.visible, self.handlers = text, False, {}
        entry.hint = self

    def configure(self, *, text):
        self.text = text

    def place(self, **_options):
        self.visible = True

    def place_forget(self):
        self.visible = False

class Entry(Widget):
    def __init__(self, root, **options):
        self.variable = options.get('textvariable') or StringVar(root)
        self.handlers = {}
        root.entry = self

    def delete(self, _first, _last=None):
        self.variable.set('')

    def insert(self, _index, text):
        self.variable.set(self.get() + text)

    def get(self):
        return self.variable.get()

    def type(self, text):
        self.handlers['<KeyPress>'](types.SimpleNamespace(char=text[0], keysym=text[0]))
        self.insert('end', text)

class Canvas(Widget):
    def __init__(self, root, **_options):
        self.items, self.options, self.clicks = {}, _options, {}
        vars(root).setdefault('canvas', self)

    def configure(self, **options):
        self.options.update(options)

    def yview_scroll(self, step, units):
        self.options['last_scroll'] = (step, units)

    def yview_moveto(self, fraction):
        self.options['last_position'] = fraction

    def tag_bind(self, item, event=None, handler=None):
        if handler:
            self.clicks[item, event] = handler
        return self.clicks.get((item, event))

    def _create(self, *_coordinates, **options):
        self.items[len(self.items) + 1] = dict(options)
        return len(self.items)
    create_text = create_polygon = create_oval = create_line = create_window = create_image = _create

    def itemconfigure(self, item, **options):
        self.items[item].update(options)

    def texts(self):
        texts = [item['text'] for item in self.items.values() if item.get('text')]
        for child in self.children():
            texts.extend(child.texts())
        return texts

    def children(self):
        return [item['window'] for item in self.items.values() if isinstance(item.get('window'), Canvas)]

class Photo:
    opened = []

    def __init__(self, master=None, file=None, size=(1920, 1080), data=None, format=None):
        self.size = size
        if data:
            assert yakala.png_info(data)
        if file:
            assert yakala.png_info(Path(file).read_bytes()), file  # the temp PNG exists while the window is up
            Photo.opened.append(file)

    def width(self):
        return self.size[0]

    def height(self):
        return self.size[1]

    def subsample(self, factor):
        return Photo(size=(-(-self.size[0] // factor), -(-self.size[1] // factor)))

def draw_cards(sources, families=('Segoe UI',)):
    """_windows_source_cards() on the fake canvas."""
    root = Root([])
    canvas, entry = Canvas(root), Entry(root)
    with fake_tkinter(), patch.object(yakala, '_font', return_value=('test', 12)):
        sys.modules['tkinter'].font.families = lambda **kw: families
        yakala._windows_source_cards(canvas, root, sources, 1, 550, 1, entry=entry)
    return root, canvas, entry

class ScreenshotFiles(YakalaCase):
    def make_store(self, prefix):
        self.tmp = tempfile.TemporaryDirectory(prefix=prefix)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / 'state'
        if os.name != 'nt':  # a temp path here has no drive letter; the rest of the pattern stays as shipped
            self.start(patch.object(yakala, 'SNIP_TEMP', re.compile(
                r'(?:[a-z]:)?/(?:[^/\r\n]+/)*packages/[^/\r\n]+/tempstate/(?:[^/\r\n]+/)*[^/\r\n]+\.png', re.I), create=True))

    def shot_file(self, content=None):
        path = self.root / 'Packages/Ornek.Uygulama_abc/TempState/ScreenClip/{0A1B}.png'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(make_png(self.pixels) if content is None else content)
        return path.as_posix()

class PopupWiringTest(ScreenshotFiles):
    def setUp(self):
        self.make_store('v3-yakala-pencere-')
        self.vault = self.root / 'Örnek Beyin'
        self.vault.mkdir()
        self.pixels = picture(8, 5)
        self.bitmap = {'image': True, 'png': None, 'dib': make_dib(self.pixels, bits=32)}

    def test_bad_bitmap_can_only_fall_back_to_a_valid_snipping_tool_file(self):
        clip = self.shot_file()
        for dib in (None, b'broken'):
            image = yakala.clipboard_image(clip, {}, payload=dict(self.bitmap, dib=dib))
            self.addCleanup(yakala._image_done, image)
            path = Path(image['path'])
            self.assertEqual(path.read_bytes(), make_png(self.pixels))
            self.assertNotEqual(path.parent, Path(clip).parent)
        self.assertIsNone(yakala.clipboard_image(self.shot_file(b'GIF89a'), {}, payload=dict(self.bitmap, dib=None)))

    def test_context_and_real_text_prevent_clipboard_reads(self):
        with patch.object(yakala, '_clipboard_payload') as probe:
            for context in ({'url': 'https://ornek.com'}, {'dosyalar': ['a.pdf']}, {'metin': 'secili metin'}):
                self.assertIsNone(yakala.clipboard_image('', context))
            for text in (REPORTED + '\nikinci satır', 'bak ' + REPORTED):
                self.assertIsNone(yakala.clipboard_image(text, {}))
            probe.assert_not_called()
        with patch.object(sys, 'platform', 'darwin'):
            self.assertIsNone(yakala._clipboard_payload())
            self.assertIsNone(yakala.clipboard_image('', {}))

    def test_failed_write_cleans_up(self):
        folder = self.root / 'temp'
        folder.mkdir()
        with patch.object(tempfile, 'mkdtemp', return_value=str(folder)), patch.object(Path, 'write_bytes', side_effect=OSError):
            self.assertIsNone(yakala.clipboard_image('', {}, payload=self.bitmap))
        self.assertFalse(folder.exists())

    def popup(self, clip, payload, script, context=None, windows=False, fresh=False, shot=None, platform=None):
        Photo.opened = []
        root = Root(script)
        tkinter = dict(Tk=lambda: root, Canvas=Canvas, Entry=Entry, PhotoImage=Photo, Label=Label, StringVar=StringVar)
        with window_model(tkinter, clip, payload, windows, fresh, shot, platform) as probe:
            result = yakala.popup(self.vault, context, state=self.state)
        return result, root, probe

    def card(self, result):
        return yakala.find_card(self.vault, result['id'])

    def saved_files(self):
        return sorted(path for path in (self.vault / INBOX / 'dosyalar').glob('*') if not path.name.startswith('.'))

    def test_screenshot_becomes_a_file_card_without_the_temp_path(self):
        script = [('key', '<Tab>'), ('look', None), ('type', 'hata ekranı'), ('key', '<Return>')]
        result, root, _ = self.popup(self.shot_file(), self.bitmap, script)
        self.assertEqual((result['status'], result['kaynak_turu']), ('yakalandi', 'dosya'))
        card = self.card(result)
        self.assertEqual((card['meta']['kaynak_turu'], card['meta']['visibility'], card['meta']['arac']), ('dosya', 'private', 'masaustu'))
        self.assertNotRegex(card['body'], 'ScreenClip|## Secim')
        self.assertIn('## Neden\n\nhata ekranı', card['body'])
        files = self.saved_files()
        self.assertEqual(len(files), 1)
        self.assertIn('[[' + INBOX + '/dosyalar/' + files[0].name + ']]', card['body'])
        self.assertEqual(decode_png(files[0].read_bytes())[3], self.pixels)
        self.assertIn('8×5', ' '.join(root.seen[0][1]))
        self.assertEqual(len(Photo.opened), 1)
        self.assertFalse(Path(Photo.opened[0]).parent.exists())

    def test_only_an_odd_number_of_tabs_selects_the_picture(self):
        clip = self.shot_file()
        for text, keys, note in [(REPORTED, 0, True), ('', 0, True), (clip, 2, True), ('', 1, False)]:
            with self.subTest(clip=text, tabs=keys):
                script = [('key', '<Tab>')] * keys + ([('type', 'aklıma gelen')] if note else [])
                result, _, _ = self.popup(text, self.bitmap, script + [('key', '<Return>')])
                self.assertEqual(result['kaynak_turu'], 'metin' if note else 'dosya')
                body = self.card(result)['body']
                self.assertIn('> aklıma gelen' if note else '## Dosyalar', body)
                self.assertNotRegex(body, 'ScreenClip|not yok')
                self.assertEqual(len(self.saved_files()), keys % 2)
                self.assertFalse(Path(Photo.opened[-1]).parent.exists())

    def test_placeholder_forwards_paste_and_never_enters_the_card(self):
        def paste(entry):
            entry.event_generate = lambda event: entry.insert('end', 'yapıştırılan taslak')
            entry.hint.handlers['<<PasteSelection>>'](None)
        script = [('look', None), ('edit', paste), ('look', None), ('edit', lambda e: e.delete(0, 'end')),
                  ('look', None), ('key', '<Return>')]
        result, root, _ = self.popup('', None, script, {'url': 'https://example.com/page'}, windows=True)
        self.assertEqual([(v, bool(h)) for v, _, h in root.seen], [('', True), ('yapıştırılan taslak', False), ('', True)])
        self.assertNotIn(root.seen[0][2], self.card(result)['body'])

    def test_cancel_discards_only_the_temporary_copy(self):
        clip = self.shot_file()
        for keys in ([], ['<Return>'], ['<Tab>', '<Tab>', '<Return>']):
            result, root, _ = self.popup(clip, self.bitmap, [('key', k) for k in keys + ['<Escape>']])
            self.assertEqual(result['status'], 'vazgecildi')
            self.assertFalse((self.vault / INBOX).exists())
            self.assertFalse(Path(Photo.opened[0]).parent.exists())
            self.assertEqual(Path(clip).read_bytes(), make_png(self.pixels))

    def test_clipboard_text_takes_priority_and_a_path_without_an_image_stays_text(self):
        for text, kind in (('kira 12.500', 'metin'), ('https://ornek.com/yazi', 'makale'), (REPORTED, 'metin')):
            payload = self.bitmap if text != REPORTED else {'image': False, 'png': None, 'dib': None}
            result, _, probe = self.popup(text, payload, [('type', 'bütçe'), ('key', '<Return>')])
            if text != REPORTED:
                probe.assert_not_called()
            self.assertEqual(result['kaynak_turu'], kind)
            self.assertIn(text, self.card(result)['body'])
            self.assertIn('bütçe', self.card(result)['body'])
        self.assertEqual((self.saved_files(), Photo.opened), ([], []))

    def test_linux_copied_files_are_saved_without_the_previously_captured_browser_url(self):
        page, hover = 'https://example.com/page', 'https://example.com/hover'
        previous = self.card(yakala.capture(self.vault, url=page))['path']
        before = previous.read_bytes()
        copied = self.file('copied document.txt', 'copied file contents')
        browser = dict(url=page, url_imlec=hover, baslik='Page', uygulama='Mozilla Firefox', url_yontem='linux-atspi-x11')
        with patch.object(yakala, 'linux_browser_context', return_value=browser), \
                patch.object(yakala, '_linux_clipboard_context', return_value={'dosyalar': [str(copied)]}):
            result, root, _ = self.popup(copied.as_uri(), None, [('look', None), ('key', '<Return>')], yakala.linux_context(), platform='linux')
        card = self.card(result)
        self.assertFalse(card['meta'].get('url'))
        self.assertEqual(card['meta']['baslik'], copied.name)
        self.assertIn(copied.name, ' '.join(root.seen[0][1]))
        self.assertNotIn('example.com', card['body'] + ' '.join(root.seen[0][1]))
        self.assertEqual([path.read_bytes() for path in self.saved_files()], [copied.read_bytes()])
        self.assertEqual(previous.read_bytes(), before)

    def many_files(self):
        return [str(self.file(f'fiş-{i}.txt', str(i))) for i in range(23)]

    @unittest.skipUnless(os.name == 'posix', 'Finder and Linux file managers name POSIX paths')
    def test_finder_and_linux_selections_say_what_the_limit_leaves_out(self):
        paths = self.many_files()
        finder = {'bundle': 'com.apple.finder', 'uygulama': 'Finder'}
        for count, left in ((20, None), (23, 3)):
            with self.subTest(count=count):
                answer = str(count) + '\n' + '\n'.join(paths[:count]) + '\n'
                with patch.object(yakala, '_osascript', return_value=answer):
                    context = yakala.mac_context(finder)
                self.assertEqual((context['dosyalar'], context.get('dosyalar_disinda')), (paths[:20], left))
                with patch.object(yakala, '_linux_clipboard_targets', return_value=([], set())), \
                        patch.object(yakala, '_linux_clipboard_files', return_value=paths[:count]):
                    context = yakala._linux_clipboard_context()
                self.assertEqual((context['dosyalar'], context.get('dosyalar_disinda')), (paths[:20], left))

    def test_window_and_card_say_how_many_files_stayed_out(self):
        paths = self.many_files()[:20]
        context = dict(dosyalar=paths, dosyalar_disinda=3)
        payload = dict(image=False, png=None, dib=None, **context)
        for supplied, clipboard in [(context, None), ({}, payload), (dict(dosyalar=paths), None)]:
            result, root, _ = self.popup('', clipboard, [('look', None), ('key', '<Return>')], supplied,
                                         platform='linux', windows=bool(clipboard), fresh=True)
            body = self.card(result)['body']
            for where in (' '.join(root.seen[0][1]), body):
                self.assertEqual('3 öğe dışarıda' in where, bool(clipboard or supplied == context))
            self.assertEqual(len(yakala._card_attachment_links({}, body)), 20)
        page = dict(url='https://example.com/page')
        result, _, _ = self.popup('', payload, [('key', '<Return>')], page, windows=True)
        self.assertNotIn('dışarıda', self.card(result)['body'])
        again, _, _ = self.popup('', payload, [('key', '<Alt-1>'), ('key', '<Return>')], page, windows=True)
        self.assertEqual((again['status'], again['id']), ('mevcut_karta_eklendi', result['id']))
        self.assertIn('3 öğe dışarıda', self.card(again)['body'])

    def test_dialogs_without_tkinter_say_how_many_files_stayed_out(self):
        context = {'dosyalar': self.many_files()[:20], 'dosyalar_disinda': 3}
        for platform, asked in (('darwin', '_osascript'), ('linux', '_linux_ask')):
            with self.subTest(platform=platform), patch.object(yakala.sys, 'platform', platform), \
                    patch.object(yakala, 'os', seen(os, name='posix')), \
                    patch.object(yakala, 'capture', return_value={'status': 'yakalandi'}) as save, \
                    patch.object(yakala, asked, return_value='neden') as ask:
                yakala._popup_fallback(self.vault, context)
                self.assertIn('3 öğe dışarıda kaldı', str(ask.call_args))
                self.assertEqual(save.call_args.kwargs['left_out'], 3)

    def test_browser_shortcuts_use_the_displayed_platform_modifier(self):
        context = {'url': 'https://example.com/page', 'url_imlec': 'https://example.com/hover',
                   'baslik': 'Page', 'baslik_imlec': 'Hover'}
        for platform, modifier in (('darwin', 'Option'), ('linux', 'Alt')):
            page_key, hover_key = '<' + modifier + '-s>', '<' + modifier + '-i>'
            scenarios = (([], context['url_imlec'], 'Hover', []),
                         ([('key', page_key)], context['url_imlec'], 'Hover', [context['url']]),
                         ([('key', page_key), ('root-key', hover_key)], context['url'], 'Page', []))
            for keys, expected, title, extras in scenarios:
                with self.subTest(platform=platform, keys=keys), \
                        patch.object(yakala, 'capture', return_value={'status': 'yakalandi'}) as save:
                    result, root, _ = self.popup('', None,
                        [('look', None), *keys, ('key', '<Return>')], context, platform=platform)
                    for key in ('I', 'S'):
                        self.assertIn(modifier + '+' + key, root.seen[0][1])
                args = save.call_args.kwargs
                self.assertEqual((args['url'], args['title'], args['extra_urls'], args['files']), (expected, title, extras, []))

    def test_windows_stale_text_is_off_even_when_window_capture_fails(self):
        for clip in ('eski özel metin', 'https://example.com/old'):
            result, _, _ = self.popup(clip, None, [('key', '<Return>'), ('key', '<Escape>')], windows=True)
            self.assertEqual(result, {'status': 'vazgecildi'})
        self.assertEqual(yakala.cards(self.vault), [])
        result, root, _ = self.popup('old text', None, [('type', 'yalnız bir not'), ('key', '<Return>')], windows=True)
        self.assertIn('yalnız bir not', self.card(result)['body'])
        self.assertNotIn('old text', self.card(result)['body'])
        self.assertFalse(root.canvas.children())

    def test_windows_fresh_clipboard_is_optional_next_to_a_page(self):
        for i, (clip, fresh, key) in enumerate([('eski özel metin', False, None), ('taze metin', True, '<Alt-m>'),
                                                ('https://example.com/copy', True, None),
                                                ('https://example.com/copy', True, '<Alt-p>')]):
            page = f'https://example.com/page{i}'
            script = [('look', None), ('type', 'notum')] + ([('key', key)] if key else [])
            result, root, _ = self.popup(clip, None, script + [('key', '<Return>')], {'url': page}, windows=True, fresh=fresh)
            card = self.card(result)
            self.assertEqual(card['meta']['url'], page)
            self.assertIn('notum', card['body'])
            self.assertEqual(clip in card['body'], bool(key))
            self.assertEqual('Pano ' in ' '.join(root.seen[0][1]), fresh)
            if not fresh:
                self.assertNotIn(clip, ' '.join(root.seen[0][1]))
            if key == '<Alt-m>':
                self.assertEqual(card['meta']['visibility'], 'private')
            if key == '<Alt-p>':
                self.assertEqual(card['meta']['ek_urller'], [clip])

    def test_turkish_alt_i_and_alt_a_with_caps_lock_preserve_the_note(self):
        page, link = 'https://example.com/page', 'https://example.com/link'
        for key, code, state in (('a', 65, 0x20000), ('A', 65, 0x20003), ('Iabovedot', 73, 0x20002)):
            context = {'url': page + key, 'url_alinti' if code == 65 else 'url_imlec': link}
            script = [('type', 'notum')] + ([('key', '<Alt-s>')] if code == 73 else [])
            script += [('alt', dict(keysym=key, keycode=code, char=key if code == 65 else 'İ', state=state)),
                       ('look', None), ('key', '<Return>')]
            result, root, _ = self.popup('', None, script, context, windows=True)
            card = self.card(result)
            self.assertEqual((root.seen[0][0], card['meta']['url']), ('notum', context['url']))
            self.assertEqual(card['meta'].get('ek_urller', []), [link] if code == 65 else [])
            self.assertEqual(link in card['body'], code == 65)

    def test_a_window_picture_requires_alt_w_and_makes_the_card_private(self):
        for enabled in (False, True):
            page = f'https://example.com/{enabled}'
            shot = yakala.clipboard_image('', {}, payload=self.bitmap, offered=True)
            script = [('key', '<Alt-w>')] if enabled else []
            result, _, _ = self.popup('', None, script + [('key', '<Return>')], {'url': page}, windows=True, shot=shot)
            card = self.card(result)
            self.assertEqual((card['meta']['url'], card['meta']['kaynak_turu']), (page, 'makale'))
            self.assertEqual((len(self.saved_files()), '## Dosyalar' in card['body']), (int(enabled), enabled))
            if enabled:
                self.assertEqual(card['meta']['visibility'], 'private')
            self.assertFalse(Path(shot['folder']).exists())

    def test_label_includes_the_ellipsis_in_its_width(self):
        with fake_tkinter():  # six pixels per character
            self.assertEqual(yakala._fit(Canvas(Root([])), 'abcdefgh', ('test', 12), 36), 'abcde…')

    def test_many_sources_fit_a_small_monitor_and_keep_controls_visible(self):
        work = (-480, 0, 0, 320)
        with patch.object(yakala, '_popup_bounds', return_value=yakala._popup_bounds(work)):
            result, root, _ = self.popup('', None,
                [('look', None), ('key', '<Next>'), ('key', '<Alt-1>'), ('key', '<Escape>')],
                {'dosyalar': [f'document-{i}.txt' for i in range(40)]}, windows=True)
        self.assertEqual(result['status'], 'vazgecildi')
        width, height = map(int, root.size.split('x'))
        self.assertLessEqual(width, 448)
        self.assertLessEqual(height, 288)
        self.assertLessEqual(yakala._popup_position(work, width, height)[0] + width, work[2])
        viewport, scroll = yakala._source_list_heights(100, 100)
        self.assertGreater(min(viewport, scroll), 101)  # bottom outline at y=101
        rows, = root.canvas.children()
        self.assertGreater(rows.options['scrollregion'][3], rows.options['height'])
        self.assertEqual(rows.options['last_scroll'], (1, 'pages'))
        self.assertEqual(rows.options['last_position'], 0)
        self.assertTrue(any('Kaydet' in text for text in root.seen[0][1]))
        self.assertFalse((self.vault / INBOX).exists())

    def test_a_fresh_picture_is_optional_beside_a_page(self):
        for context in ({}, {'url': 'https://example.com/'}):
            result, _, _ = self.popup('', self.bitmap, [('key', '<Return>')], context, windows=True, fresh=True)
            self.assertEqual(result['kaynak_turu'], 'makale' if context else 'dosya')
            self.assertEqual(len(self.saved_files()), 1)

    def test_windows_clipboard_and_window_images_are_independent(self):
        shot = yakala.clipboard_image('', {}, payload=self.bitmap, offered=True)
        self.assertIsNotNone(shot)
        result, root, _ = self.popup('taze metin', self.bitmap,
                                     [('look', None), ('key', '<Alt-g>'), ('key', '<Alt-m>'), ('key', '<Alt-w>'), ('key', '<Return>')],
                                     windows=True, shot=shot, fresh=True, context={'url': 'https://example.com/page'})
        self.assertEqual(len(self.saved_files()), 2)
        self.assertIn('> taze metin', self.card(result)['body'])
        self.assertTrue(any('Alt+M' in text for text in root.seen[0][1]))
        self.assertFalse(Path(shot['folder']).exists())

    def test_windows_escape_guard_is_armed_even_when_the_popup_got_focus(self):
        # #383. A click on the page can take focus back after the popup opens.
        guards = []
        with patch.object(yakala, '_win_hwnd', side_effect=lambda root: guards.append(yakala._win_escape_guard) or 99):
            result, root, _ = self.popup('', None, [('key', '<Escape>')], {'hwnd': 42}, windows=True)
        self.assertEqual((result['status'], root.alive), ('vazgecildi', False))
        guard = guards[-1]
        guard.assert_called_once()
        self.assertEqual(guard.call_args.args[1:3], (99, 42))
        guard.return_value.assert_called()

    def test_windows_modified_escape_in_the_focused_popup_is_left_to_the_system(self):
        # #459. Tk reports lock states as modifiers but misses the Windows keys.
        held, real = set(), getattr(ctypes, 'WinDLL', None)
        user = Mock()
        user.GetKeyState.side_effect = lambda key: -128 if key in held else 0  # SHORT, high bit = down
        cases = ((0x1, (), True), (0x4, (), True), (0x20000, (), True), (0x1 | 0x4 | 0x8, (), True),
                 (0, (0x5B,), True), (0x8, (0x5C,), True),
                 (0, (), False), (0x2, (), False), (0x8, (), False), (0x20, (), False), (0x2 | 0x8 | 0x20, (), False))
        for state, keys, modified in cases:
            held.clear()
            held.update(keys)
            with self.subTest(state=hex(state), keys=keys), \
                    patch.object(ctypes, 'WinDLL', create=True,
                                 side_effect=lambda name, **kw: user if name == 'user32' else real(name, **kw)):
                result, root, _ = self.popup('', None, [('event', ('<Escape>', {'keysym': 'Escape', 'state': state}))],
                                             windows=True)
                self.assertEqual(result, {'status': 'vazgecildi'})
                self.assertEqual(root.alive, modified, 'a modified Esc keeps the popup, a plain one cancels it')

    def test_windows_cancel_does_not_consume_sequence_and_double_enter_saves_once(self):
        state = self.state / 'yakala/pano-sira.txt'
        self.assertFalse(yakala.clipboard_fresh(self.vault, 77, self.state))
        result, root, _ = self.popup('new', None, [('key', '<Escape>')], windows=True, fresh=True)
        self.assertFalse(root.alive)
        self.assertFalse(state.exists())
        result, _, _ = self.popup('new', None, [('key', '<Return>'), ('key', '<Return>')], windows=True, fresh=True)
        self.assertEqual(len(yakala.cards(self.vault)), 1)
        self.assertEqual(state.read_text(encoding='ascii'), '77')
        self.assertFalse(yakala.clipboard_fresh(self.vault, 77, self.state))
        self.assertTrue(yakala.clipboard_fresh(self.vault, 78, self.state))
        self.assertFalse(yakala.clipboard_fresh(self.vault, None, self.state))

    def test_windows_failed_save_keeps_sequence_and_allows_retry(self):
        with patch.object(yakala, 'capture', side_effect=OSError('locked')):
            self.popup('another', None, [('key', '<Return>'), ('key', '<Escape>')], windows=True, fresh=True)
        self.assertFalse((self.state / 'yakala/pano-sira.txt').exists())
        with patch.object(yakala, 'capture', side_effect=[OSError('locked'), {'status': 'yakalandi'}]) as capture:
            result, _, _ = self.popup('new', None, [('key', '<Return>'), ('key', '<Return>')], windows=True, fresh=True)
        self.assertEqual(capture.call_count, 2)
        self.assertEqual(result['status'], 'yakalandi')

def set_clipboard(formats):
    """Replace the real clipboard with {format id or registered name: bytes}. Skips when the session has none."""
    from ctypes import wintypes
    user32, kernel32 = ctypes.WinDLL('user32'), ctypes.WinDLL('kernel32')
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD] + [ctypes.c_int] * 4 + \
        [wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes, user32.DestroyWindow.restype = [wintypes.HWND], wintypes.BOOL
    user32.OpenClipboard.argtypes, user32.OpenClipboard.restype = [wintypes.HWND], wintypes.BOOL
    user32.EmptyClipboard.argtypes, user32.EmptyClipboard.restype = [], wintypes.BOOL
    user32.CloseClipboard.argtypes, user32.CloseClipboard.restype = [], wintypes.BOOL
    user32.RegisterClipboardFormatW.argtypes, user32.RegisterClipboardFormatW.restype = [wintypes.LPCWSTR], wintypes.UINT
    user32.SetClipboardData.argtypes, user32.SetClipboardData.restype = [wintypes.UINT, wintypes.HANDLE], wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes, kernel32.GlobalAlloc.restype = [wintypes.UINT, ctypes.c_size_t], wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [wintypes.HGLOBAL], wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes, kernel32.GlobalUnlock.restype = [wintypes.HGLOBAL], wintypes.BOOL
    kernel32.GlobalFree.argtypes, kernel32.GlobalFree.restype = [wintypes.HGLOBAL], wintypes.HGLOBAL
    # EmptyClipboard needs an owner window, or SetClipboardData is refused.
    owner = user32.CreateWindowExW(0, 'STATIC', None, 0, 0, 0, 0, 0, None, None, None, None)
    if not owner:
        raise unittest.SkipTest('bu oturumda pencere acilamiyor; pano kullanilamaz')
    try:
        for _ in range(40):
            if user32.OpenClipboard(owner):
                break
            time.sleep(0.05)
        else:
            raise unittest.SkipTest('pano acilamadi; bu oturumda kullanilabilir pano yok')
        try:
            if not user32.EmptyClipboard():
                raise unittest.SkipTest('pano bosaltilamadi')
            for key, data in formats.items():
                code = key if isinstance(key, int) else user32.RegisterClipboardFormatW(key)
                handle = kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
                pointer = kernel32.GlobalLock(handle) if handle else None
                if not pointer:
                    raise unittest.SkipTest('pano icin bellek ayrilamadi')
                ctypes.memmove(pointer, data, len(data))
                kernel32.GlobalUnlock(handle)
                if not user32.SetClipboardData(code, handle):
                    kernel32.GlobalFree(handle)
                    raise unittest.SkipTest('panoya yazilamadi')
        finally:
            user32.CloseClipboard()
    finally:
        user32.DestroyWindow(owner)

def file_drop(*paths):
    """CF_HDROP payload: DROPFILES header, then wide paths, each and the list ending in NUL."""
    return struct.pack('<IiiII', 20, 0, 0, 0, 1) + ''.join(str(path) + '\0' for path in paths).encode('utf-16-le') + b'\0\0'

def native_clipboard():
    # History and remote desktop may briefly hold the clipboard after a change.
    for _ in range(20):
        payload = yakala._win_clipboard_payload()
        if payload is not None:
            return payload
        time.sleep(0.1)
    raise unittest.SkipTest('pano okunamadi')

@unittest.skipUnless(os.name == 'nt' and (os.environ.get('CI') or os.environ.get('BEYIN_TEST_PANO')),
                     'replaces the real Windows clipboard: CI runners, or BEYIN_TEST_PANO=1')
class WindowsClipboardTest(ScreenshotFiles):
    def setUp(self):
        super().setUp()
        self.addCleanup(set_clipboard, {})
        self.pixels = picture(7, 5)

    def image(self, clip=''):
        image = yakala.clipboard_image(clip, {}, payload=native_clipboard())
        self.assertIsNotNone(image)
        self.addCleanup(yakala._image_done, image)
        return image

    def test_native_formats(self):
        png = make_png(self.pixels)
        for name in ('PNG', 'image/png'):
            set_clipboard({name: png, 8: make_dib(picture(2, 2))})
            self.assertEqual(Path(self.image()['path']).read_bytes(), png)
        for bits in (24, 32):
            for top_down in (False, True):
                set_clipboard({8: make_dib(self.pixels, bits=bits, top_down=top_down)})
                self.assertEqual(decode_png(Path(self.image()['path']).read_bytes())[3], self.pixels)
        set_clipboard({13: 'yalnız metin\0'.encode('utf-16-le')})
        self.assertEqual(native_clipboard()['text'], 'yalnız metin')

    def test_screenshot_with_file_drop_and_tk_thumbnail(self):
        path = Path(self.shot_file())
        set_clipboard({8: make_dib(self.pixels, bits=32), 15: file_drop(path)})
        clip = path.as_posix()
        self.assertEqual(yakala.snip_path(clip), clip)
        image = self.image(clip)
        self.assertEqual(decode_png(Path(image['path']).read_bytes())[3], self.pixels)
        self.assertEqual(yakala.capture(self.vault, files=[image['path']])['kaynak_turu'], 'dosya')
        try:
            import tkinter
            root = tkinter.Tk()
        except Exception as exc:
            self.skipTest('tkinter penceresi acilamadi: ' + type(exc).__name__)
        self.addCleanup(root.destroy)
        root.withdraw()
        self.assertEqual(yakala._clipboard(root).strip(), clip)
        thumb = yakala._image_thumb(root, image)
        self.assertEqual((thumb.width(), thumb.height()), (7, 5))

    def test_file_drop_round_trip_in_snapshot(self):
        with tempfile.NamedTemporaryFile(suffix='.txt') as tmp:
            set_clipboard({15: file_drop(tmp.name)})
            payload = native_clipboard()
            self.assertEqual(payload.get('dosyalar'), [tmp.name])
            self.assertEqual(payload.get('text'), '')
            self.assertFalse(payload['image'])

if __name__ == '__main__':
    unittest.main()
