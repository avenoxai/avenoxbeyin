"""Secrets hidden by characters a reader never sees.

A token written with Markdown escapes (ghp\\_..., sk\\-proj...), with a default-ignorable
character inside it (U+034F COMBINING GRAPHEME JOINER, U+FE0F VARIATION SELECTOR-16,
U+3164 HANGUL FILLER, a tag character) or a blank Braille cell (U+2800), or with a numeric
HTML entity for its punctuation (&#95;) renders and copies as the same token. So does a
label and value separated by a referenced blank (Şifre:&#32;, password:&#160;). It must be
masked by the write filter, refused by the outside-the-vault check and refused by Jev's
send gate, exactly as the plain token is. The mask covers the whole written form, and
ordinary text that uses the same characters (snake\\_case in prose, an emoji with VS16,
&#38; in a title) stays text. All values are synthetic.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
sys.path.insert(0, str(ROOT / 'tests'))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_jev as advisor  # noqa: E402
from beyin_v3_preferences import save  # noqa: E402
from beyin_v3_secrets import redact, secret_field  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

GHP = 'ghp_' + 'Q7xK2mN9pL4vR8tZ1wY6sB3dF5hJ0cA2eG4i'
SK = 'sk-proj-' + 'Ab3Cd5Ef7Gh9Ij1Kl3Mn5Op7Qr9St1Uv3Wx5Yz7Ab3Cd5Ef'
PAT = 'github_pat_' + '11ABCDEFG0' + 'a1B2c3D4e5' * 8 + 'Xy'
SLACK = 'xoxb-' + '1234567890-1234567890-' + 'abcdefghijABCDEFGHIJ1234'
STRIPE = 'sk_live_' + 'Zq9Wm2Lp7Rt4Kx8Vb3Nc6Hd'
AKIA = 'AKIA' + 'QW7ERT9YUI2OPAS4'
# '~' is token punctuation: Azure AD client secrets (..8Q~..) and OpenShift sha256~ tokens.
AZURE = 'abc8Q~' + 'Ab3Cd5Ef7Gh9Ij1Kl3Mn5Op7Qr9St1U'
OPENSHIFT = 'sha256~' + 'Ab3Cd5Ef7Gh9Ij1Kl3Mn5Op7Qr9St1Uv3Wx5Yz7Ab3C'
PW = 'Xy7kL9amN2pQ4zR8'
TOKENS = (GHP, SK, PAT, SLACK, STRIPE, AKIA, AZURE, OPENSHIFT)
ASSIGNMENTS = (('API_KEY=' + PW, PW), ('db.password = ' + PW, PW), ('Şifre: ' + PW, PW),
               ('password: ' + PW, PW))
# Numeric references for the blank between a label and its value. A space, tab or
# no-break space renders as itself; a line break reference renders as a blank.
BLANK_REFERENCES = ('&#32;', '&#x20;', '&#160;', '&#xA0;', '&#9;', '&#8199;', '&#10;', '&#13;&#10;')

# Characters that render as nothing (or as a blank) and are not Unicode category Cf.
INVISIBLE = ('\u034f', '\ufe0f', '\ufe00', '\u2800', '\u3164', '\u115f', '\u17b4', '\u180b',
             '\uffa0', '\U000e0100', '\U000e0041')


def tail(value):
    return value[-10:]


def mid(value, ch):
    return value[:len(value) // 2] + ch + value[len(value) // 2:]


def markdown_escaped(text):
    # What an HTML-to-Markdown escaper and a careful writer produce; it renders unchanged.
    # Pandoc's Markdown writer also escapes '~' (strikeout and subscript are on by default).
    return text.replace('_', '\\_').replace('-', '\\-').replace('.', '\\.').replace('~', '\\~')


def entity_encoded(text, *, hexadecimal=False):
    table = {c: (f'&#x{ord(c):x};' if hexadecimal else f'&#{ord(c)};') for c in '_-.~'}
    return ''.join(table.get(c, c) for c in text)


def all_punctuation_escaped(text):
    # A Markdown escape is valid before any ASCII punctuation; a JSON encoder escapes '/'.
    return ''.join('\\' + c if c in '_-.~:/+=' else c for c in text)


def escape_between_references(text):
    # Each escaped punctuation character sits between two numeric references, so neither
    # neighbour of the backslash is a token character before the references are read.
    # assert_secret also checks the doubled backslash of the JSON form.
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
)
PEM_BODY = 'MIIEowIBAAKCAQEAq7xK2mN9pL4vR8tZ1wY6sB3dF5hJ0cA2eG4iQ7xK2mN9pL4vR8tZ'
PEM = ('-----BEGIN RSA PRIVATE KEY-----\n' + PEM_BODY + '\n' + PEM_BODY[::-1]
       + '\n-----END RSA PRIVATE KEY-----')


class InvisibleNormalizationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)

    def tearDown(self):
        self.tmp.cleanup()

    def assert_secret(self, text, value):
        for form in (text, 'Servis notu: ' + text + ' (deneme)',
                     json.dumps({'note': text}, ensure_ascii=False)):
            with self.subTest(text=form):
                result, count = redact(form, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(tail(value), result)
                self.assertEqual(secret_field({'text': form}, self.state, ''), 'text')
                with self.assertRaises(ValueError):
                    advisor._safe(self.store, {'statement': form})

    def test_provider_tokens_in_hidden_forms_are_secrets(self):
        for value in TOKENS:
            for _, text in hidden_forms(value):
                self.assert_secret(text, value)

    def test_assignments_in_hidden_forms_are_secrets(self):
        for line, value in ASSIGNMENTS:
            for _, text in hidden_forms(line):
                self.assert_secret(text, value)

    def test_a_referenced_blank_between_label_and_value_is_read(self):
        for label in ('Şifre:', 'password:', 'API_KEY=', 'token:', 'db.password ='):
            for ref in BLANK_REFERENCES:
                with self.subTest(label=label, ref=ref):
                    self.assert_secret(label + ref + PW, PW)
        result = redact('Not: password:&#10;' + PW + '\nsonraki satır', self.state)
        self.assertEqual(result, ('Not: [REDACTED]\nsonraki satır', 1))

    def test_escaped_url_and_bot_token_punctuation_is_read(self):
        # A colon, slash, plus or equals sign can be escaped too; PHP and some loggers write
        # every '/' in a JSON string as '\\/' (assert_secret also checks the JSON form).
        telegram = '123456789:AA' + 'Q7xK2mN9pL4vR8tZ1wY6sB3dF5hJ0cA2e'
        webhook = 'https://hooks.slack.com/services/' + 'T0A1B2C3D/B4E5F6G7H/' + 'Zq9Wm2Lp7Rt4Kx8Vb3Nc6Hd'
        for text, value in ((telegram.replace(':', '\\:'), telegram),
                            (webhook.replace('/', '\\/'), webhook),
                            ('AWS_SECRET_ACCESS_KEY\\=' + PW, PW)):
            with self.subTest(text=text):
                self.assert_secret(text, value)

    def test_an_escaped_private_key_block_is_a_secret(self):
        for text in (markdown_escaped(PEM), entity_encoded(PEM), PEM.replace('\n', '\u034f\n')):
            with self.subTest(text=text[:20]):
                result, count = redact('Anahtar:\n' + text + '\nson', self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(PEM_BODY[20:40], result)
                self.assertIn('son', result)
                self.assertEqual(secret_field({'text': text}, self.state, ''), 'text')
                with self.assertRaises(ValueError):
                    advisor._safe(self.store, {'statement': text})

    def test_the_mask_covers_the_whole_written_token(self):
        for value in (GHP, SK):
            for name, text in hidden_forms(value):
                with self.subTest(form=name, value=value[:4]):
                    result = redact('önce ' + text + ' sonra', self.state)
                    self.assertEqual(result, ('önce [REDACTED] sonra', 1))

    def test_ordinary_text_with_the_same_characters_stays_text(self):
        for text in STAYS_TEXT:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                self.assertIsNone(secret_field({'text': text}, self.state, ''))
                advisor._safe(self.store, {'statement': text})

    def test_a_short_literal_does_not_grow_through_normalization(self):
        # A custom literal that normalizes below four characters keeps its exact match.
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'secret-patterns.txt').write_text('a\\_b\n&#95;&#95;x\nKz\u034fQ\n', encoding='utf-8')
        for text in ('a_b ve __x ve KzQ kelimeleri', 'snake a\\-b'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))
        self.assertEqual(redact('değer a\\_b burada', self.state), ('değer [REDACTED] burada', 1))

    def test_a_custom_literal_is_found_in_its_hidden_forms(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'secret-patterns.txt').write_text('kurum_gizli.degeri\n', encoding='utf-8')
        for text in ('kurum\\_gizli\\.degeri', 'kurum&#95;gizli&#46;degeri', mid('kurum_gizli.degeri', '\ufe0f')):
            with self.subTest(text=text):
                result, count = redact('x ' + text + ' y', self.state)
                self.assertEqual((result, count), ('x [REDACTED] y', 1))

    def test_the_write_filter_stores_no_hidden_token(self):
        save(self.vault, {'secret_filter': True})
        engine = SyncEngine(self.vault, self.state)
        lines = [text for value in TOKENS for _, text in hidden_forms(value)]
        result = engine.note_create('notes/servis.md', 'Servis notu\n\n' + '\n'.join(lines) + '\n')
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        for value in TOKENS:
            self.assertNotIn(tail(value), stored)
        self.assertIn('Servis notu', stored)
        self.assertGreaterEqual(result['redacted'], len(lines))

    def test_the_cli_refuses_hidden_tokens_from_outside_the_vault(self):
        from v3_package_helpers import inherited_env, isolated_env
        env = inherited_env(**isolated_env(self.root / 'home'), BEYIN_V3_SKIP='1',
                            BEYIN_V3_INTERNAL='1')
        outside = self.root / 'elsewhere'
        outside.mkdir()
        cli = [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
               '--state', str(self.state), '--json', 'note-create']
        forms = {'escape': markdown_escaped(GHP), 'joiner': mid(SK, '\u034f'),
                 'braille': mid(GHP, '\u2800'), 'entity': entity_encoded(SK),
                 'tilde': markdown_escaped(AZURE), 'blank': 'Şifre:&#32;' + PW}
        for name, text in forms.items():
            with self.subTest(form=name):
                payload = {'source': f'notes/{name}.md', 'text': 'Token notu\n\n' + text + '\n'}
                done = subprocess.run(cli, cwd=outside, env=env, capture_output=True, timeout=300,
                                      input=json.dumps(payload, ensure_ascii=False).encode('utf-8'))
                self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertFalse((self.vault / 'notes' / f'{name}.md').exists())


if __name__ == '__main__':
    unittest.main()
