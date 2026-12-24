"""#1530: a bare "token" label that names a word is not a credential.

The secret filter read the value of a bare token label as a secret, so a note
that counts its tokens in prose ("dosya yaklaşık 5,2 bin token: özetlemeden
sonra") or that quotes a Python error message ("is not a single token:
{token_ids}") could not be edited at all: every note-edit of that note was
refused. A bare token label with a colon masks its value only when the value
does not read as a word; an assignment, a prefixed name, another secret name
and a value that looks like a credential keep the current masking.
"""
from pathlib import Path
import json
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_preferences import save
from beyin_v3_secrets import redact, secret_field
from beyin_v3_sync import SyncEngine


# The two examples of the issue and their English twin: the value reads as a
# word or as a placeholder, not as a credential.
PROSE = (
    'Not: dosya yaklaşık 5,2 bin token: özetlemeden sonra sonu kesilir.',
    'Kod: raise ValueError(f"{label!r} is not a single token: {token_ids}")',
    'Not: the file holds about 5,2k token: summary after trimming.',
    'Not: dosya yaklaşık 5,2 bin token sonra sonu kesilir.',
)

# A value that looks like a credential, an explicit assignment, a prefixed
# name and the Turkish possessive keep the current masking.
CREDENTIALS = (
    ('token=abcdefgh,mode=fast', 'abcdefgh'),
    ('token: Xy7kL9amN2pQ4zR8', 'Xy7kL9amN2pQ4zR8'),
    ('token: ghp_' + 'a' * 36, 'ghp_' + 'a' * 36),
    ('GITHUB_TOKEN=Xy7kL9amN2pQ4zR18', 'Xy7kL9amN2pQ4zR18'),
    ('access_token: Xy7kL9amN2pQ4zR18', 'Xy7kL9amN2pQ4zR18'),
    ("token'ı: Xy7kL9amN2pQ4zR18", 'Xy7kL9amN2pQ4zR18'),
    ('{"token": "synthetic_token_val_123"}', 'synthetic_token_val_123'),
    ('token := Xy7kL9amN2pQ4zR18', 'Xy7kL9amN2pQ4zR18'),
)

# A token count with Turkish thousands dots is everyday content of a usage note or a receipt.
COUNTS = (
    'Kullanım raporu çıktı. Toplam token: 12.500.000, maliyet 4 dolar', 'Toplam token: 125.000',
    'Token: 1.250.000.', 'Token: ~1.250.000 (giriş)', "Token: 1.250.000'e ulaştı", 'Token: 1.250.000’e ulaştı',
    '**Toplam token:** 12.500.000', '- `token`: 12.500.000', '{"token": "12.500.000"}',
)
# A run of digits may be a code, and another name or another shape is no count.
NO_COUNTS = (
    'Token: 12500000', 'input_token: 12.500.000', 'access_token: 12.500.000', 'token=12.500.000',
    'Şifre: 12.500.000', '**Şifre:** 12.500.000', 'Token: 1.250.abc4', 'Token: 12.500.0001',
    'Token: 12.500.000-Kx7mQ2v', '**Token:** 12.500.000Kx7mQ2v', "Token: 12.500.000'Kx7mQ2v",
)


class SecretTokenLabelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='beyin-secret-token-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.state = root / 'state'

    def test_a_bare_token_label_that_names_a_word_stays_text(self):
        for text in PROSE:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_a_dotted_token_count_stays_text(self):
        for text in COUNTS:
            for preserve in (False, True):
                with self.subTest(text=text, preserve=preserve):
                    self.assertEqual(redact(text, self.state, preserve_status=preserve), (text, 0))
            # The outside check reads the JSON form too, where the next line is glued to the count.
            with self.subTest(text=text, form='request'):
                self.assertIsNone(secret_field({'text': text + '\nSüre: 4 dk\n'}, self.state, ''))
        for text in NO_COUNTS:
            with self.subTest(text=text):
                shown, count = redact(text, self.state)
                self.assertEqual(count, 1)
                self.assertFalse(any(map(str.isdigit, shown)), shown)
        text = json.dumps('Token: 12.500.000\nAPI_KEY=Kx7mQ2vLp9')
        self.assertNotIn('Kx7mQ2vLp9', redact(text, self.state)[0])

    def test_a_credential_shaped_value_and_an_assignment_keep_masking(self):
        for text, secret in CREDENTIALS:
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1, filtered)
                self.assertNotIn(secret, filtered)

    def test_only_the_bare_label_with_a_short_one_case_word_is_exempt(self):
        # A long lowercase run (a 16-letter app password, a hex digest without a
        # digit), a mixed-case word and another secret name keep the masking.
        for text, secret in (('token: qwertyuiasdfghjk', 'qwertyuiasdfghjk'),
                             ('token: deadbeefcafebabedeadbeefcafebabe', 'deadbeefcafebabe'),
                             ('token: XyzAbcDefGhiJklMno', 'XyzAbcDefGhiJklMno'),
                             ('access_token: abcdefghijklmn', 'abcdefghijklmn')):
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1, filtered)
                self.assertNotIn(secret, filtered)

    def test_a_short_value_with_a_digit_or_mixed_case_keeps_masking(self):
        # Under the 16-letter bound, a digit or mixed case alone still marks a credential:
        # each gate of _reads_as_prose must hold on its own.
        for text, secret in (('token: abc123def456', 'abc123def456'),
                             ('token: deadbeef0123', 'deadbeef0123'),
                             ('token: XyzAbcDefGhi', 'XyzAbcDefGhi'),
                             ('Token: aBcDeFgHiJ', 'aBcDeFgHiJ')):
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1, filtered)
                self.assertNotIn(secret, filtered)

    def test_the_exemption_holds_on_every_redaction_path(self):
        # A format character sends the text through the normalized path, and
        # note writes redact with preserve_status; both must keep the word.
        text = 'Not: dosya yaklaşık 5,2 bin token: özetlemeden sonra kesilir.'
        for variant, preserve in ((text, True), (text.replace('Not:', 'N\u200bot:'), False)):
            with self.subTest(variant=variant, preserve=preserve):
                self.assertEqual(redact(variant, self.state, preserve_status=preserve), (variant, 0))

    def test_a_note_with_a_word_is_editable_and_a_note_with_a_key_is_not(self):
        save(self.vault, {'secret_filter': True})
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        prose = 'notes/prose.md'
        engine.note_create(prose, 'Not: dosya yaklaşık 5,2 bin token: özetlemeden sonra\nilk\n')
        request = {'source': prose,
                   'expected_sha256': engine.note_read(prose)['sha256'],
                   'edits': [{'old': 'ilk', 'new': 'son'}]}
        result = engine.note_edit(request)
        self.assertEqual(result['status'], 'written')
        self.assertIn('son', (self.vault / prose).read_text(encoding='utf-8'))

        keyed = 'notes/keyed.md'
        key = 'ghp_' + 'a' * 36
        path = self.vault / keyed
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('Not: token: ' + key + '\nilk\n', encoding='utf-8')
        before = path.read_bytes()
        request = {'source': keyed,
                   'expected_sha256': engine.note_read(keyed)['sha256'],
                   'edits': [{'old': 'ilk', 'new': 'son'}]}
        with self.assertRaises(ValueError) as cm:
            engine.note_edit(request)
        self.assertIn('secret_filter rejected', str(cm.exception))
        self.assertEqual((self.vault / keyed).read_bytes(), before)


if __name__ == '__main__': unittest.main()
