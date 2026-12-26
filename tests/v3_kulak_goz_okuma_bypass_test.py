"""Regression tests for kulak-goz read-tool target validation and path hardening."""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "extras" / "kulak-goz" / "kulak_goz.py"


def load_module():
    spec = importlib.util.spec_from_file_location("kulak_goz_okuma_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


kg = load_module()


class KulakGozOkumaBypassTest(unittest.TestCase):
    def test_unrelated_string_field_cannot_spoof_target_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            target = cwd / "dilim-01.mp4"
            other = cwd / "secret.txt"
            target.write_bytes(b"ok")
            other.write_bytes(b"secret")

            spoofed = [
                {
                    "ad": "read_file",
                    "parametre": {"Path": str(other), "Reason": "dilim-01.mp4"},
                },
                {
                    "ad": "view_file",
                    "parametre": {"AbsolutePath": str(other), "note": str(target)},
                },
            ]
            for tool in spoofed:
                with self.subTest(tool=tool):
                    self.assertFalse(kg.okuma_var([tool], target, cwd))
                    self.assertEqual(len(kg.ihlal_bul([tool], target, cwd)), 1)

    def test_second_path_argument_to_other_file_is_a_violation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            target = cwd / "dilim-01.mp4"
            other = cwd / "other.mp4"
            target.write_bytes(b"ok")
            other.write_bytes(b"other")

            multi = [
                {
                    "ad": "read_file",
                    "parametre": {"Path": str(target), "AbsolutePath": str(other)},
                },
                {
                    "ad": "read_file",
                    "parametre": {"Path": [str(target), str(other)]},
                },
                {
                    "ad": "view_file",
                    "parametre": {"file_path": str(target), "target_file": str(other)},
                },
            ]
            for tool in multi:
                with self.subTest(tool=tool):
                    self.assertFalse(kg.okuma_var([tool], target, cwd))
                    self.assertEqual(len(kg.ihlal_bul([tool], target, cwd)), 1)

    def test_non_path_dict_without_path_key_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            target = cwd / "dilim-01.mp4"
            target.write_bytes(b"ok")

            tool = {"ad": "read_file", "parametre": {"Reason": "dilim-01.mp4"}}
            self.assertFalse(kg.okuma_var([tool], target, cwd))
            self.assertEqual(len(kg.ihlal_bul([tool], target, cwd)), 1)

    def test_embedded_nul_byte_does_not_crash_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            target = cwd / "dilim-01.mp4"
            target.write_bytes(b"ok")

            bad = {"ad": "read_file", "parametre": {"Path": "dilim-01.mp4\x00.txt"}}
            self.assertFalse(kg.okuma_var([bad], target, cwd))
            self.assertEqual(len(kg.ihlal_bul([bad], target, cwd)), 1)
            self.assertIsNone(kg._yol("dilim-01.mp4\x00.txt", cwd))

            codex_bad = [
                {
                    "ad": kg.CODEX_YUKLE,
                    "parametre": {"path": "dilim-01.mp4\x00.txt"},
                    "tamam": True,
                    "veri": {"source_ref": "ref-1"},
                }
            ]
            self.assertEqual(len(kg.codex_ihlal(codex_bad, target, cwd)), 1)

    def test_valid_single_target_path_shapes_are_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            target = cwd / "dilim-01.mp4"
            target.write_bytes(b"ok")

            valid = [
                {"ad": "read_file", "parametre": {"Path": str(target), "Reason": "listen"}},
                {"ad": "view_file", "parametre": {"AbsolutePath": "dilim-01.mp4"}},
                {"ad": "read_file", "parametre": {"file_path": target.resolve().as_uri()}},
                {"ad": "read_file", "parametre": {"Path": str(target), "StartLine": 1}},
            ]
            for tool in valid:
                with self.subTest(tool=tool):
                    self.assertTrue(kg.okuma_var([tool], target, cwd))
                    self.assertEqual(kg.ihlal_bul([tool], target, cwd), [])


if __name__ == "__main__":
    unittest.main()
