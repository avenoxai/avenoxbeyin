"""Provider formats (#151, #227), command flags, credentials and XML (#1227).
Check both sides of each match. A secret must disappear and its surrounding text must stay.
"""
import base64
import json
from pathlib import Path
import re
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_jev import _safe
from beyin_v3_secrets import _without_format, recovery_phrase_spans, redact, secret_field

VALUE = 'Synth3ticValue99xyz'
PHRASE = 'legal winner thank year wave sausage worth useful legal winner thank yellow'
HEX_KEY = 'a9e3'*8 + '7f1c'*8  # as long as an EVM private key
DOPPLER_KEY = 'Ab3' * 14 + 'xY'
AZURE_KEY = 'Zm9vYmFyU3ludGgzdGljS2V5OTl4eXpBQkNERUY='
SAS_URL = 'https://acct.blob.core.windows.net/c/b?'


def sentry(org):
    """The base64 claim of a Sentry organization token; the org name decides its = padding."""
    return base64.b64encode(json.dumps({'iat': 1766000000.0, 'url': 'https://sentry.io',
                                        'region_url': 'https://us.sentry.io', 'org': org}).encode()).decode()


# Provider formats, each masked where it stands alone, in a sentence, in quotes and in a query. Repeated
# characters keep a fixture structurally valid and impossible as a real credential.
TOKENS = (
    'sk_live_' + '1'*24, 'sk_test_' + '2'*24, 'rk_live_' + '3'*24, 'xoxb-' + '3'*12 + '-' + '4'*13 + '-' + 'a'*24,
    'xoxp-' + '3'*12 + '-' + '4'*12 + '-' + '5'*12 + '-' + 'a'*24, 'xapp-1-' + 'A'*11 + '-' + '6'*13 + '-' + 'b'*64,
    'AIza' + 'C'*35, 'AIza' + 'C'*33 + '-_', 'npm_' + 'D'*36, 'SG.' + 'E'*22 + '.' + 'F'*43,
    'eyJhbGciOiJIUzI1NiJ9.' + 'G'*24 + '.' + 'H'*24,
    'eyJhbGciOiJSU0EtT0FFUCJ9.' + 'I'*20 + '.' + 'J'*16 + '.' + 'K'*30 + '.' + 'L'*22,
    'M' + 'T'*25 + '.' + 'G'*6 + '.' + 'x'*38, 'N' + 'z'*23 + '.' + 'Y'*6 + '.' + 'q'*27, 'sk-' + '1'*20 + '-',
    'sk-' + '2'*20 + '_', 'npm_' + '3'*36, 'https://user:@example.com/endpoint',
    'hooks.slack.com/services/T' + 'A'*10 + '/B' + 'B'*10 + '/' + 'c'*24,
    'https://discord.com/api/webhooks/' + '1'*18 + '/' + 'd'*68,
    'https://canary.discord.com/api/v10/webhooks/' + '4'*19 + '/' + 'k'*68, '2'*10 + ':AA' + 'e'*33,
    'shpat_' + 'f'*32, 'shpss_' + '0'*32, 'dop_v1_' + 'a'*64, 'dor_v1_' + 'b'*64, 'pypi-AgEIcHlwaS5vcmc' + 'g'*60,
    'lin_api_' + 'h'*40, 'dp.pt.' + 'i'*43, 'ntn_' + '3'*11 + 'j'*35, 'sntrys_' + sentry('acme') + '_' + 'k' * 43,
    'pplx-' + 'a'*48, 'hvs.' + 'b'*95, 'hvb.' + 'c'*140, 'd'*14 + '.atlasv1.' + 'e'*65, 'glrt-' + 'f'*20,
    'gldt-' + 'g'*20, 'glptt-' + 'a'*40, 'glft-' + 'h'*20, 'gloas-' + 'i'*64, 'glc_' + 'j'*40,
    'glsa_' + 'k'*32 + '_' + 'b'*8, 'AGE-SECRET-KEY-1' + 'Q'*58, 'sntryu_' + 'c'*64, 'pscale_tkn_' + 'l'*43,
    'pscale_pw_' + 'm'*43, 'PMAK-' + 'd'*24 + '-' + 'e'*34, 'pul-' + 'f'*40, 'HRKU-AA' + 'n'*58, 'dapi' + 'a'*32,
    'ops_eyJ' + 'o'*260, 'pnu_' + 'p'*36, 'ico-' + 'q'*32, 'rdme_' + 'r'*70, 'AKCp' + 's'*69,
    'dt0c01.' + 'T'*24 + '.' + 'U'*64, 'tk-us-' + 'v'*48, 'sk_prod_' + '4'*24, 'abc8Q~' + 'Ab1_~.-x'*4,
    'SK' + '0123456789abcdef'*2, 'ATATT3' + 'xA9_-='*31, 'xkeysib-' + 'a1'*32 + '-' + 'Zx9'*5 + 'q',
    'rubygems_' + 'ab12'*12, 'LTAI' + 'aB3'*6 + 'xy', 'fo1_' + 'aB3_-'*8 + 'aBc', 'fm2_' + 'aB3+/'*21,
    'fm1r_' + 'aB3+/'*21, 'CLOJARS_' + 'ab12'*15, 'api_org_' + 'abcdefghij'*3 + 'abcd',
    'sha256~' + 'aB3_-'*8 + 'aBc', 'EZAK' + 'ab3'*18, 'duffel_test_' + 'aB3_-'*8 + 'aBc', 'shippo_live_' + 'ab12'*10,
    'fio-u-' + 'aB3_'*16, 'EAAA' + 'aB3_-'*12, 'sq0atp-' + 'aB3_-'*5, 'p8e-' + 'aB3d'*8,
    'GOCSPX-' + 'a1B2c3D4'*3 + 'e5F6', 'whsec_' + 'g7H8i9J0'*4, 'whsec_' + 'K1l2M3n4'*5 + 'o5+/p6Q7r8S9t0=',
    'sb_secret_' + 'u1V2w3X4'*3 + 'y5Z6_-a', 'gsk_' + 'a1B2c3D4'*6 + 'e5F6', 'xai-' + 'g7H8i9J0'*9 + 'k1L2_m3N',
    'r8_' + 'o4P5q6R7'*4 + 's8T-_', 'nvapi-' + 'u9V0w1X2'*7 + 'y3Z4_-a5', 'dckr_pat_' + 'b6C7d8E9'*3 + 'f0-',
    *(f'cf{kind}_' + 'aB3d'*10 + 'c0ffee12' for kind in ('ut', 'at', 'k', 'ast')),
    *(f'vc{kind}_' + 'aB3d'*14 for kind in 'aikpr'), 'tvly-' + 'aB3d'*8, 'tvly-dev-' + 'aB3d'*8,
    'figd_' + 'aB3_-'*8, 'sk_' + 'c0ffee12'*6, 're_' + 'aB3d'*2 + '_' + 'eF4g'*6, 'pcsk_aB3dE_' + 'aB3'*21,
    'csk-' + 'ab3d'*12, 'napi_' + 'ab3d'*16, 'phx_' + 'aB3d'*10 + 'eF4', 'lsv2_pt_' + 'c0ffee12'*4 + '_' + 'a1'*5,
    'pat' + 'aB3d'*3 + 'eF.' + 'c0ffee12'*8, 'tskey-auth-k' + 'aB3d'*3 + 'CNTRL-' + 'eF4g'*8, 'ABSK' + 'aB3+'*27 + 'x=',
    'sbp_' + 'c0ffee12'*5, 'ya29.' + 'a0AfH6SM'*12 + '_-x9',
    *(f'dp.{kind}.' + 'Ab3' * 14 + 'x' for kind in ('pt', 'st', 'sa', 'ct', 'scim', 'audit')),
    'hf_' + 'aB3' * 11 + 'z',
    'ghs_1234567_eyJ' + 'aB3' * 11 + '.eyJ' + 'cD4_' * 45 + '.' + 'eF5-' * 85 + 'gH', 'AQ.Ab8RN6' + 'aB3_' * 10 + 'cD5-',
)
PNG = ('data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk'
       'YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==')
