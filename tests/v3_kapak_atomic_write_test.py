"""A paid PNG and the gallery must be published atomically, even with a long name."""
import base64
import unittest
from unittest.mock import patch

from tests.v3_extras_kapak_uretimi_test import Base, png_bytes, run_main, uret


class KapakAtomicWriteTest(Base):
    def test_long_prompt_name_saves_the_paid_image_and_skips_it_on_retry(self):
        prompt = self.tmp / ("istanbul-" * 26 + "ışık.txt")
        prompt.write_text("Boğazda gün doğumu", encoding="utf-8")
        out = self.tmp / "kapak"
        args = ["api", "--prompts", str(prompt), "--out", str(out)]
        image = png_bytes()
        response = {"data": [{"b64_json": base64.b64encode(image).decode("ascii")}]}
        with (patch.object(uret, "api_key", return_value=None),
              patch.object(uret, "api_call", return_value=(response, None)) as call,
              patch.object(uret, "donusturucu", return_value=(None, None)),
              patch.object(uret, "yerine_yaz", wraps=uret.yerine_yaz) as write):
            self.assertEqual(run_main(args)[0], 0)
            png = out / (prompt.stem + ".png")
            write.assert_any_call(png, image)
            write.assert_any_call(out / "index.html", (out / "index.html").read_bytes())
            self.assertEqual(png.read_bytes(), image)
            self.assertEqual(run_main(args)[0], 0)
            call.assert_called_once()

    def test_png_yap_uses_atomic_replace(self):
        src = self.tmp / "src.png"
        dst = self.tmp / "dst.png"
        data = png_bytes()
        src.write_bytes(data)
        with patch.object(uret, "yerine_yaz", wraps=uret.yerine_yaz) as write:
            ok, err = uret.png_yap(src, dst)
        self.assertTrue(ok, err)
        self.assertEqual(dst.read_bytes(), data)
        write.assert_called_once_with(dst, data)


if __name__ == "__main__":
    unittest.main()
