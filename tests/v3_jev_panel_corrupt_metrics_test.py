"""Regression tests for corrupt/non-finite timestamps and metrics in extras/kullanim-paneli/jev.py."""
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
JEV_PATH = ROOT / 'extras' / 'kullanim-paneli' / 'jev.py'


def _load_jev(path=JEV_PATH):
    spec = importlib.util.spec_from_file_location('hard7_jev_mod', path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class JevCorruptMetricsTest(unittest.TestCase):
    def setUp(self):
        self.jev = _load_jev()
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _write_log(self, lines):
        (self.state / self.jev.LOG_NAME).write_text('\n'.join(lines) + '\n', encoding='utf-8')

    def test_out_of_range_and_nonfinite_timestamps_are_skipped(self):
        now = datetime(2026, 6, 15, 12, 0, 0).timestamp()
        good = {'at': now - 60, 'purpose': 'context', 'input_tokens': 100, 'latency_ms': 42}
        self._write_log([
            json.dumps({'at': -1, 'purpose': 'context', 'input_tokens': 5}),
            json.dumps({'at': -1e12, 'purpose': 'context', 'input_tokens': 5}),
            json.dumps({'at': 1e20, 'purpose': 'context', 'input_tokens': 5}),
            '{"at": NaN, "purpose": "context", "input_tokens": 5}',
            '{"at": Infinity, "purpose": "context", "input_tokens": 5}',
            '{"at": -Infinity, "purpose": "context", "input_tokens": 5}',
            json.dumps(good),
        ])
        calls = self.jev.read_calls(self.state)
        self.assertEqual(len(calls), 1)
        result = self.jev.summary(self.state, now=now)
        self.assertEqual(result['cagri'], 1)
        self.assertEqual(result['input_token'], 100)
        self.assertEqual(result['gecikme_medyan_ms'], 42)
        # Must remain strict RFC-8259 JSON (no NaN / Infinity).
        json.dumps(result, allow_nan=False)

    def test_nonfinite_metric_values_do_not_poison_summary_or_json(self):
        now = datetime(2026, 6, 15, 12, 0, 0).timestamp()
        self._write_log([
            f'{{"at": {now - 120}, "purpose": "review", "input_tokens": NaN, "output_tokens": Infinity, "latency_ms": Infinity}}',
            json.dumps({'at': now - 60, 'purpose': 'review', 'input_tokens': 200, 'output_tokens': 50, 'latency_ms': 80}),
        ])
        price_path = self.state / 'jev-fiyat.json'
        price_path.write_text('{"usd_per_million_input_tokens": 2.0, "usd_per_million_output_tokens": NaN}', encoding='utf-8')
        result = self.jev.summary(self.state, now=now, price_path=price_path)
        self.assertEqual(result['cagri'], 2)
        self.assertEqual(result['input_token'], 200)
        self.assertEqual(result['output_token'], 50)
        self.assertEqual(result['gecikme_medyan_ms'], 80)
        self.assertIsNone(result['fiyat']['output'])
        self.assertAlmostEqual(result['usd'], 0.0004)
        json.dumps(result, allow_nan=False)

    def test_load_price_rejects_infinity_and_nan(self):
        price_path = self.state / 'jev-fiyat.json'
        price_path.write_text('{"usd_per_million_input_tokens": Infinity, "usd_per_million_output_tokens": -Infinity}', encoding='utf-8')
        price = self.jev.load_price(price_path=price_path)
        self.assertIsNone(price['input'])
        self.assertIsNone(price['output'])

    def test_all_bad_timestamps_yields_empty_summary(self):
        now = datetime(2026, 6, 15, 12, 0, 0).timestamp()
        self._write_log([
            json.dumps({'at': 99999999999999, 'purpose': 'answer'}),
            '{"at": NaN, "purpose": "answer"}',
        ])
        result = self.jev.summary(self.state, now=now)
        self.assertEqual(result['cagri'], 0)
        self.assertEqual(result['toplam_kayit'], 0)
        json.dumps(result, allow_nan=False)


if __name__ == '__main__':
    unittest.main()
