"""Everyday ways to write a login that the label rule read past.

The rule expects the separator right behind the label and one value behind it. A qualifier
between them ("Wi-Fi şifresi (misafir): V") and an Obsidian Dataview field ("şifre:: V") hid the
whole value: the note was written with it and Jev's check let it through. The same went for a
Google app password, which has blanks inside. One label for a user name and a password was worse:
the user name was masked, the password stayed and the result said one secret was redacted. PHP's
define() and SQL's CREATE USER have no separator at all. Only made-up values here.
"""
import json
from pathlib import Path
import sys
import tempfile
import time
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3 import MemoryStore
from beyin_v3_jev import _safe
from beyin_v3_preferences import save
from beyin_v3_secrets import redact, secret_field
from beyin_v3_sync import SyncEngine

V = 'Kx7mQ2vLp9'
MASK = '[REDACTED]'

QUALIFIED = (
    'Wi-Fi şifresi (misafir): {v}', 'Şifre (yeni): {v}', '**Şifre (panel):** {v}', '**Şifre (panel)**: {v}',
    '**Şifre** (panel): {v}', '- `api_key` (prod): {v}', 'API key (prod): {v}', 'Client Secret (değer) = {v}',
    'Şifre 2: {v}', 'Şifre #2: {v}', 'AWS Secret Access Key [None]: {v}', '"şifre (panel)": {v}',
    'Şifre (yeni): {v}, eskisi silindi', 'Şifre (yeni):\n{v}', 'şifre:: {v}', 'API key:: {v}', '**şifre**:: {v}',
    '- [ ] modem [şifre:: {v}', 'Şifre (panel):: {v}',
)
QUALIFIED_TEXT = (
    'Şifre (yeni): ' + MASK, 'Şifre (en az 8 karakter): kullanıcı belirler', 'Şifre (yeni): değiştirildi.',
    'Şifre (yeni): 24.12.2026 tarihinde değişti', "API key (prod): 2026-12-01'de yenilenecek",
    "Şifre (panel): 1Password'de duruyor", "Şifre (panel): Bitwarden'da, adı panel",
    'API key (docs): https://example.com/api-keys2', 'Token (GitHub): `GITHUB_TOKEN`', 'Şifre (panel): ${PANEL_PASS2}',
    'Token (toplam): 12.500.000', 'Token (giriş): 48213907', 'Token 1: 48213907', 'token (kısa): 1.250',
    'Şifre (yeni) ' + V, 'Şifreler (yeni): ' + V, 'API key count (prod): ' + V,
    # A place, a date range, numbers of a usage note and a model describe the field.
    'Private key (path): ~/.ssh/id_ed25519', 'Private key (konum): /etc/ssl/private/server1.key',
    'Private key (path): %USERPROFILE%\\.ssh\\id_rsa2', 'Şifre (dosya): C:\\Users\\ahmet\\kasa2026.kdbx',
    'Şifre (panel): [[hesaplar-2026]]', 'Şifre (panel): [kasa](notlar/kasa-2026.md)',
    'API key (endpoint): api.openai.com/v1', 'API key (nerede): config/prod2.yaml',
    'Şifre (geçerlilik): 01.01.2027-01.06.2027', 'Token (giriş/çıkış): 48.213/12.500',
    'Token (bağlam): 200.000-1.000.000', 'Token (toplam): ~12500000/ay', "Token (toplam): 48.213/12.500'e",
    'Token (model): claude-opus-4-8', 'API key (model): gpt-6.2-sol', 'Token (model): claude-haiku-4-5-20251001',
    # A type, an algorithm, a variable, a price, a quarter and a key that is already cut short.
    'Encryption key (algoritma): AES-256-GCM', 'Private key (tür): RSA-4096/PEM', 'Token (tür): OAuth2.0/Bearer',
    'API key (model): GPT-4o-mini', 'Token (model): GPT-5.5-Codex', 'API key (prod): sk-...9f3a',
    'Token (bağlam): 128K-200K', 'Token (fiyat): $15.00/milyon', 'API key (değişken): OPENAI_API_KEY_2',
    "Şifre (son değişim): 2026-Q4'te", 'Private key (konum): ${HOME}/.ssh/id_rsa2',
    'Signing key (alg): HS256/RS256', 'Private key (format): PKCS8/PEM', 'Token (toplam): 1.5M-2M/gün',
    'API key (prod): ****-9f3a', 'Şifre (kod): AES-256', 'API key (sürüm): v2.10.3',
    # Code: a call, a type and an index.
    'def create_token(user_id):\n    x509_cert = load(path)', 'def token(self): return2value',
    'apiKey :: ByteString32', 'Enter the token::\n\n    curl8080 --help', 'password[0] = form.password2',
)

