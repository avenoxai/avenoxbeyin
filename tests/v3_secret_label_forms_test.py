"""Everyday ways to write a login, a key or a token: the value behind the label is masked, the rest stays.

Covered are Turkish and English labels in either Unicode form, Markdown around a label, qualifiers between
label and value, one label for a user name and a password, PHP and SQL statements and quoted headers.
Text that shares a word with a label, or describes a field instead of filling it, stays as written.
Includes bare token prose (#1530) and Markdown labels (#1753).
"""
import json
from pathlib import Path
import sys
import time
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_jev import _safe
from beyin_v3_preferences import save
from beyin_v3_secrets import redact, secret_field
from v3_secret_stored_values_test import SecretCase

V = 'Kx7mQ2vLp9'
MASK = '[REDACTED]'
VALUE = 'Synth3ticValue99'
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
    'Server=db;Database=app;Uid=sa;Pwd={};', 'Driver={{ODBC Driver 18}};Server=db; UID=sa; PWD={}; Encrypt=yes',
    'PGPASSWORD={} psql -h db -U app', 'export PGPASSWORD="{}"', 'MYSQL_PWD={}', 'SMTP_PASS={}', 'db_pass: {}',
    'passphrase: {}', 'GPG_PASSPHRASE={}', 'Ocp-Apim-Subscription-Key: {}', '<smtp_pass>{}</smtp_pass>',
)
TURKISH_LABELS = (
    'Wi-Fi şifresi: {}', 'Geçici şifreniz: {}', 'Parolanız: {}', 'Parolam: {}',
    'E-posta şifremiz: {}', 'Banka şifresi = {}', 'ŞİFRESİ: {}', 'PAROLANIZ={}',
    'Şifren: {}', 'parolasi: {}', 'sifreniz: {}', 'WIFI_SIFRESI={}', 'parolamız: {}', '<şifresi>{}</şifresi>',
)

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

# (text, the text after redaction); {v} is the value.
ISSUE_ROWS = (
    ('şifre: {v}', MASK), ('şifre: **{v}**', MASK), ('**şifre:** {v}', '**şifre:** ' + MASK),
    ('**şifre**: {v}', '**şifre**: ' + MASK), ('- **password:** `{v}`', '- **password:** ' + MASK),
    ('__password:__ {v}', '__password:__ ' + MASK), ('| api_key | {v} |', '| api_key | ' + MASK + ' |'),
    ('`token`: `{v}`', '`token`: ' + MASK),
)
MARKED = (
    '*şifre:* {v}', '*şifre*: {v}', '_password_: {v}', '_password:_ {v}',
    '***şifre:*** {v}', '***şifre***: {v}', '**`token`**: {v}', '**`token`:** {v}',
    '==api_key:== {v}', '==api_key==: {v}', '~~password:~~ {v}', '`password:` {v}',
    '> **parola:** {v}', '> - __API anahtarı__: {v}', '1. **Şifrem** : {v}',
    '* **ŞİFRE:** {v}', '**Wi-Fi şifresi:** {v}', '**erişim anahtarınız:** {v}',
    '**DB_PASSWORD**={v}', '**token** = {v}', '**client_secret** => {v}',
    '**şifre:**\n{v}', '**şifre:**\n  {v}', '**şifre:** {v}\n**kullanıcı:** deneme',
    '**kullanıcı:** deneme **şifre:** {v} (eski)', '**şifre:** {v}, sonra',
)
TABLES = (
    '| **şifre** | {v} |', '| `api_key` | `{v}` |', '|token|{v}|', '| password | **{v}** |',
    '| parola: | {v} |', '| **parola:** | {v} |', '| ev | Şifresi | {v} | eski |',
    '| api_key | {v}', '> | erişim anahtarı | {v} |', '| __password__ | {v} |',
    # Markdown needs a header row, so a key and value table often puts its first pair there.
    '| api_key | {v} |\n| --- | --- |\n| ad | deneme |',
    '| ad | değer |\n| --- | --- |\n| api_key | {v} |\n| not | eski |',
)
TEXT = (
    # A field that is described, not filled.
    '**API key:** Settings sayfasından alınır', '- `password`: zorunlu alan', '**Şifre:** değiştirilmeli.',
    '`token:` etiketinden sonra gelen', '- **access_token**: Required', '**Token:** özetlemeden sonra',
    '**API key:** https://example.com/keys/a1b2c3', '**password:** ${DB_PASSWORD}', '**password:** $DB_PASSWORD',
    '**API key:** `OPENAI_API_KEY`', 'Token: `OPENAI_API_KEY` okunur', '**password:** <parolan-1>',
    '**password:** ********', '**Token:** `kisa`', '**Şifre:** kısa1',
    '**Token:**\nsonraki paragrafta 2 kelime', '**password**\n\nKx7mQ2vLp9 bir örnektir',
    # Not a credential label.
    '**şifreler:** ' + V, '**pad_token**: ' + V, '**API_KEY_COUNT**: ' + V, '**kullanıcı:** ' + V,
    'password** ' + V, '**' + V + '**: password',
    # Operators.
    'if (password === confirmPassword2) {', 'if password == confirmPassword2:', 'token*=multiplier22',
    'token *= multiplier22',
    # Tables: header, separator, prose, types, names, dates, addresses, templates.
    '| token | description |', '| password | gerekli |', '| api_key | string |', '| api_key | --- |',
    '|---|---|\n| :--- | ---: |', '| Parola | Zorunlu alan |', '| password | en az 12karakter |',
    '| token | getTokenCount |', '| token | özetlemeden |', '| secret_key | varchar(255) |',
    '| token | claude-opus-5-6 |', '| token | sha256-hmac |', '| password | argon2id |',
    '| token | SHA256withRSA |', '| token | 128.000 |', '| access_token | 2026-12-23T10:00 |',
    '| token | https://example.com/v2/x9y8z7k1 |', '| token | /api/v1/x9y8z7k1 |',
    '| api_key | ${API_KEY_2} |', '| api_key | OPENAI_API_KEY |', '| api_key | <api-key-2> |',
    '| password | ******** |', '| password | Kx7m |', '| password | |', '| password |\n| ' + V + ' |',
    '| token sayısı | ' + V + ' |', '| public_key | ' + V + ' |', '| pad_token | ' + V + ' |',
    'cat liste | grep token ' + V, '\\| token | ' + V + ' |',
)

