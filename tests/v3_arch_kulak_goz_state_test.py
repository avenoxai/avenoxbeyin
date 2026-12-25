"""Regression tests for kulak_goz state integrity: ihlal merge taint & atomic state writes."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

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

    def test_atomik_yaz_preserves_previous_file_on_failure_and_cleans_temp(self):
        self.assertTrue(hasattr(kulak_goz, "_atomik_yaz"), "missing _atomik_yaz atomic write helper")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "cevap-01.json"
            original = json.dumps({"durum": "tamam", "yanit": "ok"})
            target.write_text(original, encoding="utf-8")

            with patch("os.replace", side_effect=OSError("simulated disk failure")):
                with self.assertRaises(OSError):
                    kulak_goz._atomik_yaz(target, json.dumps({"durum": "yarim"}))

            self.assertEqual(target.read_text(encoding="utf-8"), original)
            leftovers = [p.name for p in Path(tmp).iterdir() if p.name != target.name]
            self.assertEqual(leftovers, [], f"unexpected leftover temp files: {leftovers}")

            kulak_goz._atomik_yaz(target, json.dumps({"durum": "yeni"}))
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["durum"], "yeni")


if __name__ == "__main__":
    unittest.main()