APP = 'qxzv kwpt mbrd hjlf'
APP_PASSWORDS = (
    'Gmail uygulama şifresi: {v}', 'App password: {v}', '**Uygulama şifresi:** {v}', '**Uygulama şifresi**: `{v}`',
    '**Uygulama şifresi** (Gmail): {v}', 'SMTP_PASSWORD={v}', 'EMAIL_HOST_PASSWORD = "{v}"',
    '{{"smtp_password":"{v}","user":"ahmet"}}', 'Uygulama parolası (Gmail): {v} (n8n için)', 'Uygulama şifresi: {v}.',
    'Uygulama şifresi: {v} - n8n için', 'Uygulama şifresi:\n{v}\nHesap: ahmet', 'şifre:: {v}',
)
APP_TEXT = (
    'Şifre: eski olan daha uzun',
    'password: must have more than eight characters', 'password: must have more than\neight characters',
    'secret: this must stay safe', 'Şifre: eski olan yine aynı', 'Not: ' + APP, 'Şifre: ' + APP + ' abcd',
    'Şifre: qxzv kwpt mbrd', 'Şifre: qxzv  kwpt mbrd hjlf', 'Uygulama şifresi ' + APP,
)

LOGINS = (
    'Kullanıcı adı / şifre: ahmet@ornek.com / {v}', 'Kullanıcı adı / şifre: admin / {v}',
    'Kullanıcı adı ve şifre: ahmet.yilmaz {v}', 'username/password: administrator / {v}',
    '**Kullanıcı adı / şifre:** admin / {v}', '**Kullanıcı adı / şifre**: ahmet@ornek.com / {v}',
    '- Kullanıcı adı/Şifre: `ahmet@ornek.com` / {v}', 'KULLANICI ADI / ŞİFRE: admin / {v}',
    'E-posta adresi ve şifresi: ahmet@ornek.com ve {v}', 'Email & password: ahmet@ornek.com, {v}',
    'user/pass = root {v}', 'Hesap, parola: admin, {v}', 'Kullanıcı adı - şifre: administrator - {v}',
    'Kullanıcı adı / şifre (panel): admin / {v}', 'Kullanıcı adı / şifre:\nadmin / {v}\nPanel: ev',
    'Panel kuruldu. Kullanıcı adı / şifre: administrator / {v}, adres notta',
    # No blank between the two: only the labels `pass` and `pwd` left the password open here.
    'user/pass: admin/{v}', 'user/pass: admin:{v}', 'user/pwd: admin/{v}', 'kullanıcı adı/pass: ahmet/{v}',
    'mail/pass: ahmet@ornek.com:{v}', 'user/pass: domain/admin / {v}',
)
LOGIN_TEXT = (
    'kullanıcı adı ve şifre: ikisi de Bitwarden içinde duruyor', 'Kullanıcı adı ve şifre: ortak 1Password kasasında',
    'Kullanıcı adı ve şifre: ahmet 24.12.2026 tarihinde değiştirdi', 'Kullanıcı adı / şifre: admin / kısa1',
    'Kullanıcı adı / şifre: bkz. https://example.com/giris2', 'username/password: ${U} / ${DB_PASS2}',
    # The sentence, the argument list or the next field goes on behind the comma.
    'Email/password: açık, GitHub/Google: kapalı', "Kullanıcı adı / şifre: yok, WhatsApp'tan sor",
    "Kullanıcı adı ve şifre: ahmet 14:30'da gönderecek", '{ email, password: hashed, createdAt }',
    'User.create({ email, password: hashed, createdBy: admin })',
    'function login(user, password: string, rememberMe: boolean)',
    # Where the login is kept, or the address it is for.
    'Kullanıcı adı ve şifre: bkz [[hesaplar-2026]]', 'Kullanıcı adı ve şifre: bkz. notlar/hesaplar-2026.md',
    'User/password: see docs/setup-v2.md', 'Kullanıcı adı ve şifre: bkz. hesaplar-2026',
    'Kullanıcı adı / şifre: admin 192.168.1.100', 'Kullanıcı adı ve şifre: modem 192.168.1.1:8080',
    'Kullanıcı adı ve şifre: panel sunucu2.example.com', 'Kullanıcı adı ve şifre: detay [hesaplar](hesap-2026.md)',
    "Kullanıcı adı / şifre: ahmet / Bitwarden'da", 'Kullanıcı adı ve şifre: panel GitHubActions gizlisinde',
    'Kullanıcı adı / parti: ahmet / ' + V, 'self.authenticated(user, password == sim_auth[12])',
    'user/pass: http://example.com/path12345', 'user/pass: https://example.com:8443/path12345',
    'user/pass: secrets/prod/db1', 'user/pass: www.example.com/giris2026', 'user/pwd: localhost:3000/giris',
    'user/pass: http://example.com:LongPath123', 'login(user, pass: string): Promise<Session>',
)

