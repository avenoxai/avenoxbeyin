"""kulak_goz must size clock frames and overlays from the slice's widest timestamp."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
KULAK = ROOT / 'extras/kulak-goz/kulak_goz.py'
sys.path.insert(0, str(KULAK.parent))
_prev_bytecode = sys.dont_write_bytecode
sys.dont_write_bytecode = True  # never leave __pycache__ inside the pack
try:
    spec = importlib.util.spec_from_file_location('kulak_goz_clock_scale', KULAK)
    kulak_goz = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kulak_goz)
finally:
    sys.dont_write_bytecode = _prev_bytecode


def _border_fg_count(frame, width, height):
    fg = bytes(kulak_goz.SAAT_YAZI)
    total_fg = 0
    border_fg = 0
    for y in range(height):
        row_start = y * width * 3
        for x in range(width):
            px = frame[row_start + x * 3 : row_start + x * 3 + 3]
            if px == fg:
                total_fg += 1
                if x == 0 or x == width - 1:
                    border_fg += 1
    return total_fg, border_fg


class KulakGozClockScaleTest(unittest.TestCase):
    def test_ten_hour_slice_does_not_clip_clock_digits(self):
        frame = next(kulak_goz.saat_kareleri(480, 270, baslangic=36000, adet=2, uzun=True))
        total_fg, border_fg = _border_fg_count(frame, 480, 270)
        self.assertGreater(total_fg, 0)
        self.assertEqual(border_fg, 0)

    def test_hour_boundary_slice_does_not_clip_clock_digits(self):
        frames = list(kulak_goz.saat_kareleri(480, 270, baslangic=3599, adet=3, uzun=False))
        total_fg, border_fg = _border_fg_count(frames[1], 480, 270)
        self.assertGreater(total_fg, 0)
        self.assertEqual(border_fg, 0)


if __name__ == '__main__':
    unittest.main()
