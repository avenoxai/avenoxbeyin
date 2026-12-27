"""The capture window: which sources it offers, how it draws and previews them, what is typed, what the card keeps.

No desktop or network is needed: the cards are drawn on the fake canvas of v3_yakala_pano_test. Only the real
preview window needs Tk and a display, and is skipped without them.
"""
import base64
import contextlib
import ctypes
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_sync as sync
import beyin_v3_triage as triage
import beyin_v3_yakala as y
import v3_yakala_pano_test as pano

PAGE = 'https://example.org/page'
HOVER = 'https://example.org/link'
QUOTE = 'https://example.org/quote'
CLIP = 'https://example.org/copied'
MAIL = 'https://outlook.office365.com/mail/inbox/id/A'
UNICODE = 0x1000000  # X11 keysym of a Unicode character: this offset plus its code point
BG, FILL, LINE = '#262624', '#2e2d2b', '#d97757'


def seen_as(name):
    """`os` as the module reads it on another platform; the real module and pathlib stay as they are."""
    return types.SimpleNamespace(**{**vars(os), 'name': name})


def source(sources, key):
    return next(item for item in sources if item['key'] == key)


def draw(sources, icons=None, thumb=None):
    """The source cards on a fake canvas; `icons` is the installed icon font, if any."""
    root = pano.Root([])
    canvas, entry = pano.Canvas(root), pano.Entry(root)
    fake = types.ModuleType('tkinter')
    fake.font = types.ModuleType('tkinter.font')
    fake.font.Font = lambda **kw: types.SimpleNamespace(measure=lambda s: len(s) * 6)
    fake.font.families = lambda **kw: ('Segoe UI', icons) if icons else ('Segoe UI',)
    with patch.dict(sys.modules, {'tkinter': fake, 'tkinter.font': fake.font}), \
            patch.object(y, '_font', return_value=('test', 12)), patch.object(y, '_image_thumb', return_value=thumb), \
            patch.object(y, '_check_glyph_font', side_effect=lambda families: icons if icons in families else None):
        y._windows_source_cards(canvas, root, sources, 1, 550, 1, entry=entry)
    return root, canvas, entry


class SourcePolicyTest(unittest.TestCase):
    def test_all_urls_are_independent_and_priority_survives_input_order(self):
        sources = y.windows_sources(dict(url=PAGE, url_imlec=HOVER, url_alinti=QUOTE), CLIP, True)
        for key in ('p', 'a', 's'):
            y._source_toggle(sources, source(sources, key))
        sources.reverse()
        for expected, extras, key in ((HOVER, [PAGE, QUOTE, CLIP], 'i'),
                                      (PAGE, [QUOTE, CLIP], 's'), (QUOTE, [CLIP], 'a'), (CLIP, [], 'p')):
            arguments = y._source_arguments(sources)
            self.assertEqual((arguments['url'], arguments['extra_urls']), (expected, extras))
            y._source_toggle(sources, source(sources, key))
        self.assertIsNone(y._source_arguments(sources)['url'])

    def test_quote_and_clipboard_use_the_existing_page_identity(self):
        for field in ('url', 'url_imlec'):
            for original, alias in ((PAGE, 'http://www.example.org/page/#section'),
                                    ('https://youtu.be/abc', 'https://youtube.com/watch?v=abc')):
                with self.subTest(field=field, original=original):
                    sources = y.windows_sources({field: original, 'url_alinti': alias}, alias, True)
                    self.assertEqual(len(sources), 1)
                    self.assertTrue(sources[0]['clipboard'])
                    self.assertTrue(sources[0]['on'])

    def test_stale_text_is_absent_fresh_text_is_off_next_to_a_page(self):
        for context in ({}, {'url': PAGE}):
            self.assertFalse(any(s['kind'] == 'text' for s in y.windows_sources(context, 'old', False)))
            sources = y.windows_sources(context, 'fresh', True)
            self.assertEqual(source(sources, 'm')['on'], not context)

    def test_window_picture_is_off_even_with_files_and_links(self):
        sources = y.windows_sources(dict(url=PAGE, dosyalar=['document.txt']), '', False,
                                    shot=dict(path='window.png', width=2, height=2))
        self.assertFalse(source(sources, 'w')['on'])
        self.assertEqual(y._source_arguments(sources)['files'], ['document.txt'])

    def test_many_files_do_not_create_invalid_multi_digit_key_bindings(self):
        sources = y.windows_sources({'dosyalar': [f'{i}.txt' for i in range(20)]}, '', False)
        self.assertEqual([s['key'] for s in sources[:9]], list('123456789'))
        self.assertTrue(all(not s['key'] for s in sources[9:]))
        self.assertEqual(len(y._source_arguments(sources)['files']), 20)

    def test_shortcuts_normalize_caps_turkish_i_and_ignore_altgr(self):
        with patch.object(y, 'os', seen_as('nt')):
            for key in 'ISAPMGW123':
                event = types.SimpleNamespace(keysym=key, keycode=ord(key), state=0x20003)
                self.assertEqual(y._source_shortcut(event), key.lower())
            for keysym in ('ı', 'İ', 'Iabovedot', 'idotless'):
                self.assertEqual(y._source_shortcut(types.SimpleNamespace(keysym=keysym, keycode=73, state=0)), 'i')
            self.assertEqual(y._source_shortcut(types.SimpleNamespace(keysym='a', keycode=65, state=0x20004)), '')
        for keysym in ('ı', 'İ', 'Iabovedot', 'idotless'):
            self.assertEqual(y._source_shortcut(types.SimpleNamespace(keysym=keysym, keycode=0, state=0)), 'i')

    def test_tiles_bind_the_note_field_and_the_whole_surface(self):
        sources = y.windows_sources({'url': PAGE, 'url_alinti': QUOTE}, '', False)
        _root, canvas, entry = draw(sources)
        self.assertIn('<Alt-KeyPress>', entry.handlers)
        event = types.SimpleNamespace(keysym='a', keycode=0, state=0)
        self.assertEqual(entry.handlers['<Alt-KeyPress>'](event), 'break')
        self.assertTrue(all(s['on'] for s in sources))
        fills = [item.get('fill') for item in canvas.items.values()]
        self.assertIn(y.PALETTE['selected'], fills)
        # A tile background has the same click handler as its text.
        background = next(i for i, item in canvas.items.items() if item.get('fill') == y.PALETTE['selected'])
        canvas.clicks[background, '<Button-1>']()
        self.assertFalse(sources[0]['on'])
        self.assertTrue(sources[1]['on'])

    def test_popup_bounds_fit_small_and_negative_origin_monitors(self):
        for work in ((0, 0, 480, 320), (-1280, -720, 0, 0), (0, 0, 3840, 2160)):
            width, height = y._popup_bounds(work)
            x, top = y._popup_position(work, width, height)
            self.assertGreaterEqual(x, work[0])
            self.assertGreaterEqual(top, work[1])
            self.assertLessEqual(x + width, work[2])
            self.assertLessEqual(top + height, work[3])


