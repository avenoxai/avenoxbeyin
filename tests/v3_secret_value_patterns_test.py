"""Value rules of the shared secret filter: private key armor, URL passwords, no over-redaction.

All fixtures are synthetic. Every case goes through redact() (the detector the write filter,
the outside-cwd refusal and the Jev send gate share) and through the gates themselves.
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

BODY = ('lQOYBGVwZHkBCADSynthetic0nlyNotARealKeyAAAAAAAAAAAAAAAAAAAAAAAAAAA',
        'SyntheticBodyLine2xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx',
        'U3ludGhldGljQm9keUxpbmUzMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAw')


def armor(label, headers=('Version: GnuPG v2', 'Comment: synthetic backup'), crc='=Ab3D',
          end=True):
    lines = ['-----BEGIN ' + label + '-----', *headers, '', *BODY]
    if crc:
        lines.append(crc)
    if end:
        lines.append('-----END ' + label + '-----')
    return '\n'.join(lines)


PUTTY = '\n'.join((
    'PuTTY-User-Key-File-3: ssh-ed25519',
    'Encryption: none',
    'Comment: synthetic-key',
    'Public-Lines: 2',
    'AAAAC3NzaC1lZDI1NTE5AAAAIPublicSyntheticLine0000000000000000000000',
    'AAAA',
    'Private-Lines: 2',
    BODY[0],
    BODY[2],
    'Private-MAC: 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef'))

PW = 'Synth3tic'
URL_SECRETS = (
    'mysql://root:' + PW + '#Value99@localhost/db',
    'postgres://app:' + PW + '?Value99@db.example.com/app',
    'redis://:' + PW + '/Value99@cache.internal:6379/0',
    'DATABASE_URL=postgresql://app:' + PW + '#Value99@db.example.com:5432/app',
    'postgres://u:' + PW + '/cd+ef==@h/db',
    'amqp://user:' + PW + '@#x/y@broker.example.com:5672/vhost',
    'Bağlantı: (mysql://root:' + PW + '#Value99@localhost).',
)
URL_TEXT = (
    'https://example.com/path?x=a:b@c',
    'https://example.com/#a:b@c',
    'http://localhost:3000/@vite/client',
    'https://medium.com:443/@user/post',
    'http://[::1]:8080/@scope/pkg',
    'docker://registry.example.com:5000/img@sha256:0123456789abcdef',
    'https://api.example.com:8443?email=a@b.com',
    'ssh://git@github.com:22/org/repo.git',
    'pip install git+ssh://git@github.com:org/repo.git@v2.1.0',
)

PROSE = (
    '## API key:\nAşağıdaki adımları izleyin.',
    'Token:\n\nKurulumdan sonra panelden alınır.',
    '### Password:\nRemember to rotate it monthly.',
    'Şifre:\nkullanıcının kendisi belirler.',
    '- API key:\n  Aşağıdaki adımları izleyin.',
    '- Password:\r\n  Ayarlar menüsünden değiştirilir.',
    'API Token\n=============\nBu bölüm anahtarı anlatır.',
    'Password\n: Kullanıcının belirlediği gizli ifade.',
    '{"password":"","user":"ahmet","role":"admin"}',
    '{"token":"abc","next":"https://example.com/page"}',
    '{"password":"kisa","user":"ahmetcan","role":"administrator"}',
)


class SecretValuePatternsTest(unittest.TestCase):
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

    def test_openpgp_private_key_armor_is_masked(self):
        for label in ('PGP PRIVATE KEY BLOCK', 'PGP SECRET KEY BLOCK'):
            for block in (armor(label), armor(label, headers=()), armor(label, crc=''),
                          armor(label, end=False), armor(label, crc='', end=False)):
                with self.subTest(label=label, block=block[-40:]):
                    result = self.assert_secret('GPG yedeğim:\n\n' + block + '\nsonra devam', BODY)
                    self.assertTrue(result.startswith('GPG yedeğim:\n\n'), result)
                    self.assertTrue(result.endswith('\nsonra devam'), result)
                    if not block.endswith('-----'):
                        continue
                    # A complete block also in the JSON form Jev scans, as a PEM block is.
                    escaped = json.dumps(block)
                    self.assertGreaterEqual(redact(escaped, self.state)[1], 1)
                    self.assertFalse(any(part in redact(escaped, self.state)[0] for part in BODY))

    def test_putty_private_lines_are_masked(self):
        result = self.assert_secret(PUTTY, (BODY[0], BODY[2]))
        self.assertIn('PuTTY-User-Key-File-3: ssh-ed25519', result)
        self.assertIn('AAAAC3NzaC1lZDI1NTE5AAAAIPublicSyntheticLine', result)

    def test_public_armor_stays_text(self):
        for text in (armor('PGP PUBLIC KEY BLOCK'), armor('PGP SIGNATURE'),
                     armor('PGP MESSAGE'), PUTTY.split('Private-Lines')[0],
                     'Private-Lines: alanı .ppk dosyasında anahtarı taşır.'):
            with self.subTest(text=text[:40]):
                self.assert_text(text)

    def test_url_password_with_reserved_characters_is_masked(self):
        control = redact('postgres://app:' + PW + 'Value99@db.example.com/app', self.state)
        self.assertEqual(control, ('postgres://[REDACTED]@db.example.com/app', 1))
        for text in URL_SECRETS:
            with self.subTest(text=text):
                result = self.assert_secret(text, (PW,))
                self.assertIn('://[REDACTED]@', result)
        self.assertEqual(redact(URL_SECRETS[0], self.state),
                         ('mysql://[REDACTED]@localhost/db', 1))
        self.assertEqual(redact(URL_SECRETS[-1], self.state),
                         ('Bağlantı: (mysql://[REDACTED]@localhost).', 1))

    def test_url_with_port_path_or_query_at_sign_stays_text(self):
        for text in URL_TEXT:
            with self.subTest(text=text):
                self.assert_text(text)

    def test_label_line_does_not_take_the_next_line(self):
        for text in PROSE:
            with self.subTest(text=text):
                self.assert_text(text)

    def test_quoted_value_ends_at_its_own_closing_quote(self):
        for text, expected in (
                ('{"password":"Synth3ticValue99","user":"ahmet","role":"admin"}',
                 '{[REDACTED],"user":"ahmet","role":"admin"}'),
                ("{'apiKey':'Synth3ticValue99','mode':'fast'}", "{[REDACTED],'mode':'fast'}"),
                ('{"password":"Xy7\\"kL9amN2","user":"ahmet"}', '{[REDACTED],"user":"ahmet"}'),
                ('{\\"password\\":\\"Synth3ticValue99\\",\\"user\\":\\"ahmet\\"}',
                 '{[REDACTED],\\"user\\":\\"ahmet\\"}'),
                ('password: "Xy7\\"kL9amN2" sonra', '[REDACTED] sonra'),
                ('password: "Xk9\'mQ2!vL" sonra', '[REDACTED] sonra'),
                ("password: 'Pa\"ssword123' sonra", '[REDACTED] sonra'),
                ('password="Xy7#kL9a"mN2$pQ4!', '[REDACTED]mN2$pQ4!'),
                ('setx API_KEY "Synth3ticValue99","next"', '[REDACTED],"next"')):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, 1))
                with self.assertRaises(ValueError):
                    advisor._safe(self.store, {'statement': text})

    def test_values_on_the_label_line_or_an_indented_line_stay_masked(self):
        for text, expected in (
                ('password:\n  Xy7kL9amN2pQ', '[REDACTED]'),
                ('db:\n  password:\n    "Xy7kL9amN2pQ"\n  host: x', 'db:\n  [REDACTED]\n  host: x'),
                ('API_KEY=Synth3ticValue99\nsonraki satir', '[REDACTED]\nsonraki satir'),
                ('## API key: Synth3ticValue99\nmetin', '## [REDACTED]\nmetin'),
                ('Token:\tSynth3ticValue99', '[REDACTED]'),
                ('password :  Synth3ticValue99', '[REDACTED]')):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, 1))
                with self.assertRaises(ValueError):
                    advisor._safe(self.store, {'statement': text})

    def test_note_create_with_the_filter_keeps_prose_and_masks_secrets(self):
        save(self.vault, {'secret_filter': True})
        doc = (PROSE[0] + '\n\n' + PROSE[1] + '\n\n```json\n'
               '{"password":"Synth3ticValue99","user":"ahmet","role":"admin"}\n```\n\n'
               + URL_SECRETS[0] + '\n\n' + armor('PGP PRIVATE KEY BLOCK') + '\n')
        result = SyncEngine(self.vault, self.state).note_create('notes/kurulum.md', doc)
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        for kept in ('## API key:', 'Aşağıdaki adımları', 'Token:', 'Kurulumdan sonra',
                     '"user":"ahmet"', '"role":"admin"', 'mysql://[REDACTED]@localhost/db'):
            self.assertIn(kept, stored)
        for secret in ('Synth3ticValue99', PW, *BODY):
            self.assertNotIn(secret, stored)

    def test_hostile_shapes_stay_linear(self):
        for text in ('x://u:' + '#' * 50000 + '@', 'x://u:' + '@a' * 30000,
                     'password: "' + '\\"' * 30000, 'password:' + '\n ' * 30000,
                     '-----BEGIN PGP PRIVATE KEY BLOCK-----\n' + 'Comment: x\n' * 20000,
                     'Private-Lines: 9\n' + 'AAAA\n' * 30000):
            with self.subTest(text=text[:20]):
                started = time.monotonic()
                redact(text, self.state)
                self.assertLess(time.monotonic() - started, 5)


if __name__ == '__main__':
    unittest.main()
