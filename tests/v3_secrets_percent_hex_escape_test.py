"""Tests for URL percent-encoding (%xx) and hex escape (\\xNN) secret redaction."""
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_secrets as secrets


class SecretsPercentHexEscapeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='avx-pct-hex-')
        self.state = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _assert_redacted(self, text, leak_fragment):
        out, count = secrets.redact(text, self.state)
        self.assertGreaterEqual(count, 1, f'expected redaction for: {text!r}, got {out!r}')
        self.assertNotIn(leak_fragment, out, f'leaked {leak_fragment!r} in {out!r}')

    def test_percent_encoded_tokens_are_redacted(self):
        tail = 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4'
        cases = [
            ('ghp%5f' + tail, tail),
            ('sk%2d' + tail, tail),
            ('hf%5f' + 'A' * 34, 'A' * 34),
            ('gsk%5f' + 'A' * 52, 'A' * 52),
            ('AK%49A1234567890ABCDEF', '1234567890ABCDEF'),
            ('password%3ds3cr3tOrnek99', 's3cr3tOrnek99'),
            ('password%3a%20s3cr3tOrnek99', 's3cr3tOrnek99'),
            ('%70assword=s3cr3tOrnek99', 's3cr3tOrnek99'),
            ('Authorization:%20Bearer%20AbCdEfGhIjKlMnOpQrStUvWx', 'AbCdEfGhIjKlMnOpQrStUvWx'),
            ('curl%20-u%20user:s3cr3tOrnek99%20https://example.com', 's3cr3tOrnek99'),
        ]
        for text, leak in cases:
            with self.subTest(text=text):
                self._assert_redacted(text, leak)

    def test_hex_escaped_tokens_are_redacted(self):
        tail = 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4'
        cases = [
            (r'ghp\x5f' + tail, tail),
            (r'ghp\\x5f' + tail, tail),
            (r'sk\x2d' + tail, tail),
            (r'hf\x5f' + 'A' * 34, 'A' * 34),
            (r'gsk\x5f' + 'A' * 52, 'A' * 52),
            (r'AK\x49A1234567890ABCDEF', '1234567890ABCDEF'),
            (r'password\x3ds3cr3tOrnek99', 's3cr3tOrnek99'),
            (r'password\x3a s3cr3tOrnek99', 's3cr3tOrnek99'),
            (r'\x70assword=s3cr3tOrnek99', 's3cr3tOrnek99'),
            (r'curl -u user\x3as3cr3tOrnek99 https://example.com', 's3cr3tOrnek99'),
        ]
        for text, leak in cases:
            with self.subTest(text=text):
                self._assert_redacted(text, leak)

    def test_benign_percent_and_hex_text_stays_unmasked(self):
        cases = [
            '100%25 ok, discount 20% done',
            'https://example.com/hello%20world',
            r'bytes = b"\x00\x01\x02"',
            'dosya yolu C:\\Users\\user\\kasa-ornek\\not.md',
        ]
        for text in cases:
            with self.subTest(text=text):
                out, count = secrets.redact(text, self.state)
                self.assertEqual(count, 0)
                self.assertEqual(out, text)


if __name__ == '__main__':
    unittest.main()
