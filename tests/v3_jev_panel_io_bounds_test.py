"""extras/kullanim-paneli/jev.py: bozuk UTF-8, derin JSON, negatif metrik ve saglayici normallestirme."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(PACK))

import jev  # noqa: E402


class JevPanelIoBoundsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='jev-panel-io-')
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.now = time.time()

    def test_read_calls_rejects_corrupt_utf8_with_dosyahatasi_and_skips_deep_json(self):
        log = self.state / jev.LOG_NAME
        valid_before = json.dumps({
            'at': self.now - 10, 'purpose': 'context', 'input_tokens': 120, 'output_tokens': 30, 'latency_ms': 40,
        })
        valid_after = json.dumps({
            'at': self.now - 5, 'purpose': 'review', 'input_tokens': 80, 'output_tokens': 20, 'latency_ms': 60,
        })
        deep = '[' * 2000 + ']' * 2000
        log.write_text(valid_before + '\n' + deep + '\n' + valid_after + '\n', encoding='utf-8')
        rows = jev.read_calls(self.state)
        self.assertEqual([r['purpose'] for r in rows], ['context', 'review'])

        log.write_bytes(b'{"at": 1, "purpose": "\xff\xfe"}\n')
        with self.assertRaises(jev.DosyaHatasi):
            jev.read_calls(self.state)

    def test_load_price_handles_deep_json_nesting_and_bom(self):
        deep_price = self.state / 'deep-price.json'
        deep_price.write_text('{' * 2000 + '}' * 2000, encoding='utf-8')
        self.assertEqual(jev.load_price(deep_price), {'input': None, 'output': None})

        bom_price = self.state / 'bom-price.json'
        bom_price.write_bytes(
            '\ufeff{"usd_per_million_input_tokens": 1.5, "usd_per_million_output_tokens": 2.5}'.encode('utf-8')
        )
        self.assertEqual(jev.load_price(bom_price), {'input': 1.5, 'output': 2.5})

    def test_negative_tokens_and_latency_do_not_corrupt_totals_or_cost(self):
        log = self.state / jev.LOG_NAME
        price = self.state / 'price.json'
        price.write_text(json.dumps({
            'usd_per_million_input_tokens': 1.0,
            'usd_per_million_output_tokens': 2.0,
        }), encoding='utf-8')
        rows = [
            {'at': self.now - 20, 'purpose': 'context', 'input_tokens': 1000, 'output_tokens': 500, 'latency_ms': 100},
            {'at': self.now - 10, 'purpose': 'context', 'input_tokens': -900, 'output_tokens': -400, 'latency_ms': -50},
        ]
        log.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')
        out = jev.summary(self.state, now=self.now, price_path=price)
        self.assertEqual(out['input_token'], 1000)
        self.assertEqual(out['output_token'], 500)
        self.assertEqual(out['gecikme_medyan_ms'], 100)
        self.assertAlmostEqual(out['usd'], (1000 * 1.0 + 500 * 2.0) / 1e6, places=12)
        self.assertEqual(out['son_cagrilar'][0]['input_token'], 0)
        self.assertEqual(out['son_cagrilar'][0]['output_token'], 0)
        self.assertIsNone(out['son_cagrilar'][0]['gecikme_ms'])
        self.assertAlmostEqual(out['son_cagrilar'][0]['usd'], 0.0, places=12)

    def test_shadow_only_provider_is_normalized_for_case_and_whitespace(self):
        cfg = self.state / 'jev.json'
        for raw_provider in (' Laya ', 'LAYA', '  laya\t'):
            with self.subTest(provider=raw_provider):
                cfg.write_text(json.dumps({'mode': 'on', 'provider': raw_provider}), encoding='utf-8')
                st = jev.status(self.state)
                self.assertEqual(st['saglayici'], 'laya')
                self.assertEqual(st['kayitli_mod'], 'on')
                self.assertEqual(st['mod'], 'shadow')

    def test_status_reads_utf8_bom_config(self):
        cfg = self.state / 'jev.json'
        cfg.write_bytes('\ufeff{"mode": "shadow", "provider": "typesafe"}'.encode('utf-8'))
        st = jev.status(self.state)
        self.assertTrue(st['yapilandirildi'])
        self.assertEqual(st['mod'], 'shadow')
        self.assertEqual(st['saglayici'], 'typesafe')


if __name__ == '__main__':
    unittest.main()