class BrowserSourceChoicesTest(unittest.TestCase):
    def context(self, **extra):
        return dict(url=PAGE, url_imlec=HOVER, baslik='Page', baslik_imlec='Link', **extra)

    def test_hover_page_and_clipboard_remain_separate_selectable_sources(self):
        choices = y._browser_source_choices(self.context(), CLIP)
        self.assertEqual([(c['key'], c['on']) for c in choices], [('i', True), ('s', False), ('p', False)])
        self.assertEqual(y._source_arguments(choices)['title'], 'Link')
        for key, expected, count in (('s', HOVER, 2), ('p', HOVER, 3), ('i', PAGE, 2)):
            y._source_toggle(choices, source(choices, key))
            self.assertEqual(y._source_arguments(choices)['url'], expected)
            self.assertEqual(sum(c['on'] for c in choices), count)
        self.assertTrue(all(c['label'].isascii() for c in choices))

    def test_text_and_image_are_off_until_explicitly_selected(self):
        picture = dict(path='/tmp/copied.png', width=2, height=2)
        choices = y._browser_source_choices(self.context(), 'copied text', picture, fresh=True)
        self.assertEqual(y._source_arguments(choices), dict(url=HOVER, title='Link', text=None, files=[], extra_urls=[]))
        for key in ('m', 'g'):
            y._source_toggle(choices, source(choices, key))
        self.assertEqual(y._source_arguments(choices),
                         dict(url=HOVER, title='Link', text='copied text', files=['/tmp/copied.png'], extra_urls=[]))

    def test_unknown_clipboard_age_does_not_offer_a_text_tile(self):
        choices = y._browser_source_choices(self.context(), 'old text')
        self.assertFalse(any(c['kind'] == 'text' for c in choices))

    def test_quote_can_join_the_browser_sources_and_duplicates_are_hidden(self):
        quote = 'https://example.org/quote'
        choices = y._browser_source_choices(self.context(url_alinti=quote))
        y._source_toggle(choices, source(choices, 'a'))
        self.assertEqual(y._source_arguments(choices)['extra_urls'], [quote])
        choices = y._browser_source_choices(self.context(url_alinti=PAGE))
        self.assertFalse(any(c['key'] == 'a' for c in choices))

    def test_copied_page_is_not_duplicated_and_hover_still_leads(self):
        choices = y._browser_source_choices(self.context(), PAGE)
        self.assertEqual(len(choices), 2)
        self.assertEqual(y._source_arguments(choices)['url'], HOVER)

    def test_ordinary_preview_and_copied_files_keep_the_existing_flow(self):
        for context in ({}, {'url': PAGE}, {'url': PAGE, 'url_imlec': PAGE},
                        {'url_imlec': HOVER}, self.context(dosyalar=['/tmp/file.txt'])):
            with self.subTest(context=context):
                self.assertIsNone(y._browser_source_choices(context, CLIP))

    def test_missing_scheme_private_and_unsafe_urls_never_become_choices(self):
        for value in ('example.org/path', 'http://127.0.0.1/', 'javascript:alert(1)',
                      'https://user:pass@example.org/', 'https://example.org/\nlink', None, 5):
            for field in ('url', 'url_imlec'):
                with self.subTest(value=value, field=field):
                    context = self.context()
                    context[field] = value
                    self.assertIsNone(y._browser_source_choices(context))

    def test_deselecting_browser_sources_saves_no_invisible_default_url(self):
        choices = y._browser_source_choices(self.context())
        y._source_toggle(choices, choices[0])
        self.assertEqual(y._source_arguments(choices), dict(url=None, title=None, text=None, files=[], extra_urls=[]))