# Near a provider format, or a sentence about it.
TOKEN_TEXT = (
    'Webhook adresi hooks.slack.com/services/ altında oluşturulur.',
    'https://hooks.slack.com/services/T000/B000/XXXX', 'https://discord.com/api/webhooks/123/abc',
    'shpat_' + 'f'*31, 'lin_api_ anahtarı', 'dop_v1_' + 'g'*64, 'saat 12:30:AA', 'build 1234567:Abc', 'ntn_' + '3'*5,
    'sntrys_ önekiyle başlar', 'pplx-' + 'a'*47, 'hvs.' + 'b'*20, 'pul-' + 'g'*40, 'dapi' + 'g'*32,
    'AGE-SECRET-KEY-1' + 'B'*58, 'rdme_' + 'R'*70, 'ico-' + 'q'*31,
    'tk-us-' + 'v'*10, 'glrt- anahtarı runner kaydında kullanılır',
    'pscale_tkn_ ile başlayan anahtar', 'sk_production_helper_function', 'dapi_client_helper and pnu_ prefix',
    'SK' + 'g'*32, 'SK' + 'a'*31, 'xSK' + 'a'*32, 'LTAI' + 'a'*19,
    'rubygems_' + 'g'*48, 'sha256~' + 'a'*20, 'shippo_live_' + 'g'*40,
    'EAAA' + 'a'*21, 'abcdQ~' + 'a'*32, 'ATATT3' + 'a'*20,
    'sha256~ özeti dosya adında', 'api_org_ önekli kuruluş anahtarı',
    'EAAA ile başlayan Square anahtarı', 'fo1_ ve fm2_ Fly.io önekleri',
    'dp.st. önekli servis anahtarı', 'dp.xx.' + 'Ab3' * 14 + 'x', 'dp.st.' + 'Ab3' * 10,
    f'dp.st.{DOPPLER_KEY[:39]}', f'dp.st.prd.{DOPPLER_KEY}z', f'dp.ct.prd.{DOPPLER_KEY}', f'dp.st.Üretim.{DOPPLER_KEY}',
    f'dp.st.{"a" * 36}.{DOPPLER_KEY}', 'dp.st.prd.log dosyası',
    'hf_TransformersAutoModelLoader', 'hf_hub_download_with_retry_and_cache', 'hf_' + 'A' * 40,
    'GOCSPX- önekli istemci sırrı', 'whsec_ ile başlayan imza sırrı',
    'sb_secret_ anahtarı', 'GOCSPX-short', 'whsec_short1', 'sb_secret_short',
    'gsk_ önekli Groq anahtarı', 'xai- ile başlayan anahtar', 'r8_ Replicate jetonu',
    'nvapi- anahtarı', 'dckr_pat_ erişim jetonu', 'sbp_ jetonu', 'ya29. erişim jetonu',
    'ghs_ önekli kurulum jetonu', 'ghs_token_helper_function.module_name_here.py', 'AQ.Ab ile başlayan anahtar',
    'gsk_short1', 'xai-short1', 'r8_short1', 'nvapi-short1', 'dckr_pat_short1', 'sbp_short1', 'ya29.short',
    'Model xai-grok-4 ve xai-grok-3-mini-fast-beta denendi; xai-org/grok-1 deposu açık.',
    'pip install xai-sdk sonra xai-sdk-python örneği', 'ya29.example adresi bir jeton değil',
    # A Supabase publishable key is meant for the browser.
    'sb_publishable_' + 'u1V2w3X4'*3 + 'y5Z6_-a', 'whsec_test', 'whsec_test_value',
    'cfut_ önekli Cloudflare jetonu', 'cfk_' + 'a'*40, 'vcp_' + 'a'*30, 'vcr_test_cassette_recorder_for_the_http_client',
    'fc-cache -fv', 'fc-' + 'c0ffee12'*4 + '.log', 'phx_live_view_form_component_for_the_account_page',
    'vcr_' + 'test_cassette_recorder_for_'*2 + 'it', 'figd_' + 'session-token-store-config-module-index', 'figd_ jetonu', 'sk_buff_head_init_and_queue_the_next_packet', 're_compile_pattern_with_flags',
    'napi_create_reference_and_threadsafe_function', 'phx_new komutu', 'patchlevel-2026.' + 'a'*64, 'tskey-auth- önekli anahtar',
    'sbp_init_project_config', 'sbp_' + 'c0ffee12'*5 + 'x',
    'Bugün Şifre ekranını düzelttik; Müşteri Arşiv klasörü yerinde kaldı.',
    'We shipped the release notes and moved the sk_live rotation doc to the wiki.',
    'commit 1f0e9d3c2b4a5968778695a4b3c2d1e0f9a8b7c6 fixed the updater',
    'id 123e4567-e89b-12d3-a456-426614174000 and 00000000-0000-0000-0000-000000000000', PNG,
    'eyJhbGciOiJIUzI1NiJ9 alone is only a header, not a token',
    '[Kurulum rehberi](https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/INSTALL.md#windows-kurulumu)',
    '![diagram](assets/Mxxxxxxxxxxxxxxxxxxxxxxxxx.abcdef.png)',
    'com.Mycompanyinternalservicesxx.abcdef.somethingveryverylongidentifier.Main',
    'npm_config_registry=https://registry.npmjs.org/ and npm_package_version',
    'task_live_rotation_helper_function and desk_test_fixture_loader_value',
    'xoxb- tokens are Slack bot tokens; AIza keys belong to Google; SG. keys to SendGrid.',
    'MNOPQRSTUVWXYZabcdefghijkl.mnopqr is a sentence fragment, not a token.',
    # A certificate is public by design.
    '-----BEGIN CERTIFICATE-----\nMIIBsyntheticPublicCertificate\n-----END CERTIFICATE-----',
    # 64 hex digits are masked only right after a private-key label: a hash has the same shape.
    f'0x{HEX_KEY}', f'tx: 0x{HEX_KEY}', f'Tx hash 0x{HEX_KEY} onaylandı.', f'block hash: 0x{HEX_KEY}',
    f'sha256: {HEX_KEY}', f'SHA-256 özeti `{HEX_KEY}`', f'pk=0x{HEX_KEY}',
    f'private key fingerprint: {HEX_KEY}', f'Private key for 0x{HEX_KEY[:40]}',
    f'private key 0x{HEX_KEY[:40]}', f'public key: 0x04{HEX_KEY}{HEX_KEY}',
    f'private key 0x{HEX_KEY}{HEX_KEY}', f'privkey=0x{HEX_KEY[:-1]}', f'privkey=0x{HEX_KEY}a',
    f'private_key_path: /home/u/{HEX_KEY}.pem', f'unprivkey 0x{HEX_KEY}',
)
# (text, the text after redaction)
MASKED = (
    *((f'Authorization: Basic {token}', 'Authorization: [REDACTED]') for token in ('YTpi', 'Og==', 'dXNlcjpwYXNz')),
    ('curl -H "Authorization: Api-Key Synth3ticValue99"', 'curl -H "[REDACTED]"'),
    *((f'Anahtar {value}.', 'Anahtar [REDACTED].') for value in (
        f'dp.st.prd.{DOPPLER_KEY[:43]}', f'dp.st.dev_personal-2.{DOPPLER_KEY[:40]}', f'dp.said.{DOPPLER_KEY}',
        f'dp.ct.{DOPPLER_KEY[:40]}', f'dp.pt.{DOPPLER_KEY}')),
    ('password := "Xy7kL9amQ2"', '[REDACTED]'), ('apiKey := "Xy7kL9amQ2pR"', '[REDACTED]'),
    ('DB_PASSWORD := "Xy7kL9amQ2"', '[REDACTED]'), ('password := `Xy7kL9amQ2`', '[REDACTED]'),
    ('api_key => "Xy7kL9amQ2pR"', '[REDACTED]'), ("'password' => 'Xy7kL9amQ2'", '[REDACTED]'),
    ('"api_key" => "Xy7kL9amQ2pR"', '[REDACTED]'), (':api_key => "Xy7kL9amQ2pR"', ':[REDACTED]'),
    ('clientSecret => Xy7kL9amQ2pR', '[REDACTED]'),
    # An unquoted value holds its own &, ), } and ].
    ('password=abc&defghijk', '[REDACTED]'), ('password=p@ss)word123', '[REDACTED]'),
    ('token=abcdefgh}ijklmn', '[REDACTED]'),
    ('https://api.example.com/v1?api_key=synthetic_secret_token_123&format=json',
     'https://api.example.com/v1?[REDACTED]&format=json'),
    *((SAS_URL + 'sig=' + AZURE_KEY.replace('=', '%3D') + suffix, SAS_URL + '[REDACTED]' + suffix)
      for suffix in ('#section', ')', '"', '&se=2026')),
    ('postgres://user:password123@localhost:5432/mydb', 'postgres://[REDACTED]@localhost:5432/mydb'),
    ('postgres://user:p@ss@host:5432/mydb', 'postgres://[REDACTED]@host:5432/mydb'),
    ('postgresql://admin:secret_pass@db.internal:5432/app', 'postgresql://[REDACTED]@db.internal:5432/app'),
    ('mysql://root:supersecret@127.0.0.1:3306/db', 'mysql://[REDACTED]@127.0.0.1:3306/db'),
    ('mongodb+srv://appuser:clusterpass99@cluster0.mongodb.net/test',
     'mongodb+srv://[REDACTED]@cluster0.mongodb.net/test'),
    ('redis://:myredispass123@cache.host:6379/0', 'redis://[REDACTED]@cache.host:6379/0'),
    ('redis://appuser:myredispass123@cache.host:6379/0', 'redis://[REDACTED]@cache.host:6379/0'),
    ('amqp://guest:secretguest@localhost:5672/', 'amqp://[REDACTED]@localhost:5672/'),
    # XML elements with a secret name.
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
    ('<server>\n  <id>nexus</id>\n  <username>deploy</username>\n'
     '  <password>Xy7kL9amQ2</password>\n  <passphrase>Ab12Cd34Ef</passphrase>\n</server>',
     '<server>\n  <id>nexus</id>\n  <username>deploy</username>\n'
     '  <password>[REDACTED]</password>\n  <passphrase>[REDACTED]</passphrase>\n</server>'),
    # A weak password in its own flag.
    ('mysql -u root -pRofile app', 'mysql -u root -p[REDACTED] app'),
)
# curl -u/--user and the proxy option, beside other options and other secrets.
CURL_MASKED = (
    ('curl -u admin:Xy7kL9amQ2 https://api.example.com',
     'curl -u [REDACTED] https://api.example.com'),
    ('curl --user admin:Xy7kL9amQ2 https://api.example.com',
     'curl --user [REDACTED] https://api.example.com'),
    ('curl --user=admin:Xy7kL9amQ2 https://api.example.com',
     'curl --user=[REDACTED] https://api.example.com'),
    ('curl -u "admin:Xy7kL9amQ2" https://api.example.com',
     'curl -u [REDACTED] https://api.example.com'),
    ("curl -u 'admin:Xy7kL9amQ2' https://api.example.com",
     'curl -u [REDACTED] https://api.example.com'),
    ('curl --user="admin:Xy7kL9amQ2" https://api.example.com',
     'curl --user=[REDACTED] https://api.example.com'),
    ('curl -sS -X POST -u admin:Xy7kL9amQ2 https://api.example.com',
     'curl -sS -X POST -u [REDACTED] https://api.example.com'),
    ('curl -sS -X POST -H "Accept: application/json" --user admin:Xy7kL9amQ2 https://api.example.com',
     'curl -sS -X POST -H "Accept: application/json" --user [REDACTED] https://api.example.com'),
    ('curl -u :Xy7kL9amQ2 https://api.example.com',
     'curl -u [REDACTED] https://api.example.com'),
    ('curl.exe -u admin:Xy7kL9amQ2 https://api.example.com',
     'curl.exe -u [REDACTED] https://api.example.com'),
    ('curl -u admin:Xy7k\u200bL9amQ2 https://api.example.com',
     'curl -u [REDACTED] https://api.example.com'),
    ('curl -H "Authorization: Bearer aBcDeFgHiJkLmNoPqRsTuV12" -u admin:Xy7kL9amQ2 https://api.example.com',
     'curl -H "Authorization: [REDACTED]" -u [REDACTED] https://api.example.com'),
    ('curl https://a.example.com && curl -u admin:Xy7kL9amQ2 https://b.example.com',
     'curl https://a.example.com && curl -u [REDACTED] https://b.example.com'),
    ('curl -u admin:password=Synth3ticVal22bb https://api.example.com', 'curl -u [REDACTED] https://api.example.com'),
    # An earlier secret in quotes, whose mask shortens the text before -u.
    ('curl "https://api.example.com/?api_key=' + 'SampleKey42' * 50 + '&format=json" -u ops:SamplePassword63',
     'curl "https://api.example.com/?[REDACTED]&format=json" -u [REDACTED]'),
    ('curl -H "X-Api-Key: SampleKey42" -u ops:Basic YTpi https://api.example.com',
     'curl -H "X-[REDACTED] -u [REDACTED] https://api.example.com'),
    ('cu\u200brl -H "X-Api-Key: SampleKey42" -\u200bu ops:SamplePassword63',
     'cu\u200brl -H "X-[REDACTED] -\u200bu [REDACTED]'),
    *((f'curl -H "X-Api-Key: FakeHeader42" -u ops:Fake{split}Password63 gsk_' + 'FakeToken1234' * 4,
       'curl -H "X-[REDACTED] -u [REDACTED] [REDACTED]') for split in ('', '\u200b')),
)
# (text, the secret part that must be gone)
HIDDEN = (
    ('{"api_key": "synthetic_key_123456"}', 'synthetic_key_123456'),
    ('{"access_token": "synthetic_token_123"}', 'synthetic_token_123'),
    ('{"token": "synthetic_token_val_123"}', 'synthetic_token_val_123'),
    ('{"secret": "synthetic_secret_val_123"}', 'synthetic_secret_val_123'),
    ('{"password": "synthetic_password_123"}', 'synthetic_password_123'),
    ('{"passwd": "synthetic_passwd_val_123"}', 'synthetic_passwd_val_123'),
    ('{\'api_key\': \'synthetic_key_123456\'}', 'synthetic_key_123456'),
    ('api_key: "synthetic_key_123456"', 'synthetic_key_123456'),
    # Quoted values that hold a quote or a backslash.
    ('password: "Xk9\'mQ2!vL"', "Xk9'mQ2!vL"), ("password: 'Pa\"ssword123'", 'Pa"ssword123'),
    ('password: "abc\\\\defghij"', 'abc\\\\defghij'), ('password: "it\'sasecret1"', "it'sasecret1"),
    ('{"password": "Xk9\'mQ2!vLzz"}', "Xk9'mQ2!vLzz"), ('{"password": "abc\\"defghij"}', 'abc\\"defghij'),
    ('Set password: "hunter2hunter2".', 'hunter2hunter2'),
    ('<password>\n  MySuperSecretPass123!\n</password>', 'MySuperSecretPass123!'),
    ('<api_key>\r\n\tcustom_provider_key_987654\r\n</api_key>', 'custom_provider_key_987654'),
    ('<password><![CDATA[CdataSecretValue42!]]></password>', 'CdataSecretValue42!'),
    ('<secret>\n  <![CDATA[\n    WrappedSecretToken88\n  ]]>\n</secret>', 'WrappedSecretToken88'),
    *((f'<password>{blank}Qw7rT2Zx9kLm{blank}</password>', 'Qw7rT2')
      for blank in (' ' * 90, '\n' + ' ' * 20, '\u00a0' * 70)),
    *((text % AZURE_KEY, AZURE_KEY[:12]) for text in (
        'DefaultEndpointsProtocol=https;AccountName=acct;AccountKey=%s;'
        'EndpointSuffix=core.windows.net',
        '"AzureWebJobsStorage": "DefaultEndpointsProtocol=https;AccountName=acct;AccountKey=%s"',
        'Endpoint=sb://ns.servicebus.windows.net/;SharedAccessKeyName=Root;SharedAccessKey=%s',
        'HostName=hub.azure-devices.net;DeviceId=d1;SharedAccessKey=%s', 'storage_account_key: %s', 'ACCOUNT_KEY=%s',
        'https://acct.blob.core.windows.net/c/b?sv=2022-11-02&ss=b&sig=%s&se=2026')),
    # An EVM private key in JSON and on its own line.
    (f'"privKey": "0x{HEX_KEY}"', HEX_KEY[-8:]), (f'{{\\"privkey\\": \\"0x{HEX_KEY}\\"}}', HEX_KEY[-8:]),
    (f'Notes\nprivate key 0x{HEX_KEY}\nnext line', HEX_KEY[-8:]),
    ('_authToken=${NPM_TOKEN}Synth3ticValue99xyz', 'Synth3tic'),
)
# Names and commands around VALUE.
VALUE_HIDDEN = (
    '"refreshToken": "%s"', 'authToken: %s', 'githubToken=%s', 'botToken=%s',
    'dbPassword: %s', '"adminPassword": "%s"', 'appSecret = "%s"',
    'jwtSecret: %s', 'stripeSecretKey: %s', 'openaiApiKey: %s',
    '//registry.npmjs.org/:_authToken=%s', '_authToken: %s',
    # The value of `_authToken` may be the command or the label of a secret itself.
    '_authToken: redis-cli -a %s ping', '_dbPassword=mysqldump -p%s db', '_apiSecret = sshpass -p %s ssh h',
    '`_authToken`: **şifre:** %s', '_authToken=\\n`token`: `%s`',
    # An old mask hides no neighbour.
    'docker login token: "[REDACTED]" -p %s', '**şifre**:\n%s,token: [REDACTED]', '<password>token: [REDACTED],%s</password>',
    'DB=%s_password=[REDACTED]', '**şifre**:\n%s;mnemonic: ' + PHRASE, '**token:** `password: [REDACTED],%s`',
    'mysql --password %s -u root', 'docker login --password "%s"',
    'cli --token %s', 'cli --api-key %s', 'cli --client-secret %s',
    'cli --db-password %s', 'gh auth login --with-token %s', 'cli --secret-key `%s`', 'cli --TOKEN %s',
)
TEXT = (
    'Temiz bir Turkce ve English sentence; anahtar degeri icermiyor.',
    'Authorization: API-Key credentials are required.', 'Use basic configuration defaults', 'basic authentication',
    'Basic YWJjZA==', 'Basic not_base64!', 'password: "must be rotated every month"',
    '{"password": "must be rotated every month"}', 'secret: "follow the instructions carefully"',
    'şifre: "her ay değiştirilmeli"', 'ENCRYPTION_KEY_PATH=/etc/keys/app.pem',
    'Parola sıfırlama ekranı düzeltildi.', 'clientKeyword: description',
    'maxTokens: 4096', 'padToken = eosToken', 'passwordHash: sha256',
    'showPassword: false', 'publicKey: Synth3ticValue99xyz',
    'tokenizer.padToken = tokenizer.eosToken', 'Tokenizer: Synth3ticValue99xyz',
    'NOTOKENS: Synth3ticValue99xyz', '_maxTokens: 4096', '_passwordHash: sha256',
    '//registry.npmjs.org/:_authToken=${NPM_TOKEN}', '`//registry.npmjs.org/:_authToken=${NPM_TOKEN}`.',
    '//registry.npmjs.org/:_authToken="${NPM_TOKEN}"', '_authToken=<jeton-buraya>', '_authToken=[REDACTED]',
    '_padToken: Synth3ticValue99xyz',
    '{"parola": "[REDACTED]"}', "{'parola': '[REDACTED]'}", '{\\"parola\\": \\"[REDACTED]\\"}', 'github_token: [REDACTED]\nşifre: "[REDACTED]"', 'API_KEY=[REDACTED]',
    'cli --password-file /run/Synth3ticValue99xyz',
    'cli --token-file Synth3ticValue99xyz', 'cli --no-password Synth3ticValue99xyz',
    'docker login --password-stdin Synth3ticValue99xyz',
    'cli --password --user Synth3ticValue99xyz', 'cli --token $GITHUB_TOKEN',
    'the --password flag is deprecated', 'cli --max-tokens 4096',
    'cli --tokenizer Synth3ticValue99xyz', 'cli --passwords Synth3ticValue99xyz', 'a--token Synth3ticValue99xyz',
    'password := ""', 'password := short', 'password := "short"', 'password := "must be rotated monthly"',
    'password: "Xy7 kL9 amQ2"', 'password="Xy7 kL9 amQ2"', 'api_key => short', 'api_key => "short"',
    'PUBLIC_KEY := "Xy7kL9amQ2pR"', 'pad_token := "Xy7kL9amQ2pR"', 'auth_token: >-\n  Lm3Np4Qr5St6Uv7W',
    'DefaultEndpointsProtocol=https;AccountName=acct;AccountKey=;', 'SharedAccessKeyName=RootManageSharedAccessKey;',
    'AccountName=acct;EndpointSuffix=core.windows.net', 'https://example.com/p?sig=short&x=1',
    'https://normal-domain.com/path?query=value', 'http://localhost:8080/health', 'postgres://localhost:5432/mydb',
    '<password></password>', '<password>   </password>', '<password/>', '<password>short</password>',
    '<password>1234567</password>', '<password>***</password>', '<password>********</password>',
    '<password>xxxxxxxx</password>', '<password>changeme</password>', '<password>CHANGEME</password>',
    '<password>placeholder</password>', '<password>${DB_PASS}</password>', '<password>${env.DB_PASSWORD}</password>',
    '<password>$DB_PASSWORD</password>', '<password>{{DB_PASS}}</password>', '<password>%DB_PASSWORD%</password>',
    '<password>#{db.pass}</password>', '<password>[REDACTED]</password>',
    '<password>must be rotated monthly</password>', '<title>SomeVeryLongTitle123</title>',
    '<div>SomeVeryLongContent123</div>', '<username>administrator123</username>',
    '<password_file>/etc/secrets/pass</password_file>', '<password-policy>minimum-8-chars</password-policy>',
    '<pad_token>tokenizer_pad_123</pad_token>', '<public_key>MIIBIjANBgkqhkiG9w0B</public_key>',
    '<password>Xy7kL9amQ2</username>', '<password>\n  changeme\n</password>',
    '<password>\n  ${DB_PASS}\n</password>', '<password><![CDATA[placeholder]]></password>',
    '<password><![CDATA[short]]></password>', 'git push -u origin main', 'git push -u origin:main',
    'python -u script.py', 'python -u a:b', 'ls -u', 'curl -u admin https://api.example.com',
    'curl -u admin: https://api.example.com', 'curl -u "admin:" https://api.example.com',
    'curl --user admin https://api.example.com', 'curl --user=admin: https://api.example.com',
    'curl -u user:pass https://api.example.com', 'curl -u user:password https://api.example.com',
    'curl -u admin:changeme https://api.example.com', 'curl -u admin:$PASS https://api.example.com',
    'curl -u admin:${DB_PASS} https://api.example.com', 'curl -u "admin:$PASS" https://api.example.com',
    'curl -u admin:[REDACTED] https://api.example.com', 'curl -u admin:******** https://api.example.com',
    'curl -u <user>:<password> https://api.example.com', 'curl https://api.example.com && git push -u origin:main',
    'curl https://api.example.com; python -u foo:bar', 'curl -sS https://api.example.com\ngit push -u origin:main',
    'curl -u user:pass\nnext line', 'curl -su admin https://api.example.com', 'curl -uadmin https://api.example.com',
    'curl -su user:pass https://api.example.com', 'curl -uuser:$PASS https://api.example.com',
    'curl -su "admin:${DB_PASS}" https://api.example.com', 'curl --proxy-user user:changeme https://api.example.com',
    'curl -ou:sonuc.txt https://api.example.com', 'curl -Tu:dosya https://api.example.com',
    'curl -sS https://api.example.com \\\n\ngit push -u origin:main',
    'curl -sS https://api.example.com\n-u origin:main', 'curl -s https://api.example.com && python -su foo:bar',
)
# Texts of these that stay in a note, but Jev reads as sensitive and does not send.
NOT_SENT = ('secret: "follow the instructions carefully"', '//registry.npmjs.org/:_authToken=${NPM_TOKEN}',
            '_authToken=<jeton-buraya>')
