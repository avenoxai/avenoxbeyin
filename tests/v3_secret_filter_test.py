"""Opt-in write-path secret filtering; all fixtures are synthetic."""
import base64
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'template/.claude/scripts'))
from beyin_v3_preferences import save
from beyin_v3_secrets import redact
from beyin_v3_sync import SyncEngine


# Intent tables. The same status sentence can also be a synthetic password fixture.
MUST_MASK = (
    'apiKey: abc',
    'API_KEY=abc',
    'clientSecret = "abc"',
    'accessToken: abc',
    'parola: abc',
    'Parola: abc',
    'PAROLA=abc',
    'şifre: abc',
    'Şifre: abc',
    'ŞİFRE: abc',
    'sifre: abc',
    'SIFRE=abc',
    'şifrem: abc',
    'parolası: abc',
    'apiKey: `Synth3ticValue99`',
    'parola: "synthetic pass phrase 98"',
    'setx API_KEY Synth3ticValue99',
    '"privateKey": "abc"',
    'apiKey: Synth3ticValue99',
    'API_KEY=Synth3ticValue99',
    'clientSecret = "Synth3ticValue99"',
    'accessToken: Synth3ticValue99',
    'parola: Synth3ticValue99',
    'Parola: Synth3ticValue99',
    'PAROLA=Synth3ticValue99',
    'şifre: Synth3ticValue99',
    'Şifre: Synth3ticValue99',
    'ŞİFRE: Synth3ticValue99',
    'sifre: Synth3ticValue99',
    'SIFRE=Synth3ticValue99',
    'şifrem: Synth3ticValue99',
    'parolası: Synth3ticValue99',
    '"privateKey": "Synth3ticValue99"',
    'ENCRYPTION_KEY=Synth3ticValue99',
    'APP_SIGNING_KEY="Synth3ticValue99"',
    'masterKey = Synth3ticValue99',
    'DB_SIFRE=Synth3ticValue99',
    'Authorization: apikey Synth3ticValue99',
    'Authorization: Api-Key Synth3ticValue99',
    'setx CLIENT_SECRET "Synth3ticValue99"',
    'setx API_KEY abc',
    'appClientSecret: Synth3ticValue99',
    'Şifre: değiştirilmedi.',
    'Parola: yenilenecek.',
    'Şifre: sentetikdeneme.',
    'Şifre=değiştirilmedi.',
    'Şifre: "değiştirilmedi."',
    'Parola: `yenilenecek.`',
    '"Şifre": "değiştirilmedi."',
    'DB_SIFRE: yenilenecek.',
    'SIFRE:yenilenecek.',
    'Şifre: Yenilenecek.',
    'Şifre: yenilenecek9.',
    'Şifre: yenilenecek!',
    'password: yenilenecek.',
    'Şifre: yenilenecek',
    'Şifre: sen\u200btetikdeneme.',
    'Şi\u200bfre: yenilenecek.',
    'Şifre: değiştirilmedi.9',
    'Şifre: yenilenecek.123',
    'parola: zorbalikxq.',
    'şifre: zorbalikxq.',
    'Parola: değişkenparola.',
)

MUST_KEEP = (
    'Şifre değiştirme ekranı yenilendi.',
    'parola politikası toplantısı yarın',
    'token sayısı 4000 oldu',
    'keyboard: türkçe q',
    'monkey: 3',
    'passwordless giriş açıldı',
    'anahtar teslim proje',
    'Şifre sıfırlama bağlantısı e-postayla gönderildi.',
    'Sifre belirleme adımını kullanıcı tamamladı.',
    'Parola ekranında iki yeni seçenek var.',
    'Yeni API anahtarı yalnızca test ortamında kullanılacak.',
    'Yerel ayarları açmak için kısayolu kullan.',
    'Giriş yöntemi: parola veya güvenlik anahtarı.',
    'şifre: "her ay değiştirilmeli"',
    'ENCRYPTION_KEY_PATH=/etc/keys/app.pem',
    'clientKeyword: description',
    'The keyboard layout is Turkish Q.',
    'Rotate the password every month.',
    'The token count reached 4000.',
    'Set up passwordless sign-in for the demo.',
    'The client key is stored in the keychain.',
    'The master key can be rotated in settings.',
    'API key: `OPENAI_API_KEY` kullanılır.',
    'setx API_KEY komutunu kullan.',
    'Şifre: değiştirilmedi.',
    'Parola: yenilenecek.',
    'Authorization: API-Key credentials are required.',
    'The configuration field clientSecret must be present.',
    'ŞİFRE: yenilenecek.',
    'SIFRE: değiştirilmedi.',
    'sifre: yenilenecek.',
    'şifrem: değiştirilmedi.',
    'parolası: yenilenecek.',
    'PAROLA: değiştirilmedi.',
    'Şifre: değiştirilmiştir.',
    'Şifre: değiştirilmedi',
    'Parola: yenilenecek mi?',
    'Password: unchanged.',
    'The token expires in November.',
    'The signing key rotates monthly.',
    'Update the encryption key after the meeting.',
    'Parola değişikliği ertelendi.',
    'Şifreyi değiştirmek için ayarları aç.',
    'Bir sonraki toplantıda parola konuşulacak.',
    'Şifre: sıfırlanacak.',
    'Parola: güncellendi.',
    'sifre: doğrulandı.',
    'Parola: unchanged.',
)


class SecretFilterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root/'vault'; self.vault.mkdir()
        self.state = root/'state'
        self.engine = SyncEngine(self.vault, self.state)
        self.token = 'sk-' + ('SyntheticOnly' * 3)

    def test_basic_auth_valid_short_credentials_and_plain_prose(self):
        for token in ('YTpi', 'Og==', 'dXNlcjpwYXNz'):
            with self.subTest(token=token):
                self.assertEqual(redact('Authorization: Basic ' + token, self.state),
                                 ('Authorization: [REDACTED]', 1))
        for text in ('Use basic configuration defaults', 'basic authentication',
                     'Basic YWJjZA==', 'Basic not_base64!'):
            self.assertEqual(redact(text, self.state), (text, 0))

    def test_default_off_preserves_text(self):
        result = self.engine.note_create('notes/default.md', 'Demo '+self.token)
        self.assertEqual(result['secrets_redacted'], 0)
        self.assertIn(self.token, (self.vault/'notes/default.md').read_text())

    def test_enabled_filter_redacts_all_three_write_paths_and_reports_health(self):
        save(self.vault, {'secret_filter': True})
        reference = self.vault/'reference.md'; reference.write_text('Synthetic reference.\n')
        self.engine.sync()
        note = self.engine.note_create('notes/filtered.md', 'Demo '+self.token)
        task = self.engine.task_create('tasks/filtered.md', 'Bearer '+'x'*24,
            {'id':'filtered-task','title':'Synthetic','status':'active','owner':'Synthetic Owner'})
        receipt = self.engine.receipt('filtered-event', 'api_key='+self.token,
                                      ['reference.md'], 'codex')
        for result in (note, task, receipt):
            self.assertGreaterEqual(result['redacted'], 1)
            self.assertNotIn(self.token, (self.vault/result['source']).read_text())
            self.assertIn('[REDACTED]', (self.vault/result['source']).read_text())
        doctor = subprocess.run([sys.executable, str(ROOT/'scripts/beyin_v3.py'), '--vault', str(self.vault),
                                 '--state', str(self.state), 'doctor'], capture_output=True, text=True)
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        self.assertGreaterEqual(json.loads(doctor.stdout)['secret_filter']['total'], 3)
        from beyin_v3_hook import drain_queue
        drain_queue(self.vault, self.state)
        hook_health = json.loads((self.state/'hook-health.json').read_text(encoding='utf-8'))
        self.assertGreaterEqual(hook_health['sync']['secrets_redacted'], 3)

    def test_builtin_patterns_cover_documented_token_families(self):
        values = [
            'ghp_' + 'A'*24,
            'github_pat_' + 'B'*24,
            'sk-proj-' + 'A'*24,
            'sk-admin-' + 'B'*24,
            'hf_' + 'D'*34,
            'ASIA' + 'E'*16,
            'sk-' + 'C'*24,
            'AKIA' + 'D'*16,
            'Bearer ' + 'e'*24,
            'password=synthetic-password',
            'password' + ' '*24 + '= synthetic-password',
            '-----BEGIN PRIVATE KEY-----\nSYNTHETIC\n-----END PRIVATE KEY-----',
        ]
        filtered, count = redact('\n'.join(values), self.state)
        self.assertEqual(count, len(values))
        self.assertNotIn('SYNTHETIC', filtered)
        self.assertEqual(filtered.count('[REDACTED]'), len(values))
        clean = 'Temiz bir Turkce ve English sentence; anahtar degeri icermiyor.'
        self.assertEqual(redact(clean, self.state), (clean, 0))

    def test_provider_token_formats_are_redacted(self):
        """#151: provider formats the dashed sk- pattern never saw. Repeated characters
        keep every fixture structurally valid and impossible as a real credential."""
        values = [
            'sk_live_' + '1'*24,
            'sk_test_' + '2'*24,
            'rk_live_' + '3'*24,
            'xoxb-' + '3'*12 + '-' + '4'*13 + '-' + 'a'*24,
            'xoxp-' + '3'*12 + '-' + '4'*12 + '-' + '5'*12 + '-' + 'a'*24,
            'xapp-1-' + 'A'*11 + '-' + '6'*13 + '-' + 'b'*64,
            'AIza' + 'C'*35,
            'AIza' + 'C'*33 + '-_',
            'npm_' + 'D'*36,
            'SG.' + 'E'*22 + '.' + 'F'*43,
            'eyJhbGciOiJIUzI1NiJ9.' + 'G'*24 + '.' + 'H'*24,
            'eyJhbGciOiJSU0EtT0FFUCJ9.' + 'I'*20 + '.' + 'J'*16 + '.' + 'K'*30 + '.' + 'L'*22,
            'M' + 'T'*25 + '.' + 'G'*6 + '.' + 'x'*38,
            'N' + 'z'*23 + '.' + 'Y'*6 + '.' + 'q'*27,
            'sk-' + '1'*20 + '-',
            'sk-' + '2'*20 + '_',
            'npm_' + '3'*36,
            'https://user:@example.com/endpoint',
        ]
        for value in values:
            with self.subTest(value=value[:12]):
                for text in (value, f'Anahtar: {value} (sentetik).', f'"{value}"', f'key={value}&x=1'):
                    filtered, count = redact(text, self.state)
                    self.assertGreaterEqual(count, 1)
                    self.assertNotIn(value, filtered)
                    self.assertNotIn(value[8:], filtered)

    def test_webhook_urls_and_more_provider_formats_are_redacted(self):
        """Formats from the gitleaks default rules; repeated characters as above."""
        values = [
            'hooks.slack.com/services/T' + 'A'*10 + '/B' + 'B'*10 + '/' + 'c'*24,
            'https://discord.com/api/webhooks/' + '1'*18 + '/' + 'd'*68,
            'https://canary.discord.com/api/v10/webhooks/' + '4'*19 + '/' + 'k'*68,
            '2'*10 + ':AA' + 'e'*33,
            'shpat_' + 'f'*32,
            'shpss_' + '0'*32,
            'dop_v1_' + 'a'*64,
            'dor_v1_' + 'b'*64,
            'pypi-AgEIcHlwaS5vcmc' + 'g'*60,
            'lin_api_' + 'h'*40,
            'dp.pt.' + 'i'*43,
            'ntn_' + '3'*11 + 'j'*35,
        ]
        for value in values:
            with self.subTest(value=value[:12]):
                for text in (value, f'Anahtar: {value} (sentetik).', f'"{value}"', f'key={value}&x=1'):
                    filtered, count = redact(text, self.state)
                    self.assertGreaterEqual(count, 1)
                    self.assertNotIn(value, filtered)
                    self.assertNotIn(value[8:], filtered)
        for text in ('Webhook adresi hooks.slack.com/services/ altında oluşturulur.',
                     'https://hooks.slack.com/services/T000/B000/XXXX',
                     'https://discord.com/api/webhooks/123/abc',
                     'shpat_' + 'f'*31, 'lin_api_ anahtarı', 'dop_v1_' + 'g'*64,
                     'saat 12:30:AA', 'build 1234567:Abc', 'ntn_' + '3'*5):
            with self.subTest(text=text[:24]):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_sentry_organization_token_is_redacted(self):
        # Sentry organization auth tokens (SENTRY_AUTH_TOKEN in CI): sntrys_, a base64 JSON
        # claim that opens with eyJ, an underscore and a 43-character secret.
        claim = base64.b64encode(json.dumps({'iat': 1766000000.0, 'url': 'https://sentry.io',
                                             'region_url': 'https://us.sentry.io', 'org': 'acme'}).encode()).decode()
        value = 'sntrys_' + claim + '_' + 'k' * 43
        for text in (value, f'Anahtar: {value} (sentetik).', f'"{value}"', f'key={value}&x=1'):
            with self.subTest(text=text[:12]):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(claim, filtered)
                self.assertNotIn('k' * 43, filtered)
        for text in ('sntrys_ önekiyle başlar', 'sntrys_' + claim, 'sntrys_eyJ_' + 'k' * 43):
            with self.subTest(text=text[:24]):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_sentry_organization_token_ends_where_its_secret_does(self):
        # The claim keeps its base64 padding, so the org name decides whether = precedes the secret.
        paddings = set()
        for org in ('acme', 'acme1', 'acme12'):
            claim = base64.b64encode(json.dumps({'iat': 1766000000.0, 'url': 'https://sentry.io',
                                                 'org': org}).encode()).decode()
            paddings.add(claim.count('='))
            value = 'sntrys_' + claim + '_' + 'k' * 43
            with self.subTest(org=org):
                self.assertEqual(redact(value + '.', self.state), ('[REDACTED].', 1))
                for text in (value + 'k', value + '_x', 'sntrys_' + claim.replace('eyJ', 'abc', 1) + '_' + 'k' * 43):
                    self.assertEqual(redact(text, self.state), (text, 0))
        self.assertEqual(paddings, {0, 1, 2})

    def test_planetscale_sentence_punctuation(self):
        for size in (32, 43, 64):
            token = 'pscale_pw_' + 'x.y' + 'a' * (size - 3)
            for punctuation in ('.', '...', '!,', ''):
                with self.subTest(size=size, punctuation=punctuation):
                    self.assertEqual(redact('Use ' + token + punctuation, self.state),
                                     ('Use [REDACTED]' + punctuation, 1))

    def test_infrastructure_and_platform_token_formats_are_redacted(self):
        """More fixed-prefix formats from the gitleaks default rules. Each one passed through
        untouched when it stood alone, outside a NAME=value assignment."""
        values = [
            'pplx-' + 'a'*48,
            'hvs.' + 'b'*95,
            'hvb.' + 'c'*140,
            'd'*14 + '.atlasv1.' + 'e'*65,
            'glrt-' + 'f'*20,
            'gldt-' + 'g'*20,
            'glptt-' + 'a'*40,
            'glft-' + 'h'*20,
            'gloas-' + 'i'*64,
            'glc_' + 'j'*40,
            'glsa_' + 'k'*32 + '_' + 'b'*8,
            'AGE-SECRET-KEY-1' + 'Q'*58,
            'sntryu_' + 'c'*64,
            'pscale_tkn_' + 'l'*43,
            'pscale_pw_' + 'm'*43,
            'PMAK-' + 'd'*24 + '-' + 'e'*34,
            'pul-' + 'f'*40,
            'HRKU-AA' + 'n'*58,
            'dapi' + 'a'*32,
            'ops_eyJ' + 'o'*260,
            'pnu_' + 'p'*36,
            'ico-' + 'q'*32,
            'rdme_' + 'r'*70,
            'AKCp' + 's'*69,
            'dt0c01.' + 'T'*24 + '.' + 'U'*64,
            'tk-us-' + 'v'*48,
            'sk_prod_' + '4'*24,
        ]
        for value in values:
            with self.subTest(value=value[:12]):
                for text in (value, f'Anahtar: {value} (sentetik).', f'"{value}"', f'key={value}&x=1'):
                    filtered, count = redact(text, self.state)
                    self.assertGreaterEqual(count, 1)
                    self.assertNotIn(value, filtered)
                    self.assertNotIn(value[8:], filtered)
        for text in ('pplx-' + 'a'*47, 'hvs.' + 'b'*20, 'pul-' + 'g'*40, 'dapi' + 'g'*32,
                     'AGE-SECRET-KEY-1' + 'B'*58, 'rdme_' + 'R'*70, 'ico-' + 'q'*31,
                     'tk-us-' + 'v'*10, 'glrt- anahtarı runner kaydında kullanılır',
                     'pscale_tkn_ ile başlayan anahtar', 'sk_production_helper_function',
                     'dapi_client_helper and pnu_ prefix'):
            with self.subTest(text=text[:24]):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_cloud_and_commerce_token_formats_are_redacted(self):
        """Further gitleaks default rules: Azure AD client secrets, Twilio, Atlassian, Brevo,
        RubyGems, Alibaba, Fly.io, Clojars, Hugging Face org, OpenShift, EasyPost, Duffel,
        Shippo, Frame.io, Square and Adobe. Each one passed through untouched when it stood
        alone, outside a NAME=value assignment."""
        values = [
            'abc8Q~' + 'Ab1_~.-x'*4,
            'SK' + '0123456789abcdef'*2,
            'ATATT3' + 'xA9_-='*31,
            'xkeysib-' + 'a1'*32 + '-' + 'Zx9'*5 + 'q',
            'rubygems_' + 'ab12'*12,
            'LTAI' + 'aB3'*6 + 'xy',
            'fo1_' + 'aB3_-'*8 + 'aBc',
            'fm2_' + 'aB3+/'*21,
            'fm1r_' + 'aB3+/'*21,
            'CLOJARS_' + 'ab12'*15,
            'api_org_' + 'abcdefghij'*3 + 'abcd',
            'sha256~' + 'aB3_-'*8 + 'aBc',
            'EZAK' + 'ab3'*18,
            'duffel_test_' + 'aB3_-'*8 + 'aBc',
            'shippo_live_' + 'ab12'*10,
            'fio-u-' + 'aB3_'*16,
            'EAAA' + 'aB3_-'*12,
            'sq0atp-' + 'aB3_-'*5,
            'p8e-' + 'aB3d'*8,
        ]
        for value in values:
            with self.subTest(value=value[:12]):
                for text in (value, f'Anahtar: {value} (sentetik).', f'"{value}"', f'key={value}&x=1'):
                    filtered, count = redact(text, self.state)
                    self.assertGreaterEqual(count, 1)
                    self.assertNotIn(value, filtered)
                    self.assertNotIn(value[8:], filtered)
        for text in ('SK' + 'g'*32, 'SK' + 'a'*31, 'xSK' + 'a'*32, 'LTAI' + 'a'*19,
                     'rubygems_' + 'g'*48, 'sha256~' + 'a'*20, 'shippo_live_' + 'g'*40,
                     'EAAA' + 'a'*21, 'abcdQ~' + 'a'*32, 'ATATT3' + 'a'*20,
                     'sha256~ özeti dosya adında', 'api_org_ önekli kuruluş anahtarı',
                     'EAAA ile başlayan Square anahtarı', 'fo1_ ve fm2_ Fly.io önekleri'):
            with self.subTest(text=text[:24]):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_every_doppler_token_type_is_redacted(self):
        # Doppler writes the token type after dp.: personal (pt), service (st), service account
        # (sa), CLI (ct), SCIM and audit tokens; a CI pipeline usually holds a service token.
        for kind in ('pt', 'st', 'sa', 'ct', 'scim', 'audit'):
            value = f'dp.{kind}.' + 'Ab3' * 14 + 'x'
            for text in (value, f'DOPPLER_TOKEN: {value} (sentetik).', f'"{value}"'):
                with self.subTest(text=text[:16]):
                    filtered, count = redact(text, self.state)
                    self.assertGreaterEqual(count, 1)
                    self.assertNotIn(value[6:], filtered)
        for text in ('dp.st. önekli servis anahtarı', 'dp.xx.' + 'Ab3' * 14 + 'x', 'dp.st.' + 'Ab3' * 10):
            with self.subTest(text=text[:16]):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_doppler_service_token_with_its_config_name_is_redacted(self):
        # The documented formats (docs.doppler.com/reference/auth-token-formats): a service token
        # names its config after st., a service account identity token is said., and the key is
        # 40 to 44 characters long.
        key = 'Ab3' * 14 + 'xY'
        for value in (f'dp.st.prd.{key[:43]}', f'dp.st.dev_personal-2.{key[:40]}', f'dp.said.{key}',
                      f'dp.ct.{key[:40]}', f'dp.pt.{key}'):
            with self.subTest(text=value[:16]):
                self.assertEqual(redact(f'Anahtar {value}.', self.state), ('Anahtar [REDACTED].', 1))
        for text in (f'dp.st.{key[:39]}', f'dp.st.prd.{key}z', f'dp.ct.prd.{key}', f'dp.st.Üretim.{key}',
                     f'dp.st.{"a" * 36}.{key}', 'dp.st.prd.log dosyası'):
            with self.subTest(text=text[:24]):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_dashed_keys_redact_next_to_punctuation(self):
        """#221: a key ending in - or _ was cut short at a word boundary, and a stricter boundary
        must not let a key at the end of a sentence or after a period or dash through."""
        values = ['sk-' + 'A'*19 + '-', 'sk-proj-' + 'B'*40 + '_' + 'C'*20 + '-',
                  'sk-ant-api03-' + 'D'*60 + 'AA', 'npm_' + 'E'*36]
        for value in values:
            for text in (f'Anahtar {value}.', f'Anahtar {value}, sonra', f'cfg.{value} x', f'x-{value} y',
                         f'({value})', f'{value}_x' if value.startswith('npm_') else f'"{value}"'):
                with self.subTest(text=text[:24]):
                    filtered, count = redact(text, self.state)
                    self.assertGreaterEqual(count, 1)
                    self.assertNotIn(value[4:], filtered)

    def test_hugging_face_token_has_a_fixed_length(self):
        """#227: hf_ tokens are 34 characters; shorter or longer hf_ identifiers stay."""
        token = 'hf_' + 'aB3' * 11 + 'z'
        for text in (token, f'HF_TOKEN={token}', f'{token}_x', f'cfg.{token}.'):
            with self.subTest(text=text[:12]):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(token[3:], filtered)
        for text in ('hf_TransformersAutoModelLoader', 'hf_hub_download_with_retry_and_cache',
                     'hf_' + 'A' * 40):
            with self.subTest(text=text[:12]):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_public_certificate_is_not_a_secret(self):
        """#227: a certificate is public by design; only private key blocks are redacted."""
        cert = '-----BEGIN CERTIFICATE-----\nMIIBsyntheticPublicCertificate\n-----END CERTIFICATE-----'
        self.assertEqual(redact(cert, self.state), (cert, 0))

    def test_oauth_client_and_webhook_signing_secrets_are_redacted(self):
        """Google OAuth client secrets, Stripe/Svix webhook signing secrets and Supabase secret
        keys have a fixed prefix. Each one passed through untouched when it stood alone, outside
        a NAME=value assignment, for example pasted from a console page or a .env diff."""
        values = [
            'GOCSPX-' + 'a1B2c3D4'*3 + 'e5F6',
            'whsec_' + 'g7H8i9J0'*4,
            'whsec_' + 'K1l2M3n4'*5 + 'o5+/p6Q7r8S9t0=',
            'sb_secret_' + 'u1V2w3X4'*3 + 'y5Z6_-a',
        ]
        for value in values:
            with self.subTest(value=value[:12]):
                for text in (value, f'Anahtar: {value} (sentetik).', f'"{value}"', f'key={value}&x=1'):
                    filtered, count = redact(text, self.state)
                    self.assertGreaterEqual(count, 1)
                    self.assertNotIn(value, filtered)
        for text in ('GOCSPX- önekli istemci sırrı', 'whsec_ ile başlayan imza sırrı',
                     'sb_secret_ anahtarı', 'GOCSPX-short', 'whsec_short1', 'sb_secret_short'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_ai_provider_and_registry_tokens_are_redacted(self):
        """Groq, xAI, Replicate and NVIDIA API keys, Docker Hub and Supabase personal access
        tokens and Google OAuth access tokens have a fixed prefix. Each one passed through
        untouched when it stood alone, outside a NAME=value assignment."""
        values = [
            'gsk_' + 'a1B2c3D4'*6 + 'e5F6',
            'xai-' + 'g7H8i9J0'*9 + 'k1L2_m3N',
            'r8_' + 'o4P5q6R7'*4 + 's8T-_',
            'nvapi-' + 'u9V0w1X2'*7 + 'y3Z4_-a5',
            'dckr_pat_' + 'b6C7d8E9'*3 + 'f0-',
            'sbp_' + 'c0ffee12'*5,
            'ya29.' + 'a0AfH6SM'*12 + '_-x9',
        ]
        for value in values:
            with self.subTest(value=value[:12]):
                for text in (value, f'Anahtar: {value} (sentetik).', f'"{value}"', f'key={value}&x=1'):
                    filtered, count = redact(text, self.state)
                    self.assertGreaterEqual(count, 1)
                    self.assertNotIn(value, filtered)
        for text in ('gsk_ önekli Groq anahtarı', 'xai- ile başlayan anahtar', 'r8_ Replicate jetonu',
                     'nvapi- anahtarı', 'dckr_pat_ erişim jetonu', 'sbp_ jetonu', 'ya29. erişim jetonu',
                     'gsk_short1', 'xai-short1', 'r8_short1', 'nvapi-short1', 'dckr_pat_short1',
                     'sbp_short1', 'ya29.short',
                     'Model xai-grok-4 ve xai-grok-3-mini-fast-beta denendi; xai-org/grok-1 deposu açık.',
                     'pip install xai-sdk sonra xai-sdk-python örneği',
                     'ya29.example adresi bir jeton değil'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_webhook_secret_and_supabase_keys_leave_no_tail_and_publishable_key_stays(self):
        """whsec_, sb_secret_ and sbp_ are masked whole at a sentence end and inside inline
        code or quotes. A Supabase publishable key is meant for the browser and stays text, as
        do a test fixture name and an identifier that only starts with sbp_."""
        values = ['whsec_' + 'g7H8i9J0'*4, 'sb_secret_' + 'u1V2w3X4'*3 + 'y5Z6_-a', 'sbp_' + 'c0ffee12'*5]
        for value in values:
            for text, expected in ((f'Anahtar {value}.', 'Anahtar [REDACTED].'),
                                   (f'`{value}`', '`[REDACTED]`'),
                                   (f"'{value}',", "'[REDACTED]',"),
                                   (f'({value})!', '([REDACTED])!')):
                with self.subTest(text=text[:16]):
                    self.assertEqual(redact(text, self.state), (expected, 1))
        for text in ('sb_publishable_' + 'u1V2w3X4'*3 + 'y5Z6_-a', 'whsec_test', 'whsec_test_value',
                     'sbp_init_project_config', 'sbp_' + 'c0ffee12'*5 + 'x'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_labelled_evm_private_key_is_redacted(self):
        """An EVM private key is 64 hex digits, with or without 0x. NAME=value forms were
        already masked; a space in place of the separator, the short privkey/priv_key names,
        a _HEX suffix and the separator-free Turkish özel anahtar label left the key in the note.
        The EVM rule masks just the value. Existing assignment rules still mask the full assignment."""
        key = 'a9e3'*8 + '7f1c'*8
        for label, value in (('privkey=', '0x' + key), ('priv_key: ', '0x' + key),
                             ('PRIV_KEY=', key), ('ETH_PRIVKEY=', '0x' + key),
                             ('PRIVATE_KEY_HEX=', '0x' + key), ('private key ', '0x' + key),
                             ('Private Key ', key), ('walletPrivKey = ', '0x' + key),
                             ('özel anahtar ', '0x' + key), ('Özel anahtarım ', '0x' + key),
                             ('ÖZEL ANAHTAR ', key), ('ozel anahtari ', '0x' + key)):
            for before, after in (('', ''), ('`', '`.'), ('"', '",'), ('', '.')):
                text = f'{label}{before}{value}{after}'
                with self.subTest(text=text[:24]):
                    self.assertEqual(redact(text, self.state), (f'{label}{before}[REDACTED]{after}', 1))
        for label, value in (('özel anahtar: ', '0x' + key), ('ÖZEL ANAHTAR: ', key)):
            for wrapper, suffix, expected in (('', '', ''), ('`', '.', '.'), ('"', ',', ','), ('', '.', '')):
                with self.subTest(label=label, wrapper=wrapper, suffix=suffix):
                    text = f'{label}{wrapper}{value}{wrapper}{suffix}'
                    self.assertEqual(redact(text, self.state), ('[REDACTED]' + expected, 1))
        for text in (f'"privKey": "0x{key}"', f'{{\\"privkey\\": \\"0x{key}\\"}}',
                     f'Notes\nprivate key 0x{key}\nnext line'):
            with self.subTest(text=text[:24]):
                filtered, count = redact(text, self.state)
                self.assertEqual(count, 1)
                self.assertNotIn(key[-8:], filtered)

    def test_unlabelled_or_differently_labelled_64_hex_stays_text(self):
        """A transaction hash, a block hash and a SHA-256 digest have the private key's shape,
        so 64 hex digits are masked only right after a private-key label. pk= stays text: a
        table keyed by transaction hash writes pk=0x... too. A 40-digit address, a 128-digit
        public key and a run one digit off stay text even after the label."""
        key = 'a9e3'*8 + '7f1c'*8
        for text in (f'0x{key}', f'tx: 0x{key}', f'Tx hash 0x{key} onaylandı.', f'block hash: 0x{key}',
                     f'sha256: {key}', f'SHA-256 özeti `{key}`', f'pk=0x{key}',
                     f'private key fingerprint: {key}', f'Private key for 0x{key[:40]}',
                     f'private key 0x{key[:40]}', f'public key: 0x04{key}{key}',
                     f'private key 0x{key}{key}', f'privkey=0x{key[:-1]}', f'privkey=0x{key}a',
                     f'private_key_path: /home/u/{key}.pem', f'unprivkey 0x{key}'):
            with self.subTest(text=text[:24]):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_overlapping_provider_tokens_are_redacted_as_one_span(self):
        nvidia = 'nvapi-' + 'm7Z2'*10 + '-sk-' + 'r4'*10
        replicate = 'r8_' + 'm7Z2'*9 + 'Q'
        for form, value in (
            ('existing pattern inside new token', nvidia),
            ('existing pattern inside normalized new token', nvidia.replace('nvapi-', 'nva\u200bpi-')),
            ('new pattern inside existing token', 'sk-d9-' + replicate),
            ('new pattern inside new token', 'nvapi-' + 'q2'*11 + 'q-' + replicate),
        ):
            with self.subTest(form=form):
                self.assertEqual(redact(f'Before ({value}), after.', self.state),
                                 ('Before ([REDACTED]), after.', 1))

    def test_overlapping_matches_of_the_same_provider_pattern(self):
        token = 'ya29.' + 'h7m3'*4 + '-ya29.' + 'n4Z2'*5
        for value in (token, token.replace('ya29.', 'ya\u200b29.')):
            with self.subTest(normalized=value != token):
                self.assertEqual(redact(f'Before ({value}), after.', self.state),
                                 ('Before ([REDACTED]), after.', 1))

    def test_provider_patterns_leave_ordinary_text_and_identifiers_alone(self):
        png = ('data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk'
               'YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==')
        clean = [
            'Bugün Şifre ekranını düzelttik; Müşteri Arşiv klasörü yerinde kaldı.',
            'We shipped the release notes and moved the sk_live rotation doc to the wiki.',
            'commit 1f0e9d3c2b4a5968778695a4b3c2d1e0f9a8b7c6 fixed the updater',
            'id 123e4567-e89b-12d3-a456-426614174000 and 00000000-0000-0000-0000-000000000000',
            png,
            'eyJhbGciOiJIUzI1NiJ9 alone is only a header, not a token',
            '[Kurulum rehberi](https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/INSTALL.md#windows-kurulumu)',
            '![diagram](assets/Mxxxxxxxxxxxxxxxxxxxxxxxxx.abcdef.png)',
            'com.Mycompanyinternalservicesxx.abcdef.somethingveryverylongidentifier.Main',
            'npm_config_registry=https://registry.npmjs.org/ and npm_package_version',
            'task_live_rotation_helper_function and desk_test_fixture_loader_value',
            'xoxb- tokens are Slack bot tokens; AIza keys belong to Google; SG. keys to SendGrid.',
            'MNOPQRSTUVWXYZabcdefghijkl.mnopqr is a sentence fragment, not a token.',
        ]
        for text in clean:
            with self.subTest(text=text[:30]):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_enabled_filter_keeps_a_stripe_key_out_of_receipt_and_index(self):
        """#151 end to end: the key reached both the receipt file and memory.sqlite3."""
        save(self.vault, {'secret_filter': True})
        reference = self.vault/'reference.md'; reference.write_text('Synthetic reference.\n')
        self.engine.sync()
        key = 'sk_live_' + '1'*24
        result = self.engine.receipt('stripe-event', 'Rotated '+key+' today.', ['reference.md'], 'codex')
        self.assertGreaterEqual(result['redacted'], 1)
        self.engine.sync()
        self.assertNotIn(key, (self.vault/result['source']).read_text(encoding='utf-8'))
        for database in self.state.rglob('*.sqlite3*'):
            self.assertNotIn(key.encode(), database.read_bytes(), database.name)

    def test_custom_state_literal_is_redacted_and_never_written_to_health(self):
        save(self.vault, {'secret_filter': True})
        self.state.mkdir(parents=True, exist_ok=True)
        literal = 'CUSTOM-SYNTHETIC-CANARY'
        (self.state/'secret-patterns.txt').write_text(literal+'\n', encoding='utf-8')
        result = self.engine.note_create('knowledge/custom.md', 'Value '+literal)
        self.assertEqual(result['secrets_redacted'], 1)
        self.assertNotIn(literal, (self.vault/'knowledge/custom.md').read_text())
        database = (self.state/'secret-filter.sqlite3').read_bytes()
        self.assertNotIn(literal.encode(), database)

    def test_custom_literals_reuse_format_mapping_until_text_changes(self):
        from unittest.mock import patch
        import beyin_v3_secrets as secrets

        self.state.mkdir(exist_ok=True)
        (self.state / 'secret-patterns.txt').write_text(
            'AbsentOne\nAbsentTwo\nFixtureAA1\nAbsentThree\nFixtureBB2\n',
            encoding='utf-8', newline='\n')
        text = '\ufeffILIK FixtureA\u2060A1 and FixtureB\u2060B2.'
        after_first = '\ufeffILIK [REDACTED] and FixtureB\u2060B2.'
        with patch.object(secrets, '_without_format', wraps=secrets._without_format) as normalize:
            self.assertEqual(redact(text, self.state), ('\ufeffILIK [REDACTED] and [REDACTED].', 2))
        processed_bodies = [call.args[0] for call in normalize.call_args_list
                            if call.args[0].startswith('\ufeff')]
        self.assertEqual(processed_bodies, [text, after_first])

    def test_quoted_json_secrets_are_redacted_and_natural_text_preserved(self):
        """JSON credentials must be redacted while natural text phrases with spaces are not."""
        fixtures = [
            ('{"api_key": "synthetic_key_123456"}', 'synthetic_key_123456'),
            ('{"access_token": "synthetic_token_123"}', 'synthetic_token_123'),
            ('{"token": "synthetic_token_val_123"}', 'synthetic_token_val_123'),
            ('{"secret": "synthetic_secret_val_123"}', 'synthetic_secret_val_123'),
            ('{"password": "synthetic_password_123"}', 'synthetic_password_123'),
            ('{"passwd": "synthetic_passwd_val_123"}', 'synthetic_passwd_val_123'),
            ('{\'api_key\': \'synthetic_key_123456\'}', 'synthetic_key_123456'),
            ('api_key: "synthetic_key_123456"', 'synthetic_key_123456'),
        ]
        for text, secret in fixtures:
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(secret, filtered)
                self.assertIn('[REDACTED]', filtered)

        natural_phrases = [
            'password: "must be rotated every month"',
            '{"password": "must be rotated every month"}',
            'secret: "follow the instructions carefully"',
        ]
        for phrase in natural_phrases:
            with self.subTest(phrase=phrase):
                filtered, count = redact(phrase, self.state)
                self.assertEqual(count, 0)
                self.assertEqual(filtered, phrase)

    def test_turkish_camel_case_and_key_family_names_are_redacted(self):
        fixtures = [
            ('clientSecret: Synth3ticValue99', 'Synth3ticValue99'),
            ('ENCRYPTION_KEY=Synth3ticValue99', 'Synth3ticValue99'),
            ('APP_SIGNING_KEY="Synth3ticValue99"', 'Synth3ticValue99'),
            ('masterKey = Synth3ticValue99', 'Synth3ticValue99'),
            ('şifre: Synth3ticValue99', 'Synth3ticValue99'),
            ('Parola=Synth3ticValue99', 'Synth3ticValue99'),
            ('DB_SIFRE=Synth3ticValue99', 'Synth3ticValue99'),
            ('Authorization: apikey Synth3ticValue99', 'Synth3ticValue99'),
            ('Authorization: Api-Key Synth3ticValue99', 'Synth3ticValue99'),
        ]
        for text, secret in fixtures:
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(secret, filtered)
        for text in ('şifre: "her ay değiştirilmeli"', 'ENCRYPTION_KEY_PATH=/etc/keys/app.pem',
                     'Parola sıfırlama ekranı düzeltildi.', 'clientKeyword: description'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_turkish_password_spellings_and_possessives(self):
        for name in ('ŞİFRE', 'Şifre', 'şifre', 'SIFRE', 'sifre', 'şifrem', 'parolası'):
            with self.subTest(name=name):
                self.assertEqual(redact(f'{name}: Synth3ticValue99', self.state),
                                 ('[REDACTED]', 1))

    def test_prefixed_camel_case_names_are_redacted(self):
        value = 'Synth3ticValue99xyz'
        for text in ('"refreshToken": "%s"', 'authToken: %s', 'githubToken=%s', 'botToken=%s',
                     'dbPassword: %s', '"adminPassword": "%s"', 'appSecret = "%s"',
                     'jwtSecret: %s', 'stripeSecretKey: %s', 'openaiApiKey: %s',
                     '//registry.npmjs.org/:_authToken=%s', '_authToken: %s'):
            with self.subTest(text=text):
                filtered, count = redact(text % value, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(value, filtered)
        for text in ('maxTokens: 4096', 'padToken = eosToken', 'passwordHash: sha256',
                     'showPassword: false', 'publicKey: Synth3ticValue99xyz',
                     'tokenizer.padToken = tokenizer.eosToken', 'Tokenizer: Synth3ticValue99xyz',
                     'NOTOKENS: Synth3ticValue99xyz', '_maxTokens: 4096', '_passwordHash: sha256'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_underscored_names_hide_no_other_match(self):
        # The value of `_authToken` may be the command or the label of a secret that was masked
        # before the underscored names were known: it stays masked.
        value = 'Synth3ticValue99xyz'
        for text in ('_authToken: redis-cli -a %s ping', '_dbPassword=mysqldump -p%s db', '_apiSecret = sshpass -p %s ssh h',
                     '`_authToken`: **şifre:** %s', '_authToken=\\n`token`: `%s`'):
            with self.subTest(text=text):
                self.assertNotIn(value, redact(text % value, self.state)[0])
        (self.state / 'secret-patterns.txt').write_text('S3ntetik;Deger99\n', encoding='utf-8')
        self.assertNotIn('Deger99', redact('_authToken=S3ntetik;Deger99', self.state)[0])

    def test_npmrc_line_that_names_a_variable_stays_text(self):
        for text in ('//registry.npmjs.org/:_authToken=${NPM_TOKEN}', '`//registry.npmjs.org/:_authToken=${NPM_TOKEN}`.',
                     '//registry.npmjs.org/:_authToken="${NPM_TOKEN}"', '_authToken=<jeton-buraya>', '_authToken=[REDACTED]',
                     '_padToken: Synth3ticValue99xyz'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))
        self.assertNotIn('Synth3tic', redact('_authToken=${NPM_TOKEN}Synth3ticValue99xyz', self.state)[0])

    def test_an_old_mask_hides_no_neighbour(self):
        value = 'Xy7kL9amN2pQ'
        words = 'legal winner thank year wave sausage worth useful legal winner thank yellow'
        for text in ('docker login token: "[REDACTED]" -p %s', '**şifre**:\n%s,token: [REDACTED]', '<password>token: [REDACTED],%s</password>',
                     'DB=%s_password=[REDACTED]', '**şifre**:\n%s;mnemonic: ' + words, '**token:** `password: [REDACTED],%s`'):
            with self.subTest(text=text):
                self.assertNotIn(value, redact(text % value, self.state)[0])
        for text in ('{"parola": "[REDACTED]"}', "{'parola': '[REDACTED]'}", '{\\"parola\\": \\"[REDACTED]\\"}', 'github_token: [REDACTED]\nşifre: "[REDACTED]"', 'API_KEY=[REDACTED]'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_api_key_authorization_preserves_prose(self):
        prose = 'Authorization: API-Key credentials are required.'
        self.assertEqual(redact(prose, self.state), (prose, 0))
        quoted_header = 'curl -H "Authorization: Api-Key Synth3ticValue99"'
        self.assertEqual(redact(quoted_header, self.state), ('curl -H "[REDACTED]"', 1))

    def test_write_filter_intent_tables(self):
        save(self.vault, {'secret_filter': True})
        # Preserve the S3 row numbers so a change in either direction is visible.
        mask_misses = {*range(1, 15), 16, 18, 41, 43, 44}
        for row, text in enumerate(MUST_MASK, 1):
            with self.subTest(table='must mask', row=row, text=text):
                expected = (text, 0) if row in mask_misses else ('[REDACTED]', 1)
                self.assertEqual(self.engine._protect(text), expected)

        keep_misses = {36: '[REDACTED]', 37: '[REDACTED] mi?', 38: '[REDACTED]'}
        for row, text in enumerate(MUST_KEEP, 1):
            with self.subTest(table='must keep', row=row, text=text):
                expected = (keep_misses[row], 1) if row in keep_misses else (text, 0)
                self.assertEqual(self.engine._protect(text), expected)

    def test_status_line_in_note_and_literal_override(self):
        save(self.vault, {'secret_filter': True})
        status = 'Şifre: değiştirilmedi.'
        body = status + '\r\nŞİFRE: Synth3ticValue99\nSon satır.\u200b'
        result = self.engine.note_create('notes/status.md', body)
        self.assertEqual(result['secrets_redacted'], 1)
        content = (self.vault / result['source']).read_text(encoding='utf-8')
        self.assertIn(status + '\n[REDACTED]\nSon satır.', content)
        self.assertNotIn('Synth3ticValue99', content)
        self.assertEqual(redact(status, self.state), ('[REDACTED]', 1))
        (self.state / 'secret-patterns.txt').write_text('değiştirilmedi.\n', encoding='utf-8')
        self.assertEqual(self.engine._protect(status), ('Şifre: [REDACTED]', 1))

    def test_quoted_windows_tool_paths_keep_password_flags_redacted(self):
        value = 'Synth3ticValue99xyz'
        base = 'C:\\Program Files\\Araclar\\'
        for command in ('& "%smysql.exe" -u root -p%s app', "& '%smysqldump.exe' -uroot -p%s app",
                        '& "%sdocker.exe" login -u ci -p %s', '& "%sredis-cli.exe" -a %s ping',
                        '"%ssshpass.exe" -p %s ssh host', '& "%scurl.exe" -u admin:%s https://ornek.test'):
            self.assert_flag_value_masked(command % (base, value), value)
        for text in ('& "%smysql.exe" -u root -p app' % base, '& "%sdocker.exe" run -p 8080:80 nginx' % base,
                     'find . -name "mysql" -print', 'where "curl.exe" ve sonra mkdir -u deneme'):
            self.assert_flag_text_kept(text)

    def test_a_tool_path_given_to_another_command_is_no_password_flag(self):
        base = 'C:\\Program Files\\Araclar\\'
        for text in ('find . -name "mysql.exe" -print', "find /c -iname 'mysqldump.exe' -print0 | xargs ls",
                     'find . -name "mysql.exe" -prune -o -print', 'find . -name mysql.exe -print',
                     'find . -name "sshpass.exe" -print', 'find . -name "mysql.exe" -perm 755',
                     'if (Test-Path "%ssqlcmd.exe" -PathType Leaf) { 1 }' % base,
                     '$p = Start-Process "%ssqlcmd.exe" -PassThru -Wait' % base,
                     'Split-Path "%ssqlcmd.exe" -Parent' % base,
                     'Get-ChildItem -Filter "sqlcmd.exe" -Path C:\\ -Recurse',
                     'New-NetFirewallRule -Program "%ssqlcmd.exe" -Direction Inbound -Protocol TCP' % base):
            self.assert_flag_text_kept(text)
        value = 'rint3dSynth99xyz'  # a password that starts like one of those options
        for command in ('& "%smysql.exe" -u root -p%s app', '& "%ssqlcmd.exe" -S s -U sa -P%s',
                        '& "%sbcp.exe" db.dbo.t out f.txt -S s -U sa -P %s'):
            self.assert_flag_value_masked(command % (base, value), value)
        value = 'Zx99secretQ'
        for command in ("mysql -u root -print'%s' app", 'mysql -u root -path\\!%s app', 'sqlcmd -S s -U sa -Path"%s"',
                        'sshpass -print\\$%s ssh a@b', 'mysql -u root -print}%s app'):
            with self.subTest(command=command):
                self.assertNotIn(value, redact(command % value, self.state)[0])
        self.assertEqual(redact('mysql -u root -pRofile app', self.state)[1], 1)
        # A password can be such a word itself. 3.34.0 masked it, and a login option before it says that the tool runs.
        for text in ('mysql -u root -perm app', 'mysql -perm app', 'mysql.exe -h db -u root -print', 'sshpass -print ssh a@b',
                     'sqlcmd -S s -U sa -Path', '& "%ssqlcmd.exe" -S s -U sa -Profile' % base,
                     'osql.exe -S s -U sa -Program', 'bcp db.dbo.t out f.txt -S s -U sa -Path',
                     'sqlcmd.exe -Ssrv -Usa -Path', 'mysql.exe -perm -u root', 'mysql.exe -P 3306 -perm',
                     '& "%ssqlcmd.exe" -Path -U sa' % base, 'sshpass.exe -perm ssh a@b',
                     'ls -la && mysql.exe -perm -u root', 'Get-Date; mysql.exe -perm app', 'docker-compose up | mysql.exe -perm',
                     'start "" mysql.exe -perm app', 'Invoke-Expression mysql.exe -perm', 'find . -name x\nmysql.exe -perm app'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state)[1], 1)
        for text in ('find . -name "mysql.exe" -type f -print', 'Get-ChildItem -Filter "sqlcmd.exe" -Recurse -Path C:\\'):
            self.assert_flag_text_kept(text)

    def test_status_exception_in_free_text_metadata_only(self):
        save(self.vault, {'secret_filter': True})
        result = self.engine.task_create('tasks/status.md', 'Body.', {
            'id': 'status-example', 'status': 'active', 'owner': 'Synthetic',
            'title': 'Şifre: değiştirilmedi.', 'facts': {'Şifre': 'değiştirilmedi.'},
        })
        self.assertEqual(result['title'], 'Şifre: değiştirilmedi.')
        self.assertEqual(result['facts'], {'Şifre': '[REDACTED]'})
        self.assertEqual(result['secrets_redacted'], 1)

    def test_tool_short_password_flags_are_redacted(self):
        value = 'Synth3ticValue99xyz'
        for text, kept in (('sshpass -p %s ssh deploy@host', 'ssh deploy@host'),
                           ("sshpass -p '%s' scp a b", 'scp a b'), ('sshpass -p%s ssh h', 'ssh h'),
                           ('mysql -u root -p%s app', 'mysql -u root'), ('mariadb-dump -p"%s" db', 'db'),
                           ('mysqldump -uroot -p%s --all-databases', '--all-databases'),
                           ('docker login -u ci -p %s registry.example.com', 'registry.example.com'),
                           ('redis-cli -h cache -a %s ping', 'redis-cli -h cache')):
            with self.subTest(text=text):
                filtered, count = redact(text % value, self.state)
                self.assertEqual(count, 1)
                self.assertNotIn(value, filtered)
                self.assertIn(kept, filtered)
        # A bare -p prompts for the password; -P is a port; a variable holds no value.
        for text in ('mysql -u root -p app', 'mysql -P 3306 -p app', 'mysql -P3306 app', 'sshpass -f pw.txt ssh h',
                     'sshpass -p "$SSHPASS" ssh h', 'docker login -p', 'redis-cli -a $REDIS_PASS ping',
                     'pip install -p 3.11 paket', 'cat -p dosya', 'ssh -p 2222 host'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_sql_server_tool_password_flags_are_redacted(self):
        value = 'Synth3ticValue99xyz'
        for text, kept in (('sqlcmd -S srv -U sa -P %s -Q "SELECT 1"', '-Q "SELECT 1"'), ('sqlcmd -S srv -Usa -P%s', '-Usa -P'),
                           ("/opt/mssql-tools18/bin/sqlcmd -C -S localhost -U sa -P '%s' -i a.sql", '-i a.sql'),
                           ('sqlcmd.exe -S "tcp:srv,1433" -d Satis -U sa -P "%s"', '-d Satis'), ('osql -E -S srv -P %s', '-E -S srv'),
                           ('bcp Satis.dbo.Urun out urun.dat -c -S srv -U sa -P %s', 'out urun.dat'),
                           ('bcp "SELECT 1" queryout a.dat -c -U sa -P %s -S srv', '-S srv')):
            with self.subTest(text=text):
                filtered, count = redact(text % value, self.state)
                self.assertEqual(count, 1)
                self.assertNotIn(value, filtered)
                self.assertIn(kept, filtered)
        # Integrated login, statistics (-p), variables, placeholders and prose hold no password.
        for text in ('sqlcmd -S srv -E -Q "SELECT 1"', 'sqlcmd -S srv -E -p 1', 'sqlcmd -S srv -U sa -P "$SA_PASSWORD"',
                     'sqlcmd -S srv -U sa -P $(SA_PASS9)', 'sqlcmd -S srv -U sa -P <parola>', 'sqlcmd -S srv -U sa -P',
                     'sqlcmd -P yerine -E kullan', 'sqlcmd kur, sonra ssh -P dosya99 h', 'scp -P 2222 a h:b',
                     'bcp yerine sqlpackage -P dosya99'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_sql_server_rule_masks_a_weak_attached_value_and_hides_no_other_match(self):
        # Attached to the flag it is a password even as a plain word, as in mysql -psecret.
        self.assert_flag_value_masked('sqlcmd -S srv -Usa -Pgizlim', 'gizlim')
        for text in ('sqlcmd -Parola', 'sqlcmd -S srv -Password', "sqlcmd -P'yi kullanma"):
            self.assert_flag_text_kept(text)
        # Another tool's password among its arguments, and a custom literal with a separator in
        # it, were masked before this rule existed.
        value = 'Synth3ticValue99xyz'
        for text in ('osql -E yerine mysql -uroot -p%s -P 3306 db', 'sqlcmd -S srv -U sa -P sshpass -p %s ssh h',
                     'sqlcmd -S srv -E sshpass -p %s scp -P 2222 a h:b'):
            with self.subTest(text=text):
                self.assertNotIn(value, redact(text % value, self.state)[0])
        (self.state / 'secret-patterns.txt').write_text('S3ntetik;Deger99\n', encoding='utf-8')
        self.assertEqual(redact('sqlcmd -U sa -P S3ntetik;Deger99', self.state), ('sqlcmd -U sa -P [REDACTED]', 1))

    def assert_flag_value_masked(self, text, value):
        """The value is gone in the note, in its JSON form and in a card's JSON inside JSON, and a
        masked text is clean, or every later edit and Jev query of the note would be refused."""
        nested = json.dumps(text, ensure_ascii=False)
        for form in (text, nested, json.dumps(nested, ensure_ascii=False)):
            with self.subTest(text=form):
                filtered, count = redact(form, self.state)
                self.assertEqual(count, 1)
                self.assertNotIn(value, filtered)
                self.assertEqual(redact(filtered, self.state), (filtered, 0))

    def assert_flag_text_kept(self, text):
        nested = json.dumps(text, ensure_ascii=False)
        for form in (text, nested, json.dumps(nested, ensure_ascii=False)):
            with self.subTest(text=form):
                self.assertEqual(redact(form, self.state), (form, 0))

    def test_short_password_flag_is_found_among_its_tools_own_arguments(self):
        value = 'Synth3ticValue99xyz'
        for text in ('sshpass -v -P word -p %s ssh h', 'sshpass -Pword: -p %s ssh h',
                     'sshpass -p %s rsync -e "ssh -p 2222" a b', 'mysql app -uroot -p%s',
                     'mysqldump app users -u root -p%s > x.sql', 'mysqldump -u root app -p%s > x.sql',
                     'mysql -h "db host" -P 3307 --protocol tcp -e \'select 1;\' -p%s app',
                     'docker exec mysql mysqldump -uroot -p%s app', 'bash -c "mysql -uroot -p%s"',
                     'mysql.exe -uroot -p%s', 'mysqlcheck -p%s app', 'mariadb-import -p%s app',
                     'mysql_upgrade -p%s', 'mysql -u root \\\n  -p%s app', 'mysql -u root \\\r\n  -p%s app',
                     'mysql -u root\\\n  -p%s app',
                     'docker --config x login ghcr.io -u ci -p %s', 'docker login -u ci -p%s',
                     'docker login -u ci -p=%s', 'docker login \\\n  -u ci \\\n  -p %s ghcr.io',
                     'podman login -u ci -p %s quay.io', 'redis-cli --tls -h h -p 6380 -n 1 -a %s info',
                     'valkey-cli -a %s ping'):
            if '\r' not in text:
                self.assert_flag_value_masked(text % value, value)
            else:
                self.assertEqual(redact(text % value, self.state), (text % '[REDACTED]', 1))
                self.assertEqual(redact(json.dumps(text % value), self.state)[1], 1)

    def test_short_password_flag_value_is_masked_whole(self):
        value = 'Synth3ticValue99xyz'
        for text in ("mysql -p'ab c;%s' db", 'mysql -p"ab c&%s" db', 'mysql -pab\\;%s db', 'mysql -pab\\&%s db',
                     'sshpass -p ab\\ %s ssh h', "mysql -pab'%s' db", 'mysql -pab"%s"cd db', "mysql -p'$x%s' db",
                     'mysql -p#%s db', 'mysql -p,%s db', 'mysql -p",%s" db', 'mysql -p%s<x.sql', "mysql -p'%s'>x.sql", '(mysql -p%s)',
                     'mysql -p%s, sonra', "mysql -p%s'yi dene", '`mysql -p%s`', 'docker login -u ci -p "%s"',
                     "docker login -u ci -p '%s'", 'docker login -u ci -p %s.'):
            self.assert_flag_value_masked(text % value, value)
        # A weak value attached to the flag or in quotes is still a password.
        for text, weak in (('mysql -uroot -proot db', '-proot'), ('mysql -uroot -p1234 db', '1234'),
                           ("sshpass -p 'gizlim' ssh h", 'gizlim'), ('sshpass -pgizlim ssh h', 'gizlim'),
                           ('redis-cli -a foobared9 ping', 'foobared9'), ('sshpass -p MyPass ssh h', 'MyPass'),
                           ('sshpass -p kedi!kopek ssh h', 'kopek'),
                           ('docker login -u a -p abcdefghijklmnop r', 'abcdefghijklmnop')):
            self.assert_flag_value_masked(text, weak)

    def test_short_flag_of_another_command_or_in_prose_stays_text(self):
        for text in (
                # The flag belongs to another command on the same line or on the next one.
                'sshpass -e ssh -p 2222 deploy@host', 'sshpass -f pw.txt scp -p dosya9 h:',
                'sshpass -p "$SSHPASS" ssh -p 2222 h', 'sshpass kur, sonra ssh -p 2222 h',
                'docker run -d --name mysql -p3306:3306 mysql:8', 'docker run --name mysql -p127.0.0.1:3306:3306 x',
                'docker run --name mariadb -p3300-3306:3300-3306/tcp x', 'mysql için mkdir -pv /var/lib/x',
                'mysql verisi cp -pr a b', 'mysql ve psql -p5432', 'mysql -h x yerine ssh -p2222 h',
                'mysql -u root -p ardından mkdir -pv /x', 'mysql -u root -p app; ssh -p2222 h',
                'mysql -u root; ssh -p2222 h', 'mysql -u root | nc -p2222 h',
                'mysql -u root\nssh -p2222 h', 'docker login then docker run -p 8080:80 nginx',
                'docker login sonrası -p 8080:80 ile', 'docker login\ndocker run -p 80801 x', 'docker ps -p x99yz',
                'redis-cli get x -a dosya99', 'redis-cli yoksa apt list -a redis7', 'redis-cli -h h -p 6379 ping',
                'my-mysql -p99x', 'mysqld -p99x', 'tar -xpf a9.tar', 'mkdir -p a9/b', 'cp -p a9 b', 'psql -p 5432',
                # The flag is named in a sentence.
                'mysql -u root -p, sonra parola', 'mysql -u root -p.', '(mysql -u root -p)', '**mysql -u root -p**',
                'mysql -u root -p<dump9.sql', "mysql -p'yi kullan", "mysql -p'yi kullan, Docker'da çalışır",
                'mysql -p\u2019yi kullan', "'mysql -p' ile 'mysql -P' farklı", 'mysql -p/--password bayrağı',
                'mysql -password', 'mysql -port 3306', 'sshpass -p kullanma, parola geçmişte kalır',
                'sshpass -p kullanmamalısınız', 'Use sshpass -p only in tests', 'docker login -p yerine başka yol',
                'docker login -p 80 kez', 'docker login -password-stdin', 'redis-cli -a parolayı açık yazar'):
            self.assert_flag_text_kept(text)

    def test_short_flag_placeholders_and_code_stay_text(self):
        for text in (
                'mysql -uroot -p<parola> db', 'mysql -uroot -p[parola9] db', 'mysql -uroot -pPASSWORD db',
                'mysql -uroot -pparola db', 'mysql -uroot -pŞİFRE, sonra', 'mysql -uroot -pSifre db',
                'mysql -uroot -pPASSWORD\nshow tables9', 'sshpass -p "$(cat pw9 x)" ssh h', 'docker login -p=$HUB9 r',
                'mysql -uroot -pDB_PASSWORD db', 'mysql -uroot -p***** db', 'mysql -uroot -p%MYSQL_PWD% db',
                'mysql -uroot -p{{ db_pass9 }} db',
                'sshpass -p "<parolanız 9>" ssh h', 'docker login -u ci -p "{{ hub_pass9 }}"',
                'docker login -u ci -p ${{ secrets.HUB9 }}', 'docker login -u ci -p "${HUB9}"',
                "mysql -uroot -p'$PASS9' db", "mysql -uroot -p'$pass' db", 'mysql -uroot -p$PASS9 db',
                'f"sshpass -p {pw9} ssh {host}"', '"mysql -u%s -p%s %s" % x', '"mysql -p%(pw9)s" % x',
                '"docker login -p " + token9 + " r"', "'mysql -p'.$pass9.' db'", "'mysql -p'+pass9+' db'",
                '{"command":"mysql -u root -p","x9":true,"y":1}', '["sshpass -p","x9","y"]',
                'mysql -uroot -p[REDACTED]>x.sql', 'sshpass -p "[REDACTED]" ssh h'):
            self.assert_flag_text_kept(text)

    def test_long_cli_flags_with_a_space_are_redacted(self):
        value = 'Synth3ticValue99xyz'
        for text in ('mysql --password %s -u root', 'docker login --password "%s"',
                     'cli --token %s', 'cli --api-key %s', 'cli --client-secret %s',
                     'cli --db-password %s', 'gh auth login --with-token %s',
                     'cli --secret-key `%s`', 'cli --TOKEN %s'):
            with self.subTest(text=text):
                filtered, count = redact(text % value, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(value, filtered)
        for text in ('cli --password-file /run/Synth3ticValue99xyz',
                     'cli --token-file Synth3ticValue99xyz', 'cli --no-password Synth3ticValue99xyz',
                     'docker login --password-stdin Synth3ticValue99xyz',
                     'cli --password --user Synth3ticValue99xyz', 'cli --token $GITHUB_TOKEN',
                     'the --password flag is deprecated', 'cli --max-tokens 4096',
                     'cli --tokenizer Synth3ticValue99xyz', 'cli --passwords Synth3ticValue99xyz',
                     'a--token Synth3ticValue99xyz'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_walrus_and_hash_rocket_assignments_are_redacted(self):
        """#1227: Go := and Ruby/PHP/Perl => assignments follow the same rules as : and =."""
        from beyin_v3 import MemoryStore
        from beyin_v3_jev import _safe
        store = MemoryStore(self.state, self.vault)
        masked = (
            ('password := "Xy7kL9amQ2"', '[REDACTED]'),
            ('apiKey := "Xy7kL9amQ2pR"', '[REDACTED]'),
            ('DB_PASSWORD := "Xy7kL9amQ2"', '[REDACTED]'),
            ('password := `Xy7kL9amQ2`', '[REDACTED]'),
            ('api_key => "Xy7kL9amQ2pR"', '[REDACTED]'),
            ("'password' => 'Xy7kL9amQ2'", '[REDACTED]'),
            ('"api_key" => "Xy7kL9amQ2pR"', '[REDACTED]'),
            (':api_key => "Xy7kL9amQ2pR"', ':[REDACTED]'),
            ('clientSecret => Xy7kL9amQ2pR', '[REDACTED]'),
        )
        for text, expected in masked:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, 1))
                self.assertEqual(redact(expected, self.state), (expected, 0))
                with self.assertRaisesRegex(ValueError, '^advisor_sensitive_input$'):
                    _safe(store, {'statement': text})
        kept = (
            'password := ""',
            'password := short',
            'password := "short"',
            'password := "must be rotated monthly"',
            'password: "Xy7 kL9 amQ2"',
            'password="Xy7 kL9 amQ2"',
            'api_key => short',
            'api_key => "short"',
            'PUBLIC_KEY := "Xy7kL9amQ2pR"',
            'pad_token := "Xy7kL9amQ2pR"',
            'auth_token: >-\n  Lm3Np4Qr5St6Uv7W',
        )
        for text in kept:
            with self.subTest(kept=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                if not text.endswith('"short"'):
                    self.assertIsNone(_safe(store, {'statement': text}))

    def test_xml_secret_elements_are_redacted(self):
        """#1227: XML secret elements redact values while ignoring placeholders and non-secret tags."""
        from beyin_v3 import MemoryStore
        from beyin_v3_jev import _safe
        store = MemoryStore(self.state, self.vault)
        masked = (
            ('<password>Xy7kL9amQ2</password>', '<password>[REDACTED]</password>'),
            ('<PASSWORD>Xy7kL9amQ2</PASSWORD>', '<PASSWORD>[REDACTED]</PASSWORD>'),
            ('<Password>Xy7kL9amQ2</password>', '<Password>[REDACTED]</password>'),
            ('<password encrypted="false">Xy7kL9amQ2</password>',
             '<password encrypted="false">[REDACTED]</password>'),
            ('<api_key>Xy7kL9amQ2pR</api_key>', '<api_key>[REDACTED]</api_key>'),
            ('<api-key>Xy7kL9amQ2pR</api-key>', '<api-key>[REDACTED]</api-key>'),
            ('<apiKey>Xy7kL9amQ2pR</apiKey>', '<apiKey>[REDACTED]</apiKey>'),
            ('<secret>Xy7kL9amQ2pR</secret>', '<secret>[REDACTED]</secret>'),
            ('<token>Xy7kL9amQ2pR</token>', '<token>[REDACTED]</token>'),
            ('<passphrase>Xy7kL9amQ2pR</passphrase>', '<passphrase>[REDACTED]</passphrase>'),
            ('<db-password>Xy7kL9amQ2</db-password>', '<db-password>[REDACTED]</db-password>'),
            ('<dbPassword>Xy7kL9amQ2</dbPassword>', '<dbPassword>[REDACTED]</dbPassword>'),
            ('<sec:password>Xy7kL9amQ2</sec:password>', '<sec:password>[REDACTED]</sec:password>'),
            ('<password>  Xy7kL9amQ2  </password>', '<password>  [REDACTED]  </password>'),
            ('<password>Xy7k\u200bL9amQ2</password>', '<password>[REDACTED]</password>'),
        )
        for text, expected in masked:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, 1))
                self.assertEqual(redact(expected, self.state), (expected, 0))
                with self.assertRaisesRegex(ValueError, '^advisor_sensitive_input$'):
                    _safe(store, {'statement': text})
        maven = (
            '<server>\n  <id>nexus</id>\n  <username>deploy</username>\n'
            '  <password>Xy7kL9amQ2</password>\n  <passphrase>Ab12Cd34Ef</passphrase>\n</server>'
        )
        filtered, count = redact(maven, self.state)
        self.assertEqual(count, 2)
        self.assertIn('<username>deploy</username>', filtered)
        self.assertIn('<password>[REDACTED]</password>', filtered)
        self.assertIn('<passphrase>[REDACTED]</passphrase>', filtered)
        kept = (
            '<password></password>',
            '<password>   </password>',
            '<password/>',
            '<password>short</password>',
            '<password>1234567</password>',
            '<password>***</password>',
            '<password>********</password>',
            '<password>xxxxxxxx</password>',
            '<password>changeme</password>',
            '<password>CHANGEME</password>',
            '<password>placeholder</password>',
            '<password>${DB_PASS}</password>',
            '<password>${env.DB_PASSWORD}</password>',
            '<password>$DB_PASSWORD</password>',
            '<password>{{DB_PASS}}</password>',
            '<password>%DB_PASSWORD%</password>',
            '<password>#{db.pass}</password>',
            '<password>[REDACTED]</password>',
            '<password>must be rotated monthly</password>',
            '<title>SomeVeryLongTitle123</title>',
            '<div>SomeVeryLongContent123</div>',
            '<username>administrator123</username>',
            '<password_file>/etc/secrets/pass</password_file>',
            '<password-policy>minimum-8-chars</password-policy>',
            '<pad_token>tokenizer_pad_123</pad_token>',
            '<public_key>MIIBIjANBgkqhkiG9w0B</public_key>',
            '<password>Xy7kL9amQ2</username>',
        )
        for text in kept:
            with self.subTest(kept=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                self.assertIsNone(_safe(store, {'statement': text}))

    def test_curl_user_credentials_are_redacted(self):
        """#1227: curl -u/--user credentials redact while keeping non-curl commands and placeholders."""
        from beyin_v3 import MemoryStore
        from beyin_v3_jev import _safe
        store = MemoryStore(self.state, self.vault)
        masked = (
            ('curl -u admin:Xy7kL9amQ2 https://api.example.com',
             'curl -u [REDACTED] https://api.example.com', 1),
            ('curl --user admin:Xy7kL9amQ2 https://api.example.com',
             'curl --user [REDACTED] https://api.example.com', 1),
            ('curl --user=admin:Xy7kL9amQ2 https://api.example.com',
             'curl --user=[REDACTED] https://api.example.com', 1),
            ('curl -u "admin:Xy7kL9amQ2" https://api.example.com',
             'curl -u [REDACTED] https://api.example.com', 1),
            ("curl -u 'admin:Xy7kL9amQ2' https://api.example.com",
             'curl -u [REDACTED] https://api.example.com', 1),
            ('curl --user="admin:Xy7kL9amQ2" https://api.example.com',
             'curl --user=[REDACTED] https://api.example.com', 1),
            ('curl -sS -X POST -u admin:Xy7kL9amQ2 https://api.example.com',
             'curl -sS -X POST -u [REDACTED] https://api.example.com', 1),
            ('curl -sS -X POST -H "Accept: application/json" --user admin:Xy7kL9amQ2 https://api.example.com',
             'curl -sS -X POST -H "Accept: application/json" --user [REDACTED] https://api.example.com', 1),
            ('curl -u :Xy7kL9amQ2 https://api.example.com',
             'curl -u [REDACTED] https://api.example.com', 1),
            ('curl.exe -u admin:Xy7kL9amQ2 https://api.example.com',
             'curl.exe -u [REDACTED] https://api.example.com', 1),
            ('curl -u admin:Xy7k\u200bL9amQ2 https://api.example.com',
             'curl -u [REDACTED] https://api.example.com', 1),
            ('curl -H "Authorization: Bearer aBcDeFgHiJkLmNoPqRsTuV12" -u admin:Xy7kL9amQ2 https://api.example.com',
             'curl -H "Authorization: [REDACTED]" -u [REDACTED] https://api.example.com', 2),
            ('curl https://a.example.com && curl -u admin:Xy7kL9amQ2 https://b.example.com',
             'curl https://a.example.com && curl -u [REDACTED] https://b.example.com', 1),
        )
        for text, expected, count in masked:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, count))
                self.assertEqual(redact(expected, self.state), (expected, 0))
                with self.assertRaisesRegex(ValueError, '^advisor_sensitive_input$'):
                    _safe(store, {'statement': text})
        kept = (
            'git push -u origin main',
            'git push -u origin:main',
            'python -u script.py',
            'python -u a:b',
            'ls -u',
            'curl -u admin https://api.example.com',
            'curl -u admin: https://api.example.com',
            'curl -u "admin:" https://api.example.com',
            'curl --user admin https://api.example.com',
            'curl --user=admin: https://api.example.com',
            'curl -u user:pass https://api.example.com',
            'curl -u user:password https://api.example.com',
            'curl -u admin:changeme https://api.example.com',
            'curl -u admin:$PASS https://api.example.com',
            'curl -u admin:${DB_PASS} https://api.example.com',
            'curl -u "admin:$PASS" https://api.example.com',
            'curl -u admin:[REDACTED] https://api.example.com',
            'curl -u admin:******** https://api.example.com',
            'curl -u <user>:<password> https://api.example.com',
            'curl https://api.example.com && git push -u origin:main',
            'curl https://api.example.com; python -u foo:bar',
            'curl -sS https://api.example.com\ngit push -u origin:main',
            'curl -u user:pass\nnext line',
        )
        for text in kept:
            with self.subTest(kept=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                self.assertIsNone(_safe(store, {'statement': text}))

    def test_curl_user_is_found_in_every_option_form(self):
        """A flag cluster, an attached value, the proxy option and a command continued on the next line."""
        value, url = 'admin:Xy7kL9amQ2', ' https://api.example.com'
        forms = ('curl -su {}', 'curl -sSLu {}', 'curl -u{}', 'curl -su{}', 'curl -#u {}', 'curl -U{}',
                 'curl --proxy-user {}', 'curl --proxy-user={}', 'curl -X POST \\\n  -u {}', 'curl -sS \\\r\n-su {}',
                 'curl \\\n  -H "Accept: */*" \\\n  --user \\\n  {}', 'curl -usage -u {}', 'curl --proxy-user ops -u {}',
                 'curl -su ops --user {}')
        for form in forms:
            for quoted in ('{}', '"{}"', "'{}'"):
                text, masked = form.format(quoted.format(value)) + url, form.format('[REDACTED]') + url
                with self.subTest(text=text):
                    self.assertEqual(redact(text, self.state), (masked, 1))
                    self.assertNotIn('Xy7kL9amQ2', redact(json.dumps(text), self.state)[0])
        for form in ('curl -u{} -U{}', 'curl --proxy-user {} -su {}', 'curl -x http://p.test -U {} \\\n --user={}',
                     'curl -H "X: \u200b" -u {} -s -U {}'):
            text = form.format('ops:FakePass63', 'proxy:FakePass84') + url
            with self.subTest(both=text):
                self.assertEqual(redact(text, self.state), (form.format('[REDACTED]', '[REDACTED]') + url, 2))
        for form in ('curl -su {} -u {}', 'curl -u {} https://a.test --next -u {}', 'curl -U{} \\\n --proxy-user {}'):
            text = form.format('ops:FakePass63', 'ops:FakePass84') + url
            with self.subTest(twice=text):
                self.assertEqual(redact(text, self.state), (form.format('[REDACTED]', '[REDACTED]') + url, 2))
        for text in ('curl -su admin' + url, 'curl -uadmin' + url, 'curl -su user:pass' + url, 'curl -uuser:$PASS' + url,
                     'curl -su "admin:${DB_PASS}"' + url, 'curl --proxy-user user:changeme' + url,
                     'curl -ou:sonuc.txt' + url, 'curl -Tu:dosya' + url, 'curl -sS' + url + ' \\\n\ngit push -u origin:main',
                     'curl -sS' + url + '\n-u origin:main', 'curl -s' + url + ' && python -su foo:bar'):
            with self.subTest(kept=text):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_curl_user_after_earlier_quoted_secret_is_still_redacted(self):
        """An earlier quoted header, URL query or JSON body secret must not break curl -u redaction."""
        sample_a = 'Synth3ticVal11aa'
        sample_b = 'Synth3ticVal22bb'
        sample_b_cf = 'Synth3tic\u200bVal22bb'
        cred = 'admin:' + sample_b
        cred_cf = 'admin:' + sample_b_cf
        cases = (
            (f'curl -H "X-Api-Key: {sample_a}" -u {cred} https://api.example.com', 2),
            (f'curl -H "X-Api-Key: {sample_a}" --user "{cred}" https://api.example.com', 2),
            (f'curl "https://api.example.com/?api_key={sample_a}" -u {cred}', 2),
            (f'curl -d \'{{"api_key":"{sample_a}"}}\' -u {cred} https://api.example.com', 2),
            (f'curl -H "X-Api-Key: {sample_a}"\u200b -u {cred_cf} https://api.example.com', 2),
            (f'curl -u admin:password={sample_b} https://api.example.com', 1),
        )
        for text, expected_count in cases:
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertEqual(count, expected_count, filtered)
                self.assertNotIn(sample_b, filtered)
                self.assertNotIn(sample_b_cf, filtered)
                self.assertNotIn(sample_a, filtered)
                self.assertNotIn('admin:', filtered)
                self.assertEqual(redact(filtered, self.state), (filtered, 0))
        # A placeholder -u value still stays text even when an earlier quoted header is masked.
        placeholder = f'curl -H "X-Api-Key: {sample_a}" -u user:pass https://api.example.com'
        filtered, count = redact(placeholder, self.state)
        self.assertEqual(count, 1)
        self.assertNotIn(sample_a, filtered)
        self.assertIn('-u user:pass', filtered)

    def test_curl_user_preserves_overlapping_secret_masks(self):
        value = 'SampleKey42'
        tail = 'SampleTail27'
        url = 'https://api.example.com'
        for suffix in (tail, 'Sample\u200bTail27'):
            with self.subTest(suffix=suffix):
                command = f'curl -u ops:?api_key={value},{suffix} {url}'
                filtered, _ = redact(command, self.state)
                self.assertEqual(filtered, f'curl -u [REDACTED] {url}')
                self.assertEqual(redact(filtered, self.state), (filtered, 0))

    def test_provider_token_and_curl_user_after_quoted_secret_are_redacted(self):
        token = 'gsk_' + 'FakeToken1234' * 4
        for separator in ('', '\u200b'):
            with self.subTest(separator=separator):
                command = f'curl -H "X-Api-Key: FakeHeader42" -u ops:Fake{separator}Password63 {token}'
                self.assertEqual(redact(command, self.state),
                                 ('curl -H "X-[REDACTED] -u [REDACTED] [REDACTED]', 3))

    def test_curl_user_preserves_mask_after_long_url_is_shortened(self):
        query = 'SampleKey42' * 50
        credential = 'ops:' + 'SamplePassword63'
        command = f'curl "https://api.example.com/?api_key={query}&format=json" -u {credential}'
        expected = 'curl "https://api.example.com/?[REDACTED]&format=json" -u [REDACTED]'
        self.assertEqual(redact(command, self.state), (expected, 2))

    def test_curl_user_preserves_overlapping_custom_literal(self):
        self.state.mkdir(exist_ok=True)
        expected = 'curl -H "X-[REDACTED] -u [REDACTED] https://api.example.com'
        for tail in ('ExampleTail27', 'ExampleTail27[REDACTED]'):
            with self.subTest(tail=tail):
                credential = 'ops:ExamplePass19,' + tail
                (self.state / 'secret-patterns.txt').write_text(
                    credential + '\n', encoding='utf-8', newline='\n')
                command = f'curl -H "X-Api-Key: SampleKey42" -u {credential} https://api.example.com'
                self.assertEqual(redact(command, self.state), (expected, 2))

    def test_curl_user_preserves_overlapping_basic_auth(self):
        basic = 'YTpi'  # Synthetic a:b Basic auth value.
        command = f'curl -H "X-Api-Key: SampleKey42" -u ops:Basic {basic} https://api.example.com'
        expected = 'curl -H "X-[REDACTED] -u [REDACTED] https://api.example.com'
        self.assertEqual(redact(command, self.state), (expected, 2))

    def test_curl_without_user_option_skips_early_scan(self):
        from unittest.mock import patch
        import beyin_v3_secrets as secrets

        for command in ('curl -usage example.test', 'cu\u200brl --username example.test'):
            with (
                self.subTest(command=command),
                patch.object(secrets, '_redact', wraps=secrets._redact) as scan,
            ):
                self.assertEqual(redact(command, self.state), (command, 0))
                self.assertEqual(scan.call_count, 1)

    def test_curl_user_option_split_by_format_character(self):
        command = 'cu\u200brl -H "X-Api-Key: SampleKey42" -\u200bu ops:SamplePassword63'
        expected = 'cu\u200brl -H "X-[REDACTED] -\u200bu [REDACTED]'
        self.assertEqual(redact(command, self.state), (expected, 2))

    def test_url_query_parameter_delimiter(self):
        """URL query parameter secret redaction must stop at & delimiter."""
        url = "https://api.example.com/v1?api_key=synthetic_secret_token_123&format=json"
        filtered, count = redact(url, self.state)
        self.assertGreaterEqual(count, 1)
        self.assertNotIn("synthetic_secret_token_123", filtered)
        self.assertIn("&format=json", filtered)

    def test_unquoted_secrets_capture_special_characters(self):
        """Unquoted credential values must capture &, ), }, ] rather than splitting or leaking."""
        cases = [
            ('password=abc&defghijk', 'abc&defghijk', '[REDACTED]'),
            ('password=p@ss)word123', 'p@ss)word123', '[REDACTED]'),
            ('token=abcdefgh}ijklmn', 'abcdefgh}ijklmn', '[REDACTED]'),
        ]
        for text, secret, expected in cases:
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(secret, filtered)
                self.assertEqual(filtered, expected)

    def test_azure_connection_string_keys_and_sas_signature_are_redacted(self):
        key = 'Zm9vYmFyU3ludGgzdGljS2V5OTl4eXpBQkNERUY='
        for text in ('DefaultEndpointsProtocol=https;AccountName=acct;AccountKey=%s;'
                     'EndpointSuffix=core.windows.net',
                     '"AzureWebJobsStorage": "DefaultEndpointsProtocol=https;AccountName=acct;AccountKey=%s"',
                     'Endpoint=sb://ns.servicebus.windows.net/;SharedAccessKeyName=Root;SharedAccessKey=%s',
                     'HostName=hub.azure-devices.net;DeviceId=d1;SharedAccessKey=%s',
                     'storage_account_key: %s', 'ACCOUNT_KEY=%s',
                     'https://acct.blob.core.windows.net/c/b?sv=2022-11-02&ss=b&sig=%s&se=2026'):
            with self.subTest(text=text):
                filtered, count = redact(text % key, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(key, filtered)
                self.assertNotIn(key[:12], filtered)
        url = 'https://acct.blob.core.windows.net/c/b?'
        signature = key.replace('=', '%3D')
        for suffix in ('#section', ')', '"', '&se=2026'):
            with self.subTest(suffix=suffix):
                self.assertEqual(redact(url + 'sig=' + signature + suffix, self.state),
                                 (url + '[REDACTED]' + suffix, 1))
        for text in ('DefaultEndpointsProtocol=https;AccountName=acct;AccountKey=;',
                     'SharedAccessKeyName=RootManageSharedAccessKey;',
                     'AccountName=acct;EndpointSuffix=core.windows.net',
                     'https://example.com/p?sig=short&x=1'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_database_uri_credentials_redaction(self):
        """Database connection strings with auth must have their credentials redacted, including @ in passwords."""
        fixtures = [
            ('postgres://user:password123@localhost:5432/mydb', 'password123', 'postgres://[REDACTED]@localhost:5432/mydb'),
            ('postgres://user:p@ss@host:5432/mydb', 'p@ss', 'postgres://[REDACTED]@host:5432/mydb'),
            ('postgresql://admin:secret_pass@db.internal:5432/app', 'secret_pass', 'postgresql://[REDACTED]@db.internal:5432/app'),
            ('mysql://root:supersecret@127.0.0.1:3306/db', 'supersecret', 'mysql://[REDACTED]@127.0.0.1:3306/db'),
            ('mongodb+srv://appuser:clusterpass99@cluster0.mongodb.net/test', 'clusterpass99', 'mongodb+srv://[REDACTED]@cluster0.mongodb.net/test'),
            ('redis://:myredispass123@cache.host:6379/0', 'myredispass123', 'redis://[REDACTED]@cache.host:6379/0'),
            ('redis://appuser:myredispass123@cache.host:6379/0', 'myredispass123', 'redis://[REDACTED]@cache.host:6379/0'),
            ('amqp://guest:secretguest@localhost:5672/', 'secretguest', 'amqp://[REDACTED]@localhost:5672/'),
        ]
        for url, secret, expected in fixtures:
            with self.subTest(url=url):
                filtered, count = redact(url, self.state)
                self.assertGreaterEqual(count, 1, f"URI auth not redacted in: {url}")
                self.assertNotIn(secret, filtered)
                self.assertEqual(filtered, expected)

        clean_urls = [
            'https://normal-domain.com/path?query=value',
            'http://localhost:8080/health',
            'postgres://localhost:5432/mydb',
        ]
        for url in clean_urls:
            with self.subTest(clean_url=url):
                filtered, count = redact(url, self.state)
                self.assertEqual(count, 0)
                self.assertEqual(filtered, url)

    def test_metadata_redaction_scope_and_key_aware_facts(self):
        """Free-text metadata fields and key-aware facts must be redacted without mutating structural fields like task id and supersedes."""
        save(self.vault, {'secret_filter': True})

        # 1. task-create with task ID starting with sk- and facts with password key
        task_meta = {
            'id': 'sk-quarterly-planning-review',
            'title': 'Setup postgres://admin:dbpass123@host:5432/db',
            'status': 'active',
            'owner': 'lead-dev',
            'next_action': 'token=mysecrettokenval123',
            'facts': {'password': 'hunter2hunter2', 'environment': 'production'},
        }
        res = self.engine.task_create('tasks/plan.md', 'Clean task body.', metadata=task_meta)
        self.assertGreaterEqual(res.get('secrets_redacted', 0), 3)

        # Structural id must be preserved exactly, NOT redacted to [REDACTED]
        self.assertEqual(res['id'], 'sk-quarterly-planning-review')
        content = (self.vault / 'tasks/plan.md').read_text(encoding='utf-8')
        self.assertNotIn('dbpass123', content)
        self.assertNotIn('mysecrettokenval123', content)
        self.assertNotIn('hunter2hunter2', content)
        self.assertIn('sk-quarterly-planning-review', content)

        # 2. A second task with an sk- id must succeed without id collision
        task2_meta = {
            'id': 'sk-second-planning-review',
            'title': 'Second task',
            'status': 'active',
            'owner': 'lead-dev',
        }
        res2 = self.engine.task_create('tasks/plan2.md', 'Second body.', metadata=task2_meta)
        self.assertEqual(res2['id'], 'sk-second-planning-review')

        # 3. note_create with supersedes containing sk- id
        note_meta = {
            'id': 'sk-note-record',
            'title': 'Note superseding sk-quarterly-planning-review',
            'supersedes': ['sk-quarterly-planning-review'],
        }
        note_res = self.engine.note_create('notes/superseding.md', 'Note text.', metadata=note_meta)
        self.assertEqual(note_res['status'], 'succeeded')
        note_content = (self.vault / 'notes/superseding.md').read_text(encoding='utf-8')
        self.assertIn('sk-quarterly-planning-review', note_content)
        self.assertIn('sk-note-record', note_content)

        # 4. update_task changes redaction
        updated = self.engine.update_task('sk-quarterly-planning-review', 1, {
            'next_action': 'password=updatedsecretpass123',
            'facts': {'api_key': 'newkeytokenval123'},
            'supersedes': ['sk-second-planning-review'],
        })
        self.assertGreaterEqual(updated.get('secrets_redacted', 0), 2)
        content_up = (self.vault / 'tasks/plan.md').read_text(encoding='utf-8')
        self.assertNotIn('updatedsecretpass123', content_up)
        self.assertNotIn('newkeytokenval123', content_up)
        self.assertIn('sk-second-planning-review', content_up)

    def test_jev_safe_blocks_cards_with_json_secrets(self):
        """Jev _safe must raise ValueError('advisor_sensitive_input') when card payload contains JSON secrets."""
        from beyin_v3 import MemoryStore
        from beyin_v3_jev import _safe
        store = MemoryStore(self.state, self.vault)
        card_with_secret = [
            "search query",
            [
                {
                    "id": "card-1",
                    "title": "Secret Note",
                    "statement": json.dumps({"text": 'config: {"api_key": "synthetic_key_123456"}'}),
                    "scope": "project:test",
                    "domains": ["note"],
                }
            ],
        ]
        with self.assertRaises(ValueError) as cm:
            _safe(store, card_with_secret)
        self.assertEqual(str(cm.exception), 'advisor_sensitive_input')

    def test_quoted_values_with_quotes_or_backslashes_stay_redacted(self):
        """Main redacted these through the generic value run; keep parity for quoted values."""
        for text, secret in QUOTED_REGRESSIONS:
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(secret, filtered)
                self.assertNotIn(_tail(secret), filtered)

    def test_planted_quoted_secrets_never_reach_note_or_task_files(self):
        save(self.vault, {'secret_filter': True})
        for number, (text, secret) in enumerate(QUOTED_REGRESSIONS):
            with self.subTest(text=text):
                note = self.engine.note_create(f'notes/planted-{number}.md', 'Body ' + text,
                                               {'title': 'Note ' + text})
                task = self.engine.task_create(f'tasks/planted-{number}.md', 'Body.', {
                    'id': f'planted-{number}', 'title': 'Task', 'status': 'active',
                    'owner': 'me', 'next_action': text})
                self.assertGreaterEqual(note['secrets_redacted'], 2)
                self.assertGreaterEqual(task['secrets_redacted'], 1)
                for result in (note, task):
                    content = (self.vault/result['source']).read_text(encoding='utf-8')
                    self.assertNotIn(_tail(secret), content)

    def test_key_aware_facts_cover_non_ascii_and_escaped_values(self):
        save(self.vault, {'secret_filter': True})
        facts = {'password': 'şifre12345', 'token': "Xk9'mQ2!vL", 'secret': 'abc\\defghij',
                 'passwd': 'hunter2hunter2', 'api_key': [['güvenlik2026']], 'environment': 'production'}
        result = self.engine.task_create('tasks/tr.md', 'Body.', {
            'id': 'tr-task', 'title': 'TR', 'status': 'active', 'owner': 'me', 'facts': facts})
        self.assertEqual(result['facts'], dict({key: '[REDACTED]' for key in facts},
                                               api_key=[['[REDACTED]']], environment='production'))
        self.assertGreaterEqual(result['secrets_redacted'], 5)
        content = (self.vault/'tasks/tr.md').read_text(encoding='utf-8')
        for fragment in ('ifre12345', 'mQ2!vL', 'defghij', 'hunter2hunter2', 'venlik2026'):
            self.assertNotIn(fragment, content)
        self.assertIn('production', content)
        updated = self.engine.update_task('tr-task', 1, {
            'facts': {'password': 'güçlüParola99', 'token': "it'sasecret1"},
            'next_action': 'password: "Pa\\"ssword123"'})
        self.assertEqual(updated['facts'], {'password': '[REDACTED]', 'token': '[REDACTED]'})
        self.assertGreaterEqual(updated['secrets_redacted'], 3)
        content = (self.vault/'tasks/tr.md').read_text(encoding='utf-8')
        for fragment in ('Parola99', 'sasecret1', 'ssword123'):
            self.assertNotIn(fragment, content)

    def test_every_field_a_writer_fills_is_redacted(self):
        save(self.vault, {'secret_filter': True})
        token = 'ghp_' + 'B' * 36
        metadata = {'summary': f'Anahtar {token}', 'tags': ['plan', token], 'aliases': [token], 'owner': token,
                    'baglanti': {'adres': f'https://x.example/?access_token={token}', 'notlar': [[token], {'k': token}]},
                    'api_key': 'Synth3ticValue99', 'description': 'Parola: gerekli', 'sira': 3, 'taslak': True}
        self.engine.note_create('notes/ust-bilgi.md', 'Gövde.', metadata=metadata)
        content = (self.vault / 'notes/ust-bilgi.md').read_text(encoding='utf-8')
        self.assertNotIn(token, content)
        self.assertNotIn('Synth3ticValue99', content)
        for kept in ('Anahtar', 'plan', 'Parola: gerekli', '"sira": 3', '"taslak": true'):
            self.assertIn(kept, content)
        words = 'abandon ability able about above absent absorb abstract absurd abuse access accident'.split()
        self.engine.note_create('notes/kurtarma.md', 'Gövde.', metadata={'seed phrase': words})
        self.assertNotIn('abstract', (self.vault / 'notes/kurtarma.md').read_text(encoding='utf-8'))

        self.engine.task_create('tasks/sahip.md', 'Gövde.', metadata={
            'id': 'sahip-1', 'title': 'Görev', 'status': 'active', 'owner': token, 'project': 'atlas'})
        content = (self.vault / 'tasks/sahip.md').read_text(encoding='utf-8')
        self.assertNotIn(token, content)
        self.assertIn('atlas', content)

    def test_a_word_list_in_a_note_header_is_not_a_recovery_phrase(self):
        save(self.vault, {'secret_filter': True})
        words = 'music art garden history school travel science sport kitchen coffee family winter river city'.split()
        keys = 'müzik sanat bahçe tarih okul gezi bilim spor mutfak kahve aile kış nehir şehir'.split()
        for name, metadata in (('harita', {'kelimeler': dict(zip(keys, words))}),
                               ('satirlar', {'kelimeler': [{key: word} for key, word in zip(keys, words)]}),
                               ('seviye', {'words': [{'word': word, 'level': n % 3 + 1} for n, word in enumerate(words)]}),
                               ('puan', {'tags': words[:7], 'yil': 2024, 'puan': 4, 'konular': words[7:]}),
                               ('etiketler', {'tags': words[:7], 'yil': 2024, 'aliases': words[7:]})):
            with self.subTest(name=name):
                result = self.engine.note_create(f'notes/{name}.md', 'Gövde.', metadata=metadata)
                self.assertEqual(result['secrets_redacted'], 0)
                content = (self.vault / f'notes/{name}.md').read_text(encoding='utf-8')
                self.assertEqual([word for word in words if word not in content], [])

    def test_a_numbered_phrase_in_a_note_header_is_masked_in_any_order(self):
        save(self.vault, {'secret_filter': True})
        words = 'abandon ability able about above absent absorb abstract absurd abuse access accident'.split()
        rows = [{'no': no + 1, 'kelime': words[no]} for half in range(6) for no in (half, half + 6)]
        for name, header in (('kart', {'puanlar': list(range(1, 13)), 'kart': rows}),
                             ('dolgu', {'kart': [{**row, 'no': f'{row["no"]:04d}'} for row in rows]}),
                             ('anahtar', {'kart': {f'kart2_{row["no"]}': {'kelime': row['kelime']} for row in rows}})):
            with self.subTest(name):
                self.engine.note_create(f'notes/{name}.md', 'Gövde.', metadata=header)
                content = (self.vault / f'notes/{name}.md').read_text(encoding='utf-8')
                self.assertEqual([word for word in words if f'"{word}"' in content], [])

    def test_a_phrase_laid_out_in_columns_in_a_note_header_is_masked(self):
        save(self.vault, {'secret_filter': True})
        words = 'abandon ability able about above absent absorb abstract absurd abuse access accident'.split()
        for name, card in (('iki', [[words[n], words[n + 6]] for n in range(6)]),
                           ('uc', [[words[n], words[n + 4], words[n + 8]] for n in range(4)]),
                           ('yan', [{'sol': words[n], 'sag': words[n + 6]} for n in range(6)])):
            with self.subTest(name):
                self.engine.note_create(f'notes/{name}.md', 'Gövde.', metadata={'type': 'note', 'kart': card, 'proje': 'home'})
                content = (self.vault / f'notes/{name}.md').read_text(encoding='utf-8')
                self.assertEqual([word for word in words if f'"{word}"' in content], [])

    def test_a_receipt_an_earlier_release_stored_can_be_sent_again(self):
        self.engine.note_create('notes/el.md', 'Gövde.')
        summary = 'npm ayarı //registry.npmjs.org/:_authToken=Zq7Xw9Kt2Lm4Pq8R yapıldı'
        links = ['https://ornek.example/x?_csrfToken=Zq7Xw9Kt2Lm4Pq8R']
        send = lambda text, links, id='eski': self.engine.receipt(id, text, ['notes/el.md'], 'claude', links=links)
        # Neither rule existed there: the text and the address were stored as given.
        with patch.object(SyncEngine, '_links', lambda self, links, stored=False: links):
            send(summary, links)
        save(self.vault, {'secret_filter': True})
        stored = {path: path.read_bytes() for path in (self.vault / 'receipts').glob('*.md')}
        self.assertEqual(send(summary, links)['secrets_redacted'], 0)
        self.assertEqual({path: path.read_bytes() for path in (self.vault / 'receipts').glob('*.md')}, stored)
        with self.assertRaisesRegex(ValueError, 'collision'):
            send(summary + ' başka', links)
        with self.assertRaisesRegex(ValueError, 'link contains a secret'):
            send('temiz', links, 'yeni')
        # The person deleted the file: nothing brings the secret back.
        for path in stored:
            path.unlink()
        with self.assertRaises(ValueError):
            send(summary, links)
        self.assertEqual(list((self.vault / 'receipts').glob('*.md')), [])

    def test_field_name_that_completes_a_secret_and_note_source_are_redacted(self):
        save(self.vault, {'secret_filter': True})
        value = 'Xy7kL9am2pQ4zR8w'
        self.engine.note_create('notes/baslik.md', 'Gövde.', metadata={
            'headers': {'Authorization': f'Token {value}'}, 'Authorization': f'ApiKey {value}',
            'source': f'https://x.example/?access_token={value}', 'description': 'Parola: gerekli'})
        content = (self.vault / 'notes/baslik.md').read_text(encoding='utf-8')
        self.assertNotIn(value, content)
        self.assertIn('https://x.example/', content)
        self.assertIn('Parola: gerekli', content)
        words = 'legal winner thank year wave sausage worth useful legal winner thank yellow'.split()
        self.engine.note_create('notes/kelimeler.md', 'Gövde.', metadata={
            f'kelime{number}': word for number, word in enumerate(words, 1)})
        self.assertNotIn('sausage', (self.vault / 'notes/kelimeler.md').read_text(encoding='utf-8'))

    def test_a_masked_field_does_not_lock_the_note_against_later_edits(self):
        save(self.vault, {'secret_filter': True})
        self.engine.note_create('notes/kilit.md', 'Eski satır.', metadata={'wifi_parolası': 'Synth3ticValue99'})
        path = self.vault / 'notes/kilit.md'
        self.assertIn('"wifi_parolası": "[REDACTED]"', path.read_text(encoding='utf-8'))

        def edit(old, new):
            return self.engine.note_edit({'source': 'notes/kilit.md', 'edits': [{'old': old, 'new': new}],
                                          'expected_sha256': self.engine.note_read('notes/kilit.md')['sha256']})
        edit('Eski satır.', 'Yeni satır.')
        self.assertIn('Yeni satır.', path.read_text(encoding='utf-8'))
        with self.assertRaises(ValueError):
            edit('Yeni satır.', 'parola: Synth3ticValue77')

    def test_a_masked_value_with_marks_around_it_is_not_masked_again(self):
        save(self.vault, {'secret_filter': True})
        for index, line in enumerate(('Şifre: [REDACTED].', '(şifre: [REDACTED])', 'Şifre: **[REDACTED]**',
                                      'Şifre: `[REDACTED]`…', 'api_key=[REDACTED]!')):
            with self.subTest(line=line):
                self.assertEqual(redact(line, self.state), (line, 0))
                source = f'notes/maskeli-{index}.md'
                self.engine.note_create(source, line + '\nEski satır.\n')
                self.engine.note_edit({'source': source, 'edits': [{'old': 'Eski', 'new': 'Yeni'}],
                                       'expected_sha256': self.engine.note_read(source)['sha256']})
                self.assertIn(line + '\nYeni satır.', (self.vault / source).read_text(encoding='utf-8'))
        # What is glued to the mask, or fills a field on a line written with an escaped break, is masked.
        for text in ('Şifre: [REDACTED]Synth3ticValue99', 'Şifre: Synth3ticValue99[REDACTED]',
                     'Şifre: [REDACTED].Synth3ticValue99', '"şifre: [REDACTED]\\nparola:Synth3ticValue99"',
                     'parola: [REDACTED]\\nPGPASSWORD=galatasaray'):
            with self.subTest(text=text):
                shown, count = redact(text, self.state)
                self.assertEqual(count, 1)
                self.assertNotRegex(shown, 'Synth3ticValue99|galatasaray')
        chain = 'password:[REDACTED]\\n' * 300
        self.assertEqual(redact(chain, self.state), (chain, 0))
        started = time.monotonic()
        redact(chain * 40, self.state)
        self.assertLess(time.monotonic() - started, 5)

    def test_completion_criterion_is_redacted_like_other_free_text_metadata(self):
        save(self.vault, {'secret_filter': True})
        created = self.engine.task_create('tasks/strict.md', 'Body.', {
            'id': 'strict-task', 'title': 'Strict', 'status': 'active', 'owner': 'Synthetic Owner',
            'completion_contract': 'strict', 'completion_criterion': 'Deploy with token=abcdefghijkl'})
        self.assertEqual(created['completion_criterion'], 'Deploy with [REDACTED]')
        updated = self.engine.update_task('strict-task', 1, {'completion_criterion': 'Rotate '+self.token})
        self.assertGreaterEqual(updated['secrets_redacted'], 1)
        self.assertEqual(updated['completion_criterion'], 'Rotate [REDACTED]')
        content = (self.vault/'tasks/strict.md').read_text(encoding='utf-8')
        self.assertNotIn('abcdefghijkl', content)
        self.assertNotIn(self.token, content)

    def test_escaped_label_boundaries_keep_unicode_names_and_prefixes(self):
        value = "SyntheticFixture73"
        for index, label in enumerate(("ŞİFREN", "özel anahtar", "_token", "apiKey", "DB_PASS")):
            for depth in range(9):
                with self.subTest(label=index, depth=depth):
                    escape = '\\' * depth
                    quoted = escape + '"' + label + escape + '"'
                    masked, count = redact(quoted + ": " + value, self.state)
                    self.assertEqual(count, 1)
                    self.assertNotIn(value, masked)

    def test_pathological_runs_stay_linear(self):
        for text in ('\\' * 20000 + 'password', 'x://' + ':' * 20000, 'x://' + 'a:' * 10000,
                     'password: "' + 'a' * 20000, 'password: "a' * 2000,
                     'password=' + ' ' * 100000 + '"' + 'A' * 7,
                     'password=' + '`' * 100000, 'password=`' + 'a' * 100000 + ' x',
                     'password=`' * 20000, 'password=' + '`a' * 50000,
                     'password=`' + 'A_' * 100000 + 'A`', 'password=' + '`' * 100000 + 'A_B',
                     'password:\n```javascript\n' * 20000,
                     'password=``' + 'a`' * 50000, 'password=``' + 'a`' * 50000 + ' x',
                     'API_KEY: ``' + 'ab`' * 50000 + '`', 'password=``' * 20000,
                     'password=```' + 'a`' * 100000 + ' x', 'password=```' + 'a``' * 70000 + ' x',
                     'password=```abcdefgh' * 15000 + ' x', 'API_KEY=```' + 'a`' * 100000,
                     ''.join('password=' + '`' * n + 'abcdefgh' for n in range(600, 0, -1)) + ' x',
                     'password: ' + '```abcdefgh`` ' * 30000, 'API_KEY=`abcdefgh' + '`' * 200000 + 'x y',
                     'password=abcdefgh' + '`' * 200000 + 'a', 'password=abcdefgh' + ',;`' * 100000 + ' x',
                     'password=abcdefgh`' * 30000, 'setx API_KEY abcd1234,' + '`' * 200000 + 'b',
                     'setx API_KEY abcd1234' + ',' * 200000 + 'b', 'password="abcdefgh"' + 'x' * 200000,
                     'setx API_KEY `' + 'a1' * 100000 + ' x', 'setx API_KEY ' + '`' * 200000 + '1',
                     'setx API_KEY `1' + '.' * 200000 + 'x', 'setx API_KEY `1abcdefg' + '.,' * 100000,
                     'setx API_KEY `$' + 'a`$' * 70000 + '1 /M', 'setx API_KEY `1abcdefg ' * 20000,
                     'set -x API_KEY ' + '`a1' * 70000 + '``` x',
                     'password=`' + 'A_' * 100000 + 'A=' + '`' * 100000 + 'x',
                     'Token: `A_B=` ' * 20000, 'password=`A_B=``' * 20000,
                     ('Token: `A_B=`' + '\\' * 9 + 'n ') * 20000, ('Token: `A_B=`' + '\\"' * 9 + ' ') * 20000,
                     ("Token: `A_B=`'" + 'a' * 20 + '\\' * 9 + 'n ') * 10000,
                     'password' + ' ' * 100000 + ':= "' + 'A' * 7,
                     'password ' + ':= ' * 20000,
                     '<password>' + 'a' * 100000,
                     '<password ' + 'a' * 100000 + '>Xy7kL9amQ2</password>',
                     '<a.b.' * 20000 + '>',
                     '<password>' * 20000,
                     'curl ' * 20000,
                     'curl ' + '-H "x" ' * 5000 + 'https://example.com',
                     'curl ' + 'a ' * 20000,
                     'curl -u ' + 'a' * 100000,
                     'curl -u "' + 'a' * 100000,
                     'curl -u' + 'a' * 100000, 'curl -' + 's' * 100000, 'curl -su' * 12000, 'curl \\\n' * 15000,
                     'curl ' + '-ua ' * 25000, 'curl' + ' \\\n' * 30000 + 'x',
                     'privkey' + ' ' * 100000 + 'x', 'private key ' * 20000,
                     'privkey=' + 'a' * 100000, 'privkey' + ' =' * 50000,
                     'özel anahtar ' + '\\' * 100000 + '"',
                     'mysql ' * 20000, 'mysql -a ' * 15000, 'mysql -a b c ' * 10000, 'mysql -a"' * 15000,
                     'mysql -a "' * 12000, 'mysql -p"a ' * 12000, 'mysql \\\n' * 15000, 'mysql -' + 'a' * 100000,
                     'mysql -p' + '\\a' * 50000, 'mysql -p' + "a'b" * 40000, 'mysql' + ' ' * 100000 + 'x',
                     'docker login ' * 10000, 'docker -a login -a ' * 6000, 'sshpass -P a -v ' * 8000,
                     'redis-cli -h a ' * 8000, 'sqlcmd -S a ' * 8000, 'bcp a out b -c ' * 6000):
            with self.subTest(text=text[:12], length=len(text)):
                # The bound is relative to plain text of the same length on this machine, so a slow
                # runner does not fail a linear scan; a quadratic one is thousands of times slower.
                # Processor time, so other programs on a busy machine do not count.
                plain = ('hello world abc ' * (len(text) // 16 + 1))[:len(text)]
                # The same work costs over twice the processor time on a slow core of a busy hybrid
                # processor, and the two measurements can land on different cores. Only a scan that is
                # over the bound every time is slow; a quadratic one still is.
                for attempt in range(3):
                    started = time.process_time()
                    redact(plain, self.state)
                    plain_seconds = time.process_time() - started
                    started = time.process_time()
                    redact(text, self.state)
                    seconds = time.process_time() - started
                    if plain_seconds < 2.0 and seconds < max(2.0, 25 * plain_seconds):
                        break
                # A scan that turns quadratic on every input also slows the baseline: plain text
                # keeps the absolute bound, so the relative one cannot follow it up.
                self.assertLess(plain_seconds, 2.0)
                self.assertLess(seconds, max(2.0, 25 * plain_seconds))

    def test_jev_safe_blocks_secret_on_a_later_line(self):
        """JSON escapes a newline as \\n, so a key at the start of line 2+ needs the raw-string scan."""
        from beyin_v3 import MemoryStore
        from beyin_v3_jev import _safe
        store = MemoryStore(self.state, self.vault)
        statements = ['Setup notes\npassword: hunter2hunter2', 'Deploy\ttoken=abcdefghijkl',
                      'Windows notes\r\nsecret=abcdefghijkl', 'Kurulum\npassword: şifre12345']
        statements += ['Notes\n' + text for text, _ in QUOTED_REGRESSIONS]
        for statement in statements:
            for card in (dict(id='c', title='t', statement=statement, scope='s', domains=['d']),
                         dict(id='c', title=statement, statement='clean', scope='s', domains=['d'])):
                with self.subTest(statement=statement, field='title' if card['title'] != 't' else 'statement'):
                    with self.assertRaises(ValueError) as cm:
                        _safe(store, ['query', [card]])
                    self.assertEqual(str(cm.exception), 'advisor_sensitive_input')
        clean = dict(id='c', title='t', statement='Setup notes\nrotate the password monthly', scope='s', domains=['d'])
        self.assertIsNone(_safe(store, ['query', [clean]]))

    def test_metadata_object_keys_holding_secrets_are_redacted_and_refused(self):
        from beyin_v3_secrets import OutsideSecretRefused
        save(self.vault, {'secret_filter': True})
        secret_a = 'sk-' + 'a' * 24 + '12345678'
        secret_b = 'sk-' + 'b' * 24 + '12345678'
        labeled_key = 'api_key=SyntheticKeyVal99'

        # Single secret key in facts, innocent value preserved
        res = self.engine.note_create(
            'notes/key-secret-single.md',
            'Clean body.',
            metadata={'facts': {secret_a: 'ok', 'plain_key': 'plain_val'}},
        )
        content = (self.vault / 'notes/key-secret-single.md').read_text(encoding='utf-8')
        self.assertNotIn(secret_a, content)
        self.assertIn('[REDACTED]', content)
        self.assertIn('ok', content)
        self.assertIn('plain_key', content)
        self.assertIn('plain_val', content)
        self.assertGreaterEqual(res['redacted'], 1)

        # Colliding secret keys and literal [REDACTED] key in both orders preserve every value
        res_col1 = self.engine.note_create(
            'notes/key-secret-collide-1.md',
            'Clean body.',
            metadata={'facts': {secret_a: 'first', secret_b: 'second', '[REDACTED]': 'existing'}},
        )
        col1_text = (self.vault / 'notes/key-secret-collide-1.md').read_text(encoding='utf-8')
        self.assertNotIn(secret_a, col1_text)
        self.assertNotIn(secret_b, col1_text)
        self.assertEqual(res_col1['redacted'], 2)
        col1_facts = self.engine._protect_metadata(
            {'facts': {secret_a: 'first', secret_b: 'second', '[REDACTED]': 'existing'}}
        )[0]['facts']
        self.assertEqual(col1_facts['[REDACTED]'], 'existing')
        self.assertEqual(sorted(col1_facts.values()), ['existing', 'first', 'second'])

        col2_facts, col2_count = self.engine._protect_metadata(
            {'facts': {'[REDACTED]': 'existing', secret_a: 'first'}}
        )
        self.assertEqual(col2_count, 1)
        self.assertEqual(col2_facts['facts']['[REDACTED]'], 'existing')
        self.assertEqual(sorted(col2_facts['facts'].values()), ['existing', 'first'])

        # Nested list under a secret key masks key once without KeyError
        nested_meta, nested_count = self.engine._protect_metadata(
            {'facts': {secret_a: [['inner_ok']]}}
        )
        self.assertEqual(nested_count, 1)
        self.assertEqual(nested_meta['facts'], {'[REDACTED]': [['inner_ok']]})

        # Masked key probe does not falsely redact an innocent value
        labeled_meta, labeled_count = self.engine._protect_metadata(
            {'facts': {labeled_key: 'harmless'}}
        )
        self.assertEqual(labeled_count, 1)
        self.assertNotIn(labeled_key, json.dumps(labeled_meta))
        self.assertEqual(list(labeled_meta['facts'].values()), ['harmless'])

        # Non-facts metadata dict field also redacts keys
        custom_meta, custom_count = self.engine._protect_metadata(
            {'custom_map': {secret_a: 'ok'}}
        )
        self.assertEqual(custom_count, 1)
        self.assertEqual(custom_meta['custom_map'], {'[REDACTED]': 'ok'})

        # Innocent keys remain untouched
        clean_meta, clean_count = self.engine._protect_metadata(
            {'facts': {'api_label': 'ok', 'note': 'plain'}}
        )
        self.assertEqual(clean_count, 0)
        self.assertEqual(clean_meta['facts'], {'api_label': 'ok', 'note': 'plain'})

        # secret_policy='refuse' rejects secret keys before writing (even when secret_filter is off)
        save(self.vault, {'secret_filter': False})
        refusing = SyncEngine(self.vault, self.state)
        refusing.secret_policy = 'refuse'
        with self.assertRaises(OutsideSecretRefused):
            refusing.note_create(
                'notes/key-secret-refused.md',
                'Clean body.',
                metadata={'facts': {secret_a: 'ok'}},
            )
        self.assertFalse((self.vault / 'notes/key-secret-refused.md').exists())


# Every quoted-value regression example from the maintainer review of #76:
# (planted text, secret). _tail() is an escape-free fragment that must not survive JSON frontmatter.
QUOTED_REGRESSIONS = [
    ('password: "Xk9\'mQ2!vL"', "Xk9'mQ2!vL"),
    ("password: 'Pa\"ssword123'", 'Pa"ssword123'),
    ('password: "abc\\\\defghij"', 'abc\\\\defghij'),
    ('password: "it\'sasecret1"', "it'sasecret1"),
    ('{"password": "Xk9\'mQ2!vLzz"}', "Xk9'mQ2!vLzz"),
    ('{"password": "abc\\"defghij"}', 'abc\\"defghij'),
    ('Set password: "hunter2hunter2".', 'hunter2hunter2'),
]


def _tail(secret):
    return re.split(r'[\'"\\]', secret)[-1]


if __name__ == '__main__': unittest.main()
