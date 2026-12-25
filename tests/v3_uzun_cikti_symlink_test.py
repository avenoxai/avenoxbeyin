"""Regression tests for dangling .beyin-runtime.json symlink in extras/uzun-cikti/kisalt.py."""
from __future__ import annotations

import importlib.util
import os
import pathlib
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "extras" / "uzun-cikti" / "kisalt.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("uzun_cikti_kisalt_test_mod", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TestUzunCiktiMarkerDanglingSymlink(unittest.TestCase):
    def test_kaydet_rejects_dangling_runtime_marker_symlink(self) -> None:
        kisalt = _load_module()
        with tempfile.TemporaryDirectory(prefix="avx-uzun-cikti-") as tmp:
            root = pathlib.Path(tmp)
            target_dir = root / "cache"
            target_dir.mkdir()
            marker = root / ".beyin-runtime.json"

            used_real_symlink = False
            try:
                os.symlink(root / "missing-runtime.json", marker)
                used_real_symlink = True
            except OSError:
                pass

            if used_real_symlink:
                self.assertFalse(os.path.exists(marker))
                self.assertTrue(os.path.lexists(marker))
                with self.assertRaises(OSError):
                    kisalt.kaydet(str(target_dir), b"ornek veri")
            else:
                real_lexists = os.path.lexists

                def fake_lexists(path: os.PathLike[str] | str) -> bool:
                    if os.path.normcase(os.fspath(path)) == os.path.normcase(os.fspath(marker)):
                        return True
                    return real_lexists(path)

                with mock.patch.object(os.path, "lexists", side_effect=fake_lexists):
                    with self.assertRaises(OSError):
                        kisalt.kaydet(str(target_dir), b"ornek veri")


if __name__ == "__main__":
    unittest.main()
