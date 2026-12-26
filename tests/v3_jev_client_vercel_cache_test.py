"""Vercel quantized choice answers must hit cache instead of failing probability_sum."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_jev_client as client  # noqa: E402


class JevClientVercelCacheTest(unittest.TestCase):
    def test_vercel_quantized_choice_response_hits_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / 'jev.json').write_text(
                json.dumps({'mode': 'on', 'provider': 'vercel'}),
                encoding='utf-8',
            )
            candidates = [{
                'id': 'c0',
                'claim': 'Short notes work.',
                'quotes': ['Short notes work.'],
                'context': [],
            }]
            calls = []

            def transport(url, body, key, timeout):
                calls.append(body)
                return {
                    'answers': {
                        q: {
                            'type': 'choice',
                            'choice': 'supports',
                            'confidence': 0.90,
                            'probabilities': {
                                'supports': 0.90,
                                'contradicts': 0.05,
                                'says_nothing': 0.04,
                            },
                        }
                        for q in body['questions']
                    },
                    'usage': {'input_tokens': 10, 'output_tokens': 5},
                }

            with patch.dict(os.environ, {'TYPESAFE_API_KEY': 'test-key'}, clear=True):
                first = client.evaluate(
                    vault, '', candidates, purpose='answer_check', transport=transport
                )
                second = client.evaluate(
                    vault, '', candidates, purpose='answer_check', transport=transport
                )
            self.assertFalse(first['degraded'], first)
            self.assertEqual(first['http_requests'], 1)
            self.assertTrue(second['cache_hit'], second)
            self.assertEqual(second['http_requests'], 0)
            self.assertNotIn('cache_unavailable', second['diagnostics'])
            self.assertEqual(len(calls), 1)


if __name__ == '__main__':
    unittest.main()
