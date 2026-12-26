"""Mobile / external ingest server (#288): what a capture becomes, HTTP answers, token rules, slow clients.

Synthetic tokens only.
"""
import contextlib
from datetime import datetime, timedelta, timezone
from http.client import HTTPMessage
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
import unicodedata
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_ingest_server as ingest_server
from beyin_v3_sync import SyncEngine, parse
from beyin_v3_triage import _front_values
from beyin_v3_yakala_notice import find_inbox
from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import ScratchDirectory, clean_environ, inherited_env, isolated_env

CLI = ROOT / 'scripts/beyin_v3.py'
_spec = importlib.util.spec_from_file_location('v3_ingest_token_cli', CLI)
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

TOKEN = 'k7Qw2-Zr9xLm4_Tb8nVc3-Hd6yPs'


def wait_until(done, seconds=10):
    deadline = time.monotonic() + seconds
    while not done() and time.monotonic() < deadline:
        time.sleep(0.02)
    return done()


def read_to_end(client):
    answer = b''
    while chunk := client.recv(65536):
        answer += chunk
    return answer


def status_of(answer):
    return int(answer.split(b' ', 2)[1])


class IngestCase(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-ingest-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.enterContext(clean_environ())
        os.environ.pop('BEYIN_INGEST_TOKEN', None)
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def save(self, data, *now):
        return ingest_server.save_capture(self.vault, data, *now)[0]

    def shown(self, target):
        """The note below its header, without empty lines."""
        body = target.read_text(encoding='utf-8').split('---\n', 2)[2]
        return [line for line in body.splitlines() if line]

    def notes(self):
        return sorted(self.vault.rglob('*.md'))

    def serve(self, token=None):
        server = ingest_server.create_server(self.vault, host='127.0.0.1', port=0, token=token)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(5)))
        return server

    def request(self, server, data=None, token=None, path='/ingest', method=None, **headers):
        """(status, headers, body) of one request with an ordinary HTTP client."""
        port = server if isinstance(server, int) else server.server_address[1]
        if token is not None:
            headers['Authorization'] = f'Bearer {token}'
        request = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=data, method=method,
                                         headers={name.replace('_', '-'): value for name, value in headers.items()})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.headers, error.read()

    def post(self, server, token=None, text='mobil not'):
        return self.request(server, json.dumps({'text': text}).encode(), token, Content_Type='application/json')[0]

    def connect(self, server, *headers, path='/ingest', end=True):
        """A raw client that has sent its header lines; end=False leaves the header block open."""
        client = socket.create_connection(server.server_address, timeout=10)
        self.addCleanup(client.close)
        lines = (f'POST {path} HTTP/1.1', 'Host: x', *headers, *(['', ''] if end else ['']))
        client.sendall('\r\n'.join(lines).encode('latin-1'))
        return client

    def post_in_memory(self, body, content_type='application/json'):
        """(status, answer) of the handler itself, without a socket."""
        handler = object.__new__(ingest_server.IngestHandler)
        handler.path = '/ingest'
        handler.vault = self.vault
        handler.headers = HTTPMessage()
        handler.headers['Content-Type'] = content_type
        handler.headers['Content-Length'] = str(len(body))
        handler._send_json = Mock()
        with io.BytesIO(body) as handler.rfile:
            handler.do_POST()
        handler._send_json.assert_called_once()
        return handler._send_json.call_args.args


