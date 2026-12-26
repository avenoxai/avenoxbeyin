"""jev.py must skip out-of-range timestamps and reject non-finite JSON numbers."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
JEV = ROOT / 'extras/kullanim-paneli/jev.py'
sys.path.insert(0, str(JEV.parent))
spec = importlib.util.spec_from_file_location('kullanim_paneli_jev_finite', JEV)
jev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(jev)


class JevPanelFiniteTest(unittest.TestCase):
    def test_out_of_range_timestamps_are_skipped_without_crashing(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            lines = [
                '{"at": 1700000000000, "purpose": "context"}',
                '{"at": 1e20, "purpose": "context"}',
                '{"at": NaN, "purpose": "context"}',
                '{"at": Infinity, "purpose": "context"}',
                '{"at": -1e20, "purpose": "context"}',
                '{"at": 1764500000, "purpose": "context", "input_tokens": 100, "output_tokens": 20, "latency_ms": 50}',
            ]
            (state / jev.LOG_NAME).write_text('\n'.join(lines) + '\n', encoding='utf-8')
            result = jev.summary(state, now=1764500100)
            self.assertEqual(result['toplam_kayit'], 1)
            self.assertEqual(result['cagri'], 1)
            self.assertEqual(result['input_token'], 100)

    def test_non_finite_metric_values_produce_strict_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            line = (
                '{"at": 1764500000, "purpose": "context", '
                '"input_tokens": Infinity, "output_tokens": -Infinity, "latency_ms": NaN}'
            )
            (state / jev.LOG_NAME).write_text(line + '\n', encoding='utf-8')
            result = jev.summary(state, now=1764500100)
            encoded = json.dumps(result, allow_nan=False)
            self.assertIsInstance(encoded, str)
            self.assertEqual(result['input_token'], 0)
            self.assertEqual(result['output_token'], 0)
            self.assertIsNone(result['gecikme_medyan_ms'])

    def test_load_price_rejects_non_finite_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            price = Path(tmp) / jev.PRICE_NAME
            price.write_text(
                '{"usd_per_million_input_tokens": Infinity, "usd_per_million_output_tokens": NaN}',
                encoding='utf-8',
            )
            self.assertEqual(jev.load_price(price_path=price), {'input': None, 'output': None})


if __name__ == '__main__':
    unittest.main()
