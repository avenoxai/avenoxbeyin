"""Regression tests for dangling symlink vault markers in extras/threejs-motoru/arac/sunucu.py."""
from __future__ import annotations

import importlib.util
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "extras" / "threejs-motoru" / "arac" / "sunucu.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("threejs_sunucu_test_mod", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TestThreejsSunucuDanglingSymlink(unittest.TestCase):
    def test_kok_sorunu_rejects_dangling_symlink_vault_marker(self) -> None:
        sunucu = _load_module()
        with tempfile.TemporaryDirectory(prefix="avx-threejs-sunucu-") as tmp:
            root = pathlib.Path(tmp)
            scene = root / "scene"
            scene.mkdir()
            fake_home = root / "home"
            fake_home.mkdir()
            marker = scene / ".beyin-version"

            used_real_symlink = False
            try:
                os.symlink(root / "missing-target", marker)
                used_real_symlink = True
            except OSError:
                pass

            with mock.patch.object(pathlib.Path, "home", return_value=fake_home):
                if used_real_symlink:
                    self.assertFalse(marker.exists())
                    self.assertTrue(os.path.lexists(marker))
                    problem = sunucu.kok_sorunu(scene)
                else:
                    real_lexists = os.path.lexists
                    real_exists = pathlib.Path.exists

                    def fake_lexists(path: os.PathLike[str] | str) -> bool:
                        if os.path.normcase(os.fspath(path)) == os.path.normcase(os.fspath(marker)):
                            return True
                        return real_lexists(path)

                    def fake_exists(self: pathlib.Path, *, follow_symlinks: bool = True) -> bool:
                        if os.path.normcase(os.fspath(self)) == os.path.normcase(os.fspath(marker)):
                            return not follow_symlinks
                        return real_exists(self)

                    with mock.patch.object(os.path, "lexists", side_effect=fake_lexists), \
                            mock.patch.object(pathlib.Path, "exists", new=fake_exists):
                        problem = sunucu.kok_sorunu(scene)

            self.assertIsNotNone(problem)
            self.assertIn("not kasasının içinde", problem)


if __name__ == "__main__":
    unittest.main()