# An Authorization header written as a JSON, Python or YAML key and value: only the scheme and its
# credential go, so the quotes stay and the text still parses.
QUOTED_AUTHORIZATION = (
    ('{{"Authorization": "Token {}"}}', '{"Authorization": "[REDACTED]"}'),
    ('{{"Authorization":"ApiKey {}","Accept":"json"}}', '{"Authorization":"[REDACTED]","Accept":"json"}'),
    ("headers={{'Authorization': 'Token {}'}}", "headers={'Authorization': '[REDACTED]'}"),
    ("requests.get(u, headers={{'authorization': 'Api-Key {}'}})",
     "requests.get(u, headers={'authorization': '[REDACTED]'})"),
    ('Authorization: "Token {}"', 'Authorization: "[REDACTED]"'),
    ("Authorization: 'ApiKey {}'", "Authorization: '[REDACTED]'"),
    ('"Authorization": Token {}', '"Authorization": [REDACTED]'),
    ('"Proxy-Authorization" : "token {}" ,', '"Proxy-Authorization" : "[REDACTED]" ,'),
    ('{{"Authorization": "Token {}, sonra"}}', '{"Authorization": "[REDACTED], sonra"}'),
)
AUTHORIZATION_TEXT = (
    'Authorization: API-Key credentials are required.', '"Authorization": "API-Key credentials are required."',
    '"Authorization": "Token authentication is required."', "'Authorization': 'Token based access'",
    '"Authorization": "Token [REDACTED]"', '"Authorization": "[REDACTED]"', '"Authorization": "Token $TOKEN"',
    '"Authorization": "Token ${API_TOKEN2}"', "'Authorization': 'Token {}'.format(key)",
    "'Authorization': f'ApiKey {api_key}'", '"Authorization": "Token <anahtar2026>"',
    '"Authorization": "Token " + key', '"Authorization": "Token kisa"', '"Authorization": "Token YOUR_API_KEY"',
    '"Authorization": "ApiKey your-api-key"', '"Authorization": "Token authentication"',
    '"authorizationToken": 5, "tokens": "Token sayisi12"',
)

