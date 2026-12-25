import argparse
import importlib.util
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zlib

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / "extras" / "kapak-uretimi" / "uret.py"


def _load_module():
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("kapak_uret_test_mod", MODULE_PATH)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.dont_write_bytecode = prev


def _minimal_png(width=16, height=9):
    def chunk(kind, data):
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\x11\x22\x33" * width for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def _make_junction_or_symlink(link_path: Path, target_dir: Path) -> bool:
    if os.name == "nt":
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        return res.returncode == 0
    try:
        os.symlink(target_dir, link_path, target_is_directory=True)
        return True
    except OSError:
        return False


class KapakTeslimJunctionTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()
        self.tmp = Path(tempfile.mkdtemp(prefix="avx-kapak-teslim-test-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def _teslim_args(self, folder: Path, ids=None):
        return argparse.Namespace(
            klasor=str(folder),
            idler=ids or ["v01"],
            boyut="32x18",
            zemin="0a0a0a",
            kirp=False,
        )

    def test_cmd_teslim_refuses_junction_teslim_dir(self):
        folder = self.tmp / "out"
        outside = self.tmp / "outside"
        folder.mkdir()
        outside.mkdir()
        (folder / "v01.png").write_bytes(_minimal_png(32, 18))
        teslim_link = folder / "teslim"
        self.assertTrue(_make_junction_or_symlink(teslim_link, outside), "Could not create test junction/symlink")
        wrote = []

        def fake_jpg_yap(src, dst, width, height, alpha, **kwargs):
            Path(dst).write_bytes(b"\xff\xd8\xff\xe0FAKE")
            wrote.append(Path(dst))
            return True, "fake"

        with mock.patch.object(self.mod, "donusturucu", return_value=("ffmpeg", "C:/ffmpeg/ffmpeg.exe")):
            with mock.patch.object(self.mod, "jpg_yap", side_effect=fake_jpg_yap):
                rc = self.mod.cmd_teslim(self._teslim_args(folder))

        self.assertEqual(rc, 1)
        self.assertEqual(wrote, [])
        self.assertFalse((outside / "v01.jpg").exists())

    def test_cmd_teslim_refuses_symlink_or_junction_output_folder_src_escape(self):
        folder = self.tmp / "out"
        outside = self.tmp / "outside"
        folder.mkdir()
        outside.mkdir()
        outside_png = outside / "v01.png"
        outside_png.write_bytes(_minimal_png(32, 18))
        src_link = folder / "v01.png"
        try:
            os.symlink(outside_png, src_link)
        except OSError:
            self.skipTest("File symlinks not permitted for this user")

        with mock.patch.object(self.mod, "donusturucu", return_value=("ffmpeg", "C:/ffmpeg/ffmpeg.exe")):
            with mock.patch.object(self.mod, "jpg_yap") as jpg_mock:
                rc = self.mod.cmd_teslim(self._teslim_args(folder))

        self.assertEqual(rc, 1)
        jpg_mock.assert_not_called()

    def test_kos_sanitizes_env_and_cwd(self):
        fake_bin = self.tmp / "tools" / "ffmpeg.exe"
        fake_bin.parent.mkdir(parents=True)
        fake_bin.write_bytes(b"")
        fake_env = {
            **os.environ,
            "PATH": os.pathsep.join([".", "relbin", str(fake_bin.parent)]),
        }
        with mock.patch.dict(os.environ, fake_env, clear=True):
            with mock.patch.object(
                self.mod.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([str(fake_bin)], 0, "", ""),
            ) as run_mock:
                ok, _ = self.mod._kos([str(fake_bin), "-version"], timeout=10)
        self.assertTrue(ok)
        kwargs = run_mock.call_args.kwargs
        env = kwargs.get("env")
        self.assertIsNotNone(env, "_kos must pass sanitized env")
        entries = [e for e in env.get("PATH", "").split(os.pathsep) if e]
        self.assertNotIn(".", entries)
        self.assertNotIn("relbin", entries)
        if os.name == "nt":
            self.assertEqual(env.get("NoDefaultCurrentDirectoryInExePath"), "1")
        self.assertEqual(kwargs.get("cwd"), str(fake_bin.parent))


if __name__ == "__main__":
    unittest.main()
