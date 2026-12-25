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

    def test_a_coded_blank_in_the_value_does_not_uncover_it(self):
        for text in ('{"url":"https:\\/\\/ali:Zeytin%2099Agac@db.test\\/x"}', 's\u0327ifre: Zeytin%2C99Agaci',
                     '{"api\\_key": "Gizli%2099Parola"}', '{"api\\_key": "Gizli\\u002099Parola"}'):
            with self.subTest(text=text):
                self._assert_redacted(text, '99')

    def test_both_kinds_in_one_text_are_read_in_every_way(self):
        for text in ('api\\_key="Qw7r%20T2&lt;Zx9kLm"', 'password&#61;Qw7r%2CT2&nbsp;x  api%5Fkey%3DZx9kLm4Pv8Tt'):
            with self.subTest(text=text):
                out, _ = secrets.redact(text, self.state)
                self.assertNotIn('Qw7r', out)
                self.assertNotIn('Zx9kLm', out)

    def test_a_coded_label_or_tag_hides_the_value_below_a_blank_line(self):
        # Every reading covers the whole text: one paragraph at a time is faster and loses each of these.
        far = 'Düz bir paragraf.\n\n' * 5
        for text in ('şifre%3D\n\nQw7rT2Zx9kLm4Pv8', 'parola\\u003d\r\n \r\nQw7rT2Zx9kLm4Pv8',
                     '&lt;password&gt;\n\nQw7rT2Zx9kLm4Pv8\n\n&lt;/password&gt;'):
            with self.subTest(text=text):
                out, _ = secrets.redact(far + text + '\n\n' + far, self.state)
                self.assertNotIn('Qw7r', out)
                self.assertEqual((out.count(far), out.startswith(far)), (2, True))

    def test_a_coded_character_elsewhere_changes_nothing_for_a_secret(self):
        for text, value in (('-----BEGIN&nbsp;PRIVATE KEY-----\n\n' + 'QUJDQUJDQUJD\n\n' * 6 + '-----END PRIVATE KEY-----', 'QUJD'),
                            ('<password>&lt;![CDATA[\n\nTest987654]]></password>', 'Test9'),
                            ('Private-Lines%3A 1\r\nQUJDQUJDQUJD\r\n\r\nson', 'QUJD'),
                            ('password&#37;3DTest987654\n\n100%25 tamam', 'Test9')):
            with self.subTest(text=text):
                self.assertNotIn(value, secrets.redact(text, self.state)[0])

    def test_a_coded_word_of_the_user_is_hidden_in_every_paragraph(self):
        with tempfile.TemporaryDirectory() as state:
            Path(state, 'secret-patterns.txt').write_text('Mavi%20Kuş99\n', encoding='utf-8')
            self.assertNotIn('Kuş99', secrets.redact('Mavi Kuş99\n\nmerhaba&nbsp;dünya', state)[0])


if __name__ == '__main__':
    unittest.main()
