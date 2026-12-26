"""Regression tests for Cikti.__init__() and Cikti.galeri() path/id guards in extras/kapak-uretimi/uret.py."""
from __future__ import annotations

import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import unittest
from contextlib import redirect_stderr

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "extras" / "kapak-uretimi" / "uret.py"


def _load_module():
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("kapak_uret_galeri_guard_test_mod", MODULE_PATH)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = previous


class TestKapakGaleriGuard(unittest.TestCase):
    def test_galeri_blocks_external_preview_and_traversal_dosya(self) -> None:
        uret = _load_module()
        with tempfile.TemporaryDirectory(prefix="avx-kapak-galeri-") as tmp:
            root = pathlib.Path(tmp)
            out = root / "out"
            out.mkdir()
            # Outside file that a traversal path would reach
            (root / "outside.png").write_bytes(b"outside")
            # Valid local image inside out/
            (out / "v01.png").write_bytes(b"local")
            (out / "v02.png").write_bytes(b"local2")
            (out / "onizleme").mkdir()
            (out / "onizleme" / "v02.jpg").write_bytes(b"thumb")

            manifest = {
                "kosular": [],
                "isler": [
                    {
                        "id": "v01",
                        "dosya": "v01.png",
                        "onizleme": "https://evil.example/track.png",
                        "durum": "tamam",
                    },
                    {
                        "id": "v02",
                        "dosya": "v02.png",
                        "onizleme": "onizleme/v02.jpg",
                        "durum": "tamam",
                    },
                    {
                        "id": "v03",
                        "dosya": "../outside.png",
                        "durum": "tamam",
                    },
                    {
                        "id": "v04",
                        "dosya": "v01.png",
                        "onizleme": "//evil.example/proto.png",
                        "durum": "tamam",
                    },
                    {
                        "id": "v05",
                        "dosya": "v01.png",
                        "onizleme": "data:image/svg+xml,<svg/>",
                        "durum": "tamam",
                    },
                    {
                        "id": "v06",
                        "dosya": "v01.png",
                        "onizleme": "onizleme/../../outside.png",
                        "durum": "tamam",
                    },
                ],
            }
            (out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

            cikti = uret.Cikti(out, "api")
            cikti.galeri()
            page = (out / "index.html").read_text(encoding="utf-8")

            self.assertNotIn("evil.example", page)
            self.assertNotIn("data:image/svg+xml", page)
            self.assertNotIn("../outside.png", page)
            self.assertNotIn("outside.png", page)
            # Valid preview and safe fallback remain intact
            self.assertIn('src="onizleme/v02.jpg"', page)
            self.assertIn('href="v02.png"', page)
            self.assertIn('src="v01.png"', page)
            self.assertIn('href="v01.png"', page)
            self.assertIn('görsel yok', page)

    def test_galeri_skips_non_string_id_in_manifest(self) -> None:
        uret = _load_module()
        with tempfile.TemporaryDirectory(prefix="avx-kapak-id-") as tmp:
            out = pathlib.Path(tmp)
            (out / "v01.png").write_bytes(b"local")
            manifest = {
                "kosular": [],
                "isler": [
                    {"id": 123, "dosya": "123.png", "durum": "tamam"},
                    {"id": True, "dosya": "true.png", "durum": "tamam"},
                    {"id": ["bad"], "dosya": "bad.png", "durum": "tamam"},
                    {"id": "v01", "dosya": "v01.png", "durum": "tamam"},
                ],
            }
            (out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

            cikti = uret.Cikti(out, "api")
            self.assertEqual(list(cikti.rows.keys()), ["v01"])
            cikti.galeri()
            page = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn('href="v01.png"', page)
            self.assertNotIn('123.png', page)

    def test_cikti_handles_non_list_isler_or_non_dict_manifest(self) -> None:
        uret = _load_module()
        with tempfile.TemporaryDirectory(prefix="avx-kapak-shape-") as tmp:
            out = pathlib.Path(tmp)
            (out / "manifest.json").write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                cikti = uret.Cikti(out, "api")
            self.assertEqual(cikti.rows, {})
            self.assertEqual(cikti.runs, [])
            self.assertIn("eski manifest.json okunamadı", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
