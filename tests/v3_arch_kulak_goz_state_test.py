"""Regression tests for kulak_goz state integrity: ihlal merge taint."""
import unittest

from v3_extras_kulak_goz_test import kg


class KulakGozStateTest(unittest.TestCase):
    def test_birlestir_preserves_ihlal_from_later_merged_finding(self):
        clean = {"an_sn": 10, "tur": "sorun", "not": "ilk", "guven": "orta", "dilim": [1]}
        violating = dict(clean, an_sn=11, dilim=[2], ihlal=True)
        merged = kg.birlestir([clean, violating])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["dilim"], [1, 2])
        self.assertTrue(merged[0].get("ihlal"), "ihlal taint must survive merge into clean finding")


if __name__ == "__main__":
    unittest.main()
