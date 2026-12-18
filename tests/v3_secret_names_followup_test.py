"""Secret names: Turkish key and token labels, and common credential spellings.

A value after "API anahtarı:", "Erişim anahtarı:", "Gizli anahtar:", "Token'ım:" or an
ODBC "Pwd=", "PGPASSWORD=", "MYSQL_PWD=", "SMTP_PASS=", "passphrase:" must be read the
same way as after "API key:" or "Password=": masked by the write filter, refused by the
outside-the-vault check and refused by Jev's send gate. Ordinary text that shares a word
with these names (Anahtar kelime, PWD=/path, a public key label) stays text.
All values are synthetic.
"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_jev as advisor  # noqa: E402
from beyin_v3_preferences import save  # noqa: E402
from beyin_v3_secrets import redact, secret_field  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

# An unprefixed 32-hex key, as many services issue, and a mixed password.
HEX = 'b81f3c0e9a4d4e27a6c5f1d2e3b4a59c'
PW = 'Xy7kL9amN2pQ4zR8'

TURKISH_KEY_LABELS = (
    'API anahtarı: {}', 'API anahtarım: {}', 'Erişim anahtarı: {}', 'Gizli anahtar: {}',
    "Token'ım: {}", 'Tokenim: {}', 'Hava durumu API ANAHTARI = {}', 'API_ANAHTARI={}',
    'api_anahtari={}', 'Özel anahtar: {}', 'ozel_anahtar: {}', 'erisim anahtariniz: {}',
    'ERİŞİM ANAHTARI: {}', 'GİZLİ ANAHTARIMIZ: {}', 'Erişim tokeni: {}', 'Bot token’ın: {}',
    'Servis API-anahtarın = {}', '<api_anahtari>{}</api_anahtari>',
)
CREDENTIAL_SPELLINGS = (
    'Server=db;Database=app;Uid=sa;Pwd={};',
    'Driver={{ODBC Driver 18}};Server=db; UID=sa; PWD={}; Encrypt=yes',
    'PGPASSWORD={} psql -h db -U app',
    'export PGPASSWORD="{}"',
    'MYSQL_PWD={}',
    'SMTP_PASS={}',
    'db_pass: {}',
    'passphrase: {}',
    'GPG_PASSPHRASE={}',
    'Ocp-Apim-Subscription-Key: {}',
    '<smtp_pass>{}</smtp_pass>',
)
STAYS_TEXT = (
    'Anahtar kelime: yapayzeka',
    'Anahtar kelimeler: yapay zeka, ajan, bellek2024',
    'Genel anahtar: ' + HEX,
    'Açık anahtar: ' + HEX,
    'PWD=/Users/ornek/Projects/uygulama2',
    'OLDPWD=/home/ornek/src/proje2024',
    'pwd: /home/ornek/proje2024',
    'Bypass: ' + PW,
    'Tokenin süresi: 3600 saniye',
    'API anahtarını kopyala: Ayarlar sayfası',
    'Gizli anahtarlar: ' + HEX,
)


class SecretNamesFollowupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)

    def tearDown(self):
        self.tmp.cleanup()

    def assert_secret(self, text, value):
        for form in (text, json.dumps({'note': text}, ensure_ascii=False), 'Servis notu\n' + text):
            with self.subTest(text=form):
                result, count = redact(form, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(value, result)
                self.assertEqual(secret_field({'text': form}, self.state, ''), 'text')
                with self.assertRaises(ValueError):
                    advisor._safe(self.store, {'statement': form})

    def test_turkish_key_and_token_labels_are_secret_names(self):
        for label in TURKISH_KEY_LABELS:
            for value in (HEX, PW):
                self.assert_secret(label.format(value), value)

    def test_common_credential_spellings_are_secret_names(self):
        for template in CREDENTIAL_SPELLINGS:
            self.assert_secret(template.format(PW), PW)

    def test_the_write_filter_stores_none_of_them(self):
        save(self.vault, {'secret_filter': True})
        engine = SyncEngine(self.vault, self.state)
        lines = [t.format(HEX) for t in TURKISH_KEY_LABELS + CREDENTIAL_SPELLINGS]
        result = engine.note_create('notes/servis.md', 'Servis notu\n\n' + '\n'.join(lines) + '\n')
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        self.assertNotIn(HEX, stored)
        self.assertIn('Servis notu', stored)
        self.assertGreaterEqual(result['redacted'], len(lines))

    def test_the_mask_covers_the_same_span_as_the_english_name(self):
        # The name and its value are one mask, as for API key: and Password=; the
        # rest of the line and of a connection string stays readable.
        self.assertEqual(redact('Hava API anahtarı: ' + HEX + ' (deneme)', self.state),
                         redact('Hava API key: ' + HEX + ' (deneme)', self.state))
        self.assertEqual(redact('Hava API anahtarı: ' + HEX + ' (deneme)', self.state),
                         ('Hava [REDACTED] (deneme)', 1))
        self.assertEqual(redact('Uid=sa;Pwd=' + PW + ';Encrypt=yes', self.state),
                         ('Uid=sa;[REDACTED];Encrypt=yes', 1))

    def test_words_that_share_a_name_stay_text(self):
        for text in STAYS_TEXT:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                self.assertIsNone(secret_field({'text': text}, self.state, ''))
                advisor._safe(self.store, {'statement': text})

    def test_status_lines_after_a_key_label_stay_text(self):
        for text in ('API anahtarı: yenilendi.', 'Erişim anahtarınız: sıfırlandı.', 'Tokenim: yenilendi.'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state, preserve_status=True), (text, 0))


if __name__ == '__main__':
    unittest.main()
