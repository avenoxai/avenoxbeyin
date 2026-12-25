"""Atomic write tests for extras/kapak-uretimi/uret.py (API PNG, AGY PNG, gallery HTML)."""
import base64
import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib


ROOT = Path(__file__).resolve().parents[1]
URET_PATH = ROOT / "extras/kapak-uretimi/uret.py"


def _load_uret():
    spec = importlib.util.spec_from_file_location("kapak_uret_atomic", URET_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tiny_png(width=4, height=4, color=(20, 40, 60)):
    def chunk(kind, data):
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    raw = b"".join(b"\x00" + bytes(color) * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


class KapakAtomicWriteTest(unittest.TestCase):
    def test_long_prompt_name_saves_the_paid_image_and_skips_it_on_retry(self):
        uret = _load_uret()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prompt = root / ("istanbul-" * 26 + "ışık.txt")
            prompt.write_text("Boğazda gün doğumu", encoding="utf-8")
            out = root / "kapak"
            args = ["api", "--prompts", str(prompt), "--out", str(out)]
            image = _tiny_png()
            response = {"data": [{"b64_json": base64.b64encode(image).decode("ascii")}]}
            with (patch.object(uret, "api_key", return_value=None),
                  patch.object(uret, "api_call", return_value=(response, None)) as call,
                  patch.object(uret, "donusturucu", return_value=(None, None))):
                self.assertEqual(uret.main(args), 0)
                self.assertEqual((out / (prompt.stem + ".png")).read_bytes(), image)
                self.assertEqual(uret.main(args), 0)
                call.assert_called_once()

    def test_png_yap_uses_atomic_replace(self):
        uret = _load_uret()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src.png"
            dst = root / "dst.png"
            data = _tiny_png()
            src.write_bytes(data)

            calls = []
            real_yerine_yaz = uret.yerine_yaz

            def spy(path, payload):
                calls.append(Path(path))
                return real_yerine_yaz(path, payload)

            with patch.object(uret, "yerine_yaz", side_effect=spy):
                ok, err = uret.png_yap(src, dst)

            self.assertTrue(ok, err)
            self.assertEqual(dst.read_bytes(), data)
            self.assertEqual(calls, [dst], "png_yap must write PNG via yerine_yaz() for crash/symlink safety")

    def test_cmd_api_writes_png_atomically(self):
        uret = _load_uret()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "out"
            prompt_file = root / "p1.txt"
            prompt_file.write_text("A calm studio desk\n", encoding="utf-8")
            png_bytes = _tiny_png(color=(10, 20, 30))

            class Args:
                prompts = [str(prompt_file)]
                temel = None
                acilar = None
                jobs = None
                ortak = None
                refs = None
                out = str(out_dir)
                model = "sunburst"
                boyut = "auto"
                kalite = "low"
                paralel = 1
                yeniden = False
                kuru = False
                zaman_asimi = 10
                api_url = "https://api.openai.com/v1"

            writes = []
            real_yerine_yaz = uret.yerine_yaz

            def spy(path, payload):
                writes.append(Path(path).name)
                return real_yerine_yaz(path, payload)

            fake_resp = {"data": [{"b64_json": base64.b64encode(png_bytes).decode("ascii")}], "usage": {}}
            with (
                patch.object(uret, "api_key", return_value="sk-test-fake"),
                patch.object(uret, "api_call", return_value=(fake_resp, None)),
                patch.object(uret, "donusturucu", return_value=(None, None)),
                patch.object(uret, "yerine_yaz", side_effect=spy),
            ):
                rc = uret.cmd_api(Args())

            self.assertEqual(rc, 0)
            self.assertEqual((out_dir / "p1.png").read_bytes(), png_bytes)
            self.assertIn("p1.png", writes, "cmd_api must write PNG via yerine_yaz()")
            self.assertIn("index.html", writes, "Cikti.galeri must write index.html via yerine_yaz()")


if __name__ == "__main__":
    unittest.main()
