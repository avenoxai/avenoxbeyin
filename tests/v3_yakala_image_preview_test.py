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


class PreviewFallbackTest(unittest.TestCase):
    def test_narrow_image_respects_the_height_limit_without_gdi(self):
        fake = types.ModuleType('tkinter')
        fake.PhotoImage = lambda **_options: pano.Photo(size=(1, 2000))
        picture = {'path': 'shot.png', 'width': 1, 'height': 2000}
        with patch.dict(sys.modules, {'tkinter': fake}), patch.object(y, 'os', types.SimpleNamespace(name='posix')):
            image = y._preview_photo(None, picture, 0.2)
        self.assertEqual((image.width(), image.height()), (1, 400))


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

    def test_esc_closes_the_preview_and_keeps_draft_selection_and_focus(self):
        tk = self.tk
        entry = tk.Entry(self.root)
        entry.pack()
        entry.insert(0, 'taslak not')
        entry.select_range(0, 6)
        entry.focus_set()
        self.root.update()
        close = y._image_preview(self.root, {'path': str(self.path), 'width': 320, 'height': 180}, entry)
        self.root.update()
        self.assertIsNotNone(close)
        self.assertEqual(len(self.toplevels()), 2)
        if os.name == 'nt':
            self.assertEqual(len(self.root._preview_windows), 2)
        self.toplevels()[1].event_generate('<Escape>')
        self.root.update()
        self.assertEqual(self.toplevels(), [])
        self.assertEqual(getattr(self.root, '_preview_windows', set()), set())
        self.assertEqual(entry.get(), 'taslak not')
        self.assertTrue(entry.selection_present())
        self.assertEqual((entry.index('sel.first'), entry.index('sel.last')), (0, 6))
        self.assertIs(self.root.focus_lastfor(), entry)

    def test_an_image_larger_than_the_screen_is_shrunk_to_fit(self):
        tk = self.tk
        big = Path(self.path).with_name('big.png')
        width = self.root.winfo_screenwidth() * 2
        height = self.root.winfo_screenheight() * 2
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

    def test_unreadable_image_opens_nothing(self):
        self.assertIsNone(y._image_preview(self.root, {'path': str(self.path) + '.yok', 'width': 1, 'height': 1}))
        self.assertEqual(self.toplevels(), [])


if __name__ == '__main__':
    unittest.main()