class SourceListGeometryTest(unittest.TestCase):
    def test_every_card_edge_is_inside_the_list_canvas(self):
        # A Tk canvas of height H shows rows 0..H-1. Cards are drawn from y=1, so the last card's bottom
        # outline lies on row 1 + content; it must stay below the viewport's last visible row.
        for count in range(1, 9):
            for room in (40, 120, 260, 480):
                with self.subTest(count=count, room=room):
                    height, gap = y._source_row_layout(count, room)
                    content = (height + gap) * count - gap
                    viewport, scroll = y._source_list_heights(content, room)
                    self.assertGreaterEqual(scroll - 1, 1 + content)
                    if content <= room:  # nothing scrolls: the whole list, both edges included, is on screen
                        self.assertGreaterEqual(viewport - 1, 1 + content)
                        self.assertEqual(viewport, scroll)
                    else:
                        self.assertLess(viewport, scroll)


class CheckGlyphFontTest(unittest.TestCase):
    def test_prefers_fluent_then_mdl2_and_only_on_windows(self):
        both = {'Segoe UI', 'Segoe Fluent Icons', 'Segoe MDL2 Assets'}
        self.assertEqual(y._check_glyph_font(both, windows=True), 'Segoe Fluent Icons')
        self.assertEqual(y._check_glyph_font({'Segoe MDL2 Assets'}, windows=True), 'Segoe MDL2 Assets')
        self.assertIsNone(y._check_glyph_font({'Segoe UI'}, windows=True))
        self.assertIsNone(y._check_glyph_font(both, windows=False))


class CheckBoxDrawingTest(unittest.TestCase):
    def test_icon_font_box_shows_one_filled_glyph_when_on_and_an_outline_when_off(self):
        sources = y.windows_sources({'url': PAGE, 'url_alinti': QUOTE}, '', False)
        canvas = draw(sources, 'Segoe Fluent Icons')[1]
        boxes = {i: item for i, item in canvas.items.items() if item.get('text') in (y.CHECK_BOX, y.CHECK_BOX_CHECKED)}
        self.assertEqual(len(boxes), 2 * len(sources))
        self.assertTrue(all(item['font'] == ('Segoe Fluent Icons', 15) for item in boxes.values()))
        # The page starts selected, the quote does not: exactly one filled box shows, the other an outline.
        shown = [item['text'] for item in boxes.values() if item.get('state', 'normal') != 'hidden']
        self.assertEqual(sorted(shown), sorted([y.CHECK_BOX_CHECKED, y.CHECK_BOX]))
        # The old text tick never shows next to an icon box.
        ticks = [item for item in canvas.items.values() if item.get('text') == '✓']
        self.assertTrue(all(item.get('state') == 'hidden' for item in ticks))
        # A click on the filled box toggles like the rest of the card.
        filled = next(i for i, item in boxes.items() if item['text'] == y.CHECK_BOX_CHECKED and item.get('state') != 'hidden')
        canvas.clicks[filled, '<Button-1>']()
        self.assertFalse(sources[0]['on'])
        self.assertEqual([item['text'] for item in boxes.values() if item.get('state', 'normal') != 'hidden'],
                         [y.CHECK_BOX, y.CHECK_BOX])

    def test_without_the_icon_font_the_polygon_box_and_text_tick_stay(self):
        sources = y.windows_sources({'url': PAGE}, '', False)
        canvas = draw(sources)[1]
        self.assertFalse(any(item.get('text') in (y.CHECK_BOX, y.CHECK_BOX_CHECKED) for item in canvas.items.values()))
        ticks = [item for item in canvas.items.values() if item.get('text') == '✓']
        self.assertEqual([item.get('state') for item in ticks], ['normal'])


@unittest.skipUnless(os.name == 'nt', 'the preview is wired on Windows only')
class ThumbnailClickTest(unittest.TestCase):
    def test_thumbnail_click_opens_the_preview_and_keeps_the_selection(self):
        shot = {'path': 'C:/tmp/shot.png', 'width': 1920, 'height': 1080, 'method': 'WGC'}
        sources = y.windows_sources({'url': PAGE}, '', False, shot=shot)
        picture = next(item for item in sources if item.get('image'))
        before = [item['on'] for item in sources]
        thumb = types.SimpleNamespace(width=lambda: 56, height=lambda: 32)
        root, canvas, entry = draw(sources, thumb=thumb)
        item = next(i for i, data in canvas.items.items() if data.get('image') is thumb)
        with patch.object(y, '_image_preview') as preview:
            self.assertEqual(canvas.clicks[item, '<Button-1>'](), 'break')
        preview.assert_called_once_with(root, picture['image'], entry)
        self.assertEqual([item['on'] for item in sources], before)
        # The rest of the card still toggles the image source.
        name = next(i for i, data in canvas.items.items() if data.get('text') == picture['label'])
        canvas.clicks[name, '<Button-1>']()
        self.assertTrue(picture['on'])


