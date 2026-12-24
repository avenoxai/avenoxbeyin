"""Windows: a click on a source card's thumbnail opens the image large before it is saved (#1076).

The card wiring runs on the fake canvas; the preview window itself needs a real Tk and is skipped without one.
"""
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_yakala as y
import v3_yakala_pano_test as pano


PAGE = 'https://example.org/page'


class EscapeScopeTest(unittest.TestCase):
    def test_esc_in_a_preview_window_is_left_to_the_preview(self):
        self.assertIsNone(y._escape_scope(77, 42, 99, own={77}))
        self.assertEqual(y._escape_scope(50, 42, 99, own={77}), 'pass')
        self.assertEqual(y._escape_scope(42, 42, 99, own={77}), 'consume')


class PreviewFitTest(unittest.TestCase):
    def test_small_images_double_large_ones_shrink_to_the_room(self):
        self.assertEqual(y._preview_fit(300, 200, 1440, 780), 2.0)
        self.assertEqual(y._preview_fit(1200, 700, 1440, 780), 1.0)
        self.assertAlmostEqual(y._preview_fit(2880, 1600, 1440, 780), 0.4875)
        self.assertEqual(y._preview_fit(1000, 900, 4000, 3000), 2.0)
        self.assertEqual(y._preview_fit(2000, 1200, 8000, 6000), 1.0)  # too many pixels to double


def png_bytes(width, height):
    """A small valid opaque PNG, built without Tk."""
    import struct
    import zlib
    rows = b''.join(b'\x00' + b'\x23\x55\xaa' * width for _ in range(height))
    return (y.PNG_MAGIC + y._png_chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) +
            y._png_chunk(b'IDAT', zlib.compress(rows)) + y._png_chunk(b'IEND', b''))


def visible_desktop():
    """Whether this process's window station is one a user can see (WSF_VISIBLE)."""
    import ctypes
    from ctypes import wintypes

    class Flags(ctypes.Structure):
        _fields_ = [('inherit', wintypes.BOOL), ('reserved', wintypes.BOOL), ('flags', wintypes.DWORD)]

    user = ctypes.WinDLL('user32')
    user.GetProcessWindowStation.restype = wintypes.HANDLE
    user.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                               ctypes.c_void_p]
    flags = Flags()
    read = user.GetUserObjectInformationW(user.GetProcessWindowStation(), 1, ctypes.byref(flags),
                                          ctypes.sizeof(flags), None)
    return not read or bool(flags.flags & 1)


class RecordingTk:
    """A fake tkinter whose PhotoImage records what it was asked to decode."""

    class TclError(Exception):
        pass

    def __init__(self, size):
        self.calls = []
        self.size = size

    def PhotoImage(self, **options):
        self.calls.append(options)
        return pano.Photo(size=self.size)

    def module(self):
        fake = types.ModuleType('tkinter')
        fake.PhotoImage, fake.TclError = self.PhotoImage, self.TclError
        return fake


class PreviewFallbackTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def picture(self, data, width, height, name='shot.png'):
        path = self.dir / name
        path.write_bytes(data)
        return {'path': str(path), 'width': width, 'height': height}

    def preview(self, picture, scale, size=(1, 1)):
        tk = RecordingTk(size)
        with patch.dict(sys.modules, {'tkinter': tk.module()}), patch.object(y, 'os', types.SimpleNamespace(name='posix')):
            return y._preview_photo(None, picture, scale), tk.calls

    def test_narrow_image_respects_the_height_limit_without_gdi(self):
        image, _calls = self.preview(self.picture(png_bytes(1, 2000), 1, 2000), 0.2, size=(1, 2000))
        self.assertEqual((image.width(), image.height()), (1, 400))

    def test_the_decoder_gets_the_checked_bytes_not_the_path(self):
        data = png_bytes(4, 3)
        image, calls = self.preview(self.picture(data + b'trailing', 4, 3), 1.0, size=(4, 3))
        self.assertIsNotNone(image)
        self.assertEqual(len(calls), 1)
        self.assertNotIn('file', calls[0])
        import base64
        self.assertEqual(base64.b64decode(calls[0]['data']), data)  # only the PNG itself, not what follows it

    def test_nothing_reaches_the_decoder_outside_the_capture_limits(self):
        cases = {
            'changed after capture': self.picture(png_bytes(5, 3), 4, 3, 'changed.png'),  # 15 pixels: under the limit
            'not a png': self.picture(b'GIF89a' + b'\x00' * 64, 4, 3, 'fake.png'),
            'broken crc': self.picture(png_bytes(4, 3)[:-1] + b'\x00', 4, 3, 'crc.png'),
            'missing': {'path': str(self.dir / 'yok.png'), 'width': 4, 'height': 3},
            'too many pixels': self.picture(png_bytes(20, 10), 20, 10, 'pixels.png'),  # 200 > the patched 100
        }
        for label, picture in cases.items():
            with self.subTest(label), patch.object(y, 'IMAGE_PIXEL_LIMIT', 100):
                image, calls = self.preview(picture, 0.5)
                self.assertIsNone(image)
                self.assertEqual(calls, [])

    def test_a_file_over_the_byte_limit_is_not_read_whole(self):
        picture = self.picture(png_bytes(4, 3) + b'\x00' * 64, 4, 3)
        reads = []
        real_open = open

        def spy(path, mode='r', *args, **kw):
            handle = real_open(path, mode, *args, **kw)
            original = handle.read
            handle.read = lambda n=-1: reads.append(n) or original(n)
            return handle
        with patch.object(y, 'IMAGE_LIMIT', 32), patch('builtins.open', spy):
            image, calls = self.preview(picture, 1.0)
        self.assertIsNone(image)
        self.assertEqual(calls, [])
        self.assertEqual(reads, [33])


