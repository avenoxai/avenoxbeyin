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
    # An @ before the #, ? or / in the password: the whole password goes.
    'mysql://root:P@ss#' + PW + '@localhost/db',
    'postgres://u:P@ss?' + PW + '@host/db',
    'postgres://u:P@ss/' + PW + '@host/db',
    'mongodb://u:P@ss?' + PW + '@10.0.0.5:27017/?authSource=admin',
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
    # A placeholder port before a path segment that opens with @.
    'http://localhost:${PORT}/@vite/client',
    'http://localhost:PORT/@vite/client',
    'https://HOST:PORT/@user/post',
    'Open http://<host>:<port>/@vite/client in the browser',
    'http://127.0.0.1:port/@fs/Users/x',
    'http://localhost:${PORT}/@vite/client@x',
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
    '{"password":"","user":"ahmetcanadmin12"}',
    "{'password':'','user':'ahmetcanadmin12'}",
    'Token:\n2024-12-10 tarihinde yenilendi.',
    'Password:\nZorunludur.',
    '## API key:\n1. Panele gir.',
    'Token :\nKurulumdan sonra panelden alınır.',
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
        self.assertEqual(redact(URL_SECRETS[6], self.state),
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
                ('setx API_KEY "Synth3ticValue99","next"', '[REDACTED],"next"')):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, 1))
                with self.assertRaises(ValueError):
                    advisor._safe(self.store, {'statement': text})

    def test_quoted_value_keeps_its_escaped_and_repeated_quotes(self):
        for text, expected in (
                ("$env:API_KEY = 'Xy7k''L9amN2pQ'", '$env:[REDACTED]'),
                ("db:\n  password: 'Xy7k''L9amN2pQ'\n  host: x", 'db:\n  [REDACTED]\n  host: x'),
                ("setx DB_PASSWORD 'Xy7k''L9amN2pQ'", '[REDACTED]'),
                ("mysql --password 'Xy7k''L9amN2pQ' -h db", 'mysql [REDACTED] -h db'),
                ("export DB_PASSWORD='Xy7k'\"'\"'L9amN2pQ'", 'export [REDACTED]'),
                ("export DB_PASSWORD='Xy7k'\\''L9amN2pQ'", 'export [REDACTED]'),
                ('DB_PASSWORD="Xy7k""L9amN2pQ"', '[REDACTED]'),
                ('password = """Xy7kL9amN2pQ"""', '[REDACTED]'),
                ("PASSWORD = '''Xy7kL9amN2pQ'''", '[REDACTED]'),
                ('setx API_KEY """Xy7kL9amN2pQ"""', '[REDACTED]'),
                ('--password ""Xy7kL9amN2pQ""', '[REDACTED]'),
                ("password=''Xy7kL9amN2pQ''", '[REDACTED]'),
                ('token = ""Xy7kL9amN2pQ""', '[REDACTED]')):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, 1))
                self.assert_secret(text, ('L9amN2pQ',))
        # A quote inside an unescaped value still ends it; the head never shows.
        result, count = redact('password="Xy7#kL9a"mN2$pQ4!', self.state)
        self.assertEqual(count, 1)
        self.assertNotIn('kL9a', result)

    def test_any_space_but_a_line_break_may_surround_the_separator(self):
        for space in (' ', ' ', ' ', '　', '\x0b', '\x0c', '\x85', ' '):
            for text in ('password:' + space + 'Xy7kL9amN2pQ',
                         'Mot de passe / password' + space + ': Xy7kL9amN2pQ',
                         'API_KEY' + space + '=' + space + 'Xy7kL9amN2pQ'):
                with self.subTest(text=text):
                    self.assert_secret(text, ('Xy7kL9amN2pQ',))

    def test_a_lone_token_under_its_label_stays_masked(self):
        for text, expected in (
                ('Password:\nXy7kL9amN2pQ', '[REDACTED]'),
                ('Wifi parolası:\nXy7kL9amN2pQ', 'Wifi [REDACTED]'),
                ('API key:\nXy7kL9amN2pQ4zR8\nBu anahtar gizli.', '[REDACTED]\nBu anahtar gizli.'),
                ('password =\nXy7kL9amN2pQ', '[REDACTED]'),
                ('Password:\r\nXy7kL9amN2pQ\r\nsonra', '[REDACTED]\r\nsonra'),
                ('Password:\n\n\nXy7kL9amN2pQ', '[REDACTED]'),
                ('password:\n\tXy7kL9amN2pQ', '[REDACTED]')):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, 1))
                self.assert_secret(text, ('Xy7kL9amN2pQ',))
                # The JSON form Jev scans (ensure_ascii=False, as Jev writes it).
                self.assertEqual(redact(json.dumps(text, ensure_ascii=False), self.state)[1], 1)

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
               + URL_SECRETS[0] + '\n\n' + armor('PGP PRIVATE KEY BLOCK') + '\n\n'
               'Wifi parolası:\nLone7Token99\n\npassword: Nbsp7Value99\n\n'
               "$env:API_KEY = 'Dbl7''Quote99x'\n\nmysql://root:P@ss#Hash7Tail99@localhost/db\n\n"
               'http://localhost:${PORT}/@vite/client\n')
        result = SyncEngine(self.vault, self.state).note_create('notes/kurulum.md', doc)
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        for kept in ('## API key:', 'Aşağıdaki adımları', 'Token:', 'Kurulumdan sonra',
                     '"user":"ahmet"', '"role":"admin"', 'mysql://[REDACTED]@localhost/db',
                     'http://localhost:${PORT}/@vite/client'):
            self.assertIn(kept, stored)
        for secret in ('Synth3ticValue99', PW, *BODY, 'Lone7Token99', 'Nbsp7Value99', 'Quote99x',
                       'Hash7Tail99'):
            self.assertNotIn(secret, stored)

    def test_hostile_shapes_stay_linear(self):
        for text in ('x://u:' + '#' * 50000 + '@', 'x://u:' + '@a' * 30000,
                     'password: "' + '\\"' * 30000, 'password:' + '\n ' * 30000,
                     '-----BEGIN PGP PRIVATE KEY BLOCK-----\n' + 'Comment: x\n' * 20000,
                     'Private-Lines: 9\n' + 'AAAA\n' * 30000,
                     'x://u:' + '/@' * 30000, 'x://u:p#q@' * 30000,
                     'password:' + '\\n\\t' * 30000, 'password:\n\n\n' * 10000,
                     'password: "a' + '"' * 30000, "password: 'a" + "'\\''" * 10000):
            with self.subTest(text=text[:20]):
                started = time.monotonic()
                redact(text, self.state)
                self.assertLess(time.monotonic() - started, 5)


if __name__ == '__main__':
    unittest.main()