# Lines of configuration files, logs, code and prose. Alone and as one note each gives the same result.
LINES = (
    ('{"password":"abcdefghij","host":"db.example.com","port":5432}',
     '{[REDACTED],"host":"db.example.com","port":5432}'),
    ('{"api_key":"Xy7kL9amN2pQ4zR8","region":"eu-west-1"}', '{[REDACTED],"region":"eu-west-1"}'),
    ('{"user":"deploy","token":"tk_demo_1234abcd5678","scope":"read"}',
     '{"user":"deploy",[REDACTED],"scope":"read"}'),
    ('  "client_secret": "Zq9Wm2Lp7Rt4Kx8V",', '  [REDACTED],'),
    ('    "DB_PASSWORD": "Hunter2Example!x", "DB_HOST": "localhost"', '    [REDACTED], "DB_HOST": "localhost"'),
    ('{"access_token": "aT0kEn.Demo.Value99", "expires_in": 3600}', '{[REDACTED], "expires_in": 3600}'),
    ('{"secret":"short"}', '{"secret":"short"}'),
    ('[{"name":"api","password":"Pa55w0rdDemo#1"},{"name":"web","password":"Other99Demo"}]',
     '[{"name":"api",[REDACTED]},{"name":"web",[REDACTED]}]'),
    ('Server=x;Password=abcdefgh;Database=foo;', 'Server=x;[REDACTED];Database=foo;'),
    ('Server=db.local;User Id=sa;Password=Xy7kL9amN2;Encrypt=true;',
     'Server=db.local;User Id=sa;[REDACTED];Encrypt=true;'),
    ('Host=localhost;Port=5432;Username=app;Password=Demo1234Pass;Database=app',
     'Host=localhost;Port=5432;Username=app;[REDACTED];Database=app'),
    ('Data Source=srv;Initial Catalog=demo;password=Pq8Rs7Tu6Vw5;Trusted_Connection=False',
     'Data Source=srv;Initial Catalog=demo;[REDACTED];Trusted_Connection=False'),
    ('AccountName=demo;AccountKey=QUJDREVGR0hJSktMTU5PUA==;EndpointSuffix=core.windows.net',
     'AccountName=demo;[REDACTED];EndpointSuffix=core.windows.net'),
    ('token=abcdefgh,mode=fast', '[REDACTED],mode=fast'),
    ('api_key=Xy7kL9amN2pQ4zR8,timeout=30,retries=3', '[REDACTED],timeout=30,retries=3'),
    ('user=bob, password=Sw0rdfish99, role=admin', 'user=bob, [REDACTED], role=admin'),
    ('secret=abcd1234efgh;next=1', '[REDACTED];next=1'),
    ('mode=fast,token=Lm3Np4Qr5St6,debug=false', 'mode=fast,[REDACTED],debug=false'),
    ('OPENAI_API_KEY=Demo1234NotReal5678', '[REDACTED]'), ('DB_PASSWORD=Xy7#kL9a,mN2$pQ4!', '[REDACTED],mN2$pQ4!'),
    ('export AWS_SECRET_ACCESS_KEY="DemoSecretAccessKeyValue0123456789abcd"', 'export [REDACTED]'),
    ('STRIPE_SECRET=Abc123Def456Ghi789 # test only', '[REDACTED] # test only'),
    ('MY_SECRET=short', 'MY_SECRET=short'),
    ('PUBLIC_API_URL=https://example.com/docs', 'PUBLIC_API_URL=https://example.com/docs'),
    ("GITHUB_TOKEN='Ghp1Demo2Value3Here4'", '[REDACTED]'), ('SECRET_KEY = Kx8Vq2Lm7Np4Rt9W', '[REDACTED]'),
    ('DB_PASSWORD="Xy7#kL9a"mN2$pQ4!', '[REDACTED]mN2$pQ4!'),
    ('API_KEY: Xy7#kL9a;mN2$pQ4!.', '[REDACTED];mN2$pQ4!.'), ('password: Hunter2Example', '[REDACTED]'),
    ('  api_key: "Xy7kL9amN2pQ4zR8"', '  [REDACTED]'),
    ('    secret: Zq9Wm2Lp7Rt4Kx8V # rotate monthly', '    [REDACTED] # rotate monthly'),
    ('token: abc', 'token: abc'),
    ('db:\n  user: app\n  password: Demo1234Pass\n  host: db.local',
     'db:\n  user: app\n  [REDACTED]\n  host: db.local'),
    ('auth_token: >-\n  Lm3Np4Qr5St6Uv7W', 'auth_token: >-\n  Lm3Np4Qr5St6Uv7W'),
    ('export TYPESAFE_API_KEY=Xy7kL9amN2pQ4zR8', 'export [REDACTED]'),
    ('export DB_PASSWORD=Xy7#kL9a mN2 ve devam', 'export [REDACTED] mN2 ve devam'),
    ('setx API_KEY Xy7kL9am;N2pQ4zR8, sonra', '[REDACTED];N2pQ4zR8, sonra'),
    ("setx API_KEY 'Xy7kL9am'N2pQ4zR8", '[REDACTED]N2pQ4zR8'),
    ('setx /M TYPESAFE_API_KEY Abcd1234Efgh5678', '[REDACTED]'),
    ('SETX OPENAI_API_KEY "Xy7kL9amN2pQ4zR8" /M', '[REDACTED] /M'),
    ('setx TYPESAFE_API_KEY komutunu kullan', 'setx TYPESAFE_API_KEY komutunu kullan'),
    ('set -gx MY_SECRET Qw3Er4Ty5Ui6', '[REDACTED]'),
    ('[Environment]::SetEnvironmentVariable("DB_PASSWORD", "Xy7kL9amN2pQ4zR8", "User")',
     '[Environment]::[REDACTED], "User")'),
    ('setx API_KEY Xy7kL9am,N2pQ4zR8', '[REDACTED],N2pQ4zR8'),
    ('postgres://app:Demo1234Pass@db.example.com:5432/app', 'postgres://[REDACTED]@db.example.com:5432/app'),
    ('https://deploy:Tk9Lm8Np7@git.example.com/repo.git', 'https://[REDACTED]@git.example.com/repo.git'),
    ('redis://:Sw0rdfish99@cache.local:6379/0', 'redis://[REDACTED]@cache.local:6379/0'),
    ('https://example.com/callback?access_token=Xy7kL9amN2pQ4zR8&state=abc',
     'https://example.com/callback?[REDACTED]&state=abc'),
    ('https://example.com/?secret_key=abcd1234efgh5678&format=md', 'https://example.com/?[REDACTED]&format=md'),
    ('Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789', 'Authorization: [REDACTED]'),
    ('Authorization: Token Xy7kL9amN2pQ4zR8', '[REDACTED]'),
    ('Authorization: Basic ZGVtbzpkZW1vcGFzc3dvcmQ=', 'Authorization: [REDACTED]'),
    ("curl -H 'Authorization: Bearer aBcDeFgHiJkLmNoPqRsTuV12' https://api.example.com",
     "curl -H 'Authorization: [REDACTED]' https://api.example.com"),
    ('X-Api-Key: Xy7kL9amN2pQ4zR8', 'X-[REDACTED]'),
    ('| DB_PASSWORD | Xy7kL9amN2pQ4zR8 | prod |', '| DB_PASSWORD | [REDACTED] | prod |'),
    ('2026-11-27T10:00:00Z level=info msg="login" password=Demo1234Pass user=app',
     '2026-11-27T10:00:00Z level=info msg="login" [REDACTED] user=app'),
    ('api_key=Xy7kL9am;N2pQ4zR8', '[REDACTED];N2pQ4zR8'),
    ('Şifre değiştirildi, yeni password=Gizli1234Deger oldu; lütfen kaydet.',
     'Şifre değiştirildi, yeni [REDACTED] oldu; lütfen kaydet.'),
    ('Müşteri API key: Xy7kL9amN2pQ4zR8 olarak ayarlandı.', 'Müşteri [REDACTED] olarak ayarlandı.'),
    ('Arşiv tokenı yenilendi ama token=kisa kaldı.', 'Arşiv tokenı yenilendi ama token=kisa kaldı.'),
    ('Kurulumda OPENAI_API_KEY değişkenini ayarla ve terminali yeniden aç.',
     'Kurulumda OPENAI_API_KEY değişkenini ayarla ve terminali yeniden aç.'),
    ('Toplantıda parola politikasını konuştuk, kimse şifre yazmadı.',
     'Toplantıda parola politikasını konuştuk, kimse şifre yazmadı.'),
    ('Secret: Ab12Cd34Ef56, sonra diğer adıma geç.', '[REDACTED], sonra diğer adıma geç.'),
    ("password=Abcdefgh1234'yi kullanma, yenisini üret.", '[REDACTED] kullanma, yenisini üret.'),
    ("İstanbul ofisindeki sunucunun token'ı: Zq9Wm2Lp7Rt4Kx8V", 'İstanbul ofisindeki sunucunun [REDACTED]'),
    ('tokenizer.pad_token = tokenizer.eos_token', 'tokenizer.pad_token = tokenizer.eos_token'),
    ('os.environ["TYPESAFE_API_KEY"] = "Xy7kL9amN2pQ4zR8"', 'os.environ[[REDACTED]'),
    ("client = Client(api_key='Xy7kL9amN2pQ4zR8', timeout=10)", 'client = Client([REDACTED], timeout=10)'),
    ('const password = process.env.DB_PASSWORD || "Fallback123Pw";', 'const [REDACTED] || "Fallback123Pw";'),
    ('password=Xy7kL9am\r\nnext_line=1', '[REDACTED]\r\nnext_line=1'),
    ('-----BEGIN PRIVATE KEY-----\nQUJDQUJDQUJDQUJDQUJDQUJD\n-----END PRIVATE KEY-----', '[REDACTED]'),
    ('Nothing secret here, just a note about deploying the quartz site.',
     'Nothing secret here, just a note about deploying the quartz site.'),
)
TOOLS = 'C:\\Program Files\\Araclar\\'
# Password flags of command-line tools around VALUE, and a part of the text that stays.
FLAG_COMMANDS = (
    ('sshpass -p %s ssh deploy@host', 'ssh deploy@host'),
    ("sshpass -p '%s' scp a b", 'scp a b'), ('sshpass -p%s ssh h', 'ssh h'),
    ('mysql -u root -p%s app', 'mysql -u root'), ('mariadb-dump -p"%s" db', 'db'),
    ('mysqldump -uroot -p%s --all-databases', '--all-databases'),
    ('docker login -u ci -p %s registry.example.com', 'registry.example.com'),
    ('redis-cli -h cache -a %s ping', 'redis-cli -h cache'),
    ('sqlcmd -S srv -U sa -P %s -Q "SELECT 1"', '-Q "SELECT 1"'), ('sqlcmd -S srv -Usa -P%s', '-Usa -P'),
    ("/opt/mssql-tools18/bin/sqlcmd -C -S localhost -U sa -P '%s' -i a.sql", '-i a.sql'),
    ('sqlcmd.exe -S "tcp:srv,1433" -d Satis -U sa -P "%s"', '-d Satis'), ('osql -E -S srv -P %s', '-E -S srv'),
    ('bcp Satis.dbo.Urun out urun.dat -c -S srv -U sa -P %s', 'out urun.dat'),
    ('bcp "SELECT 1" queryout a.dat -c -U sa -P %s -S srv', '-S srv'),
)
# The flag among its tool's own arguments, and a value with quotes, escapes or punctuation.
FLAG_VALUES = (
    'sshpass -v -P word -p %s ssh h', 'sshpass -Pword: -p %s ssh h',
    'sshpass -p %s rsync -e "ssh -p 2222" a b', 'mysql app -uroot -p%s',
    'mysqldump app users -u root -p%s > x.sql', 'mysqldump -u root app -p%s > x.sql',
    'mysql -h "db host" -P 3307 --protocol tcp -e \'select 1;\' -p%s app',
    'docker exec mysql mysqldump -uroot -p%s app', 'bash -c "mysql -uroot -p%s"',
    'mysql.exe -uroot -p%s', 'mysqlcheck -p%s app', 'mariadb-import -p%s app',
    'mysql_upgrade -p%s', 'mysql -u root \\\n  -p%s app', 'mysql -u root \\\r\n  -p%s app',
    'mysql -u root\\\n  -p%s app', 'docker --config x login ghcr.io -u ci -p %s', 'docker login -u ci -p%s',
    'docker login -u ci -p=%s', 'docker login \\\n  -u ci \\\n  -p %s ghcr.io',
    'podman login -u ci -p %s quay.io', 'redis-cli --tls -h h -p 6380 -n 1 -a %s info', 'valkey-cli -a %s ping',
    "mysql -p'ab c;%s' db", 'mysql -p"ab c&%s" db', 'mysql -pab\\;%s db', 'mysql -pab\\&%s db',
    'sshpass -p ab\\ %s ssh h', "mysql -pab'%s' db", 'mysql -pab"%s"cd db', "mysql -p'$x%s' db",
    'mysql -p#%s db', 'mysql -p,%s db', 'mysql -p",%s" db', 'mysql -p%s<x.sql', "mysql -p'%s'>x.sql", '(mysql -p%s)',
    'mysql -p%s, sonra', "mysql -p%s'yi dene", '`mysql -p%s`', 'docker login -u ci -p "%s"',
    "docker login -u ci -p '%s'", 'docker login -u ci -p %s.',
    # A quoted Windows path before the flag.
    *(command.replace('@', TOOLS) for command in (
        '& "@mysql.exe" -u root -p%s app', "& '@mysqldump.exe' -uroot -p%s app",
        '& "@docker.exe" login -u ci -p %s', '& "@redis-cli.exe" -a %s ping', '"@sshpass.exe" -p %s ssh host')),
    '& "' + TOOLS + 'curl.exe" -u admin:%s https://ornek.test',
)
# A weak value attached to the flag or in quotes is still a password: (text, that value).
FLAG_WEAK = (
    ('mysql -uroot -proot db', '-proot'), ('mysql -uroot -p1234 db', '1234'),
    ("sshpass -p 'gizlim' ssh h", 'gizlim'), ('sshpass -pgizlim ssh h', 'gizlim'),
    ('redis-cli -a foobared9 ping', 'foobared9'), ('sshpass -p MyPass ssh h', 'MyPass'),
    ('sshpass -p kedi!kopek ssh h', 'kopek'), ('docker login -u a -p abcdefghijklmnop r', 'abcdefghijklmnop'),
    ('sqlcmd -S srv -Usa -Pgizlim', 'gizlim'),
)
# A password can be a word that is also an option of another command (-print, -path, -perm, -profile).
FLAG_OPTION_WORDS = (
    'mysql -u root -perm app', 'mysql -perm app', 'mysql.exe -h db -u root -print', 'sshpass -print ssh a@b',
    'sqlcmd -S s -U sa -Path', '& "%ssqlcmd.exe" -S s -U sa -Profile' % TOOLS,
    'osql.exe -S s -U sa -Program', 'bcp db.dbo.t out f.txt -S s -U sa -Path',
    'sqlcmd.exe -Ssrv -Usa -Path', 'mysql.exe -perm -u root', 'mysql.exe -P 3306 -perm',
    '& "%ssqlcmd.exe" -Path -U sa' % TOOLS, 'sshpass.exe -perm ssh a@b',
    'ls -la && mysql.exe -perm -u root', 'Get-Date; mysql.exe -perm app', 'docker-compose up | mysql.exe -perm',
    'start "" mysql.exe -perm app', 'Invoke-Expression mysql.exe -perm', 'find . -name x\nmysql.exe -perm app',
)
FLAG_TEXT = (
    'mysql -u root -p app', 'mysql -P 3306 -p app', 'mysql -P3306 app', 'sshpass -f pw.txt ssh h',
    'sshpass -p "$SSHPASS" ssh h', 'docker login -p', 'redis-cli -a $REDIS_PASS ping',
    'pip install -p 3.11 paket', 'cat -p dosya', 'ssh -p 2222 host',
    'sqlcmd -S srv -E -Q "SELECT 1"', 'sqlcmd -S srv -E -p 1', 'sqlcmd -S srv -U sa -P "$SA_PASSWORD"',
    'sqlcmd -S srv -U sa -P $(SA_PASS9)', 'sqlcmd -S srv -U sa -P <parola>', 'sqlcmd -S srv -U sa -P',
    'sqlcmd -P yerine -E kullan', 'sqlcmd kur, sonra ssh -P dosya99 h', 'scp -P 2222 a h:b',
    'bcp yerine sqlpackage -P dosya99', 'sqlcmd -Parola', 'sqlcmd -S srv -Password', "sqlcmd -P'yi kullanma",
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
    'docker login -p 80 kez', 'docker login -password-stdin', 'redis-cli -a parolayı açık yazar',
    # Placeholders, variables and code.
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
    'mysql -uroot -p[REDACTED]>x.sql', 'sshpass -p "[REDACTED]" ssh h',
    # The tool's path given to another command.
    *(text.replace('%s', TOOLS) for text in (
        '& "%smysql.exe" -u root -p app', '& "%sdocker.exe" run -p 8080:80 nginx',
        'find . -name "mysql" -print', 'where "curl.exe" ve sonra mkdir -u deneme',
        'find . -name "mysql.exe" -print', "find /c -iname 'mysqldump.exe' -print0 | xargs ls",
        'find . -name "mysql.exe" -prune -o -print', 'find . -name mysql.exe -print',
        'find . -name "sshpass.exe" -print', 'find . -name "mysql.exe" -perm 755',
        'if (Test-Path "%ssqlcmd.exe" -PathType Leaf) { 1 }', '$p = Start-Process "%ssqlcmd.exe" -PassThru -Wait',
        'Split-Path "%ssqlcmd.exe" -Parent', 'Get-ChildItem -Filter "sqlcmd.exe" -Path C:\\ -Recurse',
        'New-NetFirewallRule -Program "%ssqlcmd.exe" -Direction Inbound -Protocol TCP',
        'find . -name "mysql.exe" -type f -print', 'Get-ChildItem -Filter "sqlcmd.exe" -Recurse -Path C:\\')),
)


class SecretFilterTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'state'
        self.state.mkdir()

    def custom_literal(self, text):
        (self.state / 'secret-patterns.txt').write_text(text + '\n', encoding='utf-8', newline='\n')

    def assert_kept(self, rows):
        for text in rows:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))

    def assert_masked(self, rows):
        """Exactly the secret is masked, a masked text is clean, and Jev does not send the original."""
        for text, expected in rows:
            with self.subTest(text=text):
                count = expected.count('[REDACTED]')
                self.assertEqual(redact(text, self.state), (expected, count))
                self.assertEqual(redact(expected, self.state), (expected, 0))
                with self.assertRaisesRegex(ValueError, '^advisor_sensitive_input$'):
                    _safe(SimpleNamespace(state_dir=self.state), {'statement': text})

    def test_provider_tokens_are_masked(self):
        for value in TOKENS:
            for text in (value, f'Anahtar: {value} (sentetik).', f'"{value}"', f'key={value}&x=1'):
                with self.subTest(text=text[:24]):
                    filtered, count = redact(text, self.state)
                    self.assertGreaterEqual(count, 1)
                    self.assertNotIn(value, filtered)
                    self.assertNotIn(value[8:], filtered)
        self.assert_kept((*TOKEN_TEXT, 'curl -usage example.test', 'cu\u200brl --username example.test'))

    def test_builtin_patterns_cover_documented_token_families(self):
        values = [
            'ghp_' + 'A'*24, 'github_pat_' + 'B'*24, 'sk-proj-' + 'A'*24, 'sk-admin-' + 'B'*24, 'hf_' + 'D'*34,
            'ASIA' + 'E'*16, 'sk-' + 'C'*24, 'AKIA' + 'D'*16, 'Bearer ' + 'e'*24, 'password=synthetic-password',
            'password' + ' '*24 + '= synthetic-password',
            '-----BEGIN PRIVATE KEY-----\nSYNTHETIC\n-----END PRIVATE KEY-----',
        ]
        filtered, count = redact('\n'.join(values), self.state)
        self.assertEqual(count, len(values))
        self.assertNotIn('SYNTHETIC', filtered)
        self.assertEqual(filtered.count('[REDACTED]'), len(values))

    def test_sentry_organization_token_ends_where_its_secret_does(self):
        paddings = set()
        for org in ('acme', 'acme1', 'acme12'):
            claim = sentry(org)
            paddings.add(claim.count('='))
            value = 'sntrys_' + claim + '_' + 'k' * 43
            with self.subTest(org=org):
                self.assertEqual(redact(value + '.', self.state), ('[REDACTED].', 1))
            self.assert_kept((value + 'k', value + '_x', 'sntrys_' + claim, 'sntrys_eyJ_' + 'k' * 43,
                              'sntrys_' + claim.replace('eyJ', 'abc', 1) + '_' + 'k' * 43))
        self.assertEqual(paddings, {0, 1, 2})

    def test_planetscale_sentence_punctuation(self):
        for size in (32, 43, 64):
            token = 'pscale_pw_' + 'x.y' + 'a' * (size - 3)
            for punctuation in ('.', '...', '!,', ''):
                with self.subTest(size=size, punctuation=punctuation):
                    self.assertEqual(redact('Use ' + token + punctuation, self.state),
                                     ('Use [REDACTED]' + punctuation, 1))

    def test_dashed_keys_redact_next_to_punctuation(self):  # #221
        # A key may end in - or _, stand at the end of a sentence or follow a period or a dash.
        values = ['sk-' + 'A'*19 + '-', 'sk-proj-' + 'B'*40 + '_' + 'C'*20 + '-', 'hf_' + 'aB3' * 11 + 'z',
                  'sk-ant-api03-' + 'D'*60 + 'AA', 'npm_' + 'E'*36]
        for value in values:
            for text in (f'Anahtar {value}.', f'Anahtar {value}, sonra', f'cfg.{value} x', f'x-{value} y',
                         f'({value})', f'{value}_x' if value.startswith(('npm_', 'hf_')) else f'"{value}"'):
                with self.subTest(text=text[:24]):
                    filtered, count = redact(text, self.state)
                    self.assertGreaterEqual(count, 1)
                    self.assertNotIn(value[4:], filtered)

    def test_webhook_secrets_and_supabase_keys_leave_no_tail(self):
        values = ['whsec_' + 'g7H8i9J0'*4, 'sb_secret_' + 'u1V2w3X4'*3 + 'y5Z6_-a', 'sbp_' + 'c0ffee12'*5]
        for value in values:
            for text, expected in ((f'Anahtar {value}.', 'Anahtar [REDACTED].'),
                                   (f'`{value}`', '`[REDACTED]`'), (f"'{value}',", "'[REDACTED]',"),
                                   (f'({value})!', '([REDACTED])!')):
                with self.subTest(text=text[:16]):
                    self.assertEqual(redact(text, self.state), (expected, 1))

    def test_labelled_evm_private_key_is_masked(self):
        # An EVM private key is 64 hex digits, with or without 0x.
        key = HEX_KEY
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

    def test_overlapping_tokens_are_masked_as_one_span(self):
        nvidia = 'nvapi-' + 'm7Z2'*10 + '-sk-' + 'r4'*10
        replicate = 'r8_' + 'm7Z2'*9 + 'Q'
        google = 'ya29.' + 'h7m3'*4 + '-ya29.' + 'n4Z2'*5
        for value in (nvidia, nvidia.replace('nvapi-', 'nva\u200bpi-'), 'sk-d9-' + replicate,
                      'nvapi-' + 'q2'*11 + 'q-' + replicate, google, google.replace('ya29.', 'ya\u200b29.')):
            with self.subTest(value=value):
                self.assertEqual(redact(f'Before ({value}), after.', self.state),
                                 ('Before ([REDACTED]), after.', 1))

    def test_custom_literals_with_hidden_characters_keep_the_surrounding_text(self):
        self.custom_literal('AbsentOne\nAbsentTwo\nFixtureAA1\nAbsentThree\nFixtureBB2')
        text = '\ufeffILIK FixtureA\u2060A1 and FixtureB\u2060B2.'
        with patch('beyin_v3_secrets._without_format', wraps=_without_format) as normalize:
            self.assertEqual(redact(text, self.state), ('\ufeffILIK [REDACTED] and [REDACTED].', 2))
        # Two versions of the note need scanning, regardless of the number of absent literals.
        self.assertLessEqual(sum(call.args[0].startswith('\ufeff') for call in normalize.call_args_list), 2)

    def test_the_secret_is_masked_and_the_text_around_it_stays(self):
        self.assert_masked(MASKED)
        self.assert_masked(CURL_MASKED)
        for split in ('', '\u200b'):
            text = f'curl -u ops:?api_key=SampleKey42,Sample{split}Tail27 https://api.example.com'
            self.assertEqual(redact(text, self.state)[0], 'curl -u [REDACTED] https://api.example.com')

    def test_no_part_of_a_value_is_left(self):
        rows = HIDDEN + tuple((text % VALUE, VALUE) for text in VALUE_HIDDEN)
        for text, secret in rows:
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(secret, filtered)
                self.assertNotIn(re.split(r'[\'"\\]', secret)[-1], filtered)
                self.assertIn('[REDACTED]', filtered)

    def test_ordinary_text_stays(self):
        self.assert_kept(TEXT)
        for text in set(TEXT) - set(NOT_SENT):
            with self.subTest(sent=text):
                self.assertIsNone(_safe(SimpleNamespace(state_dir=self.state), {'statement': text}))

    def test_a_value_below_its_label_is_masked(self):
        for text in (
                'Şifre:\n- %s', 'Şifre:\n  - %s', 'Password:\n* %s', '**Şifre:**\n- %s', '- Wi-Fi şifresi:\n  - %s',
                'API key:\n1. %s', 'Şifre:\r\n\r\n- %s\r\nsonraki satır', 'Şifre 2:\n- %s', 'Parola:\n- `%s`', 'Parola:\n- **%s**',
                '## Şifre\n%s', '# Password\n\n%s\n', '### Modem şifresi\n- %s', '## **API key**\n\n`%s`', '> ## Şifre\n> %s',
                'Şifre:\\n- %s\\nsonraki', '{"body": "## Şifre\\n%s"}'):
            with self.subTest(hidden=text):
                expected = text % '[REDACTED]'
                self.assertEqual(redact(text % VALUE, self.state), (expected, 1))
                self.assertEqual(redact(expected, self.state), (expected, 0))
        self.assertEqual(redact('Şifre:\n- k#9"x}Lm2,p!q', self.state), ('Şifre:\n- [REDACTED]', 1))
        for text in (
                'Token:\n- beyin_v3_search.py\n- beyin_v3_passage.py', 'Şifre:\n- 2026-12-27 yenilendi', 'Şifre:\n- 2026-12-27',
                'Şifre:\n- 1Password', 'Şifre:\n- [[Modem 2026]]', '## Şifre\n[[Kasa2x9b]]', 'Şifre:\n- https://example.com/kasa1',
                'Parola:\n- değiştirilecek', 'Şifre:\n- en az 12 karakter', 'Token:\n- 12.500.000', 'API key:\n- ${API_KEY_2}',
                '## Token\n\nGPT-5 sayımı', '## Şifre politikası\n%s' % VALUE, '## Token sayısı\n%s' % VALUE,
                '## Şifre\n\nNot %s' % VALUE, 'Şifre\n%s' % VALUE, '## pad_token\n%s' % VALUE):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))

    def test_a_value_alone_in_a_code_block_below_its_label_is_masked(self):
        for text in (
                'Şifre:\n```\n%s\n```', 'Password:\n\n```text\n%s\n```\nsonraki satır', '## Şifre\n```\n%s\n```',
                '## **API key**\r\n\r\n````\r\n%s\r\n````', '> Şifre:\n> ```\n> %s\n> ```', '- Wi-Fi şifresi:\n  ~~~\n  %s\n  ~~~'):
            self.assert_flag_value_masked(text % VALUE, VALUE, text.partition('%s')[2])
            for value in (VALUE, 'kT9#vQ2"mLx7!pR'):
                self.assertEqual(redact(text % value, self.state), (text % '[REDACTED]', 1))
        # A value glued to the fence is no language name.
        for text in ('## Şifre\n```%s\nahmet.yilmaz\n```', '## Şifre\n~~~%s\nabQ7cdef9xK\n~~~'):
            with self.subTest(text=text):
                self.assertNotIn('kT9vQ2mLx7', redact(text % 'kT9vQ2mLx7', self.state)[0])
        # The value never runs over the end of its JSON string, at any depth.
        text = {'a': {'x': 'Şifre:\n```\nabc12'}, 'b': 'xyz\n```'}
        for _ in range(3):
            text = json.dumps(text, ensure_ascii=False, separators=(',', ':'))
            self.assert_kept((text,))
        for text in (
                '## Şifre\n```\n%s\nikinci satır\n```', 'Şifre:\n```\n%s', '## Şifre\n````\n%s\n```', 'Şifre:\n```\necho %s\n```',
                '## Şifre politikası\n```\n%s\n```'):
            self.assert_kept((text % VALUE, json.dumps(text % VALUE, ensure_ascii=False)))
        for value in ('npm run build2', '${API_KEY_2}', 'config/keys2.yaml', 'beyin_v3_search.py', 'https://example.com/kasa1'):
            self.assert_kept(('API key:\n```bash\n%s\n```' % value, '## API key\n```\n%s\n```' % value))

    def test_configuration_lines_alone_and_as_one_note(self):  # #907, #910, #1025
        rows = LINES + (('\n'.join(row[0] for row in LINES), '\n'.join(row[1] for row in LINES)),)
        for text, expected in rows:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, expected.count('[REDACTED]')))

    def assert_flag_value_masked(self, text, value, kept=''):
        """The value is gone in the note, in its JSON form and in a card's JSON inside JSON, and a
        masked text is clean, or every later edit and Jev query of the note would be refused."""
        nested = json.dumps(text, ensure_ascii=False)
        for form in (text, nested, json.dumps(nested, ensure_ascii=False)):
            with self.subTest(text=form):
                filtered, count = redact(form, self.state)
                self.assertEqual(count, 1)
                self.assertNotIn(value, filtered)
                self.assertEqual(redact(filtered, self.state), (filtered, 0))
                self.assertIn(kept if form is text else '', filtered)

    def test_password_flags_of_tools_are_masked(self):
        for text, kept in FLAG_COMMANDS:
            self.assert_flag_value_masked(text % VALUE, VALUE, kept)
        for text in FLAG_VALUES:
            self.assert_flag_value_masked(text % VALUE, VALUE)
        for text, value in FLAG_WEAK:
            self.assert_flag_value_masked(text, value)
        text = 'mysql -u root \\\r\n  -p%s app'
        self.assertEqual(redact(text % VALUE, self.state), (text % '[REDACTED]', 1))
        self.assertEqual(redact(json.dumps(text % VALUE), self.state)[1], 1)

    def test_a_password_may_look_like_another_option(self):
        value = 'rint3dSynth99xyz'
        for command in ('& "%smysql.exe" -u root -p%s app', '& "%ssqlcmd.exe" -S s -U sa -P%s',
                        '& "%sbcp.exe" db.dbo.t out f.txt -S s -U sa -P %s'):
            self.assert_flag_value_masked(command % (TOOLS, value), value)
        value = 'Zx99secretQ'
        for command in ("mysql -u root -print'%s' app", 'mysql -u root -path\\!%s app', 'sqlcmd -S s -U sa -Path"%s"',
                        'sshpass -print\\$%s ssh a@b', 'mysql -u root -print}%s app'):
            with self.subTest(command=command):
                self.assertNotIn(value, redact(command % value, self.state)[0])
        for text in FLAG_OPTION_WORDS:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state)[1], 1)

    def test_a_flag_without_a_password_stays_text(self):
        for text in FLAG_TEXT:
            nested = json.dumps(text, ensure_ascii=False)
            self.assert_kept((text, nested, json.dumps(nested, ensure_ascii=False)))

    def test_a_password_flag_hides_no_other_match(self):
        for text in ('osql -E yerine mysql -uroot -p%s -P 3306 db', 'sqlcmd -S srv -U sa -P sshpass -p %s ssh h',
                     'sqlcmd -S srv -E sshpass -p %s scp -P 2222 a h:b'):
            with self.subTest(text=text):
                self.assertNotIn(VALUE, redact(text % VALUE, self.state)[0])
        for literal, text, shown in (
                ('S3ntetik;Deger99', 'sqlcmd -U sa -P S3ntetik;Deger99', 'sqlcmd -U sa -P [REDACTED]'),
                ('ops:ExamplePass19,ExampleTail27', 'curl -H "X-Api-Key: SampleKey42" -u @ https://api.example.com',
                 'curl -H "X-[REDACTED] -u [REDACTED] https://api.example.com'),
                ('ops:ExamplePass19,ExampleTail27[REDACTED]',
                 'curl -H "X-Api-Key: SampleKey42" -u @ https://api.example.com',
                 'curl -H "X-[REDACTED] -u [REDACTED] https://api.example.com')):
            with self.subTest(literal=literal):
                self.custom_literal(literal)
                self.assertEqual(redact(text.replace('@', literal), self.state), (shown, shown.count('[REDACTED]')))
        self.custom_literal('S3ntetik;Deger99')
        self.assertNotIn('Deger99', redact('_authToken=S3ntetik;Deger99', self.state)[0])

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

    def test_curl_user_after_a_quoted_secret_is_masked(self):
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

    def test_trailing_encoded_secret_characters_are_masked_whole(self):
        for text, expected in (
                ('{"Authorization": "Basic YWRtaW46c2VjcmV0MTI\\u003d"}', '{"Authorization": "[REDACTED]"}'),
                ('Authorization: Bearer AbCdEfGhIjKlMnOpQrStUvWx%3D', 'Authorization: [REDACTED]'),
                ('{"t": "ghp_1234567890abcdefghij1234567890\\u0031"}', '{"t": "[REDACTED]"}'),
                ('api_key%3DMySecretKey123%21', '[REDACTED]'),
                ('ghp_Q7xK2mN9pL4vR8tZ1wY6sB3dF5hJ0cA2eG4&#49;', '[REDACTED]'),
                ('whsec_AbCdEfGhIjKlMnOpQrStUvWxYz01234567&equals;', '[REDACTED]')):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, 1))
        second = 'worth useful legal winner thank yello&#119;'
        spans = recovery_phrase_spans(['legal winner thank year wave sausage', second])
        self.assertEqual(len(spans), 1)
        self.assertEqual(spans[0][-1], ((1,), 0, len(second)))

    def test_pascalcase_and_acronym_credential_keys_are_masked(self):
        for text, secret in (
                ('DbPassword = "MySecretPass123"', 'MySecretPass123'),
                ('DBPassword = "MySecretPass123"', 'MySecretPass123'),
                ('AuthToken: MySecretToken123', 'MySecretToken123'),
                ('JWTSecret: MySuperSecretKey123', 'MySuperSecretKey123'),
                ('{"RootPassword": "MySecretPass123", "JwtSecret": "MySuperSecretKey123"}', 'MySecretPass123'),
                ('<DbPassword>MySecretPass123</DbPassword>', 'MySecretPass123'),
                ('<DBPassword>MySecretPass123</DBPassword>', 'MySecretPass123'),
                ('| DbPassword | MySecretPass123 |', 'MySecretPass123'),
                ('OpenAiApiKey = "MySecretKey12345"', 'MySecretKey12345'),
                ('OpenAIApiKey = "MySecretKey12345"', 'MySecretKey12345'),
                ('WifiSifresi: EvinGizliSifresi99', 'EvinGizliSifresi99'),
                ('https://example.invalid/cb?AuthToken=MySecretToken123', 'MySecretToken123'),
                ('foo\\nDBPassword=MySecretPass123', 'MySecretPass123'),
                ('myDBPASSWORD: MySecretPass123', 'MySecretPass123'), ('**DbPassword:** MySecretPass123', 'MySecretPass123')):
            with self.subTest(positive=text):
                masked, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1, masked)
                self.assertNotIn(secret, masked)
        self.assertEqual(redact('<DbPassword>MySecretPass123</DbPassword>', self.state),
                         ('<DbPassword>[REDACTED]</DbPassword>', 1))
        self.assertEqual(redact('<DBPassword>MySecretPass123</DBPassword>', self.state),
                         ('<DBPassword>[REDACTED]</DBPassword>', 1))
        self.assertEqual(secret_field({'DbPassword': 'MySecretPass123'}, self.state, ''), 'DbPassword')
        for text in (
                'DBPASSWORD = "MySecretPass123"',
                'MYSECRET = "MySecretPass123"',
                'NOTOKENS: Synth3ticValue99xyz',
                'PadToken: Synth3ticValue99xyz',
                'PasswordHash: sha256value12345',
                'ByPass = "MySecretPass123"',
                '<DBPASSWORD>MySecretPass123</DBPASSWORD>',
                # Screens, components and classes are called so in the notes of a developer.
                'ResetPassword: kullanıcı mail ile sıfırlar', "ForgotPassword: component'i login ekranında", 'AppSecret: panelden alınır',
                'CancellationToken: asenkron işi durdurur', 'MaxToken: 12500000', 'ResetPassword: https://example.com/reset2',
                "ResetPassword => navigate('/reset')", 'class ResetPassword: BaseView', 'string ResetPassword = string.Empty;',
                'var CancellationToken = tokenSource.Token;', 'DesignToken: colors.primary.500', 'OldPassword: varchar(255)',
                "**ForgotPassword:** component'i bitti", '- **DesignToken:** colors.primary.500'):
            with self.subTest(negative=text):
                self.assertEqual(redact(text, self.state), (text, 0))
        self.assertIsNone(secret_field({'DBPASSWORD': 'MySecretPass123'}, self.state, ''))

    def test_underscore_prefixed_pascal_and_acronym_credentials_are_redacted(self):
        for text, secret in (
                ('_DbPassword=MySecretPass123', 'MySecretPass123'),
                ('_DBPassword=MySecretPass123', 'MySecretPass123'),
                ('_JWTSecret=MySecretPass123', 'MySecretPass123'),
                ('_RootPassword=MySecretPass123', 'MySecretPass123'),
                ('_authToken=MySecretPass123', 'MySecretPass123')):
            with self.subTest(positive=text):
                masked, count = redact(text, self.state)
                self.assertEqual(count, 1, masked)
                self.assertNotIn(secret, masked)
        self.assertIsNotNone(secret_field({'_DbPassword': 'MySecretPass123'}, self.state, ''))
        for code in ('_DBPASSWORD=MySecretPass123', '_CancellationToken = cancellationToken;', '_ResetPassword=ResetPasswordScreen',
                     '_UserPassword = userPasswordTextBox.Text;', '_FileName=rapor_Final2026.pdf'):
            with self.subTest(code=code):
                self.assertEqual(redact(code, self.state), (code, 0))

    def test_scan_time_grows_with_the_text(self):
        # The bound is relative to plain text on this machine, so a slow runner does not fail a linear scan;
        # a quadratic one is thousands of times slower. Processor time, so that other programs do not
        # count; three attempts, because one measurement can land on a slow core.
        plain = 'hello world abc ' * 6250

        def seconds(text):
            started = time.process_time()
            redact(text, self.state)
            return time.process_time() - started
        plain_seconds = seconds(plain)
        for text in (
                '\\' * 10000 + 'password', 'x://' + ':' * 10000, 'x://' + 'a:' * 5000,
                'password: "' + 'a' * 10000, 'password: "a' * 1000, 'password=' + ' ' * 25000 + '"' + 'A' * 7,
                'password=' + '`' * 25000, 'password=`' + 'a' * 25000 + ' x',
                'password=`' * 10000, 'password=' + '`a' * 12500,
                'password=`' + 'A_' * 25000 + 'A`', 'password=' + '`' * 25000 + 'A_B',
                'password:\n```javascript\n' * 10000,
                'password=``' + 'a`' * 12500, 'password=``' + 'a`' * 12500 + ' x',
                'API_KEY: ``' + 'ab`' * 12500 + '`', 'password=``' * 10000,
                'password=```' + 'a`' * 25000 + ' x', 'password=```' + 'a``' * 17500 + ' x',
                'password=```abcdefgh' * 7500 + ' x', 'API_KEY=```' + 'a`' * 25000,
                ''.join('password=' + '`' * n + 'abcdefgh' for n in range(600, 0, -1)) + ' x',
                'password: ' + '```abcdefgh`` ' * 15000, 'API_KEY=`abcdefgh' + '`' * 50000 + 'x y',
                'password=abcdefgh' + '`' * 50000 + 'a', 'password=abcdefgh' + ',;`' * 25000 + ' x',
                'password=abcdefgh`' * 15000, 'setx API_KEY abcd1234,' + '`' * 50000 + 'b',
                'setx API_KEY abcd1234' + ',' * 50000 + 'b', 'password="abcdefgh"' + 'x' * 50000,
                'setx API_KEY `' + 'a1' * 25000 + ' x', 'setx API_KEY ' + '`' * 50000 + '1',
                'setx API_KEY `1' + '.' * 50000 + 'x', 'setx API_KEY `1abcdefg' + '.,' * 25000,
                'setx API_KEY `$' + 'a`$' * 17500 + '1 /M', 'setx API_KEY `1abcdefg ' * 10000,
                'set -x API_KEY ' + '`a1' * 17500 + '``` x', 'password=`' + 'A_' * 25000 + 'A=' + '`' * 25000 + 'x',
                'Token: `A_B=` ' * 10000, 'password=`A_B=``' * 10000,
                ('Token: `A_B=`' + '\\' * 9 + 'n ') * 10000, ('Token: `A_B=`' + '\\"' * 9 + ' ') * 10000,
                ("Token: `A_B=`'" + 'a' * 20 + '\\' * 9 + 'n ') * 5000, 'password' + ' ' * 25000 + ':= "' + 'A' * 7,
                'password ' + ':= ' * 10000, '<password>' + 'a' * 25000,
                '<password ' + 'a' * 25000 + '>Xy7kL9amQ2</password>', '<a.b.' * 10000 + '>', '<password>' * 10000,
                'curl ' * 10000, 'curl ' + '-H "x" ' * 2500 + 'https://example.com', 'curl ' + 'a ' * 10000,
                'curl -u ' + 'a' * 25000, 'curl -u "' + 'a' * 25000,
                'curl -u' + 'a' * 25000, 'curl -' + 's' * 25000, 'curl -su' * 6000, 'curl \\\n' * 7500,
                'curl ' + '-ua ' * 12500, 'curl' + ' \\\n' * 15000 + 'x',
                'privkey' + ' ' * 25000 + 'x', 'private key ' * 10000,
                'privkey=' + 'a' * 25000, 'privkey' + ' =' * 12500, 'özel anahtar ' + '\\' * 25000 + '"',
                'mysql ' * 10000, 'mysql -a ' * 7500, 'mysql -a b c ' * 5000, 'mysql -a"' * 7500,
                'mysql -a "' * 6000, 'mysql -p"a ' * 6000, 'mysql \\\n' * 7500, 'mysql -' + 'a' * 25000,
                'mysql -p' + '\\a' * 12500, 'mysql -p' + "a'b" * 20000, 'mysql' + ' ' * 25000 + 'x',
                'docker login ' * 5000, 'docker -a login -a ' * 3000, 'sshpass -P a -v ' * 4000,
                'redis-cli -h a ' * 4000, 'sqlcmd -S a ' * 4000, 'bcp a out b -c ' * 3000,
                ('<password><![CDATA[' + 'a' * 50) * 2000, 'password:[REDACTED]\\n' * 6000,
                'password:' + '\n' * 25000, 'password:\n- ' * 8000, 'password:\n- ' + 'a1' * 12500, '## ' + 'a ' * 12500,
                'password:\n```\n' * 8000, '## password\n```\n' + 'a1' * 12500, 'password:\n```' + ' ' * 25000 + 'x',
                'password:\n```\nabcdefg1\n' * 5000, 'password:\\n```\\nabcdefg1' + '\\"' * 12500,
                '## password\n' * 8000, '#' * 25000, '> ' * 12500 + '## password'):
            with self.subTest(text=text[:12], length=len(text)):
                for attempt in range(3):
                    text_seconds = seconds(text)
                    if plain_seconds < 2.0 and text_seconds < max(1.0, 50 * plain_seconds):
                        break
                    plain_seconds = seconds(plain)
                # A scan that turns quadratic on every input also slows plain text down.
                self.assertLess(plain_seconds, 2.0)
                self.assertLess(text_seconds, max(1.0, 50 * plain_seconds))

    def test_an_answer_is_masked_except_what_leads_to_a_note(self):
        key, path = 'ghp_' + 'A1b2' * 9, 'notes/ghp_' + 'A1b2' * 9 + '.md'
        kept = {'id': 'sk-quarterly-planning-review', 'source': path, 'source_sha256': 'a1' * 32, 'refs': [path],
                'supersedes': ['sk-quarterly-planning-review'], 'revision': 3, 'truncated': False, 'due_at': None}
        answer = dict(kept, title='Kira ' + key, tags=['ev', key], records=[dict(kept, text='x\nŞifre: Kx7mQ2vLp9\ny')],
                      facts={'modem_sifresi': 'Kx7mQ2vLp9', 'modem_pin': 12345678, 'sifre': 48213907, 'telefon': {'ev': 'Kx7mQ2vLp9'},
                             'api_key': {'prod': 'SyntheticKey12345'}})
        self.assertEqual(redact(answer, self.state), (dict(
            kept, title='Kira [REDACTED]', tags=['ev', '[REDACTED]'], records=[dict(kept, text='x\n[REDACTED]\ny')],
            facts={'modem_sifresi': '[REDACTED]', 'modem_pin': 12345678, 'sifre': '[REDACTED]', 'telefon': {'ev': 'Kx7mQ2vLp9'},
                   'api_key': {'prod': '[REDACTED]'}}), 1))
        self.assertEqual(redact([], self.state), ([], 0))
        with self.assertRaises(ValueError):
            redact(None, self.state)


if __name__ == '__main__':
    unittest.main()
