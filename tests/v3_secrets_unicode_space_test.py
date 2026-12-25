"""Non-ASCII horizontal whitespace (NBSP, narrow NBSP, thin/ideographic space)
must not bypass secret redaction rules.

All values are synthetic.
"""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_secrets import redact, secret_field  # noqa: E402

PW = 's3cr3tOrnek98765'
PEM_BODY = 'MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQ'
SPACES = ('\u00a0', '\u202f', '\u2009', '\u3000')


class SecretsUnicodeSpaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / 'state'

    def tearDown(self):
        self.tmp.cleanup()

    def assert_redacted(self, text, needle):
        result, count = redact(text, self.state)
        self.assertGreaterEqual(count, 1, f'not redacted: {text!r}')
        self.assertNotIn(needle, result, f'secret leaked: {result!r}')
        self.assertEqual(secret_field({'text': text}, self.state, ''), 'text')

    def test_authorization_headers_with_unicode_spaces(self):
        for sp in SPACES:
            for header in (
                f'Authorization:{sp}Api-Key{sp}{PW}',
                f'Authorization:{sp}Token{sp}{PW}',
                f'Authorization{sp}:{sp}ApiKey{sp}{PW}',
            ):
                with self.subTest(sp=hex(ord(sp)), header=header):
                    self.assert_redacted(header, PW)

    def test_cli_flags_and_setx_with_unicode_spaces(self):
        for sp in SPACES:
            for cmd in (
                f'mysql --password{sp}{PW}',
                f'gh auth login --with-token{sp}{PW}',
                f'setx DB_PASSWORD{sp}{PW}',
                f'setx{sp}/M{sp}DB_PASSWORD{sp}{PW}',
                f'set -x API_KEY{sp}{PW}',
            ):
                with self.subTest(sp=hex(ord(sp)), cmd=cmd):
                    self.assert_redacted(cmd, PW)

    def test_private_key_headers_and_xml_with_unicode_spaces(self):
        for sp in SPACES:
            cases = (
                (f'Private-Lines:{sp}1\n{PEM_BODY}', PEM_BODY[10:30]),
                (f'-----BEGIN{sp}PRIVATE{sp}KEY-----\n{PEM_BODY}\n-----END{sp}PRIVATE{sp}KEY-----',
                 PEM_BODY[10:30]),
                (f'<password{sp}name="db">{PW}</password>', PW),
            )
            for text, needle in cases:
                with self.subTest(sp=hex(ord(sp)), text=text[:30]):
                    self.assert_redacted(text, needle)

    def test_ordinary_text_with_unicode_spaces_stays_text(self):
        for sp in SPACES:
            for text in (
                f'mysql --password-file{sp}/etc/db.pass',
                f'setx DB_PASSWORD{sp}komutunu kullan',
                f'Private-Lines:{sp}abc',
                f'Fiyat:{sp}100{sp}TL',
            ):
                with self.subTest(sp=hex(ord(sp)), text=text):
                    self.assertEqual(redact(text, self.state), (text, 0))
                    self.assertIsNone(secret_field({'text': text}, self.state, ''))

    def test_many_blanks_after_a_key_header_stay_fast(self):
        import time
        text = '-----BEGIN' + ' ' * 40000 + 'x'
        started = time.perf_counter()
        self.assertEqual(redact(text, self.state), (text, 0))
        self.assertLess(time.perf_counter() - started, 10)  # it took minutes


if __name__ == '__main__':
    unittest.main()
