"""Smoothed rounded rectangles for Windows (Tk does not anti-alias polygons there), with no desktop."""
import unittest
from v3_yakala_helpers import yakala as y

BG, FILL, LINE = '#262624', '#2e2d2b', '#d97757'

class SmoothRoundRectTest(unittest.TestCase):
    def test_symmetric_antialiased_corners(self):
        for w, h, r in ((544, 56, 14), (91, 37, 10), (20, 10, 8), (7, 5, 3), (120, 300, 12)):
            with self.subTest(size=(w, h)):
                rows = y._aa_round_rect_rows(w, h, r, FILL, LINE, 1.5, BG)
                self.assertEqual([len(row) for row in rows], [w] * h)
                self.assertEqual(rows, rows[::-1])
                self.assertTrue(all(row == row[::-1] for row in rows))
                if r * 2 <= min(w, h):
                    self.assertEqual((rows[0][0], rows[0][w//2], rows[h//2][w//2]), (BG, LINE, FILL))
                    self.assertTrue(any(c not in (BG, LINE, FILL) for c in rows[1][:r]))

if __name__ == '__main__':
    unittest.main()