def draw(sources):
    root = pano.Root([])
    canvas, entry = pano.Canvas(root), pano.Entry(root)
    fake = types.ModuleType('tkinter')
    fake.font = types.ModuleType('tkinter.font')
    fake.font.Font = lambda **kw: types.SimpleNamespace(measure=lambda s: len(s) * 6)
    fake.font.families = lambda **kw: ('Segoe UI',)
    thumb = types.SimpleNamespace(width=lambda: 56, height=lambda: 32)
    with patch.dict(sys.modules, {'tkinter': fake, 'tkinter.font': fake.font}), \
            patch.object(y, '_font', return_value=('test', 12)), \
            patch.object(y, '_image_thumb', return_value=thumb):
        y._windows_source_cards(canvas, root, sources, 1, 550, 1, entry=entry)
    return root, canvas, entry, thumb


@unittest.skipUnless(os.name == 'nt', 'the preview is wired on Windows only')
class ThumbnailClickTest(unittest.TestCase):
    def test_thumbnail_click_opens_the_preview_and_keeps_the_selection(self):
        shot = {'path': 'C:/tmp/shot.png', 'width': 1920, 'height': 1080, 'method': 'WGC'}
        sources = y.windows_sources({'url': PAGE}, '', False, shot=shot)
        picture = next(source for source in sources if source.get('image'))
        before = [source['on'] for source in sources]
        root, canvas, entry, thumb = draw(sources)
        item = next(i for i, data in canvas.items.items() if data.get('image') is thumb)
        with patch.object(y, '_image_preview') as preview:
            self.assertEqual(canvas.clicks[item, '<Button-1>'](), 'break')
        preview.assert_called_once_with(root, picture['image'], entry)
        self.assertEqual([source['on'] for source in sources], before)
        # The rest of the card still toggles the image source.
        name = next(i for i, data in canvas.items.items() if data.get('text') == picture['label'])
        canvas.clicks[name, '<Button-1>']()
        self.assertTrue(picture['on'])