def reference(w, h, r, fill, outline, width, bg):
    """Every pixel computed on its own: the definition the banded helper must reproduce exactly."""
    hexrgb = lambda c: tuple(int(c.lstrip('#')[k:k + 2], 16) for k in (0, 2, 4))
    B, F, O = hexrgb(bg), hexrgb(fill), hexrgb(outline)
    rows = []
    for j in range(h):
        row = []
        for i in range(w):
            dx = abs(i + 0.5 - w / 2) - (w / 2 - r)
            dy = abs(j + 0.5 - h / 2) - (h / 2 - r)
            d = (max(dx, 0.0) ** 2 + max(dy, 0.0) ** 2) ** 0.5 + min(max(dx, dy), 0.0) - r
            outer = min(max(0.5 - d, 0.0), 1.0)
            inner = min(max(0.5 - d - width, 0.0), 1.0)
            row.append('#%02x%02x%02x' % tuple(round(B[k] * (1 - outer) + F[k] * inner + O[k] * (outer - inner))
                                               for k in range(3)))
        rows.append(row)
    return rows


class SmoothRoundRectTest(unittest.TestCase):
    def test_banded_rows_equal_the_per_pixel_definition(self):
        for size in ((544, 56, 14, 1.5), (100, 32, 8, 1), (20, 10, 8, 1), (7, 5, 3, 1), (120, 90, 12, 1)):
            w, h, r, width = size
            with self.subTest(size=size):
                self.assertEqual(y._aa_round_rect_rows(w, h, r, FILL, LINE, width, BG),
                                 reference(w, h, r, FILL, LINE, width, BG))

    def test_corner_is_background_edge_is_outline_and_centre_is_fill(self):
        rows = y._aa_round_rect_rows(200, 60, 14, FILL, LINE, 1.5, BG)
        self.assertEqual((len(rows), len(rows[0])), (60, 200))
        self.assertEqual(rows[0][0], BG)
        self.assertEqual(rows[0][100], LINE)
        self.assertEqual(rows[30][100], FILL)
        # The corner is blended, neither background nor outline: that is the anti-aliasing.
        self.assertTrue(any(c not in (BG, LINE, FILL) for c in rows[1][:14]))

    def test_shape_is_symmetric(self):
        rows = y._aa_round_rect_rows(91, 37, 10, FILL, LINE, 1.5, BG)
        self.assertEqual(rows, rows[::-1])
        self.assertTrue(all(row == row[::-1] for row in rows))


class DwmTest(unittest.TestCase):
    def test_missing_dwm_is_ignored(self):
        with patch('ctypes.WinDLL', side_effect=OSError('no dwmapi'), create=True):
            self.assertIsNone(y._win_dwm(123))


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
    """Records what Tk was asked to decode."""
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


class PreviewFitTest(unittest.TestCase):
    def test_small_images_double_large_ones_shrink_to_the_room(self):
        self.assertEqual(y._preview_fit(300, 200, 1440, 780), 2.0)
        self.assertEqual(y._preview_fit(1200, 700, 1440, 780), 1.0)
        self.assertAlmostEqual(y._preview_fit(2880, 1600, 1440, 780), 0.4875)
        self.assertEqual(y._preview_fit(1000, 900, 4000, 3000), 2.0)
        self.assertEqual(y._preview_fit(2000, 1200, 8000, 6000), 1.0)  # too many pixels to double


