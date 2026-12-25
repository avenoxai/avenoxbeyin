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
    # An @ and later a colon with digits in the password is not a host and port.
    'mysql://root:P@ss:1234' + PW + '@db.example.com/app',
    'postgres://app:Passw@rd:2024' + PW + '@db.example.com/app',
    'DATABASE_URL=postgresql://app:Pa@ss:5432' + PW + '@db.internal:5432/app',
    'amqp://guest:G@ss:1234xyz' + PW + '@localhost:5672/',
    'redis://:P@ss:1234' + PW + '@cache.example.com:6379/0',
    # An e-mail address as the user name, as in SMTP and IMAP URLs.
    'smtp://user@example.com:Xy7k#' + PW + '@smtp.example.com:587',
    'smtps://ali@firma.com.tr:Sifre?' + PW + '@mail.firma.com.tr:465/',
    # An inner @ in the password whose label looks like a host and is followed by a quote or a
    # separator is not the host either; the last @ before the path is.
    'postgres://u:P@ss.w0rd"' + PW + '@db.example.com/app',
    "postgres://u:Ali@ev.tr'nin2024" + PW + '@db.example.com/app',
    "mysql://root:Adm1n@corp.io'24" + PW + '@localhost:3306/app',
    'mysql://root:x7@Ws:9)Tq' + PW + '@localhost:3306/app',
    'DATABASE_URL=postgresql://app:Pa@ss:5432,' + PW + '@db.internal:5432/app',
    'mysql://root:x7@Ws:9]Tq' + PW + '@10.0.0.5:3306/app',
    'postgres://u:P@ss:12;' + PW + '@db.example.com/app',
    'postgres://u:P@ss:12>' + PW + '@db.example.com/app',
    'postgres://u:P@ss:12\\' + PW + '@db.example.com/app',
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
    # A user name with @ before a host and a path or port, not a password.
    'ssh://git@github.com:org/repo.git@v1.0',
    'pip install git+ssh://git@github.com:org/repo.git#egg=x@1',
    'http://a@localhost:3000?email=b@c.com',
    'http://a@localhost:3000#b@c.com',
    'http://me@host.com:8080/?q=x@y.com',
)
# A credentialed URL with a bare service host (db, postgres, cache) inside compact JSON or an
# env line: only its user and password go, the fields after it stay.
URL_FIELDS = (
    ('["DATABASE_URL=postgres://app:Pw4Xk9zz@db/app","ADMIN_EMAIL=admin@example.com","TZ=UTC"]',
     '["DATABASE_URL=postgres://[REDACTED]@db/app","ADMIN_EMAIL=admin@example.com","TZ=UTC"]'),
    ('{"mcpServers":{"pg":{"env":{"PG_URL":"postgresql://app:Pw4Xk9zz@postgres/app"},'
     '"owner":"ops@example.com"}}}',
     '{"mcpServers":{"pg":{"env":{"PG_URL":"postgresql://[REDACTED]@postgres/app"},'
     '"owner":"ops@example.com"}}}'),
    ('{"DATABASE_URL":"postgres://app:Pw4Xk9zz@db/app","ADMIN_EMAIL":"admin@example.com",'
     '"DEBUG":true}',
     '{"DATABASE_URL":"postgres://[REDACTED]@db/app","ADMIN_EMAIL":"admin@example.com",'
     '"DEBUG":true}'),
    ('{"redis":"redis://:pw4Xk9@cache/0","admin":"admin@example.com"}',
     '{"redis":"redis://[REDACTED]@cache/0","admin":"admin@example.com"}'),
    ('DATABASE_URL=postgres://app:Pw4Xk9zz@db/app;ADMIN=ops@example.com',
     'DATABASE_URL=postgres://[REDACTED]@db/app;ADMIN=ops@example.com'),
    ('DATABASE_URL=postgres://app:Pw4Xk9zz@db/app,ADMIN_EMAIL=ops@example.com',
     'DATABASE_URL=postgres://[REDACTED]@db/app,ADMIN_EMAIL=ops@example.com'),
    ('amqp://guest:Gst4Xk9zz@rabbitmq//,mailto:ops@example.com',
     'amqp://[REDACTED]@rabbitmq//,mailto:ops@example.com'),
    # The same with a dotted host and a port, and a # password in a JSON string.
    ('{"url":"mysql://root:P@ss#Xk9zz@db.example.com:3306","owner":"ops@example.com"}',
     '{"url":"mysql://[REDACTED]@db.example.com:3306","owner":"ops@example.com"}'),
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
        for text, expected in (
                ('mysql://root:P@ss:1234@db.example.com/app', 'mysql://[REDACTED]@db.example.com/app'),
                ('amqp://guest:G@ss:1234xyz@localhost:5672/', 'amqp://[REDACTED]@localhost:5672/'),
                ('smtp://user@example.com:Xy7k#L9amN2pQ@smtp.example.com:587',
                 'smtp://[REDACTED]@smtp.example.com:587'),
                ('postgres://u:P#x@h1:5432,h2:5432/db', 'postgres://[REDACTED]@h1:5432,h2:5432/db')):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, 1))

    def test_url_mask_stays_inside_its_own_field(self):
        for text, expected in URL_FIELDS:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, 1))
                if text.startswith(('{', '[')):
                    json.loads(redact(text, self.state)[0])
                with self.assertRaises(ValueError):
                    advisor._safe(self.store, {'statement': text})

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
                ('token = ""Xy7kL9amN2pQ""', '[REDACTED]'),
                # The escape may also be the first character of the value (shlex.quote output).
                ("export DB_PASSWORD=''\"'\"'Xy7kL9amN2pQ'", 'export [REDACTED]'),
                ("export DB_PASSWORD=''\\''Xy7kL9amN2pQ'", 'export [REDACTED]'),
                ('$env:DB_PASSWORD = """""Xy7kL9amN2pQ"', '$env:[REDACTED]')):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, 1))
                self.assert_secret(text, ('L9amN2pQ',))
        # A quote inside an unescaped value still ends it; the head never shows.
        result, count = redact('password="Xy7#kL9a"mN2$pQ4!', self.state)
        self.assertEqual(count, 1)
        self.assertNotIn('kL9a', result)

    def test_powershell_backtick_escaped_quote_stays_in_the_value(self):
        # PowerShell escapes a quote inside a double-quoted string with a backtick: the value
        # goes on to its real closing quote, whatever the length of the part before the escape.
        for text, expected in (
                ('$env:DB_PASSWORD = "Xy7k`"L9amN2pQ"', '$env:[REDACTED]'),
                ('[Environment]::SetEnvironmentVariable("API_KEY","Xy7k`"L9amN2pQ","User")',
                 '[Environment]::[REDACTED],"User")'),
                ('setx API_KEY "Xy7k`"L9amN2pQ"', '[REDACTED]'),
                ('$Password = "Pa`"ss`$w0rdL9amN2pQ"', '$[REDACTED]'),
                ('$env:DB_PASSWORD = "Xy7kL9am`"N2pQ4567"', '$env:[REDACTED]'),
                ('mysql --password "Xy7k`"L9amN2pQ" -h db', 'mysql [REDACTED] -h db'),
                ('{"password":"Xy7k`"L9amN2pQ","user":"ahmet"}', '{[REDACTED],"user":"ahmet"}'),
                # The escape may also be the first character of the value.
                ('$env:DB_PASSWORD = "`"Xy7kL9amN2pQ"', '$env:[REDACTED]'),
                ('[Environment]::SetEnvironmentVariable("API_KEY","`"Xy7kL9amN2pQ","User")',
                 '[Environment]::[REDACTED],"User")'),
                ('setx API_KEY "`"Xy7kL9amN2pQ"', '[REDACTED]'),
                ('mysql --password "`"Xy7kL9amN2pQ" -h db', 'mysql [REDACTED] -h db'),
                ('$Password = "`"Pa`$sL9amN2pQ"', '$[REDACTED]'),
                ('password: "`"Xy7kL9amN2pQ"', '[REDACTED]')):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, 1))
                self.assert_secret(text, ('L9amN2pQ', 'N2pQ4567'))
        # A value that really ends with a backtick before its closing quote is still hidden.
        result, count = redact('{"password":"Synth3tic`","user":"x"}', self.state)
        self.assertEqual(count, 1)
        self.assertNotIn(PW, result)
        # Inline code around a value stays outside it, as before.
        self.assertEqual(redact('`password="Xy7kL9amN2pQ"` ayarla', self.state),
                         ('`[REDACTED]` ayarla', 1))

    def test_a_quoted_command_held_in_a_json_string_stays_masked(self):
        # A command or config kept as a JSON string (tasks.json, package.json scripts, an MCP or
        # hook config) writes each quote as \" and each backslash as \\: every quote escape the
        # plain value keeps must stay inside the value in that form too, at any depth.
        commands = (
            '$env:DB_PASSWORD = "`"Xy7kL9amN2pQ"; npm start',
            '$env:DB_PASSWORD = "Xy7k`"L9amN2pQ"; npm start',
            '$env:DB_PASSWORD = "Xy7k""L9amN2pQ"; npm start',
            'export DB_PASSWORD="Xy7k\\"L9amN2pQ"; npm start',
            "export DB_PASSWORD='Xy7k'\\''L9amN2pQ'; npm start",
            "export DB_PASSWORD='Xy7k'\"'\"'L9amN2pQ'; npm start",
            'mysql --password "Xy7k`"L9amN2pQ" -h db',
            'password = """Xy7kL9amN2pQ"""',
            '--password ""Xy7kL9amN2pQ"" -h db',
            # A value whose first character is an escaped quote.
            'export DB_PASSWORD="\\"Xy7kL9amN2pQ"; npm start',
            'export DB_PASSWORD="\\"\\"Xy7kL9amN2pQ"; npm start',
            "export DB_PASSWORD=''\"'\"'Xy7kL9amN2pQ'; npm start",
            "export DB_PASSWORD=''\\''Xy7kL9amN2pQ'; npm start",
            '$env:DB_PASSWORD = """""Xy7kL9amN2pQ"; npm start',
            'mysql --password "\\"Xy7kL9amN2pQ" -h db')
        save(self.vault, {'secret_filter': True})
        engine = SyncEngine(self.vault, self.state)
        for index, command in enumerate(commands):
            once = json.dumps({'label': 'dev', 'command': command})
            twice = json.dumps({'args': [once]})
            for text in (once, twice, json.dumps([twice])):
                with self.subTest(text=text):
                    result = self.assert_secret(text, ('L9amN2pQ',))
                    self.assertIn('"label', result)
                    stored = engine.note_create(f'notes/gorev{index}-{len(text)}.md', text + '\n')
                    stored = (self.vault / stored['source']).read_text(encoding='utf-8')
                    self.assertNotIn('L9amN2pQ', stored)
        # The backslash of the closing quote counts toward the eight characters, as in 3.17.0.
        self.assertEqual(redact('{\\"password\\":\\"Xy7kL9a\\",\\"user\\":\\"ahmet\\"}', self.state),
                         ('{[REDACTED],\\"user\\":\\"ahmet\\"}', 1))
        # Short or empty fields in the same form stay text.
        for text in (json.dumps({'command': 'Write-Host "`"done`""'}),
                     json.dumps(json.dumps({'password': '', 'user': 'ahmetcanadmin12'})),
                     json.dumps(json.dumps({'password': '`', 'user': 'ahmetcanadmin12'})),
                     json.dumps({'command': "password='' ; echo 'tamamlandi bitti'"})):
            with self.subTest(text=text):
                self.assert_text(text)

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
        doc = (URL_FIELDS[1][0] + '\n\n' + PROSE[0] + '\n\n' + PROSE[1] + '\n\n```json\n'
               '{"password":"Synth3ticValue99","user":"ahmet","role":"admin"}\n```\n\n'
               + URL_SECRETS[0] + '\n\n' + armor('PGP PRIVATE KEY BLOCK') + '\n\n'
               'Wifi parolası:\nLone7Token99\n\npassword: Nbsp7Value99\n\n'
               "$env:API_KEY = 'Dbl7''Quote99x'\n\nmysql://root:P@ss#Hash7Tail99@localhost/db\n\n"
               'http://localhost:${PORT}/@vite/client\n')
        result = SyncEngine(self.vault, self.state).note_create('notes/kurulum.md', doc)
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        for kept in ('## API key:', 'Aşağıdaki adımları', 'Token:', 'Kurulumdan sonra',
                     '"user":"ahmet"', '"role":"admin"', 'mysql://[REDACTED]@localhost/db',
                     'http://localhost:${PORT}/@vite/client', URL_FIELDS[1][1]):
            self.assertIn(kept, stored)
        for secret in ('Synth3ticValue99', PW, *BODY, 'Lone7Token99', 'Nbsp7Value99', 'Quote99x',
                       'Hash7Tail99', 'Pw4Xk9zz'):
            self.assertNotIn(secret, stored)

    def test_a_backslash_before_a_doubled_quote_stays_in_the_value(self):
        # PowerShell, YAML single quotes and shell single quotes keep a backslash as written and
        # escape a quote by doubling it; the backslash must not end the value there.
        for text in ('$env:DB_PASSWORD = "Xy7k\\""' + PW + '"; npm start',
                     "$env:DB_PASSWORD = 'Xy7k\\''" + PW + "'; npm start",
                     "password: 'Xy7k\\''" + PW + "'",
                     "export DB_PASSWORD='Xy7k\\'\"'\"'" + PW + "'",
                     '$env:DB_PASSWORD = "\\""Xy7k' + PW + '"; npm start'):
            save(self.vault, {'secret_filter': True})
            for form in (text, json.dumps({'command': text})):
                with self.subTest(text=form):
                    self.assert_secret(form, (PW,))
                    result = SyncEngine(self.vault, self.state).note_create('notes/komut.md', form + '\n')
                    stored = (self.vault / result['source']).read_text(encoding='utf-8')
                    (self.vault / result['source']).unlink()
                    self.assertNotIn(PW, stored)

    def test_an_outer_literal_backslash_before_the_quote_stays_in_the_value(self):
        # A backslash doubled by an outer string literal (a Python, JS or PHP single-quoted
        # string, a single quote that JSON does not escape) is not an escaped backslash of the
        # value: the quote after it does not close the value early, whatever the head length.
        sources = ("password = 'Xy7k\\'," + PW + "'",
                   "const password = 'Xy7k\\');" + PW + "';",
                   "$password = 'Xy7k\\'];" + PW + "';",
                   "password = 'Xy7kL9am\\'," + PW + "'",
                   "const cfg = JSON.parse('{\"password\":\"Xy7k\\\\\"," + PW + "\",\"user\":\"bob\"}');",
                   "cfg = json.loads('{\"password\": \"Xy7kL9am\\\\\"," + PW + "\"}')",
                   "run('export DB_PASSWORD=\"Xy7k\\\\\";" + PW + "\"')")
        save(self.vault, {'secret_filter': True})
        engine = SyncEngine(self.vault, self.state)
        for index, source in enumerate(sources):
            once = json.dumps({'code': source})
            cell = json.dumps({'cell_type': 'code', 'source': [source]})
            for text in (source, once, '```json\n' + once + '\n```', '```json\n' + cell + '\n```'):
                with self.subTest(text=text):
                    self.assert_secret(text, (PW,))
                    stored = engine.note_create(f'notes/kod{index}-{len(text)}.md', text + '\n')
                    stored = (self.vault / stored['source']).read_text(encoding='utf-8')
                    self.assertNotIn(PW, stored)

    def test_an_unquoted_value_that_opens_with_a_backslash_stays_masked(self):
        # JSON escapes are lower case and a lone \r is a backslash and r as written: a value
        # that opens with \r, \R or \N is the value, not a line break after its label.
        for text in ('export API_KEY=\\rT9x' + PW, 'DB_PASSWORD=\\Rk' + PW + '7',
                     'set "DB_PASSWORD=\\N<3' + PW + '" && echo ok', 'API_KEY: \\R' + PW + '7 # prod',
                     'environment:\n  - DB_PASSWORD=\\Rk7' + PW + '\n  - TZ=UTC'):
            save(self.vault, {'secret_filter': True})
            for form in (text, json.dumps({'command': text})):
                with self.subTest(text=form):
                    self.assert_secret(form, (PW,))
                    result = SyncEngine(self.vault, self.state).note_create('notes/env.md', form + '\n')
                    stored = (self.vault / result['source']).read_text(encoding='utf-8')
                    (self.vault / result['source']).unlink()
                    self.assertNotIn(PW, stored)
        # The JSON form of a label that ends its line keeps its next line of prose.
        for text in ('Token:\nSonraki satir 2024 tarihinde', 'Password:\r\nZorunludur ve gizli.'):
            with self.subTest(text=text):
                self.assert_text(json.dumps(text, ensure_ascii=False))

    def test_possessive_turkish_labels_follow_the_same_value_rules(self):
        # The label list decides what is a secret name; the value rule decides where the value
        # ends. A possessive label (şifrem, parolası) is read with every value shape above.
        values = ('"Xy7k`"' + PW + '"', '"Xy7k""' + PW + '"', "'Xy7k''" + PW + "'",
                  '"Xy7k\\"' + PW + '"', "'Xy7k'\\''" + PW + "'", '"""Xy7k' + PW + '"""')
        for label in ('şifrem: ', 'parolası = ', 'Wi-Fi şifresi: ', '$ŞİFRENİZ = ', 'sifremiz='):
            for value in values:
                text = label + value + '; npm start'
                for depth in range(3):
                    with self.subTest(text=text):
                        self.assert_secret(text, (PW,))
                    text = json.dumps({'command': text}, ensure_ascii=False)
        for text, kept in (('{"şifrem":"Synth3ticValue99","user":"ahmet"}', '"user":"ahmet"'),
                           ("{'parolası':'Synth3ticValue99','mode':'fast'}", "'mode':'fast'"),
                           (json.dumps({'note': json.dumps({'şifreniz': 'Synth3ticValue99', 'role': 'x'},
                                                           ensure_ascii=False)}, ensure_ascii=False),
                            'role')):
            with self.subTest(text=text):
                self.assertIn(kept, self.assert_secret(text, ('Synth3ticValue99',)))
        for text in ('Şifreniz:\nZorunludur.', '## Wi-Fi şifresi:\nModem arkasında yazar.',
                     json.dumps('Parolası:\nSonraki satir 2024 tarihinde', ensure_ascii=False)):
            with self.subTest(text=text):
                self.assert_text(text)
        for text in ('Şifrem:\nLone7Token99', 'parolası:\n  Ind3ntedValue99',
                     json.dumps('Şifreniz:\nLone7Token99', ensure_ascii=False)):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state)[0].count('[REDACTED]'), 1)
        # A recovery phrase quoted after its label is masked whole.
        phrase = 'legal winner thank year wave sausage worth useful legal winner thank yellow'
        for text in ('mnemonic: "' + phrase + '"', json.dumps({'seed_phrase': phrase}),
                     json.dumps(json.dumps({'mnemonic': phrase}))):
            with self.subTest(text=text):
                result = self.assert_secret(text, phrase.split()[1:2])
                self.assertFalse(any(word in result for word in ('winner', 'sausage', 'yellow')))

    def test_masks_every_secret_character_that_3_24_masked(self):
        # Differential property against the 3.24.0 value rule, rebuilt from the same module
        # with only its quoted value and separator put back: whatever quoting a password uses,
        # every character of it that 3.24.0 masked is masked now. The shapes that may keep
        # more text are structural (a short or empty complete value, a label that ends its
        # line); the fields after a value and prose after a label keep their text.
        import random
        import re
        import beyin_v3_secrets as secrets
        base_quoted = r"""\\{0,8}["\']\S{8,}\\{0,8}["\']"""
        gap = secrets._SPACE + '*(?::=|=>|[:=])' + secrets._VALUE_GAP
        value = ('(?:' + base_quoted + '|' + secrets._EMPTY_ASSIGNMENT + secrets._backtick_span()
                 + '|' + secrets._unquoted_value() + ')')
        # The recovery-phrase rule is not a compiled pattern and holds no quoted value.
        base = [re.compile(p.pattern.replace(gap, r'\s*(?::=|=>|[:=])\s*')
                           .replace(secrets._SECRET_VALUE, value).replace(secrets._QUOTED_VALUE, base_quoted))
                for p in secrets.BUILTIN_PATTERNS
                if isinstance(getattr(p, 'pattern', None), str) and secrets._QUOTED_ALTERNATIVES in p.pattern]
        self.assertTrue(all(secrets._QUOTED_ALTERNATIVES not in p.pattern for p in base))
        # The login pair, the assignment, the assignment with a Markdown label (#1753), setx and
        # the long flag.
        self.assertEqual(len(base), 5)

        def masked(text):
            spans, positions = [], list(range(len(text)))

            def collect(masks):
                nonlocal positions
                mapped, end = [], 0
                for start, stop, value in masks:
                    spans.append((positions[start], positions[stop - 1] + 1))
                    mapped.extend(positions[end:start])
                    mapped.extend([positions[start]] * len(value))
                    end = stop
                mapped.extend(positions[end:])
                positions = mapped

            secrets._redact_secrets(text, (), False, collect)
            return {index for start, stop in spans for index in range(start, stop)}

        plain = 'Xy7kL9amN2pQSynth3tic0123,;)]}#@:=!$%&*+-./<>?|~^'
        dialects = (  # opening, closing, atoms that put a quote or a backslash inside
            ('"', '"', ('\\"', '\\\\', '\\$', "'", '\\`')),                 # bash, double
            ("'", "'", ("'\\''", "'\"'\"'", '\\', '"', '`')),               # bash, single
            ('"', '"', ('`"', '""', '``', '\\', "'", '`$')),                # PowerShell, double
            ("'", "'", ("''", '\\', '"', '`')),                             # PowerShell, single
            ('"', '"', ('""', '^', '\\', "'")),                             # cmd
            ("'", "'", ("''", '\\', '"')),                                  # YAML, single
            ('"', '"', ('\\"', '\\\\', "'")),                               # YAML and JSON
            ('"""', '"""', ('"x', '\\"', "'", '\\\\')),                     # Python, triple
            ("'", "'", ("\\'", '"', '\\\\')),                               # Python, JS, PHP single
            ('"', '"', ('\\\\"', "'")),                  # JSON text inside a single-quoted literal
            ('', '', ('\\r', '\\R', '\\N', '\\t')))                         # unquoted, escapes
        labels = ('password=', 'PASSWORD: ', 'export DB_PASSWORD=', '$env:DB_PASSWORD = ',
                  '{"password":', '"api_key": ', 'setx API_KEY ', '--password ', 'token := ',
                  'SetEnvironmentVariable("DB_PASSWORD", ', "os.environ['SECRET_KEY'] = ", 'parola: ',
                  # Possessive Turkish labels: the value rule is the same after them.
                  'şifrem: ', 'parolası = ', 'Wi-Fi şifresi: ', '"şifreniz": ', 'PAROLAMIZ=',
                  '$sifren = ')
        suffixes = ('', '; npm start', ' # yorum', ',"user":"bob"}', '}', ')', ' && echo ok', '\n',
                    ', "Machine")', 'x', 'Tail9', '.', '", "', "'", '"', '\\n', ',', ';x"', ')y')

        def encode(text, depth):
            for _ in range(depth):
                text = json.dumps(text, ensure_ascii=False)[1:-1]
            return text

        for seed in (7, 11, 13):
            rng = random.Random(seed)
            for _ in range(700):
                opening, closing, atoms = rng.choice(dialects)
                body = ''.join(rng.choice(atoms) if rng.random() < 0.45 else
                               ''.join(rng.choice(plain) for _ in range(rng.randint(1, 5)))
                               for _ in range(rng.randint(1, 8)))
                while len(body) < 8 or not any(c.isalnum() for c in body):
                    body += rng.choice(plain)
                depth = rng.choice((0, 0, 1, 2, 3))
                pieces = [encode(piece, depth) for piece in
                          (rng.choice(labels), opening, body, closing, rng.choice(suffixes))]
                text = ''.join(pieces)
                start = len(pieces[0]) + len(pieces[1])
                secret = set(range(start, start + len(pieces[2])))
                covered = masked(text)
                before = {index for pattern in base for match in pattern.finditer(text)
                          for index in range(*match.span())}
                with self.subTest(seed=seed, text=text):
                    self.assertFalse((before & secret) - covered)
                    # The spans above are the ones redact() replaces.
                    shown = redact(text, self.state)[0]
                    self.assertEqual(shown.replace('[REDACTED]', ''), ''.join(
                        char for index, char in enumerate(text) if index not in covered))
            # Compact JSON keeps the fields after a password, raw and in the JSON form Jev scans.
            for _ in range(100):
                password = ''.join(rng.choice(plain) for _ in range(rng.randint(8, 20)))
                for text in (json.dumps({'password': password, 'user': 'bob'}, separators=(',', ':')),
                             json.dumps({'note': json.dumps({'api_key': password, 'role': 'admin'})})):
                    with self.subTest(seed=seed, text=text):
                        shown, count = redact(text, self.state)
                        self.assertEqual(count, 1)
                        self.assertNotIn(password, shown)
                        self.assertTrue('"user":"bob"' in shown or 'role' in shown)
        for text in PROSE:
            with self.subTest(text=text):
                self.assert_text(text)

    def test_hostile_shapes_stay_linear(self):
        for text in ('x://u:' + '#' * 50000 + '@', 'x://u:' + '@a' * 30000,
                     'password: "' + '\\"' * 30000, 'password:' + '\n ' * 30000,
                     '-----BEGIN PGP PRIVATE KEY BLOCK-----\n' + 'Comment: x\n' * 20000,
                     'Private-Lines: 9\n' + 'AAAA\n' * 30000,
                     'x://u:' + '/@' * 30000, 'x://u:p#q@' * 30000,
                     'password:' + '\\n\\t' * 30000, 'password:\n\n\n' * 10000,
                     'password: "a' + '"' * 30000, "password: 'a" + "'\\''" * 10000,
                     'x://a@b:' + '#' * 50000 + '@', 'x://a@b:#' + ',x=' * 30000,
                     'x://u:p@db/' + ';x=' * 30000 + '@a.b',
                     'password: "a' + '`"' * 30000, 'x://u:p' + '@a.b"' * 30000,
                     'x://u:p@a.b' + '"' * 50000 + '@',
                     'password: \\"a' + '\\"\\"' * 30000, 'password: \\"a' + '\\\\\\"' * 30000,
                     'password: \\"' + '`\\"' * 30000, "password: 'a" + "'\\\\''" * 20000,
                     ('password: \\"aaaa\\"\\"bbbbbbbb\\" ') * 20000,
                     'password: \\"\\"\\"' + 'a\\"\\"\\"' * 20000,
                     'password: "' + '""' * 50000, "password: '" + "'\"'\"'" * 20000,
                     'password: \\"' + '\\"\\"' * 50000, 'password: \\"' + '\\\\\\"' * 50000,
                     'password: "' + 'a"x' * 50000, 'password: "abcdefgh' + '\\\\' * 50000 + 'x',
                     'password: \\"abcdefgh' + '\\\\\\\\' * 30000 + 'x', 'password="' * 20000,
                     'password = """' + 'a"' * 50000, 'password=' + '"""""""a' * 20000,
                     '{"password":"ab","user":"x"}' * 10000,
                     "password = 'Xy7k" + "\\\\'," * 30000, 'API_KEY=' + '\\R' * 50000,
                     'password:' + '\\N' * 50000 + 'x1'):
            with self.subTest(text=text[:20]):
                started = time.monotonic()
                redact(text, self.state)
                self.assertLess(time.monotonic() - started, 5)


if __name__ == '__main__':
    unittest.main()
