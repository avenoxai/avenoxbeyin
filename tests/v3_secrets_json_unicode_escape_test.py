"""Tests that JSON Unicode escapes do not bypass beyin_v3_secrets.redact."""
from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_secrets as secrets


class TestSecretsJsonUnicodeEscape(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state = self.tmp.name

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_redacts_json_unicode_escaped_tokens(self) -> None:
        cases = [
            ("ghp_underscore", "ghp\\u005f" + "A" * 36),
            ("ghp_double_escaped", "ghp\\\\u005f" + "A" * 36),
            ("sk_prefix", "\\u0073k-" + "B" * 24),
            ("sk_dash", "sk\\u002d" + "C" * 24),
            ("hf_underscore", "hf\\u005f" + "D" * 34),
            ("password_name", "\\u0070assword=s3cr3t-ornek-12345"),
            ("password_eq", "password\\u003ds3cr3t-ornek-12345"),
            ("password_colon", "password\\u003a s3cr3t-ornek-12345"),
            ("provider_gsk", "gsk\\u005f" + "E1f2" * 13),
        ]
        for label, payload in cases:
            with self.subTest(case=label):
                out, count = secrets.redact(payload, self.state)
                self.assertGreater(count, 0, f"{label} was not redacted: {out!r}")
                self.assertIn("[REDACTED]", out)
                self.assertNotEqual(out, payload)

    def test_preserves_original_span_without_leaking_tail(self) -> None:
        secret_tail = "Zz9Yy8Xx7Ww6Vv5Uu4Tt3Ss2Rr1Q"
        payload = f"prefix ghp\\u005f{secret_tail} suffix"
        out, count = secrets.redact(payload, self.state)
        self.assertEqual(count, 1)
        self.assertEqual(out, "prefix [REDACTED] suffix")
        self.assertNotIn(secret_tail, out)

    def test_hidden_unicode_escape_is_dropped_during_probe(self) -> None:
        secret_tail = "Aa1Bb2Cc3Dd4Ee5Ff6Gg7Hh8Ii9J"
        payload = f"ghp_\\u200b{secret_tail}"
        out, count = secrets.redact(payload, self.state)
        self.assertGreater(count, 0)
        self.assertNotIn(secret_tail, out)

    def test_leaves_ordinary_text_and_paths_untouched(self) -> None:
        samples = [
            "Merhaba kasa-ornek notu, \\u00e7ok temiz.",
            "Path C:\\users\\ornek\\not.md",
            "Invalid surrogate \\ud800 stays intact.",
            "Short token: kisa stays text.",
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                out, count = secrets.redact(sample, self.state)
                self.assertEqual(count, 0)
                self.assertEqual(out, sample)


if __name__ == "__main__":
    unittest.main()