STATEMENTS = (
    "define( 'DB_PASSWORD', '{v}' );", 'define("API_KEY","{v}");',
    "CREATE USER 'wp_user'@'localhost' IDENTIFIED BY '{v}';",
    "CREATE USER IF NOT EXISTS 'wp'@'%' IDENTIFIED WITH mysql_native_password BY '{v}';",
    "ALTER USER postgres WITH PASSWORD '{v}';", "create role app\n  with login encrypted password '{v}';",
    'psql -c "ALTER USER postgres WITH PASSWORD \'{v}\'"', 'CREATE USER app IDENTIFIED BY "{v}" ACCOUNT LOCK;',
)
STATEMENT_TEXT = (
    "define('CSRF_TOKEN', 'csrf_token')", "define('DB_PASSWORD', 'your_password_here')",
    "ALTER USER app WITH PASSWORD 'yeni_parola';",
    "define( 'DB_PASSWORD', getenv('DB_PASSWORD') );", "define( 'DB_PASSWORD', 'password_here' );",
    "define( 'DB_PASSWORD', '${DB_PASSWORD}' );", "define( 'DB_PASSWORD', '' );", "define( 'DB_USER', '" + V + "' );",
    "define( 'DB_PASSWORD_FILE', '/run/secrets/db1' );", "ALTER USER postgres WITH PASSWORD '$PG_PASS';",
    "ALTER USER postgres WITH PASSWORD '<parola-2026>';", "ALTER USER postgres RENAME TO 'zorunlu-alan2';",
    "CREATE USER ekranında PASSWORD 'en az 12 karakter' yazar", "Ekrandaki PASSWORD 'zorunlu-alan2' notu",
    "CREATE USER app; Ekrandaki PASSWORD 'zorunlu-alan2' notu", "Sorguda IDENTIFIED BY 'zorunlu-alan2' geçer",
)


class SecretLabelFormsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='beyin-secret-forms-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.state = root / 'state'

    def check(self, masked, text, value=V):
        """Every form loses its value and nothing else, in each place that reads the detector."""
        store = MemoryStore(self.state, self.vault)
        self.addCleanup(store.close)
        for form in masked:
            written, expected = form.format(v=value), form.format(v=MASK)
            for preserve in (False, True):
                with self.subTest(form=form, preserve=preserve):
                    self.assertEqual(redact(written, self.state, preserve_status=preserve), (expected, 1))
                    # A masked note can be edited: the second pass finds nothing.
                    self.assertEqual(redact(expected, self.state, preserve_status=preserve), (expected, 0))
            with self.subTest(form=form, check='request, Jev, NFD'):
                self.assertEqual(secret_field({'text': written + '\nson\n'}, self.state, ''), 'text')
                self.assertIsNone(secret_field({'text': expected + '\nson\n'}, self.state, ''))
                with self.assertRaisesRegex(ValueError, 'advisor_sensitive_input'):
                    _safe(store, ['soru', [{'id': 'c', 'statement': written}]])
                decomposed = redact(unicodedata.normalize('NFD', written), self.state)
                self.assertEqual((unicodedata.normalize('NFC', decomposed[0]), decomposed[1]), (expected, 1))
        for line in text:
            with self.subTest(text=line):
                self.assertEqual(redact(line, self.state), (line, 0))
                # The JSON form glues the n of the break to the label, and closes the string behind the last line.
                for note in (line, 'önce\n' + line, line + '\nson\n'):
                    self.assertIsNone(secret_field({'not': note}, self.state, ''))

    def check_linear(self, *cases):
        # Relative to plain text of the same length, so a slow runner does not fail a linear scan.
        def seconds(text):
            started = time.monotonic()
            redact(text, self.state)
            return time.monotonic() - started
        size = 100000
        plain = seconds('hello world abc ' * (size // 16))
        for head, unit in cases:
            with self.subTest(head=head, unit=unit):
                self.assertLess(seconds(head + unit * (size // len(unit)) + 'x'), max(2.0, 25 * plain))

    def test_a_qualifier_or_a_second_colon_does_not_hide_the_value(self):
        self.check(QUALIFIED, QUALIFIED_TEXT)
        for form, value in (('Wi-Fi şifresi (misafir): {v}', '12345678'), ('Şifre (panel): {v}', 'Misafir-2024!'),
                            ('Uygulama şifresi (Gmail): {v}', 'qxzvkwptmbrdhjlf'), ('şifre:: {v}', '`' + V + '`'),
                            # Words and a number may be the password itself; a random part is no path or model.
                            ('Şifre (yeni): {v}', 'mavi-kedi-2024'), ('Şifre (wifi): {v}', 'kedi.2024.masa'),
                            ('Token (yedek): {v}', '4821-3907-1122'), ('Şifre (panel): {v}', '/Kx7mQ2v/Lp9'),
                            ('API key (prod): {v}', 'wJalrXUt/K7MDENG/bPxRfiCY'),
                            ('API key (prod): {v}', 'AB_12CD34EF56'), ('API key (lisans): {v}', 'XKD-4921-QPL-118'),
                            ('Şifre (yeni): {v}', '14:30tKx7mQ2vLp9'), ('**Şifre:** {v}', 'Kx7mQ2v"'),
                            ('Token (panel): **Şifre:** {v}', V), ('API key 2: **password:** {v}', V),
                            ('Şifre (panel): `password`: {v}', V), ('token:: **Şifre:** {v}', V)):
            with self.subTest(form=form, value=value):
                self.assertEqual(redact(form.format(v=value), self.state), (form.format(v=MASK), 1))
        self.check_linear(('', 'password ('), ('', 'password (a) '), ('', 'password (a): '), ('', 'password:: '),
                          ('', '**password** [a'), ('password', ' '), ('password (', 'a'), ('password (a)', ' '),
                          ('password (a):', '\n'), ('Token (a): a', '"'), ('Token (a): a', '\\"'), ('user/pass: a, Gx', '"'), ('**şifre:** a', '\\"'), ('password (a)', '*'), ('password (a)', '\\'), ('password::', ' '))

    def test_the_name_of_the_password_app_is_no_password(self):
        for text in ('Şifre: 1Password', "Şifre: 1Password'de duruyor", 'Netflix şifresi: 1Password’de.', '**Şifre:** 1Password',
                     "- **Parola**: `1Password`", '| Şifre | 1Password |', "| **Şifre** | 1Password'da |", 'şifre:: 1Password'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                self.assertIsNone(secret_field({'note': text}, self.state, 'note'))
                self.assertEqual(redact(json.dumps([text], ensure_ascii=False), self.state)[1], 0)  # as Jev's check reads it
        for text in ('Şifre: 1Password{v}', "Şifre: 1Password'{v}", '**Şifre:** 1Password-{v}', '| Şifre | 1Password{v} |',
                     'Şifre: {v} (1Password)'):
            with self.subTest(text=text):
                self.assertNotIn(V, redact(text.format(v=V), self.state)[0])

    def test_the_note_writer_masks_a_qualified_label(self):
        save(self.vault, {'secret_filter': True})
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        result = engine.note_create('notes/ev.md', '\n\n'.join(form.format(v=V) for form in QUALIFIED) + '\n')
        self.assertEqual(result['redacted'], len(QUALIFIED))
        self.assertNotIn(V, (self.vault / 'notes/ev.md').read_text(encoding='utf-8'))

    def test_a_google_app_password_is_masked_with_its_blanks(self):
        self.check(APP_PASSWORDS, APP_TEXT, APP)
        self.check(APP_PASSWORDS[:1], (), APP.replace(' ', '\u00a0'))
        self.check_linear(('', 'password: qxzv '), ('', 'password: ' + APP + 'x '), ('password', ' '),
                          ('password:', ' '), ('password:\n', ' '), ('password: ', '`'), ('password', '\\'),
                          ('password: ' + APP, ' '), ('password: ', 'qxzv '))

    def test_a_label_behind_an_escaped_line_break_keeps_its_secret(self):
        # An agent writes "...\\n..." inside a shell argument: a backslash and an n, no line break. The value
        # before it runs on to the next blank and held the label of the next secret.
        first = ('token: 12.500.000', 'Şifre: ' + MASK, 'DB_PASSWORD=' + MASK, '**Şifre:** ' + MASK, '**Şifre:** gerekli',
                 'Token (panel): kısa', 'Kullanıcı adı / şifre: admin / Aa1bb2cc3', 'Şifre: Aa1bb2cc3',
                 '**Token:** Aa1bb2cc3', 'Kurulum bitti.')
        second = ('Şifre: {v}', 'Parola: {v}', 'DB_PASS: {v}', 'API key: {v}', 'şifre={v}', '- **Şifre:** {v}', '**Parola:** {v}',
                  'Şifre (panel): {v}', 'Kullanıcı adı / şifre: admin / {v}')
        store = MemoryStore(self.state, self.vault)
        self.addCleanup(store.close)
        for line in first:
            for label in second:
                for gap in ('\\n', '\\r\\n', '\\n\\t'):
                    text = line + gap + label.format(v=V)
                    with self.subTest(text=text):
                        shown, count = redact(text, self.state)
                        self.assertEqual((V in shown, 'Aa1bb2cc3' in shown, count > 0), (False, False, True))
                        self.assertEqual(redact(shown, self.state), (shown, 0))
                        self.assertEqual(secret_field({'summary': text}, self.state, ''), 'summary')
                        with self.assertRaisesRegex(ValueError, 'advisor_sensitive_input'):
                            _safe(store, ['soru', [{'id': 'c', 'statement': text}]])
        for text in (r'\recovery_phrase=', r'C:\nas\recoveryPhrase: ', r'not\nrecovery_phrase='):
            self.assertNotIn(V, redact(text + V, self.state)[0])
        self.assertEqual(secret_field({'şifre': MASK + '\n' + V}, self.state, ''), 'şifre')  # one value of two lines
        self.assertEqual(redact('token: 12.500.000\\nrootToken=' + V, self.state), ('token: 12.500.000\\n' + MASK, 1))
        # The short lines of a note stay text in its JSON form too.
        for text in ('Toplam token: 12.500.000\nŞifre: ' + MASK + '\nParola: gerekli\nson', 'not\nşifre: gerekli\nson'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                self.assertIsNone(secret_field({'text': text}, self.state, ''))
        # An old mask in the text opens nothing: a password with an escaped break in it, a word glued to the mask.
        for text in ('Eski parola: %s\nYeni parola: Kx7m\\tQ2vLp', '%s\nDB_PASSWORD=DOMAIN\\rkedi19', 'şifre: %s\\nGaripKedi',
                     '"password": "%s", "db_password": "Kx7m\\tQ2vLp"', 'Kullanıcı adı ve şifre: ahmet/gizlisifrem %s'):
            with self.subTest(text=text):
                self.assertNotRegex(redact(text % MASK, self.state)[0], 'Q2vLp|kedi19|GaripKedi|gizlisifrem')
                self.assertEqual(secret_field({'text': text % MASK}, self.state, ''), 'text')
        # A label glued to the value before it keeps its own value masked.
        for text in ('Wi-Fi şifresi (misafir): Kx7mQ2vLp9/**Parola:** Zr4tW8nHs3', 'Şifre 2: Kx7mQ2vLp9<br>**Şifre:** Zr4tW8nHs3',
                     'Şifre: Kx7mQ2vLp9•Parola: Zr4tW8nHs3'):
            with self.subTest(text=text):
                self.assertNotRegex(redact(text, self.state)[0], 'Kx7m|Zr4t')
        self.check_linear(('', 'şifre: V1/x/'), ('', 'password:' + MASK + '\\n'), ('', '**password:** ' + MASK + '\\n'), ('', 'token:12.500\\n'),
                          ('', 'Token (a): **şifre:** '), ('', 'password: ' + V + '\\nParola: '), ('password: ', '\\n'))

    def test_a_login_on_one_line_loses_the_password_and_keeps_the_user_name(self):
        self.check(LOGINS, LOGIN_TEXT)
        for value in ('`' + V + '`', '"' + V + '"', 'GizliParola!', 'Gizli-Parola#x'):
            with self.subTest(value=value):
                self.assertEqual(redact('Kullanıcı adı / şifre: ahmet@ornek.com / ' + value, self.state),
                                 ('Kullanıcı adı / şifre: ahmet@ornek.com / ' + MASK, 1))
        # What may be the password itself never stays as a user name, whatever its place.
        for text in ('Email and password: ' + V + ' ahmet1987@ornek.com',
                     'Email and password: GizliParola ahmet1987@ornek.com',
                     'Kullanıcı adı ve şifre: ' + V + ' 05321234567', 'Kullanıcı adı / şifre: ' + V + ' / ' + MASK,
                     'Kullanıcı adı / şifre: GizliParola / ' + V, 'Kullanıcı adı / şifre: admin/' + V,
                     'Kullanıcı adı: admin / şifre: ' + V,
                     # The label of the next field is not the password.
                     'Kullanıcı adı / şifre: admin, newPassword: ' + V, 'user/password: test, dbPassword = ' + V,
                     'Email/password: test@ornek.com, clientSecret = "' + V + '"',
                     '{ email, password: hash, resetToken: "' + V + '" }', 'username/password: admin, "authToken": "' + V + '"',
                     'Kullanıcı adı / şifre: ahmet, Gizli!Parola, ' + 'şifre: ' + V):
            with self.subTest(text=text):
                shown, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(V, shown)
                self.assertNotIn('GizliParola', shown)
                self.assertEqual(redact(shown, self.state), (shown, 0))
        self.check_linear(('', 'user/pass: '), ('', 'user/pass: a / '), ('', 'user/pass:a/'), ('user', ' '),
                          ('user/pass', ' '), ('user/pass:', ' '), ('user/pass: ', 'a'), ('user/pass: a', ' '),
                          ('user/pass: a / ', '`'), ('user/pass: a / ', 'a1'), ('', 'user/pass: a / ' + MASK + ' '),
                          ('', 'user/pass: a:'), ('user/pass: ', 'a:'), ('user/pass: ', 'a/'))

    def test_the_password_of_wp_config_and_of_a_database_user_is_masked(self):
        self.check(STATEMENTS, STATEMENT_TEXT)
        for value in ('monkey-banana-tree', 'passat-golf-polo', "Kx7\\'mQ2vLp9", "Kx7''mQ2vLp9", 'Kx7;m)Q2,"vL'):
            with self.subTest(value=value):
                self.assertEqual(redact("define( 'DB_PASSWORD', '" + value + "' );", self.state),
                                 ("define( 'DB_PASSWORD', '" + MASK + "' );", 1))
        # The result of a note names one secret per copy, so none is left behind an .env line.
        note = '\n'.join(['DB_PASSWORD=' + V, *(form.format(v=V) for form in STATEMENTS)])
        shown, count = redact(note, self.state)
        self.assertEqual((count, V in shown), (len(STATEMENTS) + 1, False))
        self.check_linear(('', 'create user '), ('', 'create user password '), ('', 'alter role identified with a '),
                          ('create', ' '), ('create user ', ' '), ('create user a password', ' '),
                          ("create user a password '", 'a'), ('', "define('password','"), ("define('password'", ' '),
                          ("define('password','", "''"), ("define('password','", '\\'))


if __name__ == '__main__':
    unittest.main()