class PreviewPhotoTest(unittest.TestCase):
    """_preview_photo(): Tk gets checked bytes from memory, never a file, and nothing over the capture limits.
    On Windows a stand-in for GDI+ shrinks first; the real one has its own test."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.temp_root = self.dir / 'temp-root'  # the OS temp root a second user might write in
        self.temp_root.mkdir()
        FakePhoto.calls = []

    def picture(self, width=400, height=300, data=None):
        path = self.dir / 'shot.png'
        path.write_bytes(png_bytes(width, height) if data is None else data)
        return {'path': str(path), 'width': width, 'height': height}

    def preview(self, picture, scale, gdi=None):
        """`gdi`: what GDI+ answers on Windows (a list, one answer per call); None is another system."""
        fake_tk = types.ModuleType('tkinter')
        fake_tk.PhotoImage = FakePhoto
        fake_tk.TclError = type('TclError', (Exception,), {})
        with patch.dict(sys.modules, {'tkinter': fake_tk}), patch.object(y, 'os', seen_as('nt' if gdi else 'posix')), \
                patch.object(tempfile, 'tempdir', str(self.temp_root)), \
                patch.object(y, '_win_resize_png', side_effect=gdi or AssertionError('GDI+')) as self.resize:
            return y._preview_photo(None, picture, scale)

    def test_without_gdi_the_closest_whole_number_ratio_shrinks_the_image(self):
        for size, scale, expected in (((1, 2000), 0.2, (1, 400)),  # narrow: the height limit still counts
                                      ((300, 200), 0.6, (180, 120))):  # 3/5, not the smaller 1/2
            with self.subTest(size=size):
                image = self.preview(self.picture(*size), scale)
                self.assertEqual((image.width(), image.height()), expected)

    def test_the_decoder_gets_the_checked_bytes_not_the_path(self):
        data = png_bytes(4, 3)
        self.assertIsNotNone(self.preview(self.picture(4, 3, data + b'trailing'), 1.0))
        self.assertEqual(FakePhoto.calls, [('data', data)])  # only the PNG itself, not what follows it

    def test_nothing_reaches_the_decoder_outside_the_capture_limits(self):
        for label, width, height, data in (
                ('changed after capture', 4, 3, png_bytes(5, 3)),  # 15 pixels: under the limit
                ('not a png', 4, 3, b'GIF89a' + b'\x00' * 64),
                ('broken crc', 4, 3, png_bytes(4, 3)[:-1] + b'\x00'),
                ('too many pixels', 20, 10, None)):  # 200 > the patched 100
            with self.subTest(label), patch.object(y, 'IMAGE_PIXEL_LIMIT', 100):
                self.assertIsNone(self.preview(self.picture(width, height, data), 0.5))
        self.assertIsNone(self.preview({'path': str(self.dir / 'yok.png'), 'width': 4, 'height': 3}, 0.5))
        self.assertEqual(FakePhoto.calls, [])

    def test_a_file_over_the_byte_limit_is_not_read_whole(self):
        picture = self.picture(4, 3, png_bytes(4, 3) + b'\x00' * 64)
        reads = []
        real_open = open

        def spy(path, mode='r', *args, **kw):
            handle = real_open(path, mode, *args, **kw)
            original = handle.read
            handle.read = lambda n=-1: reads.append(n) or original(n)
            return handle
        with patch.object(y, 'IMAGE_LIMIT', 32), patch('builtins.open', spy):
            self.assertIsNone(self.preview(picture, 1.0))
        self.assertEqual(FakePhoto.calls, [])
        self.assertEqual(reads, [33])

    def test_tk_decodes_the_gdi_bytes_from_memory_not_a_file_in_the_temp_root(self):
        picture, small = self.picture(), png_bytes(200, 150)
        image = self.preview(picture, 0.5, [small + b'trailing'])
        data, *target = self.resize.call_args.args
        self.assertEqual((bytes(data), target), (Path(picture['path']).read_bytes(), [200, 150]))
        self.assertEqual(FakePhoto.calls, [('data', small)])
        self.assertEqual((image.width(), image.height()), (200, 150))
        self.assertEqual(list(self.temp_root.iterdir()), [])  # nothing was staged in the temp root

    def test_gdi_output_that_is_not_the_wanted_png_falls_back_to_tk(self):
        for label, result in {'over the target size': declared_png(20000, 20000),  # 400 M pixels in a few hundred bytes
                              'garbage': b'not a png', 'truncated': png_bytes(200, 150)[:-6],
                              'other size': png_bytes(201, 150), 'nothing': None}.items():
            with self.subTest(label):
                FakePhoto.calls = []
                picture = self.picture()
                image = self.preview(picture, 0.5, [result])
                self.assertEqual(FakePhoto.calls, [('data', Path(picture['path']).read_bytes())])
                self.assertLessEqual(image.width(), 200)
                self.assertLessEqual(image.height(), 150)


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


def visible_desktop():
    """Whether this process's window station is one a user can see (WSF_VISIBLE)."""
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


class TypedCharTest(unittest.TestCase):
    """_typed_char(): the code point Tk kept in keysym_num, only where Windows Tk delivered '?' instead."""

    def test_a_lost_character_comes_back(self):
        # The reporter's event log under cp1254: 601 (ə) and 399 (Ə, Shift). Then Romanian comma-below letters
        # (not in cp1250), Maori macron and Welsh circumflex (not in cp1252), Latin-1 letters missing from cp1254.
        cases = [(code, letter) for letter in 'əƏșțȘȚāŵŷýþðÐ' for code in (ord(letter), UNICODE + ord(letter))]
        cases += [(0x1F600, '😀'), (UNICODE + 0x1F600, '😀'), (0x10348, '𐍈'), (UNICODE + 0x20BB7, '𠮷')]
        cases += [(UNICODE + 0xFF08, '（'), (UNICODE + 0xFE52, '﹒')]  # key names only without the Unicode offset
        for number, expected in cases:
            with self.subTest(number=hex(number)):
                self.assertEqual(y._typed_char('?', number, windows=True), expected)
                self.assertIsNone(y._typed_char('?', number, windows=False))  # macOS and Linux deliver it themselves

    def test_a_character_tk_delivered_is_left_alone(self):
        for char, number in (('ğ', 287), ('ğ', 601), ('ə', 601), ('a', 97), ('Ş', 350), ('ı', 305), ('İ', 304)):
            with self.subTest(char=char):
                self.assertIsNone(y._typed_char(char, number, windows=True))

    def test_numbers_that_name_no_character_change_nothing(self):
        # ASCII (the real ? key too), control and format characters, private use, and single UTF-16 halves.
        codes = list(range(0x00, 0xA0)) + [0xA0, 0xAD, 0x200B, 0x200E, 0x2028, 0x2029, 0xFEFF, 0xE000, 0xF8FF]
        codes += [0xD800, 0xD83D, 0xDBFF, 0xDC00, 0xDE00, 0xDFFF]
        numbers = codes + [UNICODE + code for code in codes]
        # dead_acute, dead_circumflex, ISO_Left_Tab, BackSpace, Escape, KP_Multiply, F1, Shift_L, Delete.
        numbers += [0xFE00, 0xFE51, 0xFE52, 0xFE20, 0xFF08, 0xFF1B, 0xFFAA, 0xFFBE, 0xFFE1, 0xFFFF]
        numbers += [None, '??', '601', b'601', 601.0, True, False, -1, -601, -UNICODE - 601,
                    0x110000, UNICODE + 0x110000, 0x1008FF11, 0x1005FF00, 2 ** 64, -(2 ** 64)]
        for number in numbers:
            with self.subTest(number=number):
                self.assertIsNone(y._typed_char('?', number, windows=True))

    def test_platform_follows_the_running_system_by_default(self):
        for name, expected in (('nt', 'ə'), ('posix', None)):
            with self.subTest(name=name), patch.object(y, 'os', seen_as(name)):
                self.assertEqual(y._typed_char('?', 601), expected)

    def test_invariant_over_a_grid_of_key_events(self):
        """Only Windows and char '?' change anything, and then only into the very code point Tk reported."""
        numbers = list(range(0, 0x3400)) + list(range(0xD7F0, 0xE010)) + list(range(0xFDF0, 0x10010))
        numbers += [0x1F600, 0x10FFFF, 0x110000, -1, -0x1F600]
        numbers += [UNICODE + n for n in range(0, 0x400)] + [UNICODE + n for n in range(0xD7F0, 0xE010)]
        numbers += [UNICODE + n for n in range(0xFDF0, 0x10010)] + [UNICODE + 0x10FFFF, UNICODE + 0x110000]
        changed = 0
        for number in numbers:
            code = number - UNICODE if number >= UNICODE else number
            result = y._typed_char('?', number, windows=True)
            if result is None:
                continue
            changed += 1
            self.assertEqual(result, chr(code), hex(number))
            self.assertTrue(result.isprintable(), hex(number))
            self.assertGreaterEqual(code, 0xA0, hex(number))
            self.assertFalse(0xD800 <= code <= 0xDFFF, hex(number))
            self.assertFalse(number < UNICODE and 0xFE00 <= number <= 0xFFFF, hex(number))
        self.assertGreater(changed, 10000)  # the grid really exercises the replacement path
        for number in numbers[::16]:
            for char in ('a', 'ğ', 'ə', '', ' ', '\x08', '\r', '？', '??'):
                self.assertIsNone(y._typed_char(char, number, windows=True), (char, number))
            self.assertIsNone(y._typed_char('?', number, windows=False), number)