class CaptureTest(IngestCase):
    """What save_capture writes, where, and under which name."""

    def test_save_capture_creates_inbox_markdown_with_frontmatter(self):
        target, _ = ingest_server.save_capture(self.vault, {
            'title': 'SQLite Kilitleri ve Çözümleri', 'url': 'https://example.com/sqlite-locks',
            'text': 'Windows üzerinde dosya kilitleme ve closing() kullanımı.',
            'tags': ['sqlite', 'windows', 'mimari']})
        self.assertTrue(target.resolve().is_relative_to((self.vault / '000-Inbox').resolve()))
        self.assertIn('sqlite-kilitleri-ve-cozumleri', target.name)
        content = target.read_text(encoding='utf-8')
        self.assertIn('source: "mobile-ingest"', content)
        self.assertIn('untrusted: true', content)
        self.assertIn('url: "https://example.com/sqlite-locks"', content)
        self.assertIn('Windows üzerinde dosya kilitleme', content)

    def test_an_inbox_told_by_word_receives_the_note_and_no_second_one_is_created(self):
        state = self.root / 'state'  # no saved Yakala folder
        cases = ((['📥 Gelen Kutusu'], '📥 Gelen Kutusu'), (['00_INBOX', 'Projeler'], '00_INBOX'),
                 (['📥 000-Inbox'], '📥 000-Inbox'), (['01 Inbox', 'Inbox Arşivi'], '01 Inbox'),
                 # Not certain: two inboxes, or only an archive and a hidden folder.
                 (['📥 Gelen Kutusu', '00_INBOX'], '000-Inbox'), (['Inbox Arşivi', '.inbox'], '000-Inbox'))
        for number, (folders, expected) in enumerate(cases):
            with self.subTest(folders=folders):
                vault = self.vault / str(number)
                for name in folders:
                    (vault / name).mkdir(parents=True)
                before = find_inbox(vault, state)
                target, _ = ingest_server.save_capture(vault, 'Telefondan gelen not')
                self.assertEqual(target.relative_to(vault).parts[0], expected)
                self.assertEqual({entry.name for entry in vault.iterdir()}, {*folders, expected})
                if expected in folders:  # later desktop captures keep going there too
                    self.assertEqual((before, find_inbox(vault, state)), (expected + '/Yakala', expected + '/Yakala'))

    def test_a_linked_inbox_never_receives_a_capture_and_none_is_lost(self):
        outside = self.root / 'outside'
        outside.mkdir()
        junction = patch.object(Path, 'is_symlink', lambda path: False)  # as for a junction to another disk
        for name, seen_as in (('📥 Gelen Kutusu', contextlib.nullcontext()), ('Inbox', junction), ('000-Inbox', None)):
            with self.subTest(name=name):
                self.vault = self.root / ('vault of ' + name)
                self.vault.mkdir()
                try:
                    (self.vault / name).symlink_to(outside, target_is_directory=True)
                except (OSError, NotImplementedError):
                    self.skipTest('symlinks unavailable on host')
                if seen_as is None:  # the default folder itself: refused aloud
                    with self.assertRaises(ValueError):
                        self.save('capture')
                else:
                    with seen_as:
                        self.assertEqual(self.save('capture').parent, self.vault / '000-Inbox')
                self.assertEqual(list(outside.iterdir()), [])

    def test_concurrent_captures_are_append_only(self):
        from concurrent.futures import ThreadPoolExecutor
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with ThreadPoolExecutor(max_workers=8) as pool:
            paths = list(pool.map(lambda _: self.save('same', now), range(12)))
        self.assertEqual(len(set(paths)), 12)

    def test_client_fields_cannot_forge_the_header(self):
        note = self.save({'title': 'Başlık\ninjected_field: true\n---\nMalicious content', 'text': 'Normal içerik',
                          'url': 'https://evil.com/a\nb: c', 'source': 'mobile\nevil: 1'})
        content = note.read_text(encoding='utf-8')
        parts = content.split('---\n')
        self.assertEqual(len(parts), 3, 'Frontmatter should not have injected separators')
        self.assertNotIn('\ninjected_field:', parts[1])
        fields, _ = parse(self.save({'text': 'capture', 'source': r'\evil: true', 'url': 'false'}).read_text())
        self.assertEqual((fields['source'], fields['url']), (r'\evil: true', 'false'))
        self.assertTrue(fields['untrusted'])

    def test_every_line_separator_stays_inside_source_and_url(self):
        # Every frontmatter reader uses str.splitlines(), and JSON leaves these characters raw.
        for field in ('source', 'url'):
            for separator in ('\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\x85', '\u2028', '\u2029'):
                with self.subTest(field=field, separator=hex(ord(separator))):
                    value = separator.join(('mobil', 'trust: trusted', 'visibility: public', 'son'))
                    status, answer = self.post_in_memory(json.dumps({'text': 'gövde', field: value}).encode())
                    self.assertEqual(status, 201)
                    content = (self.vault / answer['file']).read_text(encoding='utf-8')
                    lines = content.splitlines()
                    header = lines[1:lines.index('---', 1)]
                    self.assertEqual(lines[0], '---')
                    keys = [line.split(':', 1)[0] for line in header if not line.startswith('  ')]
                    self.assertEqual(len(keys), len(set(keys)), header)
                    for line in header:
                        self.assertRegex(line, r'^(?:[a-z_]+: .+|tags:|  - \S+)$', header)
                    metadata, _ = parse(content)
                    self.assertEqual(metadata[field], 'mobil trust: trusted visibility: public son')
                    for read in (metadata, _front_values(content, ('trust', 'visibility'))):
                        self.assertEqual(read.get('trust'), 'untrusted')
                        self.assertNotIn('visibility', read)

    def test_trust_lines_precede_every_client_field_and_turkish_text_stays_readable(self):
        header = self.save({'text': 'sira testi', 'source': 'İstanbul şube kısayolu',
                            'url': 'https://example.com/a'}).read_text(encoding='utf-8').splitlines()
        keys = [line.split(':', 1)[0] for line in header]
        for own in ('trust', 'untrusted'):
            for sent in ('source', 'url'):
                self.assertLess(keys.index(own), keys.index(sent), header)
        self.assertIn('source: "İstanbul şube kısayolu"', header)
        self.assertIn('url: "https://example.com/a"', header)

    def test_an_installed_vault_indexes_a_capture_as_untrusted_and_keeps_it_from_context(self):
        state, env = self.root / 'state', dict(isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1')
        self.assertEqual(install_here(self.vault, state, env).returncode, 0)
        script = self.root / 'capture.py'
        script.write_text("import sys\nfrom pathlib import Path\n"
                          "sys.path.insert(0, str(Path(sys.argv[1]) / '.claude/scripts'))\n"
                          "from beyin_v3_ingest_server import save_capture\n"
                          "save_capture(Path(sys.argv[1]), {'text': 'INSTALLED_INGEST_CANARY'})\n")
        done = run_here(script, [self.vault], self.vault, env)
        self.assertEqual(done.returncode, 0, done.stderr)
        engine = SyncEngine(self.vault, state)
        self.addCleanup(engine.store.close)
        for args in (('sync', '--json'), ('context', 'INSTALLED_INGEST_CANARY', '--json')):
            done = beyin_here(self.vault, env, *args)
            self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)['records'], [])
        [captured] = [row for row in engine.store._records() if 'INSTALLED_INGEST_CANARY' in json.dumps(row)]
        self.assertEqual(captured['trust'], 'untrusted')

    def test_tags_arrive_as_the_client_sent_them(self):
        def saved(tags):
            return parse(self.save({'text': 'gövde', 'tags': tags}).read_text(encoding='utf-8'))[0].get('tags')

        long = 'proje/' + 'müşteri-görüşmeleri/' * 3 + 'şubat'
        self.assertEqual(saved(['alışveriş', 'iş/toplantı', 'müşteri', 'İş', '#yapılacak', 'Ev işleri', long]),
                         ['alışveriş', 'iş/toplantı', 'müşteri', 'İş', 'yapılacak', 'Ev-işleri', long])
        self.assertEqual(saved(unicodedata.normalize('NFD', 'alışveriş')), ['alışveriş'])
        # Nothing but letters, digits, _, - and / reaches the header; empty parts and tags are dropped.
        self.assertEqual(saved(['a\nvisibility: public', '/iş//toplantı/', ' - ', '!!!', 'a]: {b', '\u2028x']),
                         ['a-visibility-public', 'iş/toplantı', 'a-b', 'x'])
        self.assertIsNone(saved(['!!!']))
        self.assertLessEqual(len(saved(['ş' * 5000])[0]), 100)

    def test_the_file_name_is_readable_and_carries_the_local_time(self):
        class IstanbulNow(datetime):  # UTC+3 whatever zone the test machine is in
            def astimezone(self, tz=None):
                return super().astimezone(tz or timezone(timedelta(hours=3)))
        now = IstanbulNow(2026, 12, 31, 21, 40, 1, tzinfo=timezone.utc)  # already the next year in Turkey
        for title, slug in (('Dağıtık Sistemlerde SQLite Kilitleri', 'dagitik-sistemlerde-sqlite-kilitleri'),
                            ('IĞDIR İLİ ığdır', 'igdir-ili-igdir')):
            target = self.save({'title': title, 'text': 'gövde'}, now)
            self.assertEqual(target.name, f'20270101-004001-{slug}.md')
        # The instant keeps its own offset.
        self.assertIn('\ncreated_at: 2026-12-31T21:40:01+00:00\n', target.read_text(encoding='utf-8'))

    def test_a_tag_line_is_not_a_heading(self):
        # An Obsidian tag (#alisveris) is not an ATX heading: a heading needs a space after its #.
        for text, heading in (('#alisveris süt al', '# #alisveris süt al'), ('#1 öncelik: fatura', '# #1 öncelik: fatura')):
            for data in (text, {'text': text}):
                with self.subTest(data=data):
                    self.assertEqual(self.shown(self.save(data))[:2], [heading, text])
        # A real heading still names the capture and is not repeated.
        target = self.save('## Başlık\nmetin')
        self.assertIn('-baslik', target.name)
        self.assertEqual(self.shown(target), ['## Başlık', 'metin'])

    def test_a_capture_is_named_by_its_text_not_by_the_tags_above_it(self):
        for text, first, slug in (
                ('#görev #acil\n\n# Faturayı öde\nmetin', '#görev #acil', 'faturayi-ode'),  # its own heading, once
                ('#market\nSüt, ekmek al', '# Süt, ekmek al', 'sut-ekmek-al'),
                ('#market #ev', '# #market #ev', 'market-ev')):  # only tags: there is nothing else to show
            for data in (text, {'text': text}):
                with self.subTest(data=data):
                    target = self.save(data)
                    self.assertTrue(target.read_text(encoding='utf-8').rstrip().endswith(text))
                    lines = self.shown(target)
                    self.assertEqual(lines[0], first)
                    self.assertEqual(sum(line.startswith('# ') for line in lines), 1)
                    self.assertIn('-' + slug, target.stem)
        # A title the client sends is shown above a text that opens with tags, not above a heading.
        for text, expected in (('#ev süt al', ['# Market', '#ev süt al']), ('#ev\n# Süt', ['# Market', '#ev', '# Süt']),
                               ('# Süt\nal', ['# Süt', 'al'])):
            self.assertEqual(self.shown(self.save({'title': 'Market', 'text': text})), expected)
        self.assertIn('# ' + 'a' * 60, self.shown(self.save('#ev\n' + 'a' * 100)))


