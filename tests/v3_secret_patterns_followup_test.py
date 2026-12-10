"""Secret rules: a Telegram bot token in a Bot API URL, a private key after a label, setx scan time.

All fixtures are synthetic. Every case goes through redact() (the detector the write filter,
the outside-cwd refusal, the learning ledger, the session goal and the Jev send gate share),
through secret_field() and Jev's send gate, and the key cases through note_create with the
write filter on.
"""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_jev as advisor
from beyin_v3_preferences import save
from beyin_v3_secrets import redact, secret_field
from beyin_v3_sync import SyncEngine

# 35 characters after the colon, as in a real bot token. Built in two parts so the
# synthetic value does not read as a token in the source.
TG_SECRET = 'AAF' + 'q7Zr2LxN9vKpT4mWc8YsBd1HgJ5eUo3i'
TG_TOKEN = '7012345678:' + TG_SECRET
TG_FORMS = (
    'curl -s https://api.telegram.org/bot' + TG_TOKEN + '/getMe',
    'INFO httpx: HTTP Request: POST https://api.telegram.org/bot' + TG_TOKEN
    + '/getUpdates "HTTP/1.1 200 OK"',
    'requests.exceptions.HTTPError: 401 Client Error: Unauthorized for url: '
    'https://api.telegram.org/bot' + TG_TOKEN + '/sendMessage',
    'https://api.telegram.org/file/bot' + TG_TOKEN + '/photos/file_1.jpg',
    'https://api.telegram.org/bot' + TG_TOKEN + '/setWebhook?url=https://example.org/hook',
    # A colon copied percent-encoded from a browser address bar.
    'https://api.telegram.org/bot7012345678%3A' + TG_SECRET + '/getMe',
    'https://example.org/hook?token=7012345678%3a' + TG_SECRET + '&chat=1',
)

B1 = 'MIIEowIBAAKCAQEAuSyntheticBodyLineOneAbCdEfGhIjKlMnOpQrStUvWxYz0123'
B2 = 'SyntheticBodyLineTwoQrStUvWxYz0123456789AbCdEfGhIjKlMnOpQrStUvWx'


def pem(kind='RSA PRIVATE KEY'):
    return f'-----BEGIN {kind}-----\n{B1}\n{B2}\n-----END {kind}-----'


def pgp():
    return ('-----BEGIN PGP PRIVATE KEY BLOCK-----\nVersion: GnuPG v2\n\n' + B1 + '\n' + B2
            + '\n=Ab3D\n-----END PGP PRIVATE KEY BLOCK-----')


# (text, text around the key that stays readable)
LABELED_KEYS = (
    ('private_key: ' + pem(), None),
    ('SSH_PRIVATE_KEY=' + pem('OPENSSH PRIVATE KEY'), None),
    ('Sunucu erişimi\n\nPrivate key:\n' + pem(), 'Sunucu erişimi'),
    ('Deploy anahtarı şifre: ' + pem(), 'Deploy anahtarı'),
    ('deploy:\n  private_key: ' + pem('EC PRIVATE KEY'), 'deploy:'),
    ('export DEPLOY_PRIVATE_KEY=' + pem('PRIVATE KEY') + '\nnpm start', 'npm start'),
    ('gpg_private_key: ' + pgp(), None),
    ('Parolam: ' + pem('ENCRYPTED PRIVATE KEY') + '\nsonra devam', 'sonra devam'),
    (json.dumps({'type': 'service_account', 'private_key': pem('PRIVATE KEY') + '\n',
                 'client_email': 'bot@example.iam.gserviceaccount.com'}), 'client_email'),
)


class SecretPatternsFollowupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)

    def tearDown(self):
        self.tmp.cleanup()

    def assert_secret(self, text, leaked):
        result, count = redact(text, self.state)
        self.assertGreaterEqual(count, 1, text)
        for part in leaked:
            self.assertNotIn(part, result)
        self.assertEqual(secret_field({'text': text}, self.state, ''), 'text')
        with self.assertRaises(ValueError):
            advisor._safe(self.store, {'statement': text})
        return result

    def assert_text(self, text):
        self.assertEqual(redact(text, self.state), (text, 0))
        self.assertIsNone(secret_field({'text': text}, self.state, ''))
        advisor._safe(self.store, {'statement': text})

    def test_telegram_bot_token_in_a_bot_api_url_is_masked(self):
        for text in TG_FORMS:
            for form in (text, json.dumps({'log': text})):
                with self.subTest(text=form):
                    result = self.assert_secret(form, (TG_SECRET,))
                    self.assertIn('telegram.org/' if 'telegram' in form else 'example.org/', result)

    def test_telegram_url_is_masked_by_the_write_filter(self):
        save(self.vault, {'secret_filter': True})
        result = SyncEngine(self.vault, self.state).note_create(
            'notes/hermes.md', 'Hermes kurulum notu:\n\n' + TG_FORMS[1] + '\n')
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        self.assertNotIn(TG_SECRET, stored)
        self.assertIn('https://api.telegram.org/', stored)
        self.assertIn('/getUpdates "HTTP/1.1 200 OK"', stored)

    def test_text_near_the_telegram_shape_stays_text(self):
        for text in ('bot12345:Abc ve saat 12:30', 'robot 7012345678:Abc',
                     'https://api.telegram.org/bot<TOKEN>/getMe',
                     'https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/getMe',
                     'abot7012345678:' + TG_SECRET[:20],
                     'id 17012345678%3Aabc'):
            with self.subTest(text=text):
                self.assert_text(text)

    def test_a_private_key_after_a_label_is_masked_whole(self):
        for text, kept in LABELED_KEYS:
            for form in (text, json.dumps({'note': text})):
                with self.subTest(text=form[:60]):
                    result = self.assert_secret(form, (B1, B2, 'PRIVATE KEY', 'END ', 'Ab3D'))
                    if kept and form is text:
                        self.assertIn(kept, result)

    def test_a_labeled_private_key_is_not_stored_by_the_write_filter(self):
        save(self.vault, {'secret_filter': True})
        engine = SyncEngine(self.vault, self.state)
        for index, (text, kept) in enumerate(LABELED_KEYS):
            with self.subTest(text=text[:60]):
                result = engine.note_create(f'notes/anahtar-{index}.md', text + '\n')
                stored = (self.vault / result['source']).read_text(encoding='utf-8')
                self.assertGreaterEqual(result['redacted'], 1)
                self.assertNotIn(B1, stored)
                self.assertNotIn(B2, stored)
                if kept:
                    self.assertIn(kept, stored)

    def test_set_environment_variable_chain_is_scanned_in_linear_time(self):
        # A long run with no space and no digit used to start a new scan to the end of the run
        # at every repetition. Linear text of this size takes a small fraction of a second.
        units = ('SetEnvironmentVariable("TOKEN",', "SetEnvironmentVariable('TOKEN',",
                 'SetEnvironmentVariable("TOKEN",`', 'SetEnvironmentVariable("TOKEN","')
        for unit in units:
            text = (unit * (400_000 // len(unit) + 1))[:400_000]
            with self.subTest(unit=unit):
                started = time.perf_counter()
                redact(text, self.state)
                self.assertLess(time.perf_counter() - started, 3.0)

    def test_set_environment_variable_values_still_mask(self):
        for text, secret in (
                ('[Environment]::SetEnvironmentVariable("API_KEY", `$Xy7kL9am2, "User")', 'Xy7kL9am2'),
                ('[Environment]::SetEnvironmentVariable("API_KEY",`Xy7kL9amN2pQ`,"User")', 'Xy7kL9amN2pQ'),
                ('setx API_KEY `Xy7kL9amN2pQ`', 'Xy7kL9amN2pQ'),
                ('setx API_KEY `Xy7kLamNpQzR`Q4', 'Xy7kLamNpQzR')):
            with self.subTest(text=text):
                self.assert_secret(text, (secret,))


if __name__ == '__main__':
    unittest.main()