class KeyEntry(pano.Entry):
    """The note field fed real Tk key events: Entry's class binding inserts `char` unless the widget binding broke."""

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
    """popup() with a scripted tkinter: what the note field holds after those key presses."""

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


class CardCompatibilityTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.vault = Path(temp.name)

    def meta(self, cid):
        return y.find_card(self.vault, cid)['meta']

    def search(self, query):
        """The records a sync of this vault gives to -> (an ordinary reader, a private one)."""
        state = tempfile.TemporaryDirectory(prefix='popup-private-state-')
        self.addCleanup(state.cleanup)
        engine = sync.SyncEngine(self.vault, Path(state.name))
        self.addCleanup(engine.store.close)
        self.assertEqual(engine.sync()['status'], 'succeeded')
        return (engine.store.retrieve(query)['records'], engine.store.retrieve(query, audience='private')['records'])

    def test_url_attachments_keep_the_title_type_and_privacy_on_both_platforms(self):
        attached = self.vault / 'private.txt'
        attached.write_text('private attachment', encoding='utf-8')
        for platform in ('nt', 'posix'):
            url = PAGE + '/' + platform
            # Only the card writer is under test; the commit lock's OS primitive belongs to the host.
            with patch.object(y, 'os', seen_as(platform)), \
                    patch.object(y, '_WindowsCommitLock', lambda _vault: contextlib.nullcontext()):
                saved = y.capture(self.vault, url=url, files=[attached])
                y.capture(self.vault, url=url, files=[attached])
            card = y.find_card(self.vault, saved['id'])
            self.assertEqual(card['meta']['baslik'], url)
            self.assertEqual(card['meta']['kaynak_turu'], 'makale')
            self.assertEqual(card['meta']['visibility'], 'private')
            self.assertEqual(card['body'].count('[['), 2)

    def test_optional_list_roundtrips_and_old_cards_keep_their_shape(self):
        old = y.capture(self.vault, url=PAGE)
        self.assertNotIn('ek_urller', self.meta(old['id']))
        saved = y.capture(self.vault, url=HOVER, extra_urls=[PAGE, QUOTE, PAGE, HOVER])
        card = y.find_card(self.vault, saved['id'])
        self.assertEqual(card['meta']['url'], HOVER)
        self.assertEqual(card['meta']['ek_urller'], [PAGE, QUOTE])
        self.assertIn('## Ek bağlantılar\n\n- ' + PAGE + '\n- ' + QUOTE, card['body'])
        self.assertEqual(len(y.cards(self.vault)), 2)
        with patch.object(y, 'tools', return_value={}), \
                patch.object(y, 'extract', return_value=('captured text', 'test', None)):
            result = y.process(self.vault, [saved['id']])['kartlar'][0]
        self.assertEqual(result['url'], HOVER)
        self.assertEqual(result['ek_urller'], [PAGE, QUOTE])
        self.assertEqual(self.meta(saved['id'])['ek_urller'], [PAGE, QUOTE])
        y.finish(self.vault, saved['id'], summary='ok')
        self.assertEqual(self.meta(saved['id'])['ek_urller'], [PAGE, QUOTE])

    def test_recapture_merges_links_instead_of_losing_previous_attachments(self):
        saved = y.capture(self.vault, url=PAGE, extra_urls=[QUOTE])
        again = y.capture(self.vault, url=PAGE, extra_urls=[CLIP, QUOTE])
        self.assertEqual(saved['id'], again['id'])
        y.capture(self.vault, url=PAGE, why='only note')
        card = y.find_card(self.vault, saved['id'])
        self.assertEqual(card['meta']['ek_urller'], [QUOTE, CLIP])
        self.assertEqual(card['body'].count('## Ek bağlantılar'), 1)
        self.assertEqual(card['body'].count('- ' + QUOTE), 1)
        self.assertEqual(card['body'].count('- ' + CLIP), 1)

    def test_listing_pending_and_triage_accept_the_optional_field(self):
        saved = y.capture(self.vault, url=PAGE, extra_urls=[QUOTE])
        card = y.find_card(self.vault, saved['id'])
        self.assertEqual(y.pending(self.vault), 1)
        self.assertEqual(y.listing(self.vault)['kartlar'][0]['url'], PAGE)
        front = triage._front_values(card['path'].read_text(encoding='utf-8'), ('tur', 'durum', 'visibility'))
        self.assertEqual(front, dict(tur='yakala', durum='bekliyor', visibility='internal'))
        self.assertEqual(triage.scan_inbox(self.vault, y.now().timestamp())['count'], 1)
        y.finish(self.vault, saved['id'], summary='ok')
        self.assertEqual(y.pending(self.vault), 0)
        self.assertEqual(triage.scan_inbox(self.vault, y.now().timestamp())['count'], 0)

    def test_extra_url_security_checks_happen_before_any_card_or_file_is_written(self):
        # A local address is kept as a never-fetched reference (#486); these are refused outright.
        for unsafe in ('http://0x7f.1/private', 'file:///secret', 'https://user:pass@example.org/', '-option'):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                y.capture(self.vault, url=PAGE, extra_urls=[unsafe])
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_secondary_mail_url_keeps_the_whole_card_private(self):
        mailbox = 'https://mail.google.com/mail/u/0/#inbox/synthetic-thread'
        sources = y.windows_sources({'url_imlec': PAGE, 'url': mailbox}, '', False)
        y._source_toggle(sources, source(sources, 's'))
        saved = y.capture(self.vault, why='Synthetic secondary mail privacy canary',
                          **y._source_arguments(sources))
        card = y.find_card(self.vault, saved['id'])
        self.assertEqual(card['meta']['url'], PAGE)
        self.assertEqual(card['meta']['kaynak_turu'], 'makale')
        self.assertEqual(card['meta']['ek_urller'], [mailbox])
        self.assertEqual(card['meta']['visibility'], 'private')
        self.assertFalse(triage._scan_allowed(card['path'], self.vault, frozenset()))
        ordinary, private = self.search('secondary mail privacy canary')
        self.assertEqual((ordinary, len(private)), ([], 1))

    def test_a_second_gmail_message_gets_its_own_waiting_card(self):
        inbox = 'https://mail.google.com/mail/u/0/#inbox/'
        first = y.capture(self.vault, url=inbox + 'FMfcgzQXKWdJbXqLA', title='Birinci konu')
        y.finish(self.vault, first['id'])
        second = y.capture(self.vault, url=inbox + 'FMfcgzQXKWdJbXqLB', title='İkinci konu')
        self.assertEqual(second['status'], 'yakalandi')
        meta = self.meta(second['id'])
        self.assertEqual((meta['url'], meta['baslik'], meta['durum']), (inbox + 'FMfcgzQXKWdJbXqLB', 'İkinci konu', 'bekliyor'))
        again = y.capture(self.vault, url=inbox + 'FMfcgzQXKWdJbXqLB', why='Aynı mail')
        self.assertEqual((again['status'], again['id']), ('mevcut_karta_eklendi', second['id']))
        self.assertEqual(len(y.cards(self.vault)), 2)

    def test_mail_at_other_providers_is_private_and_never_fetched(self):
        addresses = (MAIL, 'https://outlook.cloud.microsoft/mail/inbox/id/A',
                     'https://mail.yahoo.com/d/folders/1/messages/2', 'https://mail.yandex.com.tr/?uid=1#message/3',
                     'https://www.icloud.com/mail/')
        for address in addresses:
            with self.subTest(address=address):
                saved = y.capture(self.vault, url=address, title='Sentetik biyopsi konusu')
                card = y.find_card(self.vault, saved['id'])
                self.assertEqual((card['meta']['kaynak_turu'], card['meta']['visibility']), ('mail', 'private'))
                with patch.object(y, '_safe_network_url', side_effect=AssertionError('ag')):
                    text, method, note = y.extract(self.vault, card, {})
                self.assertEqual((text, method), (None, None))
                self.assertIn('Mail', note)
        ordinary, private = self.search('sentetik biyopsi konusu')
        self.assertEqual(ordinary, [])
        self.assertTrue(private)

    def test_a_mail_card_from_an_older_release_is_not_fetched_and_turns_private_when_captured_again(self):
        with patch.object(y, 'kind_of', return_value='makale'):  # an older release did not know the host
            saved = y.capture(self.vault, url=MAIL)
        self.assertEqual(self.meta(saved['id'])['visibility'], 'internal')
        with patch.object(y, '_safe_network_url', side_effect=AssertionError('ag')):
            text, _, note = y.extract(self.vault, y.find_card(self.vault, saved['id']), {})
        self.assertIsNone(text)
        self.assertIn('Mail', note)
        self.assertEqual(y.capture(self.vault, url=MAIL, why='Yine')['id'], saved['id'])
        self.assertEqual(self.meta(saved['id'])['visibility'], 'private')

    def test_a_trailing_dot_in_the_host_does_not_make_mail_an_ordinary_page(self):
        for host in ('mail.google.com.', 'OUTLOOK.office365.com.', 'mail.yandex.com.tr.'):
            self.assertEqual(y.kind_of('https://' + host + '/mail/#inbox/A'), 'mail', host)
        self.assertEqual(y.kind_of('https://mail.google.com.example.org/'), 'makale')

    def test_adding_a_mail_url_to_an_existing_card_upgrades_privacy(self):
        saved = y.capture(self.vault, url=PAGE)
        self.assertEqual(self.meta(saved['id'])['visibility'], 'internal')
        mailbox = 'https://outlook.office.com/mail/inbox/id/synthetic-thread'
        again = y.capture(self.vault, url=PAGE, extra_urls=[mailbox])
        self.assertEqual(again['id'], saved['id'])
        # Later recaptures must never downgrade the existing private card.
        y.capture(self.vault, url=PAGE, extra_urls=[QUOTE])
        with patch.object(y, 'tools', return_value={}), \
                patch.object(y, 'extract', return_value=('Synthetic public page', 'test', None)):
            y.process(self.vault, [saved['id']])
        card = y.find_card(self.vault, saved['id'])
        self.assertEqual(card['meta']['ek_urller'], [mailbox, QUOTE])
        self.assertEqual(card['meta']['visibility'], 'private')
        self.assertFalse(triage._scan_allowed(card['path'], self.vault, frozenset()))


