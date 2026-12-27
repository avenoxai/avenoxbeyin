"""Windows: a click on a source card's thumbnail opens the image large before it is saved (#1076).

The card wiring runs on the fake canvas and the decoding on a fake PhotoImage; the preview window itself
needs a real Tk and is skipped without one, and a real GDI+ round trip runs only on the Windows CI job.
"""
import base64
import os
from pathlib import Path
import struct
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_yakala as y
import v3_yakala_pano_test as pano
from v3_yakala_window_helpers import fake_tkinter, seen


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


def png_bytes(width, height, rows=None):
    """A small valid opaque PNG, built without Tk; with other `rows` only its header declares width x height."""
    rows = b''.join(b'\x00' + b'\x23\x55\xaa' * width for _ in range(height)) if rows is None else rows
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


class FakePhoto:
    """Records the options Tk was asked to decode; its size is the one the PNG header declares."""
    calls = []

    def __init__(self, size=None, steps=(), **options):
        self.steps = steps  # how it was made from the decoded one
        if size is None:
            FakePhoto.calls.append(options)
            size = struct.unpack('>II', base64.b64decode(options['data'])[16:24])
        self.size = size

    def width(self):
        return self.size[0]

    def height(self):
        return self.size[1]

    def zoom(self, factor):
        return FakePhoto((self.size[0] * factor, self.size[1] * factor), (*self.steps, ('zoom', factor)))

    def subsample(self, factor):
        return FakePhoto((-(-self.size[0] // factor), -(-self.size[1] // factor)), (*self.steps, ('subsample', factor)))


class PreviewPhotoTest(unittest.TestCase):
    """`_preview_photo` with a fake PhotoImage and, on the Windows branch, a stand-in for GDI+."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.temp_root = self.dir / 'temp-root'  # the OS temp root a second user might write in
        self.temp_root.mkdir()

    def picture(self, data, width, height, name='shot.png'):
        path = self.dir / name
        path.write_bytes(data)
        return {'path': str(path), 'width': width, 'height': height}

    def preview(self, picture, scale, gdi=None):
        """-> (the image or None, what Tk decoded). With `gdi`, the Windows shrink branch."""
        FakePhoto.calls = []
        with fake_tkinter(PhotoImage=FakePhoto, TclError=type('TclError', (Exception,), {})), \
                patch.object(y, 'os', seen(os, name='nt' if gdi else 'posix')), \
                patch.object(tempfile, 'tempdir', str(self.temp_root)), patch.object(y, '_win_resize_png', gdi):
            image = y._preview_photo(None, picture, scale)
        self.assertEqual([sorted(set(call) & {'file', 'data'}) for call in FakePhoto.calls],
                         [['data']] * len(FakePhoto.calls))  # never a file
        self.assertEqual(list(self.temp_root.iterdir()), [])  # and nothing staged in the temp root
        return image, [base64.b64decode(call['data']) for call in FakePhoto.calls]

    def test_narrow_image_respects_the_height_limit_without_gdi(self):
        image, _decoded = self.preview(self.picture(png_bytes(1, 2000), 1, 2000), 0.2)
        self.assertEqual((image.width(), image.height()), (1, 400))
        self.assertEqual(image.steps, (('subsample', 5),))  # an exact ratio needs no zoom first

    def test_the_decoder_gets_the_checked_bytes_not_the_path(self):
        data = png_bytes(4, 3)
        image, decoded = self.preview(self.picture(data + b'trailing', 4, 3), 1.0)
        self.assertEqual(decoded, [data])  # only the PNG itself, not what follows it
        self.assertEqual(image.steps, ())  # shown at its own size as it is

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
                self.assertEqual(self.preview(picture, 0.5), (None, []))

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
            self.assertEqual(self.preview(picture, 1.0), (None, []))
        self.assertEqual(reads, [33])

    def test_tk_decodes_the_gdi_bytes_from_memory(self):
        checked, small = png_bytes(400, 300), png_bytes(200, 150)
        for result in (small, small + b'trailing'):
            gdi = Mock(return_value=result)
            image, decoded = self.preview(self.picture(checked, 400, 300), 0.5, gdi)
            gdi.assert_called_once_with(checked, 200, 150)
            self.assertEqual(decoded, [small])
            self.assertEqual((image.width(), image.height()), (200, 150))

    def test_gdi_output_that_is_no_png_of_the_target_size_falls_back_to_the_checked_bytes(self):
        checked = png_bytes(400, 300)
        for label, result in {'garbage': b'not a png', 'truncated': png_bytes(200, 150)[:-6], 'nothing': None,
                              'other size': png_bytes(201, 150),
                              'bomb: 400 M pixels in a few hundred bytes': png_bytes(20000, 20000, rows=b'\x00' * 64)}.items():
            with self.subTest(label):
                image, decoded = self.preview(self.picture(checked, 400, 300), 0.5, Mock(return_value=result))
                self.assertEqual(decoded, [checked])
                self.assertLessEqual(image.width(), 200)
                self.assertLessEqual(image.height(), 150)


@unittest.skipUnless(os.name == 'nt', 'the preview is wired on Windows only')
class ThumbnailClickTest(unittest.TestCase):
    def test_thumbnail_click_opens_the_preview_and_keeps_the_selection(self):
        shot = {'path': 'C:/tmp/shot.png', 'width': 1920, 'height': 1080, 'method': 'WGC'}
        sources = y.windows_sources({'url': PAGE}, '', False, shot=shot)
        picture = next(source for source in sources if source.get('image'))
        before = [source['on'] for source in sources]
        thumb = types.SimpleNamespace(width=lambda: 56, height=lambda: 32)
        with patch.object(y, '_image_thumb', return_value=thumb):
            root, canvas, entry = pano.draw_cards(sources)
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


@unittest.skipUnless(os.name == 'nt', 'GDI+ yalniz Windows ta var')
class RealGdiInMemoryTest(unittest.TestCase):
    """The real GDI+ round trip: PNG bytes in, a PNG of exactly the target size out, no file involved."""

    def test_gdi_returns_a_png_of_the_target_size(self):
        # Parallel test workers create their own beyin-* directories in the OS
        # temp root. Check only this call's workspace, regardless of filename.
        with tempfile.TemporaryDirectory() as scratch, patch.object(tempfile, 'tempdir', scratch), \
                patch.dict(os.environ, TMPDIR=scratch, TEMP=scratch, TMP=scratch):
            out = y._win_resize_png(png_bytes(640, 360), 198, 111)
            self.assertIsInstance(out, bytes)
            self.assertEqual(y.png_info(out)[:2], (198, 111))
            self.assertEqual(os.listdir(scratch), [])

    def test_gdi_returns_nothing_for_bytes_that_are_not_an_image(self):
        self.assertIsNone(y._win_resize_png(b'not an image at all', 10, 10))


if __name__ == '__main__':
    unittest.main()