# (text, what the filter leaves of it), in the composed (NFC) spelling. macOS file names and some
# PDF and web copies hold the decomposed one: `s` + U+0327 instead of `ş`.
DECOMPOSED_SECRETS = (
    ('Şifre: ' + VALUE, '[REDACTED]'), ('ŞİFRE: ' + VALUE, '[REDACTED]'),
    ('Müşteri paneli, şifreniz: ' + VALUE + ' (değiştir)', 'Müşteri paneli, [REDACTED] (değiştir)'),
    ('**Şifre:** ' + VALUE + ' gün içinde', '**Şifre:** [REDACTED] gün içinde'),
    ('| Şifre | ' + VALUE + ' | açıklama |', '| Şifre | [REDACTED] | açıklama |'),
    ('<şifre>' + VALUE + '</şifre>', '<şifre>[REDACTED]</şifre>'), ('özel anahtar: ' + VALUE, '[REDACTED]'),
    ('Özel anahtar 0x' + 'ab12' * 16 + ' güncel', 'Özel anahtar [REDACTED] güncel'),
    ('erişim anahtarı: ' + VALUE, '[REDACTED]'), ('DB_ŞİFRE=' + VALUE, '[REDACTED]'),
    ('{"şifre": "' + VALUE + '", "ölçü": "ağır"}', '{[REDACTED], "ölçü": "ağır"}'),
    # The value itself starts or ends with a decomposed letter: no half letter stays behind.
    ('Şifre: Synth3ticş', '[REDACTED]'), ('parola: üç9Synth3tiç, sonra', '[REDACTED], sonra'),
    ('**şifre:** çSynth3ticğ', '**şifre:** [REDACTED]'),
)
# (text, a part of it that must not be left)
UNUSUAL_VALUES = (
    ('**password:** $ecretVal9x', '$ecretVal9x'), ('**password:** qwertyuiasdfghjk', 'qwertyuiasdfghjk'),
    ('**token**: XyzAbcDefGhi', 'XyzAbcDefGhi'), ('**password:** "Hunter-Example"', 'Hunter-Example'),
    ('| password | $ecretVal9x |', '$ecretVal9x'), ('| password | Summer2026 |', 'Summer2026'),
    ('| password | a\\|b7Kx9mQ2 |', 'b7Kx9mQ2'), ('| password | qwertyuiasdfghjk |', 'qwertyuiasdfghjk'),
    ('| token | 3f2b8c1a-9d4e-4c1b-8a7f-0e1d2c3b4a5f |', '3f2b8c1a'),
    # A bare token label with a colon lets a word through: not an assignment, a prefixed name, a long
    # run of letters, a mixed case word or a value with a digit.
    ('token=abcdefgh,mode=fast', 'abcdefgh'), ('token: Xy7kL9amN2pQ4zR8', 'Xy7kL9amN2pQ4zR8'),
    ('token: ghp_' + 'a' * 36, 'ghp_' + 'a' * 36), ('GITHUB_TOKEN=Xy7kL9amN2pQ4zR18', 'Xy7kL9amN2pQ4zR18'),
    ('access_token: Xy7kL9amN2pQ4zR18', 'Xy7kL9amN2pQ4zR18'), ("token'ı: Xy7kL9amN2pQ4zR18", 'Xy7kL9amN2pQ4zR18'),
    ('{"token": "synthetic_token_val_123"}', 'synthetic_token_val_123'),
    ('token := Xy7kL9amN2pQ4zR18', 'Xy7kL9amN2pQ4zR18'), ('token: qwertyuiasdfghjk', 'qwertyuiasdfghjk'),
    ('token: deadbeefcafebabedeadbeefcafebabe', 'deadbeefcafebabe'),
    ('token: XyzAbcDefGhiJklMno', 'XyzAbcDefGhiJklMno'), ('access_token: abcdefghijklmn', 'abcdefghijklmn'),
    ('token: abc123def456', 'abc123def456'), ('token: deadbeef0123', 'deadbeef0123'),
    ('token: XyzAbcDefGhi', 'XyzAbcDefGhi'), ('Token: aBcDeFgHiJ', 'aBcDeFgHiJ'),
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
STAYS_TEXT = (
    'Anahtar kelime: yapayzeka', 'Anahtar kelimeler: yapay zeka, ajan, bellek2024', 'Genel anahtar: ' + HEX,
    'Açık anahtar: ' + HEX, 'PWD=/Users/ornek/Projects/uygulama2', 'OLDPWD=/home/ornek/src/proje2024',
    'pwd: /home/ornek/proje2024', 'Bypass: ' + PW, 'Tokenin süresi: 3600 saniye',
    'API anahtarını kopyala: Ayarlar sayfası', 'Gizli anahtarlar: ' + HEX,
    'Not: dosya yaklaşık 5,2 bin token: özetlemeden sonra sonu kesilir.',
    'Kod: raise ValueError(f"{label!r} is not a single token: {token_ids}")',
    'Not: the file holds about 5,2k token: summary after trimming.',
    'Not: dosya yaklaşık 5,2 bin token sonra sonu kesilir.', 'Şifreleme: AES256GCM ile yapılıyor',
    'parolasız: girişlerde kullanılabilir', 'Şifreyi değiştirmek için ayarları aç.',
    'Parolanızı kimseyle paylaşmayın.', 'Müşteri görüşmesi öğleden sonra; ölçüm sonuçları çoğaltıldı.',
    'Şifre değiştirme ekranı güncellendi.', 'Dosya yaklaşık 5,2 bin token: özetlemeden sonra',
    '**Şifre:** güncellendi', '| şifre | değiştirildi |', 'Şifreler: güncel liste aşağıda',
)
# Text for the write filter; a request from outside the vault is still refused.
LAST_WORDS = ('Parola: değişti', 'şifre: ölçüldü')
STATUS_LINES = (
    'Şifreniz: değiştirildi.', 'Parolanız: yenilenecek.', 'Şifresi: sıfırlandı.', 'Parolanız: güncellendi.',
    'Şifresi: sıfırlanmış.', 'API anahtarı: yenilendi.', 'Erişim anahtarınız: sıfırlandı.', 'Tokenim: yenilendi.',
)


def nfd(text):
    return unicodedata.normalize('NFD', text)


class LabelCase(SecretCase):
    def literals(self, *values):
        (self.state / 'secret-patterns.txt').write_text('\n'.join(values) + '\n', encoding='utf-8')

    def assert_blocked(self, text):
        """A request from outside the vault and Jev's send gate both refuse the text."""
        self.assertEqual(secret_field({'text': text}, self.state, ''), 'text')
        with self.assertRaisesRegex(ValueError, 'advisor_sensitive_input'):
            _safe(self.store, ['soru', [{'id': 'c', 'statement': text}]])

    def assert_secret(self, text, value):
        for form in (text, json.dumps({'note': text}, ensure_ascii=False), 'Servis notu\n' + text):
            with self.subTest(text=form):
                result, count = redact(form, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(value, result)
                self.assert_blocked(form)

    def check(self, masked, text, value=V):
        """Every form loses its value and nothing else, in each place that reads the detector."""
        for form in masked:
            written, expected = form.format(v=value), form.format(v=MASK)
            for preserve in (False, True):
                with self.subTest(form=form, preserve=preserve):
                    self.assertEqual(redact(written, self.state, preserve_status=preserve), (expected, 1))
                    # A masked note can be edited: the second pass finds nothing.
                    self.assertEqual(redact(expected, self.state, preserve_status=preserve), (expected, 0))
            with self.subTest(form=form, check='request, Jev, NFD'):
                self.assert_blocked(written + '\nson\n')
                self.assertIsNone(secret_field({'text': expected + '\nson\n'}, self.state, ''))
                shown, count = redact(nfd(written), self.state)
                self.assertEqual((unicodedata.normalize('NFC', shown), count), (expected, 1))
        for line in text:
            with self.subTest(text=line):
                self.assertEqual(redact(line, self.state), (line, 0))
                # The JSON form glues the n of the break to the label, and closes the string behind the last line.
                for note in (line, 'önce\n' + line, line + '\nson\n'):
                    self.assertIsNone(secret_field({'not': note}, self.state, ''))

    def seconds(self, text):
        started = time.process_time()  # other programs on a busy machine do not count
        redact(text, self.state)
        return time.process_time() - started

    def check_linear(self, *cases):
        # Relative to plain text of the same length, so a slow runner does not fail a linear scan. One
        # pair can land on a fast and a slow core; only a scan over the bound every time is slow.
        size = 50000
        for head, unit in cases:
            with self.subTest(head=head, unit=unit):
                text = head + unit * (size // len(unit)) + 'x'
                self.assertTrue(any(self.seconds(text) < max(1.0, 25 * self.seconds('hello world abc ' * (size // 16)))
                                    for attempt in range(3)))


class SecretLabelTest(LabelCase):
    def test_label_names_in_either_unicode_form(self):
        for label in TURKISH_KEY_LABELS + CREDENTIAL_SPELLINGS + TURKISH_LABELS:
            for value in (HEX, PW, VALUE):
                self.assert_secret(label.format(value), value)
        for label in TURKISH_LABELS:
            for text in (label.format(VALUE), 'Güncel not: ' + label.format(VALUE)):
                for form in (nfd(text), nfd(text).replace('i', 'i\u200b', 1)):
                    with self.subTest(text=form):
                        shown, count = redact(form, self.state)
                        self.assertEqual(count, 1)
                        self.assertNotIn(VALUE, shown)

    def test_the_mask_covers_the_label_and_the_value(self):
        for text, expected in (('Hava API anahtarı: ' + HEX + ' (deneme)', 'Hava [REDACTED] (deneme)'),
                               ('Hava API key: ' + HEX + ' (deneme)', 'Hava [REDACTED] (deneme)'),
                               ('Uid=sa;Pwd=' + PW + ';Encrypt=yes', 'Uid=sa;[REDACTED];Encrypt=yes')):
            self.assertEqual(redact(text, self.state), (expected, 1))
        for text, expected in DECOMPOSED_SECRETS:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, 1))
                self.assertEqual(redact(nfd(text), self.state), (nfd(expected), 1))
                self.assertEqual(redact(nfd(expected), self.state), (nfd(expected), 0))
                self.assert_blocked(nfd(text))

    def test_words_that_share_a_name_stay_text(self):
        for text in STAYS_TEXT + LAST_WORDS:
            for form in (text, nfd(text)):
                for preserve in (False, True):
                    with self.subTest(text=form, preserve=preserve):
                        self.assertEqual(redact(form, self.state, preserve_status=preserve), (form, 0))
        for text in STAYS_TEXT:
            with self.subTest(text=text):
                self.assertIsNone(secret_field({'text': text}, self.state, ''))
                _safe(self.store, {'statement': text})
        for text in STATUS_LINES:
            for form in (text, nfd(text)):
                with self.subTest(text=form):
                    self.assertEqual(redact(form, self.state, preserve_status=True), (form, 0))
        # A format character sends the text through the normalized path.
        text = 'N\u200bot: dosya yaklaşık 5,2 bin token: özetlemeden sonra kesilir.'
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
        self.assertNotIn(V, redact(json.dumps('Token: 12.500.000\nAPI_KEY=' + V), self.state)[0])

    def test_no_part_of_an_unusual_value_is_left(self):
        for text, secret in UNUSUAL_VALUES:
            with self.subTest(text=text):
                shown, count = redact(text, self.state)
                self.assertEqual(count, 1)
                self.assertNotIn(secret, shown)
        # A short decomposed value: the raw text holds eight characters. Only a word is let through.
        for text, count in (('password: üçşğö12', 1), ('Parola: Ağ12xYz', 1), ('password=GüZeLiM', 1),
                            ('Parola: değişti', 0)):
            with self.subTest(text=text):
                self.assertEqual(redact(nfd(text), self.state)[1], count)

    def test_a_note_with_a_word_is_editable_and_a_note_with_a_key_is_not(self):
        save(self.vault, {'secret_filter': True})
        path = self.vault / 'notes/deneme.md'
        self.engine.note_create('notes/deneme.md', 'Not: dosya yaklaşık 5,2 bin token: özetlemeden sonra\nilk\n')

        def edit():
            return self.engine.note_edit({
                'source': 'notes/deneme.md', 'edits': [{'old': 'ilk', 'new': 'son'}],
                'expected_sha256': self.engine.note_read('notes/deneme.md')['sha256']})

        self.assertEqual(edit()['status'], 'written')
        self.assertIn('son', path.read_text(encoding='utf-8'))
        path.write_text('Not: token: ghp_' + 'a' * 36 + '\nilk\n', encoding='utf-8')
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'secret_filter rejected'):
            edit()
        self.assertEqual(path.read_bytes(), before)

    def test_the_note_writer_masks_every_form(self):
        save(self.vault, {'secret_filter': True})
        for name, value, lines in (
            ('nitelik', V, [form.format(v=V) for form in QUALIFIED]),
            ('kart', V, [text.format(v=V) for text, _ in ISSUE_ROWS]),
            ('servis', HEX, [text.format(HEX) for text in TURKISH_KEY_LABELS + CREDENTIAL_SPELLINGS]),
            ('ev', VALUE, [text.format(VALUE) for text in TURKISH_LABELS]),
            ('istek', HEX, [text.format(HEX) for text, _ in QUOTED_AUTHORIZATION]),
        ):
            with self.subTest(note=name):
                result = self.engine.note_create(f'notes/{name}.md', 'Servis notu\n\n' + '\n\n'.join(lines) + '\n')
                stored = (self.vault / result['source']).read_text(encoding='utf-8')
                self.assertEqual((result['redacted'], stored.count(MASK)), (len(lines), len(lines)))
                self.assertNotIn(value, stored)
                self.assertIn('Servis notu', stored)
        body = nfd('Müşteri görüşmesi\n\nŞifre: ' + VALUE + '\nŞifre: değiştirildi.\nÖğleden sonra ölçüm.\n')
        result = self.engine.note_create('notes/ayrisik.md', body)
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        self.assertEqual(result['redacted'], 1)
        self.assertIn(body.replace(nfd('Şifre: ') + VALUE, MASK).strip(), stored)

    def test_custom_literals_match_in_either_unicode_form(self):
        for literal in ('gizliçözümkodu', 'kâğıt-gemi'):
            for stored in (literal, nfd(literal)):
                self.literals(stored)
                for text in ('Şu ' + literal + ' öğesi', nfd('Şu ' + literal + ' öğesi')):
                    with self.subTest(stored=ascii(stored), text=ascii(text)):
                        self.assertEqual(redact(text, self.state), (
                            text.replace(literal, MASK).replace(nfd(literal), MASK), 1))
                # Dropping the marks instead of composing them would mask this other word.
                self.assertEqual(redact('gizlicozumkodu', self.state), ('gizlicozumkodu', 0))
        # The literal ends in a bare `s` that a mark follows in the text, or is short once composed.
        for literal, word in ((nfd('kodş') + 'es', 'kodşeş'), (nfd('şş'), 'şş'), ('kodes', 'kodeş')):
            with self.subTest(literal=ascii(literal)):
                self.literals(literal)
                self.assertEqual(redact('x ' + nfd(word) + ' y', self.state), ('x [REDACTED] y', 1))
        token = 'ghp_' + 'Q7xK2mN9pL4vR8tZ1wY6sB3dF5hJ0cA2eG4s'
        self.assertEqual(redact('x ' + token + '\u0327 y', self.state), ('x [REDACTED] y', 1))


class MarkdownLabelTest(LabelCase):
    def test_unspaced_backtick_value_after_marked_label_is_masked(self):
        for prefix, value in (('**Şifre:**', V), ('**Password:**', V),
                              ('**API key:**', 'sk_test_1234567890'),
                              ('*şifre:*', V), ('**API_KEY=**', 'abcd1234efgh5678'),
                              ('**Token:**', 'tok_1234567890')):
            for tick in ('`', '``'):
                text = prefix + tick + value + tick
                with self.subTest(text=text):
                    shown, count = redact(text, self.state)
                    self.assertEqual((shown, count), (prefix + MASK, 1))
                    self.assertEqual(redact(shown, self.state), (shown, 0))
        for safe in ('**Şifre:**`kisa`', '**API key:**`OPENAI_API_KEY`', '"`API_KEY=` gerekli"'):
            with self.subTest(safe=safe):
                self.assertEqual(redact(safe, self.state), (safe, 0))

    def test_backtick_chained_labels_mask_all_secrets_without_reopening(self):
        cases = (
            ('**API Key:** `SecretOne123`<br>**Şifre:** `SecretTwo456`', ('SecretOne123', 'SecretTwo456')),
            ('api_key: `SecretOne123`;password: `SecretTwo456`', ('SecretOne123', 'SecretTwo456')),
            (json.dumps({'content': 'api_key: `SecretOne123`\npassword: `SecretTwo456`'}), ('SecretOne123', 'SecretTwo456')),
            ('**API Key:** `SecretOne123`<br>**Şifre:** `SecretTwo456`<br>**Token:** `SecretThree789`',
             ('SecretOne123', 'SecretTwo456', 'SecretThree789')),
            ('password:`SecretOne123`\\n**API Key:**`SecretTwo456`<br>**API Key:** `SecretThree789`',
             ('SecretOne123', 'SecretTwo456', 'SecretThree789')),
            ('client_secret: ``SecretOne123``;api_key:SecretTwo456JWT_SECRET= short',
             ('SecretOne123', 'SecretTwo456')),
            ('api_key:`SecretOne123``token`: SecretTwo456',
             ('SecretOne123', 'SecretTwo456')),
        )
        for text, secrets in cases:
            with self.subTest(text=text):
                shown, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1, shown)
                for secret in secrets:
                    self.assertNotIn(secret, shown, shown)
                self.assertEqual(redact(shown, self.state), (shown, 0))
        for safe in ('**API Key:** `OPENAI_API_KEY`<br>**Şifre:** `kisa`',
                     'api_key: `OPENAI_API_KEY`;password: `short`'):
            with self.subTest(safe=safe):
                self.assertEqual(redact(safe, self.state), (safe, 0))

    def test_a_label_or_value_with_markup_is_masked(self):
        for text, expected in ISSUE_ROWS:
            with self.subTest(text=text):
                self.assertEqual(redact(text.format(v=V), self.state), (expected, 1))
                self.assert_blocked(text.format(v=V))
        self.assert_blocked('Kurulum\n' + TABLES[-1].format(v=V))
        for text in MARKED + TABLES:
            for preserve in (False, True):
                with self.subTest(text=text, preserve=preserve):
                    shown, count = redact(text.format(v=V), self.state, preserve_status=preserve)
                    self.assertEqual((shown, count), (text.format(v=MASK), 1))
                    self.assertEqual(redact(shown, self.state, preserve_status=preserve), (shown, 0))
        for value in ('`' + V + '`', '``' + V + '``', '"' + V + '"', '**' + V + '**'):
            with self.subTest(value=value):
                self.assertEqual(redact('**şifre:** ' + value, self.state), ('**şifre:** ' + MASK, 1))

    def test_invisible_characters_and_escapes_do_not_hide_the_label(self):
        for text in ('**Şi\u200bfre:** ' + V, '**şifre:** Kx7mQ2\u200bvLp9', '**api\\_key:** ' + V,
                     '| api\u200b_key | ' + V + ' |', '| api\\_key | ' + V + ' |'):
            with self.subTest(text=text):
                shown, count = redact(text, self.state)
                self.assertEqual(count, 1)
                self.assertTrue(shown.rstrip(' |').endswith(MASK), shown)
                self.assertEqual(redact(shown, self.state), (shown, 0))

    def test_provider_tokens_and_inner_fields_are_masked_once(self):
        key = 'gsk_' + 'aB3d' * 13
        for text, expected in (('**Token:** ' + key, '**Token:** ' + MASK),
                               ('| token | ' + key + ' |', '| token | ' + MASK + ' |'),
                               ('**api_key**: {"token":"' + V + '"}', '**api_key**: {' + MASK + '}')):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state)[0], expected)
                self.assertEqual(redact(expected, self.state), (expected, 0))
        # A marked label does not hide a known form behind its first word.
        shown, _ = redact('**secret**: kimlik/Bearer ' + 'a1' * 12, self.state)
        self.assertNotIn('a1' * 12, shown)
        self.assertEqual(redact(shown, self.state), (shown, 0))

    def test_descriptions_templates_and_other_labels_stay_text(self):
        for text in TEXT:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                # A label that ends its line has its own, older rule in the JSON form Jev also scans.
                if not text.startswith('**Token:**\n'):
                    _safe(self.store, ['soru', [{'id': 'c', 'statement': 'ilk\n' + text + '\nson'}]])
        # The JSON form of a note keeps its rows apart too.
        for text in ('**şifre:** {v}', TABLES[-1]):
            with self.subTest(form='json', text=text):
                note = json.dumps('ilk\n' + text.format(v=V) + '\nson', ensure_ascii=False)
                self.assertNotIn(V, redact(note, self.state)[0])

    def test_hostile_runs_stay_linear(self):
        self.check_linear(*(('', unit) for unit in (
            '*', '`', '|', '_', '=', '**password', '**password: ', '**password:** ', 'password:**\n',
            '| ', '|password|', '| password | a', '|password|abcdefg1x', '\\|', '|*_', 'password** ',
            'password:** `a', 'password:** "', '_token', 'password==', '|' + ' ' * 50)))
        self.check_linear(('password**', ' '), ('password:**', ' '), ('password:**', '\n'), ('|password|', 'a'),
                          ('|password|', '\\|'), ('|password|', '\\'), ('|password', ' '), ('|', ' '),
                          ('**password:** ', 'a1`'), ('password', '*'), ('password:', '*'), ('password', '`'))
        for text in (nfd('ş') * 75000, 's' + '\u0327\u0301' * 75000, nfd('Şifre: ') * 20000,
                     nfd('Şifre: ') + nfd('ş') * 75000, 'token: ' + 's' + '\u0327\u0301' * 50000,
                     nfd('Şifre: ' + VALUE + '\n') * 5000):
            with self.subTest(text=ascii(text[:12]), length=len(text)):
                self.assertLess(self.seconds(text), 15.0)


