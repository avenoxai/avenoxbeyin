"""Laya _root() must raise ValueError('endpoint_invalid') on malformed IPv6 URLs."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_laya as laya  # noqa: E402


class LayaMalformedUrlTest(unittest.TestCase):
    def test_malformed_ipv6_url_reports_endpoint_invalid(self):
        bad = 'http://[::1'
        with self.assertRaises(ValueError) as ctx_root:
            laya._root(bad)
        self.assertEqual(str(ctx_root.exception), 'endpoint_invalid')
        with self.assertRaises(ValueError) as ctx_ep:
            laya.endpoint(bad)
        self.assertEqual(str(ctx_ep.exception), 'endpoint_invalid')
        self.assertEqual(laya.health(bad)['code'], 'endpoint_invalid')


if __name__ == '__main__':
    unittest.main()
