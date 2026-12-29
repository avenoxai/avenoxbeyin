import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_secrets as secrets


class SecretLiteralOverlapTest(unittest.TestCase):
    def test_shorter_prefix_literal_does_not_leak_longer_literal_suffix(self):
        with tempfile.TemporaryDirectory() as state:
            (Path(state) / "secret-patterns.txt").write_text(
                "acme_token\nacme_token_prod_998877\n",
                encoding="utf-8",
            )
            out, count = secrets.redact("key is acme_token_prod_998877 and acme_token", state)
            self.assertEqual(out, "key is [REDACTED] and [REDACTED]")
            self.assertEqual(count, 2)
            self.assertNotIn("998877", out)

    def test_overlapping_custom_literals_merge_without_leaking_tail(self):
        with tempfile.TemporaryDirectory() as state:
            (Path(state) / "secret-patterns.txt").write_text(
                "secret_1234\n1234_prod_99\n",
                encoding="utf-8",
            )
            out, count = secrets.redact("value=secret_1234_prod_99 end", state)
            self.assertEqual(out, "value=[REDACTED] end")
            self.assertEqual(count, 1)
            self.assertNotIn("prod_99", out)

    def test_overlapping_literals_with_invisible_chars_and_adjacent_builtin_secret(self):
        with tempfile.TemporaryDirectory() as state:
            (Path(state) / "secret-patterns.txt").write_text(
                "acme_token\nacme_token_prod_998877\n",
                encoding="utf-8",
            )
            text = "val acme\u200b_token_prod_998877&nbsp;api_key=Zq7Xw9Kt2Lm4Np8R"
            out, count = secrets.redact(text, state)
            self.assertNotIn("998877", out)
            self.assertNotIn("Zq7Xw9Kt2Lm4Np8R", out)
            self.assertGreaterEqual(count, 2)

    def test_a_value_that_repeats_itself_and_a_line_copied_from_an_answer_stay_masked(self):
        for listed, text, shown in (("k6Sxk6Sx\nMYjk6Sx", "MYjk6Sxk6Sxk6Sx.", "[REDACTED]."),
                                    ("Gülşen\n[REDACTED] Yılmaz", "Gülşen Yılmaz geldi", "[REDACTED] geldi")):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as state:
                (Path(state) / "secret-patterns.txt").write_text(listed, encoding="utf-8")
                self.assertEqual(secrets.redact(text, state)[0], shown)

    def test_plain_turkish_prose_untouched_with_custom_literals(self):
        with tempfile.TemporaryDirectory() as state:
            (Path(state) / "secret-patterns.txt").write_text(
                "acme_token\nacme_token_prod_998877\n",
                encoding="utf-8",
            )
            prose = "Toplantı notlarını güncelledik; şifresini değiştirdik ve yeni anahtarları kasaya aldık."
            out, count = secrets.redact(prose, state)
            self.assertEqual(out, prose)
            self.assertEqual(count, 0)

    def test_custom_literals_compute_readings_once(self):
        with tempfile.TemporaryDirectory() as state:
            (Path(state) / "secret-patterns.txt").write_text(
                "\n".join(f"custom_secret_{i:03d}" for i in range(10)) + "\n",
                encoding="utf-8",
            )
            with patch.object(secrets, "_readings", wraps=secrets._readings) as readings:
                out, count = secrets.redact("Merhaba dünya, custom_secret_003 burada.", state)
            self.assertEqual((out, count), ("Merhaba dünya, [REDACTED] burada.", 1))
            self.assertLessEqual(readings.call_count, 3)


if __name__ == "__main__":
    unittest.main()