class LabelFormTest(LabelCase):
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
        for line in first:
            for label in second:
                for gap in ('\\n', '\\r\\n', '\\n\\t'):
                    text = line + gap + label.format(v=V)
                    with self.subTest(text=text):
                        shown, count = redact(text, self.state)
                        self.assertEqual((V in shown, 'Aa1bb2cc3' in shown, count > 0), (False, False, True))
                        self.assertEqual(redact(shown, self.state), (shown, 0))
                        self.assert_blocked(text)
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


class QuotedAuthorizationTest(LabelCase):
    def test_a_quoted_header_is_masked_like_bearer(self):
        for template, expected in QUOTED_AUTHORIZATION:
            for value in (HEX, PW, 'abcdefghijklmnopqrstuvwx7/+=='):
                text, masked = template.format(value), expected
                # The note, its JSON form and a card's JSON inside JSON.
                for _ in range(3):
                    with self.subTest(text=text):
                        self.assertEqual(redact(text, self.state), (masked, 1))
                        self.assertEqual(redact(masked, self.state), (masked, 0))
                        self.assert_blocked(text)
                    text, masked = json.dumps(text), json.dumps(masked)

    def test_a_credential_is_masked_to_its_end(self):
        self.literals('daniel2024:Gizli,Kalan!77')
        for value in ('123456789:AA' + HEX + 'x', 'daniel2024:Gizli,Kalan!77', 'daniel2024:' + HEX,
                      'abcd1234|Gizli9Kalan', 'abcd1234#(' + PW):
            for template in ('{{"Authorization": "Token {}"}}', "{{'Authorization': 'ApiKey {}'}}",
                             '{{"Authorization": "Token {}, sonra"}}', '{{"Authorization": Token {}}}'):
                text = template.format(value)
                for _ in range(3):
                    with self.subTest(text=text):
                        masked = redact(text, self.state)[0]
                        self.assertEqual(masked.count('[REDACTED]'), 1)
                        for piece in ('Gizli', 'Kalan', HEX, PW):
                            self.assertNotIn(piece, masked)
                    text = json.dumps(text)

    def test_a_copied_header_is_masked_with_the_secret_after_the_colon(self):
        for text, expected in (
                ('curl -H "Authorization: token {}:{}" https://ornek.test', 'curl -H "[REDACTED]" https://ornek.test'),
                ("curl -H 'Authorization: ApiKey {}:{}' https://ornek.test", "curl -H '[REDACTED]' https://ornek.test"),
                ('Authorization: Token {}:{}, sonra', '[REDACTED], sonra'),
                ('**Authorization: Token {}:{}**', '**[REDACTED]**')):
            with self.subTest(text=text):
                self.assertEqual(redact(text.format(HEX, PW), self.state), (expected, 1))
        self.assertEqual(redact('Authorization: Token ' + HEX + ': eski', self.state), ('[REDACTED]: eski', 1))
        # A custom literal with spaces is seen whole, not cut at its first word.
        self.literals('Gizli Söz 2026')
        self.assertEqual(redact('Authorization: Token ' + HEX + ':Gizli Söz 2026', self.state),
                         ('[REDACTED]:[REDACTED]', 2))

    def test_masked_json_is_still_json(self):
        for scheme in ('Bearer', 'Token', 'ApiKey', 'Api-Key'):
            with self.subTest(scheme=scheme):
                text = json.dumps({'headers': {'Authorization': scheme + ' ' + HEX, 'Accept': '*/*'}}, indent=1)
                self.assertEqual(json.loads(redact(text, self.state)[0]),
                                 {'headers': {'Authorization': '[REDACTED]', 'Accept': '*/*'}})

    def test_an_escaped_quote_ends_an_api_key_header(self):
        text = json.dumps({'cmd': 'curl -H "Authorization: Api-Key ' + PW + '" https://ornek.test'})
        self.assertEqual(json.loads(redact(text, self.state)[0]),
                         {'cmd': 'curl -H "[REDACTED]" https://ornek.test'})

    def test_prose_and_placeholders_stay_text(self):
        for text in AUTHORIZATION_TEXT:
            for form in (text, json.dumps(text), json.dumps(json.dumps(text))):
                with self.subTest(text=form):
                    self.assertEqual(redact(form, self.state), (form, 0))

    def test_hostile_authorization_runs_stay_linear(self):
        size = 100000
        for text in ('authorization' * 10000, 'authorization"' + ' ' * size + 'x',
                     'authorization": ' * 10000, 'authorization' + '\\' * size + '"',
                     '"authorization": "token ' * 6000, '"authorization": "token' + ' ' * size,
                     '"authorization": "apikey ' + 'a' * size + ' b',
                     '"authorization": "token ' + 'a' * size + '\\' * 20 + 'x',
                     '"authorization": token abcd1234' + '}' * size, '"authorization": token abcd1234,' * 4500,
                     '"authorization": "token ' + 'a' * (size // 2) + ' ' * (size // 2) + 'x'):
            with self.subTest(text=text[:30], length=len(text)):
                self.assertLess(self.seconds(text), 15.0)


if __name__ == '__main__':
    unittest.main()
