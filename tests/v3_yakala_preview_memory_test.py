"""Windows preview: the GDI+ shrink result reaches Tk as checked bytes in memory, never as a file.

The GDI+ step itself needs Windows; the branch around it runs everywhere with `os.name` seen as 'nt' and a
stand-in for GDI+. A real GDI+ round trip runs only on the Windows CI job.
"""
import base64
import os
from pathlib import Path
import struct
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_yakala as y


def png_bytes(width, height):
    rows = b''.join(b'\x00' + b'\x23\x55\xaa' * width for _ in range(height))
    return (y.PNG_MAGIC + y._png_chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) +
            y._png_chunk(b'IDAT', zlib.compress(rows)) + y._png_chunk(b'IEND', b''))


def declared_png(width, height):
    """A tiny PNG whose header declares width x height: what a decoder would have to allocate for."""
    rows = zlib.compress(b'\x00' * 64)
    return (y.PNG_MAGIC + y._png_chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) +
            y._png_chunk(b'IDAT', rows) + y._png_chunk(b'IEND', b''))


def header(data):
    return struct.unpack('>II', data[16:24]) if data[:8] == y.PNG_MAGIC else None


class FakePhoto:
    """Records what Tk was asked to decode; a file is read at decode time, as Tk does."""
    calls = []

    def __init__(self, master=None, file=None, data=None, format=None, size=None):
        if size is not None:
            self.size = size
            return
        if file is not None:
            raw = Path(file).read_bytes()
            FakePhoto.calls.append(('file', str(file), header(raw)))
        else:
            raw = base64.b64decode(data)
            FakePhoto.calls.append(('data', raw))
        self.size = header(raw) or (0, 0)

    def width(self):
        return self.size[0]

    def height(self):
        return self.size[1]

    def zoom(self, factor):
        return FakePhoto(size=(self.size[0] * factor, self.size[1] * factor))

    def subsample(self, factor):
        return FakePhoto(size=(-(-self.size[0] // factor), -(-self.size[1] // factor)))


class WindowsShrinkInMemoryTest(unittest.TestCase):
    """`_preview_photo` on the Windows shrink branch, with GDI+ replaced by `gdi` below."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.temp_root = self.dir / 'temp-root'  # the OS temp root a second user might write in
        self.temp_root.mkdir()
        self.capture = self.dir / 'capture'      # the capture's own private folder
        self.capture.mkdir()
        FakePhoto.calls = []

    def picture(self, width=400, height=300):
        path = self.capture / 'shot.png'
        path.write_bytes(png_bytes(width, height))
        return {'path': str(path), 'folder': str(self.capture), 'width': width, 'height': height}

    def preview(self, picture, scale, gdi):
        fake_tk = types.ModuleType('tkinter')
        fake_tk.PhotoImage = FakePhoto
        fake_tk.TclError = type('TclError', (Exception,), {})
        nt = types.SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith('__')})
        nt.name = 'nt'
        with patch.dict(sys.modules, {'tkinter': fake_tk}), patch.object(y, 'os', nt), \
                patch.object(tempfile, 'tempdir', str(self.temp_root)), patch.object(y, '_win_resize_png', gdi):
            return y._preview_photo(None, picture, scale)

    def gdi(self, result):
        """A GDI+ stand-in. With a target path (the file hand-off) it writes `result` there, as a racer that
        can write the temp root would leave it; in memory it returns `result`."""
        seen = []

        def resize(data, *rest):
            seen.append((bytes(data), rest[-2:]))
            if len(rest) == 3:
                if result is None:
                    return False
                Path(rest[0]).write_bytes(result)
                return True
            return result
        return resize, seen

    def test_tk_decodes_the_gdi_bytes_from_memory_not_a_file_in_the_temp_root(self):
        picture = self.picture()
        resize, seen = self.gdi(png_bytes(200, 150))
        image = self.preview(picture, 0.5, resize)
        self.assertEqual([target for _data, target in seen], [(200, 150)])
        self.assertEqual(seen[0][0], Path(picture['path']).read_bytes())  # GDI+ got the checked bytes
        self.assertEqual([call[0] for call in FakePhoto.calls], ['data'])  # never file=
        self.assertEqual(header(FakePhoto.calls[0][1]), (200, 150))
        self.assertEqual((image.width(), image.height()), (200, 150))
        self.assertEqual(list(self.temp_root.iterdir()), [])  # nothing was staged in the temp root

    def test_gdi_output_over_the_target_size_never_reaches_tk(self):
        bomb = declared_png(20000, 20000)  # 400 M pixels declared in a few hundred bytes
        resize, _seen = self.gdi(bomb)
        image = self.preview(self.picture(), 0.5, resize)
        decoded = [header(call[1]) if call[0] == 'data' else call[2] for call in FakePhoto.calls]
        self.assertNotIn((20000, 20000), decoded)
        self.assertEqual(decoded, [(400, 300)])  # the Tk fallback, from the checked capture bytes
        self.assertLessEqual(image.width(), 200)
        self.assertLessEqual(image.height(), 150)

    def test_gdi_output_that_is_not_a_complete_png_falls_back_to_tk(self):
        for label, result in {'garbage': b'not a png', 'truncated': png_bytes(200, 150)[:-6],
                              'other size': png_bytes(201, 150), 'nothing': None}.items():
            with self.subTest(label):
                FakePhoto.calls = []
                resize, _seen = self.gdi(result)
                image = self.preview(self.picture(), 0.5, resize)
                self.assertNotIn('file', [call[0] for call in FakePhoto.calls])
                self.assertEqual([header(call[1]) for call in FakePhoto.calls], [(400, 300)])
                self.assertIsNotNone(image)

    def test_bytes_after_the_gdi_png_are_not_given_to_tk(self):
        small = png_bytes(200, 150)
        resize, _seen = self.gdi(small + b'trailing')
        self.preview(self.picture(), 0.5, resize)
        self.assertEqual(FakePhoto.calls, [('data', small)])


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
