"""Tests for web_kopru.py ancestor symlink / NTFS junction protection."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "extras" / "web-kopru" / "web_kopru.py"


def _load_web_kopru():
    spec = importlib.util.spec_from_file_location("web_kopru_ancestor_test", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_dir_link(link_path: Path, target_path: Path) -> None:
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"mklink /J failed: {proc.stdout} {proc.stderr}")
    else:
        os.symlink(target_path, link_path, target_is_directory=True)


class WebKopruAncestorSymlinkGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.wk = _load_web_kopru()

    def test_is_out_symlink_rejects_grandparent_junction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "outside"
            outside.mkdir()
            (outside / "nested").mkdir()
            link = Path(tmp) / "jump"
            _make_dir_link(link, outside)
            out_path = link / "nested" / "BEYIN-OZET.md"

            self.assertTrue(self.wk._is_out_symlink(out_path))

    def test_atomic_write_private_refuses_grandparent_junction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "outside"
            outside.mkdir()
            nested = outside / "nested"
            nested.mkdir()
            link = Path(tmp) / "jump"
            _make_dir_link(link, outside)
            out_path = link / "nested" / "BEYIN-OZET.md"

            with self.assertRaises(ValueError):
                self.wk._atomic_write_private(out_path, "secret export")

            self.assertFalse((nested / "BEYIN-OZET.md").exists())

    def test_atomic_write_private_allows_normal_nested_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "normal" / "sub" / "BEYIN-OZET.md"
            self.wk._atomic_write_private(out_path, "hello")
            self.assertEqual(out_path.read_text(encoding="utf-8"), "hello")

    def test_cmd_ayristir_rejects_ancestor_junction_on_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "outside"
            nested = outside / "nested"
            nested.mkdir(parents=True)
            note = nested / "gelen.md"
            note.write_text("[BEYIN-NOTU]\nbaslik: test\nozet: ok\n[/BEYIN-NOTU]\n", encoding="utf-8")
            link = Path(tmp) / "jump"
            _make_dir_link(link, outside)

            target = link / "nested" / "gelen.md"
            self.assertTrue(self.wk._has_any_link_in_ancestors(target))


if __name__ == "__main__":
    unittest.main()
