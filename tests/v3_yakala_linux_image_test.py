"""Linux/Wayland clipboard pictures: synthetic producers only, never touch the user's clipboard."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as yakala  # noqa: E402
from v3_yakala_pano_test import make_png, picture  # noqa: E402


@unittest.skipUnless(sys.platform.startswith('linux'), 'Wayland subprocess fixtures require Linux')
class WaylandImageTest(unittest.TestCase):
    def reader(self, folder, body):
        """A wl-paste stand-in that runs `body`."""
        executable = Path(folder) / 'fake-wl-paste'
        executable.write_text('#!' + sys.executable + '\nimport sys, time\n' + body)
        executable.chmod(0o700)
        return str(executable)

    def picture_reader(self, folder, data, code=0):
        return self.reader(folder, 'assert sys.argv[1:] == ["--no-newline", "--type", "image/png"]\n'
                                   'sys.stdout.buffer.write(' + repr(data) + ')\nsys.exit(' + str(code) + ')\n')

    def read(self, executable, wayland=True, **options):
        with patch.dict(os.environ, {'WAYLAND_DISPLAY': 'wayland-0'} if wayland else {}, clear=True), \
                patch.object(yakala, '_which', return_value=executable):
            return yakala._linux_image_payload(**options)

    def test_image_only_is_offered_and_temp_copy_is_cleaned(self):
        png = make_png(picture(3, 2))
        with tempfile.TemporaryDirectory(prefix='yakala-fake-') as folder:
            with patch.object(yakala.sys, 'platform', 'linux'), \
                    patch.dict(os.environ, {'WAYLAND_DISPLAY': 'wayland-0'}), \
                    patch.object(yakala, '_which', return_value=self.picture_reader(folder, png)):
                image = yakala.clipboard_image('', {})
        self.assertIsNotNone(image)
        try:
            self.assertEqual((image['width'], image['height']), (3, 2))
            self.assertEqual(Path(image['path']).read_bytes(), png)
        finally:
            yakala._image_done(image)
        self.assertFalse(Path(image['path']).exists())

    def test_wayland_reader_rejects_bad_png_and_oversize_and_missing_helper(self):
        png = make_png(picture(2, 2))

        with tempfile.TemporaryDirectory(prefix='yakala-fake-') as folder:
            good = self.picture_reader(folder, png)
            self.assertEqual(self.read(good, limit=len(png))['png'], png)
            self.assertIsNone(self.read(good, wayland=False))
            self.assertIsNone(self.read(None))
            for data, code, options in ((png, 1, {}), (png[:-4], 0, {}), (png + b'x', 0, {'limit': len(png)})):
                with self.subTest(size=len(data), code=code):
                    self.assertIsNone(self.read(self.picture_reader(folder, data, code), **options))

    def test_oversized_stream_is_stopped_before_producer_finishes(self):
        with tempfile.TemporaryDirectory(prefix='yakala-overflow-') as folder:
            marker = Path(folder) / 'finished'
            producer = self.reader(folder, 'sys.stdout.buffer.write(b"x" * (8 * 1024 * 1024))\n'
                                           'open(' + repr(str(marker)) + ', "w").close()\n')
            self.assertIsNone(self.read(producer, limit=128))
            self.assertFalse(marker.exists(), 'oversized clipboard producer was allowed to finish')

    def test_stalled_producer_is_killed_on_timeout(self):
        with tempfile.TemporaryDirectory(prefix='yakala-stall-') as folder:
            started = time.monotonic()
            with patch.object(yakala, 'CLIP_TIMEOUT', 0.1):
                self.assertIsNone(self.read(self.reader(folder, 'time.sleep(10)\n')))
            self.assertLess(time.monotonic() - started, 9)


if __name__ == '__main__':
    unittest.main()
