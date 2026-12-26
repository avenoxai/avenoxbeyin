"""Secrets written so that a reader sees them and a plain pattern does not.

Markdown escapes, characters that render as nothing, HTML references, JSON, percent and hex escapes and
blanks other than a space all show or copy as the same secret. Each form is masked by the write filter,
refused from outside the vault and refused by Jev's send gate; ordinary text with the same characters
stays text. All values are synthetic.
"""
import base64
import json
from pathlib import Path
import sys
import time
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
sys.path.insert(0, str(ROOT / 'tests'))
from beyin_v3_jev import _safe  # noqa: E402
from beyin_v3_preferences import save  # noqa: E402
from beyin_v3_secrets import redact, secret_field  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402
from v3_in_process import run_here  # noqa: E402
from v3_package_helpers import ScratchDirectory, inherited_env, install, isolated_env, run_python  # noqa: E402

GHP = 'ghp_' + 'Q7xK2mN9pL4vR8tZ1wY6sB3dF5hJ0cA2eG4i'
SK = 'sk-proj-' + 'Ab3Cd5Ef7Gh9Ij1Kl3Mn5Op7Qr9St1Uv3Wx5Yz7Ab3Cd5Ef'
PAT = 'github_pat_' + '11ABCDEFG0' + 'a1B2c3D4e5' * 8 + 'Xy'
SLACK = 'xoxb-' + '1234567890-1234567890-' + 'abcdefghijABCDEFGHIJ1234'
STRIPE = 'sk_live_' + 'Zq9Wm2Lp7Rt4Kx8Vb3Nc6Hd'
AKIA = 'AKIA' + 'QW7ERT9YUI2OPAS4'
# '~' is token punctuation: Azure AD client secrets (..8Q~..) and OpenShift sha256~ tokens.
AZURE = 'abc8Q~' + 'Ab3Cd5Ef7Gh9Ij1Kl3Mn5Op7Qr9St1U'
OPENSHIFT = 'sha256~' + 'Ab3Cd5Ef7Gh9Ij1Kl3Mn5Op7Qr9St1Uv3Wx5Yz7Ab3C'
TOKENS = (GHP, SK, PAT, SLACK, STRIPE, AKIA, AZURE, OPENSHIFT)
PW = 'Xy7kL9amN2pQ4zR8'
ASSIGNMENTS = (('API_KEY=' + PW, PW), ('db.password = ' + PW, PW), ('Şifre: ' + PW, PW),
               ('password: ' + PW, PW))
KEY = 'sk-' + 'A' * 40
ENCODED = base64.b64encode(KEY.encode()).decode('ascii')

GHP_TAIL = 'abcdefghijklmnopqrstuvwxyz1234'
SK_TAIL = 'proj-abcdefghijklmnopqrstuvwxyz1234'
MIXED_TAIL = 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4'
WORD = 's3cr3tOrnek98765'
BASIC = base64.b64encode(b'demo:s3cr3t-ornek').decode('ascii')
PEM_BODY = 'MIIEowIBAAKCAQEAq7xK2mN9pL4vR8tZ1wY6sB3dF5hJ0cA2eG4iQ7xK2mN9pL4vR8tZ'
PEM = ('-----BEGIN RSA PRIVATE KEY-----\n' + PEM_BODY + '\n' + PEM_BODY[::-1]
       + '\n-----END RSA PRIVATE KEY-----')

# References for the blank between a label and its value. A space, tab or no-break space renders
# as itself; a line break reference renders as a blank.
BLANK_REFERENCES = ('&#32;', '&#x20;', '&#160;', '&#xA0;', '&#9;', '&#8199;', '&#10;', '&#13;&#10;')

# Characters that render as nothing (or as a blank) and are not Unicode category Cf.
INVISIBLE = ('\u034f', '\ufe0f', '\ufe00', '\u2800', '\u3164', '\u115f', '\u17b4', '\u180b',
             '\uffa0', '\U000e0100', '\U000e0041')
SPACES = ('\u00a0', '\u202f', '\u2009', '\u3000')


