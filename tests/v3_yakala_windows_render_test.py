"""Windows source card rendering: the last card keeps its bottom edge and check boxes use the icon font.

No desktop is needed: the list geometry is a pure helper, and the cards are drawn on the fake canvas.
"""
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_yakala as y
import v3_yakala_pano_test as pano


PAGE = 'https://example.org/page'
QUOTE = 'https://example.org/quote'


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


def draw(sources, icons):
    root = pano.Root([])
    canvas, entry = pano.Canvas(root), pano.Entry(root)
    fake = types.ModuleType('tkinter')
    fake.font = types.ModuleType('tkinter.font')
    fake.font.Font = lambda **kw: types.SimpleNamespace(measure=lambda s: len(s) * 6)
    fake.font.families = lambda **kw: ('Segoe UI', icons) if icons else ('Segoe UI',)
    with patch.dict(sys.modules, {'tkinter': fake, 'tkinter.font': fake.font}), \
            patch.object(y, '_font', return_value=('test', 12)), \
            patch.object(y, '_check_glyph_font', side_effect=lambda families: icons if icons in families else None):
        y._windows_source_cards(canvas, root, sources, 1, 550, 1, entry=entry)
    return canvas


class CheckBoxDrawingTest(unittest.TestCase):
    def test_icon_font_box_shows_one_filled_glyph_when_on_and_an_outline_when_off(self):
        sources = y.windows_sources({'url': PAGE, 'url_alinti': QUOTE}, '', False)
        canvas = draw(sources, 'Segoe Fluent Icons')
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
        canvas = draw(sources, None)
        self.assertFalse(any(item.get('text') in (y.CHECK_BOX, y.CHECK_BOX_CHECKED) for item in canvas.items.values()))
        ticks = [item for item in canvas.items.values() if item.get('text') == '✓']
        self.assertEqual([item.get('state') for item in ticks], ['normal'])


if __name__ == '__main__':
    unittest.main()
