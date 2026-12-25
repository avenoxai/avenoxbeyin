"""Regression tests for UTF-8 BOM manifest.json reading in extras/kapak-uretimi/uret.py."""
from __future__ import annotations

import argparse
import importlib.util
import io
import json
import pathlib
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "extras" / "kapak-uretimi" / "uret.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("kapak_uret_test_mod", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TestKapakManifestBom(unittest.TestCase):
    def _write_bom_manifest(self, folder: pathlib.Path) -> None:
        payload = {
            "kosular": [{"yol": "api", "tarih": "2026-12-25"}],
            "isler": [
                {
                    "id": "kapak-1",
                    "dosya": "kapak-1.png",
                    "durum": "tamam",
                    "istek_hash": "abc123",
                }
            ],
        }
        (folder / "manifest.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8-sig",
        )

    def test_cikti_reads_manifest_with_utf8_bom(self) -> None:
        uret = _load_module()
        with tempfile.TemporaryDirectory(prefix="avx-kapak-bom-") as tmp:
            folder = pathlib.Path(tmp)
            self._write_bom_manifest(folder)
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                cikti = uret.Cikti(folder, "api")
            self.assertIn("kapak-1", cikti.rows)
            self.assertEqual(len(cikti.runs), 1)
            self.assertNotIn("eski manifest.json okunamadı", stderr.getvalue())

    def test_cmd_denetle_reads_manifest_with_utf8_bom(self) -> None:
        uret = _load_module()
        with tempfile.TemporaryDirectory(prefix="avx-kapak-bom-") as tmp:
            folder = pathlib.Path(tmp)
            self._write_bom_manifest(folder)
            stdout = io.StringIO()
            stderr = io.StringIO()
            args = argparse.Namespace(klasor=str(folder), json=False)
            with redirect_stdout(stdout), redirect_stderr(stderr):
                uret.cmd_denetle(args)
            self.assertNotIn("manifest.json okunamadı", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
