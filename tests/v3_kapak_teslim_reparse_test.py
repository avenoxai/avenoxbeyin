"""Regression tests for kapak-uretimi symlink/junction guards and denetle/jpg_yap safety."""
from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "extras" / "kapak-uretimi" / "uret.py"


def load_module():
    spec = importlib.util.spec_from_file_location("uret_teslim_reparse_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


uret = load_module()


def make_png(width=16, height=9, color=(20, 40, 80)):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + bytes(color) * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def make_junction(link_path: Path, target_path: Path) -> bool:
    if os.name != "nt":
        try:
            link_path.symlink_to(target_path, target_is_directory=True)
            return True
        except OSError:
            return False
    res = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
        capture_output=True,
        check=False,
        timeout=10,
    )
    return res.returncode == 0


class KapakTeslimReparseTest(unittest.TestCase):
    def test_cmd_teslim_blocks_teslim_junction_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            folder = base / "tur1"
            outside = base / "outside"
            folder.mkdir()
            outside.mkdir()
            (folder / "v01.png").write_bytes(make_png(160, 90))
            sentinel = outside / "v01.jpg"
            sentinel.write_bytes(b"keep-me")
            teslim_link = folder / "teslim"
            if not make_junction(teslim_link, outside):
                self.skipTest("cannot create junction or symlink in this environment")

            def fake_kos(cmd, timeout=120):
                Path(cmd[-1]).write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)
                return True, ""

            args = argparse.Namespace(
                klasor=str(folder),
                idler=["v01"],
                boyut="160x90",
                zemin="0a0a0a",
                kirp=False,
            )
            with mock.patch.object(uret, "donusturucu", return_value=("ffmpeg", "ffmpeg")), \
                 mock.patch.object(uret, "_kos", side_effect=fake_kos), \
                 redirect_stdout(io.StringIO()), \
                 redirect_stderr(io.StringIO()):
                rc = uret.cmd_teslim(args)

            self.assertEqual(rc, 1)
            self.assertEqual(sentinel.read_bytes(), b"keep-me")

    def test_cmd_teslim_blocks_reparse_source_and_dest_via_lstat(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "v01.png").write_bytes(make_png(160, 90))
            real_lstat = os.lstat

            def fake_lstat_reparse(path, *args, **kwargs):
                st = real_lstat(path, *args, **kwargs)
                if Path(path).name == "v01.png":
                    return mock.Mock(
                        st_mode=st.st_mode,
                        st_reparse_tag=0xA000000C,
                    )
                return st

            args = argparse.Namespace(
                klasor=str(folder),
                idler=["v01"],
                boyut="160x90",
                zemin="0a0a0a",
                kirp=False,
            )
            with mock.patch.object(uret, "donusturucu", return_value=("ffmpeg", "ffmpeg")), \
                 mock.patch.object(uret, "_kos", side_effect=AssertionError("must not invoke ffmpeg")), \
                 mock.patch.object(os, "lstat", side_effect=fake_lstat_reparse), \
                 redirect_stdout(io.StringIO()), \
                 redirect_stderr(io.StringIO()):
                rc = uret.cmd_teslim(args)

            self.assertEqual(rc, 1)

    def test_agy_gorseli_rejects_reparse_conversation_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            brain = base / "brain"
            outside = base / "outside"
            brain.mkdir()
            outside.mkdir()
            img = outside / "out.png"
            img.write_bytes(make_png(16, 9))
            conv = "conv-12345678"
            link = brain / conv
            if not make_junction(link, outside):
                self.skipTest("cannot create junction or symlink in this environment")

            result = uret.agy_gorseli(brain, conv, time.time() - 10)
            self.assertIsNone(result)

    def test_cmd_denetle_keeps_valid_rows_when_one_manifest_entry_is_malformed(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "manifest.json").write_text(
                json.dumps(
                    {
                        "isler": [
                            None,
                            {},
                            {"id": 123, "durum": "tamam"},
                            {"id": "missing_one", "durum": "tamam", "istenen_boyut": "160x90"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            args = argparse.Namespace(klasor=str(folder), oran=None, json=True)
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = uret.cmd_denetle(args)

            self.assertEqual(rc, 1)
            payload = json.loads(out.getvalue())
            self.assertTrue(any(f["id"] == "missing_one" for f in payload["bulgular"]))

    def test_jpg_yap_does_not_overwrite_target_when_size_limit_exceeded(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            src = folder / "v01.png"
            dst = folder / "teslim" / "v01.jpg"
            src.write_bytes(make_png(160, 90))
            dst.parent.mkdir(parents=True)
            dst.write_bytes(b"old-good-jpg")

            def fake_kos(cmd, timeout=120):
                Path(cmd[-1]).write_bytes(b"X" * 5000)
                return True, ""

            with mock.patch.object(uret, "donusturucu", return_value=("ffmpeg", "ffmpeg")), \
                 mock.patch.object(uret, "_kos", side_effect=fake_kos):
                ok, _ = uret.jpg_yap(src, dst, 160, 90, False, sinir=100)

            self.assertFalse(ok)
            self.assertEqual(dst.read_bytes(), b"old-good-jpg")


if __name__ == "__main__":
    unittest.main()
