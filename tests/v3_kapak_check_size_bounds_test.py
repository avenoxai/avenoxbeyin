"""kapak-uretimi check_size must reject zero and negative dimensions."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
URET = ROOT / 'extras/kapak-uretimi/uret.py'
sys.path.insert(0, str(URET.parent))
_prev_bytecode = sys.dont_write_bytecode
sys.dont_write_bytecode = True  # never leave __pycache__ inside the pack
try:
    spec = importlib.util.spec_from_file_location('kapak_uretimi_check_size_bounds', URET)
    uret = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(uret)
finally:
    sys.dont_write_bytecode = _prev_bytecode


class KapakCheckSizeBoundsTest(unittest.TestCase):
    def test_zero_and_negative_sizes_exit_nonzero(self):
        for size in ('0x1024', '1024x0', '0x0', '-2048x-1152', '-102400x-16'):
            with self.subTest(size=size), self.assertRaises(SystemExit) as caught:
                uret.check_size(size)
            self.assertNotEqual(caught.exception.code, 0)

    def test_valid_sizes_remain_accepted(self):
        for size in ('auto', '1024x1024', '1920x1088'):
            with self.subTest(size=size):
                self.assertIsNone(uret.check_size(size))


if __name__ == '__main__':
    unittest.main()