class RequestTest(IngestCase):
    """Bodies, content types and answers of the HTTP endpoint."""

    def test_http_server_lifecycle_and_endpoints(self):
        server = self.serve('test-secret-token')
        status, _, body = self.request(server, path='/health')
        self.assertEqual((status, json.loads(body)['service'], json.loads(body)['status']),
                         (200, 'beyin-ingest-server', 'ok'))
        self.assertEqual(self.request(server, path='/000-Inbox/something.md')[0], 404)  # no vault file is served
        data = json.dumps({'text': 'İzinsiz fırlatma'}).encode()
        for name, token, path in (('no token', None, '/ingest'), ('wrong token', 'wrong-token', '/ingest'),
                                  ('token in the query', None, '/ingest?token=test-secret-token')):
            with self.subTest(name):
                self.assertEqual(self.request(server, data, token, path, Content_Type='application/json')[0], 401)
        self.assertEqual(self.notes(), [])
        status, _, body = self.request(server, data, 'test-secret-token', Content_Type='application/json')
        self.assertEqual((status, json.loads(body)['status']), (201, 'accepted'))
        content = (self.vault / json.loads(body)['file']).read_text(encoding='utf-8')
        self.assertIn('İzinsiz fırlatma', content)
        self.assertIn('untrusted: true', content)
        status, headers, _ = self.request(server, method='OPTIONS')
        self.assertEqual((status, headers.get('Access-Control-Allow-Origin')), (204, '*'))
        try:
            oversized = b'x' * (ingest_server.MAX_PAYLOAD_BYTES + 10)
            self.assertEqual(self.request(server, oversized, 'test-secret-token', Content_Type='text/plain')[0], 413)
        except (urllib.error.URLError, ConnectionError) as error:
            # The kernel can reset the connection before the client has read the answer.
            self.assertIsInstance(getattr(error, 'reason', error), ConnectionError)

    def test_json_response_tolerates_disconnects_at_each_write_stage(self):
        def handler(stage, error):
            handler = object.__new__(ingest_server.IngestHandler)
            handler.send_response, handler.send_header, handler.end_headers, handler.wfile = (Mock() for _ in range(4))
            write = {'headers': handler.end_headers, 'body': handler.wfile.write, 'flush': handler.wfile.flush}[stage]
            write.side_effect = error
            return handler, write
        for stage in ('headers', 'body', 'flush'):
            for error in (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                with self.subTest(stage=stage, error=error.__name__):
                    subject, write = handler(stage, error('client disconnected'))
                    subject._send_json(413, {'error': 'payload_too_large'})
                    write.assert_called_once()
        subject, _ = handler('body', OSError('unrelated I/O failure'))
        with self.assertRaisesRegex(OSError, 'unrelated I/O failure'):
            subject._send_json(200, {'status': 'ok'})

    def test_utf8_bom_is_not_part_of_the_capture(self):
        note = '{"title":"Liste","text":"süt al"}'
        for media_type, sent, heading in (('application/json', note, '# Liste'),
                                          ('text/plain', note, '# Liste'),
                                          ('text/plain', '# Toplantı notu\r\nsüt al', '# Toplantı notu'),
                                          ('text/plain', 'süt \ufeff al', '# süt \ufeff al')):
            with self.subTest(media_type=media_type, sent=sent):
                _, answer = self.post_in_memory(('\ufeff' + sent).encode('utf-8'), media_type)
                lines = self.shown(self.vault / answer['file'])
                self.assertEqual(lines[0], heading)
                self.assertIn('süt', '\n'.join(lines))
                # Only the leading mark goes; one inside the text stays (title line and body).
                self.assertEqual('\n'.join(lines).count('\ufeff'), 2 * sent.count('\ufeff'))

    def test_tokenless_loopback_refuses_browser_writes_but_accepts_native(self):
        with self.assertRaises(ValueError):  # beyond this computer a token is required
            ingest_server.create_server(self.vault, host='0.0.0.0', port=0)
        server = self.serve()
        for headers in ({'Origin': 'https://attacker.example'}, {'Origin': 'null'},
                        {'Sec_Fetch_Site': 'cross-site'}):
            with self.subTest(headers=headers):
                status, answered, _ = self.request(server, b'capture', **headers)
                self.assertEqual((status, answered.get('Access-Control-Allow-Origin')), (403, None))
        self.assertFalse((self.vault / '000-Inbox').exists())
        status, answered, _ = self.request(server, b'native capture')
        self.assertEqual((status, answered.get('Access-Control-Allow-Origin')), (201, None))

    @unittest.skipUnless(os.name == 'posix' and shutil.which('bash') and shutil.which('curl'), 'needs bash and curl')
    def test_documented_phone_recipes_save_any_text(self):
        guide = (ROOT / 'docs/v3/INGEST-SERVER.md').read_text(encoding='utf-8')
        token = 'deneme-' + 'q9Zr' * 6
        server = self.serve(token)
        recipe = re.search(r'^yakala\(\) \{$.*?^\}$', guide, re.S | re.M)[0]
        for shown, value in (('BILGISAYAR_ADRESI:8484', f'127.0.0.1:{server.server_address[1]}'), ('TOKEN', token)):
            self.assertIn(shown, recipe)
            recipe = recipe.replace(shown, value)
        for text in ('yarın ekmek al', 'Alışveriş\n\nsüt al', 'Ali "salı gel" dedi', r'C:\yeni\not.txt', '@ahmet aradı'):
            with self.subTest(text=text):
                sent = subprocess.run(['bash', '-c', recipe + '\nyakala "$1"', 'bash', text], capture_output=True, timeout=30,
                                      env={'PATH': os.environ['PATH'], 'HOME': str(self.root), 'NO_PROXY': '*'})
                answer = json.loads(sent.stdout)
                self.assertEqual(answer.get('status'), 'accepted', answer)
                self.assertIn(text, (self.vault / answer['file']).read_text(encoding='utf-8'))
        # Shared text pasted into hand-written JSON breaks at the first quote or line break in the same way.
        self.assertNotIn('"[Kestirme Girdisi]"', guide)

    def test_dropped_clients_print_no_traceback_and_leave_the_server_healthy(self):
        server = self.serve()
        errors, accepted, closed = [], [], []
        server.handle_error = lambda request, address: errors.append(address)
        process_request, shutdown_request = server.process_request, server.shutdown_request
        server.process_request = lambda request, address: (accepted.append(1), process_request(request, address))
        server.shutdown_request = lambda request: (closed.append(1), shutdown_request(request))
        # Winsock linger uses two shorts; POSIX uses two native ints.
        linger = struct.pack('hh' if sys.platform == 'win32' else 'ii', 1, 0)
        for sent in (b'POST /ingest HTTP/1.1\r\nContent-Length: 100\r\n\r\nhalf data', b'',
                     b'OPTIONS /ingest HTTP/1.1\r\n\r\n', b'GET /health HTTP/1.1\r\n\r\n'):
            client = socket.create_connection(server.server_address)
            if sent:  # otherwise closed in order, right after the connect
                client.sendall(sent)
                client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            client.close()
            time.sleep(0.05)
        self.assertEqual(self.request(server, path='/health')[0], 200)
        # A reset that lands before accept() may never reach the server (ECONNABORTED), so wait
        # for every accepted request, the /health one included, instead of a fixed count.
        wait_until(lambda: len(closed) >= len(accepted))
        self.assertEqual(len(closed), len(accepted))
        self.assertEqual(errors, [])

    def test_malformed_requests_are_refused_and_the_server_stays_up(self):
        server = self.serve()

        def exchange(payload):
            with socket.create_connection(server.server_address, timeout=5) as connection:
                connection.sendall(payload)
                connection.shutdown(socket.SHUT_WR)
                return read_to_end(connection)

        def post(body, media_type, length=None):
            return exchange(b'POST /ingest HTTP/1.1\r\nContent-Type: ' + media_type + b'\r\nContent-Length: ' +
                            (length or str(len(body)).encode()) + b'\r\n\r\n' + body)
        self.assertIn(b'400', exchange(b'\xff\xfe\xfa\r\n\r\n'))  # not even a request line
        for body, length, status, message in (
                (b'', b'not-a-number', 400, b'Invalid Content-Length'), (b'', b'-50', 400, b'Negative Content-Length'),
                (b'', b'2000000', 413, b'Payload exceeds'), (b'{"text": "incomplete', None, 400, b'Malformed JSON'),
                (b'\xff', None, 400, b'Invalid UTF-8 payload'), (b'{"text":"\\ud800"}', None, 400, b'bad_request')):
            with self.subTest(body=body, length=length):
                response = post(body, b'application/json', length)
                self.assertEqual(status_of(response), status)
                self.assertIn(message, response)
        self.assertEqual(self.notes(), [])
        # Explicit plain text remains a supported ingest format.
        self.assertEqual(status_of(post(b'{this is plain text', b'text/plain')), 201)
        self.assertEqual(len(self.notes()), 1)
        self.assertEqual(self.request(server, path='/health')[0], 200)

    def test_plain_text_that_also_reads_as_json_is_saved_as_written(self):
        # A year, a list, a quoted line or a config snippet is valid JSON, but text/plain asks for the text itself.
        for body in ('2026', '[1, 2, 3]', 'true', '"Hayal gücü bilgiden önemlidir"', '7' * 5000,
                     '{"mcpServers": {"örnek": {"command": "py"}}}'):
            with self.subTest(body=body[:30]):
                status, answer = self.post_in_memory(body.encode('utf-8'), 'text/plain; charset=utf-8')
                self.assertEqual(status, 201)
                self.assertEqual(self.shown(self.vault / answer['file'])[-1], body)
        # A JSON object with a known field keeps its fields whatever the header says.
        body = json.dumps({'title': 'Başlık', 'text': 'gövde'}).encode('utf-8')
        self.assertIn('# Başlık', self.shown(self.vault / self.post_in_memory(body, 'text/plain')[1]['file']))

    def test_a_json_request_without_a_saved_field_is_never_accepted_as_an_empty_note(self):
        for body in ('{"metin": "Randevu salı 14:30"}', '{}', '{"text": null, "content": "süt al"}', '{"text": " "}'):
            with self.subTest(body=body):
                status, response = self.post_in_memory(body.encode('utf-8'))
                self.assertEqual((status, response['error']), (400, 'missing_fields'))
        self.assertEqual(self.notes(), [])
        # One known field is enough.
        self.assertEqual(self.post_in_memory(b'{"url": "https://example.com/a"}')[0], 201)

    def test_json_null_title_and_text_are_not_saved_as_the_word_none(self):
        status, response = self.post_in_memory(b'{"title": null, "text": "merhaba dunya"}')
        self.assertEqual(status, 201)
        content = (self.vault / response['file']).read_text(encoding='utf-8')
        self.assertIn('# merhaba dunya', content)
        self.assertNotIn('None', content)
        self.assertNotIn('None', self.save({'title': 'Baslik', 'text': None}).read_text(encoding='utf-8'))

    def test_ingest_content_type_uses_media_type_only(self):
        for content_type, expected in (
            ('Application/JSON; charset=utf-8', b'capture'),
            ('text/plain; profile="application/json"', b'"capture"'),
        ):
            with self.subTest(content_type=content_type):
                status, response = self.post_in_memory(b'"capture"', content_type)
                self.assertEqual(status, 201)
                self.assertEqual((self.vault / response['file']).read_bytes().splitlines()[-1], expected)

    def test_ingest_decode_limits_follow_content_type(self):
        body = b'{"text":"capture"}'
        for error in (ValueError, RecursionError):
            with self.subTest(error=error), patch.object(ingest_server.json, 'loads', side_effect=error):
                status, response = self.post_in_memory(body, 'application/json')
                self.assertEqual(status, 400)
                self.assertEqual(response['error'], 'invalid_json')
                status, response = self.post_in_memory(body, 'text/plain')
                self.assertEqual(status, 201)
                self.assertEqual((self.vault / response['file']).read_bytes().splitlines()[-1], body)

    def test_a_port_in_use_is_refused_on_windows(self):
        server = ingest_server.create_server(self.vault, host='127.0.0.1', port=0)
        self.addCleanup(server.server_close)
        windows = os.name in ('nt', 'cygwin')
        self.assertEqual(server.allow_reuse_address, not windows)
        if windows:
            with self.assertRaises(OSError):
                ingest_server.create_server(self.vault, host='127.0.0.1', port=server.server_address[1]).server_close()


class RefusalDeliveryTest(IngestCase):
    """A refused capture gets its HTTP answer even when the body is still on its way."""

    def status(self, server, *headers, path='/ingest'):
        client = self.connect(server, *headers, path=path)
        try:
            for _ in range(2):  # a closed peer answers the first piece with a reset; the second one meets it
                time.sleep(0.1)  # long enough for the server to answer and close before the next piece
                client.sendall(b'x' * 15)
            return status_of(read_to_end(client))
        except ConnectionError as error:
            return type(error).__name__

    def test_refusals_reach_a_client_that_sends_its_body_after_the_headers(self):
        good, bad, size = f'Authorization: Bearer {TOKEN}', 'Authorization: Bearer tahmin', 'Content-Length: 30'
        cases = (('no token', (size,), '/ingest', 401),
                 ('unknown path', (good, size), '/baska', 404),
                 ('no length', (good,), '/ingest', 411),
                 ('invalid length', (good, 'Content-Length: otuz'), '/ingest', 400),
                 ('too large', (good, 'Content-Length: 2000000'), '/ingest', 413),
                 ('wrong token', (bad, size), '/ingest', 401))
        server = self.serve(TOKEN)
        for name, headers, path, expected in cases:
            with self.subTest(name):
                self.assertEqual(self.status(server, *headers, path=path), expected)
        with self.subTest('locked out'):
            self.assertEqual([self.post(server, 'tahmin') for _ in range(4)], [401] * 4)
            self.assertEqual(self.status(server, bad, size), 429)
        with self.subTest('browser page'):
            self.assertEqual(self.status(self.serve(), 'Origin: https://example.org', size), 403)
        self.assertEqual(self.notes(), [])

    def test_a_refused_client_that_keeps_sending_is_still_cut(self):
        with patch.object(ingest_server, 'REFUSED_BODY_SECONDS', 0.3):
            server = self.serve(TOKEN)
            client = self.connect(server, 'Content-Length: 1000000')
            started = time.monotonic()
            with self.assertRaises(ConnectionError):
                while time.monotonic() - started < 20:
                    client.sendall(b'x')
                    time.sleep(0.02)
            wait_until(lambda: not server._slots)
            self.assertEqual(server._slots, {})

    def test_the_answer_ends_at_once_and_only_a_refusal_lingers(self):
        # Read to the end of the stream; the 10 s client timeout is far below the server's wait.
        with patch.multiple(ingest_server, REFUSED_BODY_SECONDS=60.0, READ_TIMEOUT_SECONDS=60.0):
            server = self.serve(TOKEN)
            refused = self.connect(server, 'Content-Length: 30')
            self.assertEqual(status_of(read_to_end(refused)), 401)
            self.assertEqual(len(server._slots), 1)  # still open, waiting for the body
            refused.close()
            accepted = self.connect(server, f'Authorization: Bearer {TOKEN}', 'Content-Length: 5')
            accepted.sendall(b'selam')
            self.assertEqual(status_of(read_to_end(accepted)), 201)
            wait_until(lambda: not server._slots)
            self.assertEqual(server._slots, {})  # the client has not closed its side

    def test_refused_clients_that_stay_open_do_not_take_the_place_of_a_capture(self):
        # Any client reaches a refusal without a token; lingering ones must not fill the caps.
        limits = {'total': patch.object(ingest_server, 'MAX_CONNECTIONS', 8),
                  'per address': patch.object(ingest_server.IngestServer, '_per_address_limited',
                                              staticmethod(lambda key: True))}
        for name, limit in limits.items():
            with self.subTest(name), limit, \
                    patch.multiple(ingest_server, REFUSED_BODY_SECONDS=60.0, READ_TIMEOUT_SECONDS=60.0):
                server = self.serve(TOKEN)
                refused = [self.connect(server, 'Content-Length: 30') for _ in range(12)]
                for client in refused:  # all twelve are in and answered, so the caps below no longer move up
                    with contextlib.suppress(ConnectionError):
                        client.recv(4096)
                wait_until(lambda: len(server._slots) <= 4)
                client = self.connect(server, f'Authorization: Bearer {TOKEN}', 'Content-Length: 5')
                client.sendall(b'selam')
                self.assertEqual(status_of(client.recv(4096)), 201)


def _handler_threads():
    return [t for t in threading.enumerate() if 'process_request_thread' in t.name]


class _WinsockShutdownSocket(socket.socket):
    """shutdown() as Winsock does it for a socket another thread is reading.

    The peer still gets FIN, but SD_RECEIVE signals nothing locally, so a
    thread of this process blocked in select()/recv() on the socket sleeps on
    until its own timeout. On Linux and macOS shutdown() wakes that thread.
    """

    def shutdown(self, how):
        if how in (socket.SHUT_WR, socket.SHUT_RDWR):
            super().shutdown(socket.SHUT_WR)


def _winsock_shutdown():
    accept = ingest_server.IngestServer.get_request

    def get_request(server):
        conn, address = accept(server)
        return _WinsockShutdownSocket(conn.family, conn.type, conn.proto, fileno=conn.detach()), address

    return patch.object(ingest_server.IngestServer, 'get_request', get_request)


class SlowClientTest(IngestCase):
    """Slow or numerous clients cannot pin the server; at the cap a slow one makes room for a capture."""

    def slow(self, server):
        return self.connect(server, end=False)

    def upload(self, server, length):
        """A client with a valid token whose headers are complete and whose body is still missing."""
        return self.connect(server, 'Content-Type: text/plain', f'Authorization: Bearer {TOKEN}',
                            f'Content-Length: {length}')

    @staticmethod
    def _closed_by_server(sock):
        """True once the server closed or answered (EOF, reset or response bytes)."""
        try:
            readable, _, _ = select.select([sock], [], [], 0)
            if not readable:
                return False
            sock.recv(4096)
            return True
        except OSError:
            return True

    def seconds_until_closed(self, client, chunk):
        """Every piece arrives well inside the per-read timeout; only an absolute deadline ends it."""
        started = time.monotonic()
        while time.monotonic() - started < 8:
            try:
                if self._closed_by_server(client):
                    break
                client.sendall(chunk)
            except OSError:
                break
            time.sleep(0.1)
        return time.monotonic() - started

    def capture(self, server, token=TOKEN):
        """The status, or what went wrong, within a few seconds."""
        try:
            request = urllib.request.Request(f'http://127.0.0.1:{server.server_address[1]}/ingest', b'yakalama',
                                             {'Authorization': f'Bearer {token}'} if token else {})
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status
        except urllib.error.HTTPError as error:
            error.close()
            return error.code
        except OSError as error:
            return f'{type(error).__name__}: {error}'

    def test_a_drip_of_headers_or_body_is_cut_at_its_deadline(self):
        with patch.multiple(ingest_server, HEADER_DEADLINE_SECONDS=0.5, REQUEST_DEADLINE_SECONDS=1.0):
            server = self.serve(TOKEN)
            for name, client, chunk in (('headers, no token', self.slow(server), b'X-a: b\r\n'),
                                        ('body, valid token', self.upload(server, 1000), b'a')):
                with self.subTest(name):
                    self.assertLess(self.seconds_until_closed(client, chunk), 5)
        self.assertEqual(self.notes(), [])

    def test_a_flood_is_capped_and_a_capture_lands_during_it(self):
        # What an attacker holds must not depend on how the platform wakes a thread blocked reading a closed socket.
        # Loopback has no per-address cap: the flood's source ports are labelled one LAN peer.
        flood_ports = set()
        one_address = {
            '_address_key': staticmethod(lambda address: 'lan-peer' if address[1] in flood_ports else 'phone'),
            '_per_address_limited': staticmethod(lambda key: True)}
        cases = (('total', 16, patch.object(ingest_server, 'MAX_CONNECTIONS', 16)),
                 ('per address', ingest_server.MAX_CONNECTIONS_PER_ADDRESS,
                  patch.multiple(ingest_server.IngestServer, **one_address)))
        for name, cap, limit in cases:
            for wakes, platform in (('posix', contextlib.nullcontext()), ('winsock', _winsock_shutdown())):
                with self.subTest(name, shutdown=wakes), limit, platform:
                    server = self.serve(TOKEN)
                    baseline = len(_handler_threads())
                    flood = []
                    for _ in range(50):
                        client = socket.socket()
                        self.addCleanup(client.close)
                        client.settimeout(5)
                        client.bind(('127.0.0.1', 0))
                        flood_ports.add(client.getsockname()[1])
                        with contextlib.suppress(OSError):
                            client.connect(server.server_address)
                            client.sendall(b'POST /ingest HTTP/1.1\r\nHost: x\r\n')
                            flood.append(client)
                        time.sleep(0.005)
                    time.sleep(0.4)
                    self.assertLessEqual(len(_handler_threads()) - baseline, cap)
                    held = [client for client in flood if not self._closed_by_server(client)]
                    self.assertEqual(len(held), cap)
                    # Inside the flood's header deadline.
                    self.assertEqual(self.capture(server), 201)
                    flood_ports.clear()

    def test_same_address_reconnecting_slow_clients_do_not_block_captures(self):
        # Every local client shares 127.0.0.1: a handful of slow clients that
        # reconnect whenever they are cut must not lock out the owner's captures.
        def attack(server, stop):
            while not stop.is_set():
                with contextlib.suppress(OSError), \
                        contextlib.closing(socket.create_connection(server.server_address, timeout=5)) as client:
                    client.sendall(b'POST /ingest HTTP/1.1\r\nHost: x\r\n')
                    client.settimeout(0.5)
                    while not stop.is_set():
                        try:
                            client.recv(1)  # reply or close: reconnect
                            break
                        except socket.timeout:
                            client.sendall(b'X-a: b\r\n')

        for token in (TOKEN, None):
            with self.subTest(token=bool(token)):
                server, stop = self.serve(token), threading.Event()
                threads = [threading.Thread(target=attack, args=(server, stop), daemon=True) for _ in range(16)]
                for thread in threads:
                    thread.start()
                try:
                    time.sleep(0.6)
                    for number in range(4):
                        outcomes = []
                        while len(outcomes) < 3 and 201 not in outcomes:  # as a phone that tries again
                            outcomes.append(self.capture(server, token))
                        self.assertEqual(outcomes[-1], 201, f'capture {number} during the attack: {outcomes}')
                finally:
                    stop.set()
                    for thread in threads:
                        thread.join(timeout=5)

    def test_full_server_closes_oldest_slow_connection_for_a_capture(self):
        with patch.object(ingest_server, 'MAX_CONNECTIONS', 4):
            server = self.serve(TOKEN)
            slow = []
            for _ in range(4):
                slow.append(self.slow(server))
                time.sleep(0.05)
            time.sleep(0.2)
            self.assertFalse(any(self._closed_by_server(client) for client in slow))
            self.assertEqual(self.capture(server), 201)
            self.assertTrue(wait_until(lambda: self._closed_by_server(slow[0])),
                            'oldest slow connection was not closed')
            self.assertFalse(self._closed_by_server(slow[-1]), 'newest slow connection was closed')

    def test_connection_past_its_headers_is_not_closed_for_a_newcomer(self):
        with patch.object(ingest_server, 'MAX_CONNECTIONS', 2):
            server = self.serve(TOKEN)
            upload = self.upload(server, 11)
            time.sleep(0.3)
            slow = self.slow(server)
            time.sleep(0.3)
            # Full: the newcomer takes the slow client's slot, not the upload's.
            self.assertEqual(self.capture(server), 201)
            self.assertTrue(wait_until(lambda: self._closed_by_server(slow)), 'slow connection kept its slot')
            self.assertFalse(self._closed_by_server(upload), 'upload in progress was closed')
            upload.sendall(b'kept upload')
            self.assertEqual(status_of(upload.recv(4096)), 201)

    def test_full_server_without_slow_connections_answers_busy(self):
        with patch.object(ingest_server, 'MAX_CONNECTIONS', 1):
            server = self.serve(TOKEN)
            upload = self.upload(server, 5)
            time.sleep(0.3)
            extra = socket.create_connection(server.server_address, timeout=5)
            self.addCleanup(extra.close)  # still open while the server ends its side
            reply = read_to_end(extra)
            self.assertTrue(reply.startswith(b'HTTP/1.0 503'), reply[:60])
            self.assertIn(b'Retry-After: 5', reply)
            upload.sendall(b'hello')
            self.assertEqual(status_of(upload.recv(4096)), 201)

    def test_a_connection_whose_read_fails_unexpectedly_does_not_stop_the_server(self):
        """The serving thread reads every connection's headers; an error there ends one connection only."""
        server = self.serve(TOKEN)
        real_read = ingest_server.IngestServer._read_headers
        failed = []

        def read_headers(server, conn):
            if not failed:
                failed.append(conn)
                raise RuntimeError('unexpected failure while reading one connection')
            return real_read(server, conn)

        with patch.object(ingest_server.IngestServer, '_read_headers', read_headers):
            unlucky = self.slow(server)
            self.assertTrue(wait_until(lambda: failed), 'the first connection never reached the header reader')
            self.assertTrue(wait_until(lambda: self._closed_by_server(unlucky)), 'the failed connection was left open')
            self.assertEqual(self.capture(server), 201)


def token_args(vault, *args):
    return cli.parser(embedded=True).parse_args(['--vault', str(vault), 'ingest-server', *args])


class CommandLineTokenTest(IngestCase):
    """Safe forms keep the Bearer token off the command line."""

    def start_cli(self, *token_args):
        """(port, output) of a real server process; output() ends it and returns its stdout and stderr."""
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        logs = [self.root / 'server.out', self.root / 'server.err']
        out, err = (self.enterContext(path.open('w', encoding='utf-8')) for path in logs)
        # A redirected Windows console uses the ANSI code page; force one so every platform sees it.
        env = inherited_env(BEYIN_UPDATES_OFF='1', BEYIN_V3_NO_SPAWN='1', PYTHONIOENCODING='cp1254')
        env.pop('BEYIN_INGEST_TOKEN', None)
        process = subprocess.Popen([sys.executable, str(CLI), '--vault', str(self.vault), 'ingest-server',
                                    '--host', '127.0.0.1', '--port', str(port), *token_args],
                                   stdout=out, stderr=err, env=env, cwd=self.root)

        def output():
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=30)
            return [path.read_text(encoding='utf-8') for path in logs]
        self.addCleanup(output)
        deadline = time.monotonic() + 90
        while True:
            self.assertIsNone(process.poll(), logs[1].read_text(encoding='utf-8'))
            try:
                self.assertEqual(self.request(port, path='/health')[0], 200)
                return port, output
            except OSError:
                if time.monotonic() > deadline:
                    self.fail('server did not start')
                time.sleep(0.1)

    def test_a_new_token_file_authenticates_the_real_server_and_redirected_text_is_utf8(self):
        self.vault = self.root / 'kasa-\U0001F9E0'  # outside the code page
        path = self.root / 'anahtar-\u0130\u015f-\U0001F9E0' / 'ingest-token'
        for folder in (self.vault, path.parent):
            folder.mkdir()
        port, output = self.start_cli('--token-file', str(path))
        token = path.read_text(encoding='utf-8').strip()
        self.assertEqual([self.post(port, 'not-' + token), self.post(port, token)], [401, 201])
        self.assertEqual(len(self.notes()), 1)
        out, err = output()
        self.assertIn('İkinci Beyin Ingest', out)
        self.assertIn(f'Kasa: {self.vault}', out)
        self.assertIn(f"Yeni ingest token'i oluşturuldu: {path}", err)
        self.assertNotIn(token, out + err)

    def test_new_token_notice_survives_a_file_name_that_is_not_utf8(self):
        # Linux hands such a name to Python with lone surrogates. macOS and Windows refuse or
        # change it, so a stand-in file is opened and only the notice sees the name.
        name, stand_in = str(self.root / 'anahtar-\udcfe'), self.root / 'stand-in'
        real, raw = os.open, io.BytesIO()
        err = io.TextIOWrapper(raw, encoding='utf-8', errors='backslashreplace', write_through=True)
        with patch.object(os, 'open', lambda path, *args: real(stand_in if str(path) == name else path, *args)), \
                patch.object(sys, 'stderr', err), patch.object(sys, 'stdout', io.StringIO()):
            token = cli.ingest_token_file(name)
        notice = raw.getvalue().decode('utf-8')
        self.assertIn('anahtar-\\udcfe', notice)
        self.assertEqual(stand_in.read_text(encoding='ascii').strip(), token)
        self.assertNotIn(token, notice)

    def test_token_value_on_the_command_line_still_starts_with_a_warning(self):
        # Launch entries and scripts written for 3.25.0 pass --token <value>.
        marker = 'ARGV-MARKER-' + secrets.token_hex(8)
        port, output = self.start_cli('--token', marker)
        self.assertEqual([self.post(port, 'not-' + marker), self.post(port, marker)], [401, 201])
        out, err = output()
        self.assertNotIn(marker, out + err)
        warning = ingest_server.COMMAND_LINE_TOKEN_WARNING
        for part in ('--token-file', 'BEYIN_INGEST_TOKEN', 'surec listesinde'):
            self.assertIn(part, warning)
        self.assertEqual(err.count(warning), 1, err)
        self.assertEqual(out.count('Uyari: ' + warning), 1, out)

    def test_token_from_a_file_or_the_environment_gets_no_command_line_warning(self):
        token = '-' + secrets.token_urlsafe(32)  # URL-safe values can start with a dash
        path = self.root / 'ingest-token'
        path.write_text(token + '\n', encoding='utf-8')
        os.chmod(path, 0o600)
        self.assertEqual(ingest_server.token_warnings(token_args(self.vault, '--token-file', str(path)).token,
                                                      loopback=False), [])
        for fine in (token, None):
            self.assertEqual(ingest_server.token_warnings(fine, loopback=True), [])
        argv = token_args(self.vault, '--token=' + token)
        self.assertEqual(argv.token, token)
        self.assertEqual(ingest_server.token_warnings(argv.token, loopback=True),
                         [ingest_server.COMMAND_LINE_TOKEN_WARNING])

    def test_missing_token_file_is_created_with_a_strong_private_token(self):
        path = self.root / 'ingest-token'
        with contextlib.redirect_stderr(io.StringIO()) as notice:
            token = token_args(self.vault, '--token-file', str(path)).token
        self.assertIn(str(path), notice.getvalue())
        self.assertNotIn(token, notice.getvalue())
        self.assertEqual(path.read_text(encoding='utf-8').strip(), token)
        self.assertGreaterEqual(len(token), 40)
        if os.name != 'nt':
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        with patch.object(ingest_server, 'IngestServer', NoBind):
            ingest_server.create_server(self.vault, host='0.0.0.0', port=8484, token=token)
        self.assertEqual(token_args(self.vault, '--token-file', str(path)).token, token)

    def refused(self, path, *options):
        """What the command prints when it does not take this token file."""
        done = run_here(CLI, [*options, '--vault', self.vault, 'ingest-server', '--port', '0', '--token-file', path],
                        self.root, inherited_env())
        output = (done.stdout + done.stderr).decode('utf-8')
        self.assertEqual(done.returncode, 2, output)
        self.assertNotIn('Traceback', output)
        return output

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits; Windows uses ACLs')
    def test_token_file_readable_by_other_accounts_is_refused(self):
        token = secrets.token_urlsafe(32)
        path = self.root / 'ingest-token'
        path.write_text(token + '\n', encoding='utf-8')
        os.chmod(path, 0o644)
        output = self.refused(path)
        self.assertNotIn(token, output)
        self.assertIn('chmod 600', output)

    def test_directory_as_token_file_is_refused_without_traceback(self):
        folder = self.root / 'token-klasoru'
        folder.mkdir()
        for options in ((), ('--json',)):
            with self.subTest(options=options):
                self.assertIn('token dosyası', self.refused(folder, *options))
                self.assertEqual(list(folder.iterdir()), [])