def mid(value, ch):
    return value[:len(value) // 2] + ch + value[len(value) // 2:]


def markdown_escaped(text):
    # What an HTML-to-Markdown escaper, Pandoc (also '~') and a careful writer produce.
    return text.replace('_', '\\_').replace('-', '\\-').replace('.', '\\.').replace('~', '\\~')


def entity_encoded(text, *, hexadecimal=False):
    table = {c: (f'&#x{ord(c):x};' if hexadecimal else f'&#{ord(c)};') for c in '_-.~'}
    return ''.join(table.get(c, c) for c in text)


def all_punctuation_escaped(text):
    # A Markdown escape is valid before any ASCII punctuation; a JSON encoder escapes '/'.
    return ''.join('\\' + c if c in '_-.~:/+=' else c for c in text)


def escape_between_references(text):
    # Neither neighbour of the backslash is a token character before the references are read.
    out = []
    for i, c in enumerate(text):
        before = i + 1 < len(text) and text[i + 1] in '_-.~' and c not in '_-.~'
        after = i > 0 and text[i - 1] in '_-.~' and c not in '_-.~'
        if c in '_-.~':
            out.append('\\' + c)
        elif before or after:
            out.append(f'&#{ord(c)};')
        else:
            out.append(c)
    return ''.join(out)


def hidden_forms(value):
    yield 'markdown escape', markdown_escaped(value)
    yield 'every punctuation escaped', all_punctuation_escaped(value)
    yield 'escape between references', escape_between_references(value)
    yield 'escape next to a zero-width reference', (
        markdown_escaped(value).replace('\\', '&#8203;\\', 1)
        .replace('\\_', '\\_&#x200b;').replace('\\-', '\\-&#x200b;'))
    yield 'decimal entity', entity_encoded(value)
    yield 'hex entity', entity_encoded(value, hexadecimal=True)
    yield 'padded entity', value.replace('_', '&#0095;').replace('-', '&#00045;')
    yield 'letter entity', '&#' + str(ord(value[0])) + ';' + value[1:]
    yield 'zero-width entity', mid(value, '&#8203;')
    for ch in INVISIBLE:
        yield f'U+{ord(ch):04X} inside', mid(value, ch)
    yield 'U+034F between every character', '\u034f'.join(value)
    yield 'escape after a zero-width space', mid(markdown_escaped(value), '\u200b')
    yield 'escape and joiner', mid(markdown_escaped(value), '\u034f')
    for ref in BLANK_REFERENCES:
        yield f'blanks as {ref}', value.replace(' ', ref)


NAMED_REFERENCES = (
    (f'Authorization: Bearer&nbsp;{WORD}extra123456', WORD),
    (f'Authorization: Bearer&Tab;{WORD}extra123456', WORD),
    (f'Authorization: Bearer&NewLine;{WORD}extra123456', WORD),
    (f'Authorization: Bearer&ZeroWidthSpace; {WORD}extra123456', WORD),
    (f'ghp_&shy;{GHP_TAIL}', GHP_TAIL[-10:]),
    (f'ghp_&zwnj;{GHP_TAIL}', GHP_TAIL[-10:]),
    (f'ghp_&zwj;{GHP_TAIL}', GHP_TAIL[-10:]),
    (f'ghp_&lrm;{GHP_TAIL}', GHP_TAIL[-10:]),
    (f'ghp_&rlm;{GHP_TAIL}', GHP_TAIL[-10:]),
    (f'setx DB_PASSWORD&nbsp;{WORD}', WORD),
    (f'mysql --password&nbsp;{WORD}', WORD),
    (f'API_KEY&equals;{WORD}', WORD),
    (f'password&colon; {WORD}', WORD),
    (f'ghp&lowbar;{GHP_TAIL}', GHP_TAIL[-10:]),
    (f'sk&hyphen;{SK_TAIL}', SK_TAIL[-10:]),
    (f'sk&dash;{SK_TAIL}', SK_TAIL[-10:]),
    (f'sk&minus;{SK_TAIL}', SK_TAIL[-10:]),
    (f'Authorization: Api&hyphen;Key&nbsp;{WORD}', WORD),
    (f'https://user&colon;{WORD}@db.example.org/app', WORD),
    (f'https://user:{WORD}&commat;db.example.org/app', WORD),
    (f'&lt;password&gt;{WORD}&lt;/password&gt;', WORD),
    (PEM.replace('RSA ', '').replace('-', '&minus;'), PEM_BODY[10:30]),
    (f'API&lowbar;KEY&equals;{WORD}', WORD),
    (f'db&period;password&equals;{WORD}', WORD),
)
PADDED_REFERENCES = (
    (f'&#00000115;k-{SK_TAIL}', SK_TAIL[-10:]),
    (f'&#x0000073;k-{SK_TAIL}', SK_TAIL[-10:]),
    (f'ghp&#000000000095;{GHP_TAIL}', GHP_TAIL[-10:]),
    (f'API_KEY&#000000061;{WORD}', WORD),
)
JSON_ESCAPES = (
    ('ghp\\u005f' + 'A' * 36, 'A' * 36),
    ('ghp\\\\u005f' + 'A' * 36, 'A' * 36),
    ('\\u0073k-' + 'B' * 24, 'B' * 24),
    ('sk\\u002d' + 'C' * 24, 'C' * 24),
    ('hf\\u005f' + 'D' * 34, 'D' * 34),
    ('\\u0070assword=s3cr3t-ornek-12345', 'ornek'),
    ('password\\u003ds3cr3t-ornek-12345', 'ornek'),
    ('password\\u003a s3cr3t-ornek-12345', 'ornek'),
    ('gsk\\u005f' + 'E1f2' * 13, 'E1f2'),
    ('ghp_\\u200b' + MIXED_TAIL, MIXED_TAIL),
)
PERCENT_ESCAPES = (
    ('ghp%5f' + MIXED_TAIL, MIXED_TAIL),
    ('sk%2d' + MIXED_TAIL, MIXED_TAIL),
    ('hf%5f' + 'A' * 34, 'A' * 34),
    ('gsk%5f' + 'A' * 52, 'A' * 52),
    ('AK%49A1234567890ABCDEF', '1234567890ABCDEF'),
    ('password%3ds3cr3tOrnek99', 's3cr3tOrnek99'),
    ('password%3a%20s3cr3tOrnek99', 's3cr3tOrnek99'),
    ('%70assword=s3cr3tOrnek99', 's3cr3tOrnek99'),
    ('Authorization:%20Bearer%20AbCdEfGhIjKlMnOpQrStUvWx', 'AbCdEfGhIjKlMnOpQrStUvWx'),
    ('curl%20-u%20user:s3cr3tOrnek99%20https://example.com', 's3cr3tOrnek99'),
)
HEX_ESCAPES = (
    (r'ghp\x5f' + MIXED_TAIL, MIXED_TAIL),
    (r'ghp\\x5f' + MIXED_TAIL, MIXED_TAIL),
    (r'sk\x2d' + MIXED_TAIL, MIXED_TAIL),
    (r'hf\x5f' + 'A' * 34, 'A' * 34),
    (r'gsk\x5f' + 'A' * 52, 'A' * 52),
    (r'AK\x49A1234567890ABCDEF', '1234567890ABCDEF'),
    (r'password\x3ds3cr3tOrnek99', 's3cr3tOrnek99'),
    (r'password\x3a s3cr3tOrnek99', 's3cr3tOrnek99'),
    (r'\x70assword=s3cr3tOrnek99', 's3cr3tOrnek99'),
    (r'curl -u user\x3as3cr3tOrnek99 https://example.com', 's3cr3tOrnek99'),
)
CODED_BLANK_IN_THE_VALUE = (
    ('{"url":"https:\\/\\/ali:Zeytin%2099Agac@db.test\\/x"}', '99'),
    ('s\u0327ifre: Zeytin%2C99Agaci', '99'),
    ('{"api\\_key": "Gizli%2099Parola"}', '99'),
    ('{"api\\_key": "Gizli\\u002099Parola"}', '99'),
)
CODED_CHARACTER_ELSEWHERE = (
    ('-----BEGIN&nbsp;PRIVATE KEY-----\n\n' + 'QUJDQUJDQUJD\n\n' * 6 + '-----END PRIVATE KEY-----', 'QUJD'),
    ('<password>&lt;![CDATA[\n\nTest987654]]></password>', 'Test9'),
    ('Private-Lines%3A 1\r\nQUJDQUJDQUJD\r\n\r\nson', 'QUJD'),
    ('password&#37;3DTest987654\n\n100%25 tamam', 'Test9'),
)

STAYS_TEXT = (
    'Fonksiyonun adı my\\_helper\\_name olsun.',
    'Değişken: snake\\_case\\_word, bir de kebab\\-case\\-word.',
    '\\_\\_init\\_\\_ ve \\*\\*kalın\\*\\* yazı.',
    'Teşekkürler \u2764\ufe0f harika oldu \U0001f44d\U0001f3fd',
    'Tom &#38; Jerry, 3 &#60; 5 ve &#95;&#95;init&#95;&#95;',
    'Klasör: C:\\Users\\_temp\\-eski',
    'password=&#42;&#42;&#42;&#42;',
    'Boşluk\u2800ile\u3164ayrılmış kelimeler',
    '\u1100\u1161\u11a8 ve \u115f\u1160 ayrık Hangul',
    '\\- madde değil\n\\* yıldız değil\n1\\. sıra değil',
    'Yaklaşık\\~5 dakika, \\~\\~eski fiyat\\~\\~ ve H\\~2\\~O',
    'Fiyat:&#160;100&#32;TL, süre:&#9;3&#10;gün',
    'password:&#32;&#42;&#42;&#42;&#42; ve Şifre:&#160;\\_\\_\\_\\_',
    'Tom &amp; Jerry ve 3 &lt; 5',
    'Fiyat:&nbsp;100&nbsp;TL, kargo:&nbsp;yok',
    'Telif &copy; 2026 &trade; ornek',
    'password&equals;&lowbar;&lowbar;&lowbar;&lowbar;',
    'API_KEY&colon; &lowbar;&lowbar;&lowbar;&lowbar;',
    'Merhaba kasa-ornek notu, \\u00e7ok temiz.',
    'Path C:\\users\\ornek\\not.md',
    'Invalid surrogate \\ud800 stays intact.',
    'Short token: kisa stays text.',
    '100%25 ok, discount 20% done',
    'https://example.com/hello%20world',
    r'bytes = b"\x00\x01\x02"',
    'dosya yolu C:\\Users\\user\\kasa-ornek\\not.md',
    ENCODED,  # base64 is not decoded, except after a Basic scheme with a colon in it
    'Basic anVzdHVzZXJuYW1l',
    'Basic anVz\u200bdHVzZXJuYW1l',
    'Basic information about the project.',
)


class HiddenTextTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='beyin-hidden-text-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.engine = SyncEngine(self.vault, self.state)
        self.store = self.engine.store

    def custom_literals(self, text):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'secret-patterns.txt').write_text(text, encoding='utf-8')

    def assert_masked(self, text, value):
        result, count = redact(text, self.state)
        self.assertGreaterEqual(count, 1)
        self.assertNotIn(value, result)
        self.assertEqual(secret_field({'text': text}, self.state, ''), 'text')

    def assert_secret(self, text, value):
        for form in (text, 'Servis notu: ' + text + ' (deneme)',
                     json.dumps({'note': text}, ensure_ascii=False)):
            with self.subTest(text=form):
                self.assert_masked(form, value[-10:])
                with self.assertRaises(ValueError):
                    _safe(self.store, {'statement': form})

    def test_tokens_and_assignments_in_hidden_forms_are_secrets(self):
        for line, value in (*zip(TOKENS, TOKENS), *ASSIGNMENTS):
            for _, text in hidden_forms(line):
                self.assert_secret(text, value)

    def test_a_referenced_blank_between_label_and_value_is_read(self):
        for label in ('Şifre:', 'password:', 'API_KEY=', 'token:', 'db.password ='):
            for ref in BLANK_REFERENCES:
                self.assert_secret(label + ref + PW, PW)
        result = redact('Not: password:&#10;' + PW + '\nsonraki satır', self.state)
        self.assertEqual(result, ('Not: [REDACTED]\nsonraki satır', 1))

    def test_escaped_url_and_bot_token_punctuation_is_read(self):
        # PHP and some loggers write every '/' in a JSON string as '\\/'.
        telegram = '123456789:AA' + 'Q7xK2mN9pL4vR8tZ1wY6sB3dF5hJ0cA2e'
        webhook = 'https://hooks.slack.com/services/' + 'T0A1B2C3D/B4E5F6G7H/' + 'Zq9Wm2Lp7Rt4Kx8Vb3Nc6Hd'
        for text, value in ((telegram.replace(':', '\\:'), telegram),
                            (webhook.replace('/', '\\/'), webhook),
                            ('AWS_SECRET_ACCESS_KEY\\=' + PW, PW)):
            self.assert_secret(text, value)

    def test_an_escaped_private_key_block_is_a_secret(self):
        for text in (markdown_escaped(PEM), entity_encoded(PEM), PEM.replace('\n', '\u034f\n')):
            with self.subTest(text=text[:20]):
                self.assert_masked(text, PEM_BODY[20:40])
                self.assertIn('son', redact('Anahtar:\n' + text + '\nson', self.state)[0])
                self.assert_masked('Anahtar:\n' + text + '\nson', PEM_BODY[20:40])
                with self.assertRaises(ValueError):
                    _safe(self.store, {'statement': text})

    def test_coded_characters_do_not_hide_a_secret(self):
        for rows in (NAMED_REFERENCES, PADDED_REFERENCES, JSON_ESCAPES, PERCENT_ESCAPES, HEX_ESCAPES,
                     CODED_BLANK_IN_THE_VALUE, CODED_CHARACTER_ELSEWHERE):
            for text, value in rows:
                with self.subTest(text=text):
                    self.assert_masked(text, value)

    def test_blanks_other_than_a_space_do_not_hide_a_secret(self):
        for sp in SPACES:
            for text, value in (
                (f'Authorization:{sp}Api-Key{sp}{WORD}', WORD),
                (f'Authorization:{sp}Token{sp}{WORD}', WORD),
                (f'Authorization{sp}:{sp}ApiKey{sp}{WORD}', WORD),
                (f'mysql --password{sp}{WORD}', WORD),
                (f'gh auth login --with-token{sp}{WORD}', WORD),
                (f'setx DB_PASSWORD{sp}{WORD}', WORD),
                (f'setx{sp}/M{sp}DB_PASSWORD{sp}{WORD}', WORD),
                (f'set -x API_KEY{sp}{WORD}', WORD),
                (f'Private-Lines:{sp}1\n{PEM_BODY}', PEM_BODY[10:30]),
                (f'-----BEGIN{sp}PRIVATE{sp}KEY-----\n{PEM_BODY}\n-----END{sp}PRIVATE{sp}KEY-----',
                 PEM_BODY[10:30]),
                (f'<password{sp}name="db">{WORD}</password>', WORD),
            ):
                with self.subTest(sp=hex(ord(sp)), text=text):
                    self.assert_masked(text, value)

    def test_basic_auth_in_hidden_forms_is_masked_whole(self):
        slashed = base64.b64encode(b'demo:s3c?>~~').decode('ascii')
        self.assertTrue({'/', '+'} <= set(slashed))
        for credential in (
            BASIC,
            *(BASIC[:6] + ch + BASIC[6:] for ch in ('\u200b', '\u200c', '\u00ad', '\ufeff')),
            f'{BASIC[:6]}&#{ord(BASIC[6])};{BASIC[7:]}',
            slashed.replace('+', r'\+').replace('/', r'\/'),
        ):
            with self.subTest(credential=credential):
                self.assertEqual(redact('Authorization: Basic ' + credential, self.state),
                                 ('Authorization: [REDACTED]', 1))
        self.assertEqual(redact(f'Authorization: Basic\u200b {BASIC}', self.state),
                         ('Authorization: [REDACTED]', 1))
        groq = 'gsk_' + 'A1' * 26
        self.assertEqual(redact(f'{groq} Authorization: Basic {BASIC[:6]}\u200b{BASIC[6:]}', self.state),
                         ('[REDACTED] Authorization: [REDACTED]', 2))

    def test_the_mask_covers_the_whole_written_token(self):
        for value in (GHP, SK):
            for name, text in hidden_forms(value):
                with self.subTest(form=name, value=value[:4]):
                    result = redact('önce ' + text + ' sonra', self.state)
                    self.assertEqual(result, ('önce [REDACTED] sonra', 1))
        self.assertEqual(redact('prefix ghp\\u005fZz9Yy8Xx7Ww6Vv5Uu4Tt3Ss2Rr1Q suffix', self.state),
                         ('prefix [REDACTED] suffix', 1))

    def test_format_characters_keep_the_text_around_the_secret(self):
        cases = [('Before (sk-' + ch + 'A' * 40 + ') after.', 'Before ([REDACTED]) after.', 1)
                 for ch in ('\u200b', '\u200c', '\u200d', '\u2060', '\ufeff', '\u200e', '\u202e', '\u2066')]
        cases += [
            ('\u200b'.join(KEY), '[REDACTED]', 1),
            ('Before\u200b (' + KEY + ') after\u2060.', 'Before\u200b ([REDACTED]) after\u2060.', 1),
            ('x\u200b' + KEY, 'x\u200b[REDACTED]', 1),
            ('hf_' + 'A' * 34 + '\u2060B', '[REDACTED]\u2060B', 1),
            ('sk-' + 'A' * 25 + '\u200b' + 'B' * 25, '[REDACTED]', 1),
            ('x\u200b' + KEY + ' / sk-\u2060' + 'B' * 40, 'x\u200b[REDACTED] / [REDACTED]', 2),
            ('xsk-' + 'A' * 40 + ' ordinary\u200btext', 'xsk-' + 'A' * 40 + ' ordinary\u200btext', 0),
        ]
        for value, expected, count in cases:
            with self.subTest(value=value):
                self.assertEqual(redact(value, self.state), (expected, count))
                self.assertEqual(redact(expected, self.state), (expected, 0))

    def test_a_value_that_holds_a_reference_is_hidden_whole(self):
        labels = ('pass\u200bword', 'API\\_KEY', unicodedata.normalize('NFD', 'şifre'), 'api\u200b-key', 'password')
        texts = [f'{label}="Qw7rT2{reference}Zx9kLm4Pv8"' for label in labels
                 for reference in ('&lt;', '&nbsp;', '&quot;', '&zwnj;', '&NewLine;')]
        texts += ['api\\_key="Qw7r%20T2&lt;Zx9kLm"', 'password&#61;Qw7r%2CT2&nbsp;x  api%5Fkey%3DZx9kLm4Pv8Tt']
        for text in texts:
            with self.subTest(text=text):
                result = redact(text, self.state)[0]
                self.assertNotIn('Qw7r', result)
                self.assertNotIn('Zx9kLm', result)

    def test_a_coded_label_or_tag_hides_the_value_below_a_blank_line(self):
        # Every reading covers the whole text: one paragraph at a time is faster and loses each of these.
        far = 'Düz bir paragraf.\n\n' * 5
        for text in ('şifre%3D\n\nQw7rT2Zx9kLm4Pv8', 'parola\\u003d\r\n \r\nQw7rT2Zx9kLm4Pv8',
                     '&lt;password&gt;\n\nQw7rT2Zx9kLm4Pv8\n\n&lt;/password&gt;'):
            with self.subTest(text=text):
                out, _ = redact(far + text + '\n\n' + far, self.state)
                self.assertNotIn('Qw7r', out)
                self.assertEqual((out.count(far), out.startswith(far)), (2, True))

    def test_ordinary_text_with_the_same_characters_stays_text(self):
        spaced = [text for sp in SPACES for text in (
            f'mysql --password-file{sp}/etc/db.pass', f'setx DB_PASSWORD{sp}komutunu kullan',
            f'Private-Lines:{sp}abc', f'Fiyat:{sp}100{sp}TL')]
        for text in (*STAYS_TEXT, *spaced):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                self.assertIsNone(secret_field({'text': text}, self.state, ''))
                _safe(self.store, {'statement': text})

    def test_many_blanks_after_a_key_header_stay_fast(self):
        text = '-----BEGIN' + ' ' * 40000 + 'x'
        started = time.perf_counter()
        self.assertEqual(redact(text, self.state), (text, 0))
        self.assertLess(time.perf_counter() - started, 10)  # it took minutes

    def test_a_custom_literal_is_found_in_its_hidden_forms(self):
        self.custom_literals('kurum_gizli.degeri\nmy-\u200bsecret\nMavi%20Kuş99\n')
        for text in ('kurum\\_gizli\\.degeri', 'kurum&#95;gizli&#46;degeri', mid('kurum_gizli.degeri', '\ufe0f')):
            with self.subTest(text=text):
                self.assertEqual(redact('x ' + text + ' y', self.state), ('x [REDACTED] y', 1))
        for text in ('my-secret', 'my-\u200bsecret', 'my-\u2060secret'):
            with self.subTest(text=ascii(text)):
                self.assertEqual(redact('Before\u200b (' + text + ') after\u2060.', self.state),
                                 ('Before\u200b ([REDACTED]) after\u2060.', 1))
                with self.assertRaisesRegex(ValueError, '^advisor_sensitive_input$'):
                    _safe(self.store, {'statement': text})
        self.assertNotIn('Kuş99', redact('Mavi Kuş99\n\nmerhaba&nbsp;dünya', self.state)[0])

    def test_a_custom_literal_that_shrinks_too_far_keeps_its_exact_match_only(self):
        # Below four characters, or equal to the mask itself, once the hidden characters are gone.
        clean = 'Bu not tamamen zararsiz bir metin; anahtar yok.'
        for literal, untouched in (
            ('\ufeff\ufeff\ufeffa', clean), ('\ufeff' * 4, clean), ('\u200bab\u200b', clean), ('a\u2060bc', clean),
            ('a\\_b', 'a_b ve __x ve KzQ kelimeleri'), ('a\\_b', 'snake a\\-b'),
            ('&#95;&#95;x', 'a_b ve __x ve KzQ kelimeleri'), ('Kz\u034fQ', 'a_b ve __x ve KzQ kelimeleri'),
            ('[RE\u200bDACTED]', 'Already [REDACTED].'),
            ('prefix[RE\u200bDACTED]suffix', 'Already prefix[REDACTED]suffix.'),
            ('RE\u200bDA', '[REDACTED]'), ('RE\u200bDA', 'ordinary REDA text'),
        ):
            with self.subTest(literal=ascii(literal), untouched=untouched):
                self.custom_literals(literal + '\n')
                self.assertEqual(redact('değer ' + literal + ' burada', self.state), ('değer [REDACTED] burada', 1))
                self.assertEqual(redact(literal, self.state), ('[REDACTED]', 1))
                self.assertEqual(redact(untouched, self.state), (untouched, 0))
                self.assertIsNone(_safe(self.store, {'statement': untouched}))

    def test_the_write_filter_stores_no_hidden_token(self):
        save(self.vault, {'secret_filter': True})
        lines = [text for value in TOKENS for _, text in hidden_forms(value)]
        lines += ['Before (sk-\u200b' + 'A' * 40 + ') after.']
        result = self.engine.note_create('notes/servis.md', 'Servis notu\n\n' + '\n'.join(lines) + '\n')
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        for value in (*TOKENS, KEY):
            self.assertNotIn(value[-10:], stored)
        self.assertIn('Servis notu', stored)
        self.assertIn('Before ([REDACTED]) after.', stored)
        self.assertGreaterEqual(result['redacted'], len(lines))

    def test_the_cli_refuses_hidden_tokens_from_outside_the_vault(self):
        env = inherited_env(**isolated_env(self.root / 'home'), BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1')
        outside = self.root / 'elsewhere'
        outside.mkdir()
        args = ['--vault', self.vault, '--state', self.state, '--json', 'note-create']
        forms = {'escape': markdown_escaped(GHP), 'joiner': mid(SK, '\u034f'),
                 'braille': mid(GHP, '\u2800'), 'entity': entity_encoded(SK),
                 'tilde': markdown_escaped(AZURE), 'blank': 'Şifre:&#32;' + PW}
        for name, text in forms.items():
            with self.subTest(form=name):
                payload = {'source': f'notes/{name}.md', 'text': 'Token notu\n\n' + text + '\n'}
                run = run_python if name == 'escape' else run_here
                done = run(ROOT / 'scripts/beyin_v3.py', args, outside, env, payload)
                self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(b'secret', done.stderr)
                self.assertFalse((self.vault / 'notes' / f'{name}.md').exists())

    def test_the_installed_cli_masks_hidden_keys_and_keeps_base64(self):
        env = inherited_env(**isolated_env(self.root / 'home'))
        save(self.vault, {'secret_filter': True})
        installed = install(self.vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        for number, (value, expected) in enumerate((
            ('sk-\u200b' + 'A' * 40, '[REDACTED]'), ('x\u200b' + KEY, 'x\u200b[REDACTED]'),
            ('hf_' + 'A' * 34 + '\u2060B', '[REDACTED]\u2060B'), (ENCODED, ENCODED),
        )):
            with self.subTest(number=number):
                run = run_here if number else run_python
                done = run(self.vault / 'beyin.py', ['note-create', '--json'], self.vault, env,
                           {'source': f'notes/cli-{number}.md', 'text': value})
                self.assertEqual(done.returncode, 0, done.stderr)
                result = json.loads(done.stdout)
                self.assertEqual(result['redacted'], int(value != expected))
                stored = (self.vault / result['source']).read_text(encoding='utf-8')
                self.assertIn(expected, stored)
                self.assertNotIn('A' * 20, stored)


if __name__ == '__main__':
    unittest.main()
