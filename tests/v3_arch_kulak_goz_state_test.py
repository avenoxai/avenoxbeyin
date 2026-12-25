"""Regression tests for kulak_goz state integrity: ihlal merge taint."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "extras" / "kulak-goz" / "kulak_goz.py"
SPEC = importlib.util.spec_from_file_location("kulak_goz_arch_test", MODULE_PATH)
kulak_goz = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(kulak_goz)


class KulakGozStateTest(unittest.TestCase):
    def test_birlestir_preserves_ihlal_from_later_merged_finding(self):
        clean = {
            "an": "00:10",
            "an_sn": 10.0,
            "tur": "sorun",
            "not": "birinci dilim bulgusu",
            "guven": "orta",
            "dilim": [1],
            "dogrulama": "bekliyor",
        }
        violating = {
            "an": "00:11",
            "an_sn": 11.0,
            "tur": "sorun",
            "not": "ikinci dilim bulgusu",
            "guven": "yuksek",
            "dilim": [2],
            "dogrulama": "bekliyor",
            "ihlal": True,
        }
        merged = kulak_goz.birlestir([clean, violating], pay=3.0)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["dilim"], [1, 2])
        self.assertTrue(merged[0].get("ihlal"), "ihlal taint must survive merge into clean finding")


if __name__ == "__main__":
    unittest.main()