class CaptureInputTest(unittest.TestCase):
    """No caller depends on the working folder, and a title Windows cut inside a character never stops the card."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='yakala-ctx-capture-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir()
        (self.root / 'rel.txt').write_text('relative', encoding='utf-8')

    def test_relative_file_path_is_refused(self):
        with contextlib.chdir(self.root):
            with self.assertRaises(ValueError):
                y.capture(self.vault, files=['rel.txt'], state=self.state)
        self.assertEqual(y.cards(self.vault, self.state), [])
        self.assertEqual(list(self.vault.rglob('rel.txt')), [])

    def test_cli_still_takes_a_path_relative_to_where_it_runs(self):
        out = io.StringIO()
        with contextlib.chdir(self.root), contextlib.redirect_stdout(out):
            code = y.main(['--json', 'ekle', 'rel.txt'], vault=self.vault, state=self.state)
        self.assertIn(code, (0, None))
        result = json.loads(out.getvalue())
        self.assertEqual(result['status'], 'yakalandi')
        stored = [p for p in self.vault.rglob('rel.txt')]
        self.assertEqual([p.read_text(encoding='utf-8') for p in stored], ['relative'])

    def test_capture_writes_a_card_for_a_title_with_a_lone_surrogate(self):
        result = y.capture(self.vault, url='https://example.com/haber', why='okunacak \udc80',
                                app='chrome\ud800', title='Haber \ud83d basligi 😀', state=self.state)
        self.assertEqual(result['status'], 'yakalandi')
        text = (self.vault / result['path']).read_text(encoding='utf-8')
        self.assertIn('Haber � basligi \U0001F600', text)
        self.assertIn('okunacak �', text)
        self.assertEqual(list(self.vault.rglob('.yakala-*')), [])
        again = y.capture(self.vault, text='Secim \udfff', title='T \udbff', state=self.state)
        self.assertEqual(again['status'], 'yakalandi')
        self.assertIn('Secim �', (self.vault / again['path']).read_text(encoding='utf-8'))

    def test_windows_context_cleans_the_window_title(self):
        title = 'Haber \ud83d basligi - Google Chrome'
        user32, kernel32 = MagicMock(), MagicMock()
        user32.GetForegroundWindow.return_value = 1234
        user32.GetWindowTextLengthW.return_value = len(title) + 4
        user32.GetPhysicalCursorPos.return_value = 0
        kernel32.OpenProcess.return_value = 0

        def text(window, buffer, size):
            buffer.value = title
            return len(title)
        user32.GetWindowTextW.side_effect = text
        try:
            probe = ctypes.create_unicode_buffer(8)
            probe.value = '\ud83d'
        except (TypeError, ValueError):
            self.skipTest('this ctypes cannot hold a lone surrogate')
        with patch.object(ctypes, 'windll', MagicMock(user32=user32, kernel32=kernel32), create=True), \
                patch.object(y, '_clipboard_sequence', return_value=None):
            context = y.windows_context(read_url=False)
        self.assertEqual(context.get('pencere'), 'Haber � basligi - Google Chrome')
        json.dumps(context, ensure_ascii=False).encode('utf-8')


if __name__ == '__main__':
    unittest.main()