class NoBind:
    """Stands in for the listening socket so a non-loopback check never opens a LAN port."""

    def __init__(self, address, handler):
        self.server_address = address
        self.RequestHandlerClass = handler


class TokenStrengthTest(IngestCase):
    """A token that could never authenticate or a known one on a LAN bind is refused; weak ones start with a warning."""

    PLACEHOLDERS = ('COK_GIZLI_PAROLANIZ', 'cok_gizli_parolaniz-2026-telefon-icin',
                    # Retyped rather than copied: case, separators and Turkish letters do not hide it.
                    'COK GIZLI PAROLANIZ', 'Cok-Gizli-Parolaniz', 'ÇOK_GIZLI_PAROLANIZ',
                    # The docs show `Bearer <token>`: the bare word is no token either.
                    '<token>', 'TOKEN')
    # Short or low-variety tokens start with a warning; the lockout bounds online guessing.
    WEAK = ('1', '0000', 'a' * 40, 'ab' * 20, 'kisa-ama-karisik-9')

    def lan_servers(self, token):
        """The same token given directly and through the environment, for a server the whole LAN can reach."""
        yield lambda: ingest_server.create_server(self.vault, host='0.0.0.0', port=8484, token=token)
        with patch.dict(os.environ, {'BEYIN_INGEST_TOKEN': token}):
            yield lambda: ingest_server.create_server(self.vault, host='0.0.0.0', port=8484)

    def one_warning(self, token, loopback):
        [warning] = ingest_server.token_warnings(token, loopback=loopback)
        if len(token) >= 4:
            self.assertNotIn(token, warning)
        return warning

    def send_raw(self, server, header):
        """The status for an Authorization header of the given wire bytes (None: no header)."""
        lines = [b'POST /ingest HTTP/1.1', b'Host: 127.0.0.1', b'Content-Type: application/json',
                 b'Content-Length: 21', b'Connection: close', b'', b'{"text": "ham soket"}']
        if header is not None:
            lines.insert(1, b'Authorization: ' + header)
        with socket.create_connection(server.server_address, timeout=30) as client:
            client.sendall(b'\r\n'.join(lines))
            return status_of(read_to_end(client))

    def test_non_loopback_bind_refuses_placeholder_tokens(self):
        with patch.object(ingest_server, 'IngestServer', NoBind):
            for placeholder in self.PLACEHOLDERS:
                with self.subTest(token=placeholder):
                    for start in self.lan_servers(placeholder):
                        with self.assertRaises(ValueError) as caught:
                            start()
                        self.assertIn('belgelerdeki ornek token', str(caught.exception))
                        if len(placeholder) > 5:  # 'token' is part of the message itself
                            self.assertNotIn(placeholder.lower(), str(caught.exception).lower())
                    # Loopback is reachable only from this computer.
                    ingest_server.create_server(self.vault, host='127.0.0.1', port=8484, token=placeholder)
            # The word alone is a placeholder, a token that contains it is not.
            for fine in ('token-' + secrets.token_urlsafe(24), 'Gizli-Parola-' + secrets.token_hex(12)):
                with self.subTest(fine=fine):
                    ingest_server.create_server(self.vault, host='0.0.0.0', port=8484, token=fine)
            strong = secrets.token_urlsafe(32)
            server = ingest_server.create_server(self.vault, host='0.0.0.0', port=8484, token=strong)
            self.assertEqual(server.RequestHandlerClass.token, strong)
            self.assertEqual(ingest_server.token_warnings(strong, loopback=False), [])

    def test_non_loopback_bind_starts_with_a_warning_for_weak_tokens(self):
        with patch.object(ingest_server, 'IngestServer', NoBind):
            for weak in self.WEAK:
                with self.subTest(token=weak):
                    for start in self.lan_servers(weak):
                        self.assertEqual(start().RequestHandlerClass.token, weak)
                    self.assertIn('--token-file', self.one_warning(weak, loopback=False))
                    self.assertEqual(ingest_server.token_warnings(weak, loopback=True), [])

    def test_start_banner_and_stderr_carry_each_warning_once_without_the_token(self):
        class Served(NoBind):
            def serve_forever(self):
                raise KeyboardInterrupt

            def server_close(self):
                pass

        token = cli.ingest_token_on_argv('kisa 0000')
        out, err = io.StringIO(), io.StringIO()
        with patch.object(ingest_server, 'IngestServer', Served), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            ingest_server.run_server(self.vault, host='0.0.0.0', port=8484, token=token)
        warnings = ingest_server.token_warnings(token, loopback=False)
        self.assertEqual(len(warnings), 3)
        for warning in warnings:
            self.assertEqual(err.getvalue().count(warning), 1)
            self.assertEqual(out.getvalue().count('Uyari: ' + warning), 1)
        self.assertNotIn(str(token), out.getvalue() + err.getvalue())

    def test_token_that_could_never_authenticate_is_refused_instead_of_never_matching(self):
        # A header line ends at a line break, and a letter above U+00FF has no one-byte form that
        # browsers, Python or Android clients could send.
        for never in ('GİZLİ-şifre-2026-telefon-anahtari-uzun', 'yumuşak-ğ-' + secrets.token_hex(12),
                      'satir\nsonu-' + secrets.token_hex(12), 'satir\rbasi-' + secrets.token_hex(12)):
            for given, environment in ((never, {}), (None, {'BEYIN_INGEST_TOKEN': never})):
                with self.subTest(token=given, environment=environment), patch.dict(os.environ, environment):
                    with self.assertRaises(ValueError) as caught:
                        ingest_server.create_server(self.vault, host='127.0.0.1', port=0, token=given)
                    self.assertIn('tasinamayan bir karakter', str(caught.exception))
                    self.assertIn('--token-file', str(caught.exception))
                    self.assertNotIn(never, str(caught.exception))

    def test_unusual_tokens_start_with_a_warning_and_authenticate(self):
        latin = 'Güçlü-Anahtar-Öykü-Çâîû-' + secrets.token_hex(6)  # one byte a letter, as a browser sends it
        for token, word in ((latin, 'OkHttp'), ('iki kelime ' + secrets.token_urlsafe(24), 'bosluk'),
                            ('sekme\tli-' + secrets.token_hex(12), 'kontrol karakteri'),
                            ('zil\x07-' + secrets.token_hex(12), 'kontrol karakteri'),
                            ('c1\x85-' + secrets.token_hex(12), 'kontrol karakteri')):
            with self.subTest(token=token):
                self.assertIn(word, self.one_warning(token, loopback=True))
                with patch.object(ingest_server, 'IngestServer', NoBind):
                    for start in self.lan_servers(token):
                        start()
                server = self.serve(token)
                self.assertEqual(self.send_raw(server, b'Bearer ' + token.encode('latin-1')), 201)
                self.assertEqual(self.send_raw(server, b'Bearer x' + token.encode('latin-1')), 401)
        self.assertIn('OkHttp', self.one_warning(latin, loopback=False))
        server = self.serve(latin)
        self.assertEqual(self.post(server, latin), 201)
        self.assertEqual(self.send_raw(server, b'Bearer ' + latin.encode('utf-8')), 201)  # curl, Termux
        self.assertEqual(self.post(server, latin.replace('ü', 'u')), 401)
        self.assertEqual(self.send_raw(server, b'Bearer ' + latin.encode('utf-8')[:-1]), 401)
        self.assertEqual(self.send_raw(server, None), 401)
        self.assertEqual(len(self.notes()), 7)

    def test_bearer_header_is_compared_as_wire_bytes(self):
        server, good = self.serve(TOKEN), b'Bearer ' + TOKEN.encode('ascii')
        for header, expected in ((good, 201), (good + 'ç'.encode('utf-8'), 401), (good + 'ç'.encode('latin-1'), 401)):
            self.assertEqual(self.send_raw(server, header), expected)

    def test_failed_bearer_attempts_lock_the_client_out_for_a_while(self):
        clock = [1000.0]
        with patch.object(ingest_server, '_now', lambda: clock[0]):
            server = self.serve(TOKEN)
            self.assertEqual(self.post(server), 401)  # no credential presented: not a guess
            statuses = [self.post(server, f'tahmin-{n:04d}') for n in range(12)]
            self.assertEqual(statuses[:5], [401] * 5)
            self.assertEqual(set(statuses[5:]), {429})
            self.assertEqual(self.post(server, TOKEN), 429)  # a lucky guess during the lockout is not tried
            self.assertEqual(self.notes(), [])
            clock[0] += 3600
            self.assertEqual(self.post(server, TOKEN), 201)
            self.assertEqual(self.post(server, 'tahmin-yeni'), 401)
        self.assertEqual(len(self.notes()), 1)


if __name__ == '__main__':
    unittest.main()
