"""Smoothed rounded rectangles for Windows (Tk does not anti-alias polygons there), with no desktop."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_yakala as y


BG, FILL, LINE = '#262624', '#2e2d2b', '#d97757'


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
        for size in ((544, 56, 14, 1.5), (100, 32, 8, 1), (20, 10, 8, 1), (7, 5, 3, 1), (120, 300, 12, 1)):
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


if __name__ == '__main__':
    unittest.main()
