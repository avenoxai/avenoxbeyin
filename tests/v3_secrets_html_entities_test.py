"""Named HTML entities and zero-padded numeric references must not bypass secret redaction.

All values are synthetic.
"""
from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_secrets import redact, secret_field  # noqa: E402

GHP_TAIL = 'abcdefghijklmnopqrstuvwxyz1234'
SK_TAIL = 'proj-abcdefghijklmnopqrstuvwxyz1234'
PW = 's3cr3tOrnek98765'
PEM_BODY = 'MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQ'


class SecretsHtmlEntitiesTest(unittest.TestCase):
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

    def test_named_whitespace_and_invisible_entities(self):
        cases = (
            (f'Authorization: Bearer&nbsp;{PW}extra123456', PW),
            (f'Authorization: Bearer&Tab;{PW}extra123456', PW),
            (f'Authorization: Bearer&NewLine;{PW}extra123456', PW),
            (f'Authorization: Bearer&ZeroWidthSpace; {PW}extra123456', PW),
            (f'ghp_&shy;{GHP_TAIL}', GHP_TAIL[-10:]),
            (f'ghp_&zwnj;{GHP_TAIL}', GHP_TAIL[-10:]),
            (f'ghp_&zwj;{GHP_TAIL}', GHP_TAIL[-10:]),
            (f'ghp_&lrm;{GHP_TAIL}', GHP_TAIL[-10:]),
            (f'ghp_&rlm;{GHP_TAIL}', GHP_TAIL[-10:]),
            (f'setx DB_PASSWORD&nbsp;{PW}', PW),
            (f'mysql --password&nbsp;{PW}', PW),
        )
        for text, needle in cases:
            with self.subTest(text=text):
                self.assert_redacted(text, needle)

    def test_named_punctuation_entities(self):
        cases = (
            (f'API_KEY&equals;{PW}', PW),
            (f'password&colon; {PW}', PW),
            (f'ghp&lowbar;{GHP_TAIL}', GHP_TAIL[-10:]),
            (f'sk&hyphen;{SK_TAIL}', SK_TAIL[-10:]),
            (f'sk&dash;{SK_TAIL}', SK_TAIL[-10:]),
            (f'sk&minus;{SK_TAIL}', SK_TAIL[-10:]),
            (f'Authorization: Api&hyphen;Key&nbsp;{PW}', PW),
            (f'https://user&colon;{PW}@db.example.org/app', PW),
            (f'https://user:{PW}&commat;db.example.org/app', PW),
            (f'&lt;password&gt;{PW}&lt;/password&gt;', PW),
            (f'&minus;&minus;&minus;&minus;&minus;BEGIN PRIVATE KEY&minus;&minus;&minus;&minus;&minus;\n'
             f'{PEM_BODY}\n'
             f'&minus;&minus;&minus;&minus;&minus;END PRIVATE KEY&minus;&minus;&minus;&minus;&minus;',
             PEM_BODY[10:30]),
            (f'API&lowbar;KEY&equals;{PW}', PW),
            (f'db&period;password&equals;{PW}', PW),
        )
        for text, needle in cases:
            with self.subTest(text=text):
                self.assert_redacted(text, needle)

    def test_zero_padded_numeric_entities(self):
        cases = (
            (f'&#00000115;k-{SK_TAIL}', SK_TAIL[-10:]),
            (f'&#x0000073;k-{SK_TAIL}', SK_TAIL[-10:]),
            (f'ghp&#000000000095;{GHP_TAIL}', GHP_TAIL[-10:]),
            (f'API_KEY&#000000061;{PW}', PW),
        )
        for text, needle in cases:
            with self.subTest(text=text):
                self.assert_redacted(text, needle)

    def test_a_value_that_holds_a_reference_is_hidden_whole(self):
        labels = ('pass\u200bword', 'API\\_KEY', unicodedata.normalize('NFD', 'şifre'), 'api\u200b-key', 'password')
        for label in labels:
            for reference in ('&lt;', '&nbsp;', '&quot;', '&zwnj;', '&NewLine;'):
                text = f'{label}="Qw7rT2{reference}Zx9kLm4Pv8"'
                with self.subTest(text=text):
                    result = redact(text, self.state)[0]
                    self.assertNotIn('Qw7rT2', result)
                    self.assertNotIn('Zx9kLm4Pv8', result)

    def test_ordinary_named_entities_stay_text(self):
        for text in (
            'Tom &amp; Jerry ve 3 &lt; 5',
            'Fiyat:&nbsp;100&nbsp;TL, kargo:&nbsp;yok',
            'Telif &copy; 2026 &trade; ornek',
            'password&equals;&lowbar;&lowbar;&lowbar;&lowbar;',
            'API_KEY&colon; &lowbar;&lowbar;&lowbar;&lowbar;',
        ):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                self.assertIsNone(secret_field({'text': text}, self.state, ''))


if __name__ == '__main__':
    unittest.main()