class PreviewWindowTest(unittest.TestCase):
    def setUp(self):
        # The preview is wired on Windows only. Elsewhere these tests would put a real, topmost,
        # screen-sized window on the developer's desktop, so they need the same opt-in as the other
        # real-window tests.
        if os.name != 'nt' and os.environ.get('BEYIN_TEST_PENCERE') != '1':
            self.skipTest('opens a real window: set BEYIN_TEST_PENCERE=1 on a machine with a display')
        try:
            import tkinter as tk
            self.root = tk.Tk()
        except Exception as exc:
            self.skipTest('tkinter penceresi acilamadi: ' + type(exc).__name__)
        self.addCleanup(self.root.destroy)
        self.tk = tk
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'shot.png'
        image = tk.PhotoImage(master=self.root, width=320, height=180)
        image.put('#2355aa', to=(0, 0, 320, 180))
        image.write(str(self.path), format='png')

    def toplevels(self):
        return [w for w in self.root.winfo_children() if isinstance(w, self.tk.Toplevel)]

    def focus(self, entry):
        """Focus the draft, or skip where Windows gives no window the focus: a service or SSH
        session has no visible desktop."""
        entry.focus_set()
        self.root.update()
        if os.name != 'nt':
            return
        entry.focus_force()
        self.root.update()
        if self.root.focus_get() is not entry and not visible_desktop():
            self.skipTest('bu oturumun görünür masaüstü yok; Windows odak vermiyor')

    def test_esc_closes_the_preview_and_keeps_draft_selection_and_focus(self):
        tk = self.tk
        entry = tk.Entry(self.root)
        entry.pack()
        entry.insert(0, 'taslak not')
        entry.select_range(0, 6)
        self.focus(entry)
        close = y._image_preview(self.root, {'path': str(self.path), 'width': 320, 'height': 180}, entry)
        self.root.update()
        self.assertIsNotNone(close)
        self.assertEqual(len(self.toplevels()), 2)
        if os.name == 'nt':
            self.assertEqual(len(self.root._preview_windows), 2)
        view = self.toplevels()[1]
        if self.root.focus_get() is not view:
            # Another process's window (parallel GUI tests) took the focus and gave it back to the draft;
            # Tk then sends the generated key there. The preview's own focus is checked on Windows by hand.
            view.focus_force()
            self.root.update()
        view.event_generate('<Escape>')
        self.root.update()
        self.assertEqual(self.toplevels(), [])
        self.assertEqual(getattr(self.root, '_preview_windows', set()), set())
        self.assertEqual(entry.get(), 'taslak not')
        self.assertTrue(entry.selection_present())
        self.assertEqual((entry.index('sel.first'), entry.index('sel.last')), (0, 6))
        self.assertIs(self.root.focus_lastfor(), entry)

    def test_a_window_manager_close_takes_the_dim_layer_with_it(self):
        """Alt+F4 sends WM_CLOSE to the focused image window; the dimmed screen must go too."""
        tk = self.tk
        entry = tk.Entry(self.root)
        entry.pack()
        entry.insert(0, 'taslak not')
        self.focus(entry)
        close = y._image_preview(self.root, {'path': str(self.path), 'width': 320, 'height': 180}, entry)
        self.root.update()
        self.assertIsNotNone(close)
        dim, view = self.toplevels()
        if os.name == 'nt':
            import ctypes
            ctypes.windll.user32.PostMessageW(y._win_hwnd(view), 0x0010, 0, 0)  # WM_CLOSE, as Alt+F4 sends it
        else:
            view.tk.call(view.protocol('WM_DELETE_WINDOW'))
        for _ in range(5):
            self.root.update()
        self.assertEqual(self.toplevels(), [])
        self.assertEqual(getattr(self.root, '_preview_windows', set()), set())
        self.assertEqual(entry.get(), 'taslak not')
        self.assertIs(self.root.focus_lastfor(), entry)

    def test_an_image_larger_than_the_screen_is_shrunk_to_fit(self):
        tk = self.tk
        big = Path(self.path).with_name('big.png')
        width = self.root.winfo_screenwidth() * 2
        height = self.root.winfo_screenheight() * 2
        if width * height > y.IMAGE_PIXEL_LIMIT:  # a 4K screen at 100%: twice it is no capture Yakala keeps
            self.skipTest('ekranin iki kati yakalama piksel sinirini asiyor')
        image = tk.PhotoImage(master=self.root, width=width, height=height)
        image.put('#ddaa22', to=(0, 0, width, height))
        image.write(str(big), format='png')
        close = y._image_preview(self.root, {'path': str(big), 'width': width, 'height': height})
        self.root.update()
        self.addCleanup(close)
        view = self.toplevels()[1]
        canvas = next(w for w in view.winfo_children() if isinstance(w, tk.Canvas))
        self.assertLessEqual(int(canvas['width']), width * 0.75 / 2 + 1)
        self.assertLessEqual(int(canvas['height']), height * 0.75 / 2)
        self.assertGreater(int(canvas['width']), 0)
        # The scaled image is kept on the picture: reopening it decodes nothing again.
        picture = {'path': str(big), 'width': width, 'height': height}
        first = y._preview_photo(self.root, picture, 0.25)
        self.assertIs(y._preview_photo(self.root, picture, 0.25), first)

    @unittest.skipUnless(os.name == 'nt', 'GDI+ is Windows only')
    def test_windows_shrinks_with_gdi_and_falls_back_to_tk(self):
        width, height = 640, 360
        big = Path(self.path).with_name('gdi.png')
        big.write_bytes(png_bytes(width, height))
        real, calls = y._win_resize_png, []

        def spy(data, w, h):
            calls.append((bytes(data), w, h))
            return real(data, w, h)
        picture = {'path': str(big), 'width': width, 'height': height}
        with patch.object(y, '_win_resize_png', spy):
            image = y._preview_photo(self.root, picture, 0.31)
        # GDI+ path: called with the checked bytes and its exact target size is what Tk shows.
        self.assertEqual(calls, [(big.read_bytes(), 198, 111)])
        self.assertEqual((image.width(), image.height()), (198, 111))
        # Tk fallback: GDI+ fails, Tk's zoom/subsample still yields an image no larger than the target.
        picture = {'path': str(big), 'width': width, 'height': height}
        with patch.object(y, '_win_resize_png', return_value=None):
            image = y._preview_photo(self.root, picture, 0.31)
        self.assertIsNotNone(image)
        self.assertLessEqual(image.width(), 198)
        self.assertLessEqual(image.height(), 111)
        self.assertNotEqual((image.width(), image.height()), (198, 111))  # Tk's ratio is not exact here

    @unittest.skipUnless(os.name == 'nt', 'GDI+ is Windows only')
    def test_gdi_rejects_bytes_that_are_not_an_image(self):
        self.assertIsNone(y._win_resize_png(b'not an image at all', 10, 10))

    def test_image_done_drops_the_cached_preview_with_the_thumbnail(self):
        folder = Path(tempfile.mkdtemp())
        picture = {'path': str(self.path), 'width': 320, 'height': 180, 'folder': str(folder)}
        self.assertIsNotNone(y._preview_photo(self.root, picture, 1.0))
        y._image_done(picture)
        self.assertNotIn('preview', picture)
        self.assertFalse(folder.exists())

    def test_unreadable_image_opens_nothing(self):
        self.assertIsNone(y._image_preview(self.root, {'path': str(self.path) + '.yok', 'width': 1, 'height': 1}))
        self.assertEqual(self.toplevels(), [])


if __name__ == '__main__':
    unittest.main()
