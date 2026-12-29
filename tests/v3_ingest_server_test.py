"""Mobile capture (#288), from an HTTP request to a note on disk."""
import contextlib
from datetime import datetime, timedelta, timezone
from http.client import HTTPMessage
import io
import json
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import socket
import sqlite3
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

from v3_line_endings_test import module
from v3_package_helpers import ROOT, inherited_env, ScratchDirectory, clean_environ, isolated_env

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_ingest_server as ingest_server
from beyin_v3_sync import SyncEngine, parse
from beyin_v3_triage import _front_values
from beyin_v3_yakala_notice import find_inbox
from v3_in_process import beyin_here, fresh_runtime, install_here, run_here

TOKEN = 'k7Qw2-Zr9xLm4_Tb8nVc3-Hd6yPs'

def wait_until(done, seconds=10):
    deadline = time.monotonic() + seconds
    while not done() and time.monotonic() < deadline:
        time.sleep(0.02)
    return done()

def read_to_end(client):
    return b''.join(iter(lambda: client.recv(65536), b''))

def status_of(answer):
    return int(answer.split(b' ', 2)[1])

class IngestCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.enterContext(clean_environ())
        os.environ.pop('BEYIN_INGEST_TOKEN', None)
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def save(self, data, *now):
        return ingest_server.save_capture(self.vault, data, *now)[0]

    def shown(self, target):
        body = target.read_text(encoding='utf-8').split('---\n', 2)[2]
        return [line for line in body.splitlines() if line]

    def notes(self):
        return sorted(self.vault.rglob('*.md'))

    def serve(self, token=None):
        server = ingest_server.create_server(self.vault, host='127.0.0.1', port=0, token=token)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def request(self, server, data=None, token=None, path='/ingest', method=None, timeout=30, **headers):
        port = server if isinstance(server, int) else server.server_address[1]
        if token is not None:
            headers['Authorization'] = f'Bearer {token}'
        request = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=data, method=method,
                                         headers={name.replace('_', '-'): value for name, value in headers.items()})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.headers, error.read()

    def post(self, server, token=None, text='mobil not'):
        return self.request(server, json.dumps({'text': text}).encode(), token, Content_Type='application/json')[0]

    def connect(self, server, *headers, path='/ingest', end=True):
        client = socket.create_connection(server.server_address, timeout=10)
        self.addCleanup(client.close)
        lines = (f'POST {path} HTTP/1.1', 'Host: x', *headers, *(['', ''] if end else ['']))
        client.sendall('\r\n'.join(lines).encode('latin-1'))
        return client

    def post_in_memory(self, body, content_type='application/json'):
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

    def test_every_line_separator_stays_inside_source_and_url(self):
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

    def test_client_fields_cannot_forge_the_header(self):
        note = self.save({'title': 'Başlık\ninjected_field: true\n---\nMalicious content', 'text': 'Normal içerik',
                          'url': 'https://evil.com/a\nb: c', 'source': 'mobile\nevil: 1'})
        content = note.read_text(encoding='utf-8')
        parts = content.split('---\n')
        self.assertEqual(len(parts), 3, 'Frontmatter should not have injected separators')
        self.assertNotIn('\ninjected_field:', parts[1])
        fields, _ = parse(self.save({'text': 'capture', 'source': r'\evil: true', 'url': 'false'}).read_text(encoding='utf-8'))
        self.assertEqual((fields['source'], fields['url']), (r'\evil: true', 'false'))
        self.assertTrue(fields['untrusted'])
        self.assertEqual(parse(self.save({'url': 'https://example.com/'}).read_text(encoding='utf-8'))[0]['url'],
                         'https://example.com/')

    def test_an_installed_vault_indexes_a_capture_as_untrusted_and_keeps_it_from_context(self):
        state, env = self.root / 'state', dict(isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1')
        self.assertEqual(install_here(self.vault, state, env, repeated=False).returncode, 0)
        self.save({'text': 'INSTALLED_INGEST_CANARY', 'source': 'mobile'})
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

    def test_blank_url_source_and_null_tags_stay_clean(self):
        note = self.save({'text': 'Kısa not', 'url': '   ', 'source': '   ', 'tags': ['iş', None, '  ', 2026]})
        fields, body = parse(note.read_text(encoding='utf-8'))
        self.assertEqual(fields['source'], 'mobile-ingest')
        self.assertNotIn('url', fields)
        self.assertEqual(fields['tags'], ['iş', '2026'])
        self.assertNotIn('Kaynak:', body)
        self.assertIsNone(parse(self.save({'text': 'Not', 'tags': [None]}).read_text(encoding='utf-8'))[0].get('tags'))

        # Pasted URLs with surrounding spaces are trimmed and not duplicated when already in the body.
        deduped = self.save({'text': 'Bkz: https://example.com/a', 'url': '  https://example.com/a  ', 'source': ' iPhone '})
        fields, body = parse(deduped.read_text(encoding='utf-8'))
        self.assertEqual((fields['url'], fields['source']), ('https://example.com/a', 'iPhone'))
        self.assertNotIn('Kaynak:', body)

        # Negative control: a real URL absent from the body is kept in both header and body.
        kept = self.save({'text': 'Sadece özet', 'url': ' https://example.com/b '})
        fields, body = parse(kept.read_text(encoding='utf-8'))
        self.assertEqual(fields['url'], 'https://example.com/b')
        self.assertIn('Kaynak: https://example.com/b\n', body)

    def test_the_file_name_is_readable_and_carries_the_local_time(self):
        class IstanbulNow(datetime):  # UTC+3 whatever zone the test machine is in
            def astimezone(self, tz=None):
                return super().astimezone(tz or timezone(timedelta(hours=3)))
        now = IstanbulNow(2026, 12, 31, 21, 40, 1, tzinfo=timezone.utc)  # already the next year in Turkey
        for title, slug in (('Dağıtık Sistemlerde SQLite Kilitleri', 'dagitik-sistemlerde-sqlite-kilitleri'),
                            ('IĞDIR İLİ ığdır', 'igdir-ili-igdir')):
            target = self.save({'title': title, 'text': 'gövde'}, now)
            self.assertEqual(target.name, f'20270101-004001-{slug}.md')
        self.assertIn('\ncreated_at: 2026-12-31T21:40:01+00:00\n', target.read_text(encoding='utf-8'))

    def test_heading_and_file_name_ignore_leading_tags_without_changing_text(self):
        for text, first, slug in (
                ('#alisveris süt al', '# #alisveris süt al', 'alisveris-sut-al'),
                ('#1 öncelik: fatura', '# #1 öncelik: fatura', '1-oncelik-fatura'),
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
        self.assertEqual(self.shown(self.save('## Başlık\nmetin')), ['## Başlık', 'metin'])
        for text, expected in (('#ev süt al', ['# Market', '#ev süt al']), ('#ev\n# Süt', ['# Market', '#ev', '# Süt']),
                               ('# Süt\nal', ['# Süt', 'al'])):
            self.assertEqual(self.shown(self.save({'title': 'Market', 'text': text})), expected)
        self.assertIn('# ' + 'a' * 60, self.shown(self.save('#ev\n' + 'a' * 100)))

class RequestTest(IngestCase):
    def test_http_server_lifecycle_and_endpoints(self):
        server = self.serve('test-secret-token')
        status, _, body = self.request(server, path='/health')
        self.assertEqual((status, json.loads(body)['service'], json.loads(body)['status']),
                         (200, 'beyin-ingest-server', 'ok'))
        self.assertEqual(self.request(server, path='/000-Inbox/something.md')[0], 404)  # no vault file is served
        data = json.dumps({'text': 'İzinsiz fırlatma'}).encode()
        for token, path in [(None, '/ingest'), ('wrong-token', '/ingest'), (None, '/ingest?token=test-secret-token')]:
            self.assertEqual(self.request(server, data, token, path, Content_Type='application/json')[0], 401, path)
        self.assertEqual(self.notes(), [])
        status, _, body = self.request(server, data, 'test-secret-token', Content_Type='application/json')
        self.assertEqual((status, json.loads(body)['status']), (201, 'accepted'))
        content = (self.vault / json.loads(body)['file']).read_text(encoding='utf-8')
        self.assertIn('İzinsiz fırlatma', content)
        self.assertIn('untrusted: true', content)
        self.assertIn('source: "mobile-ingest"', content)
        status, headers, _ = self.request(server, method='OPTIONS')
        self.assertEqual((status, headers.get('Access-Control-Allow-Origin')), (204, '*'))
        oversized = b'x' * (ingest_server.MAX_PAYLOAD_BYTES + 10)
        self.assertEqual(self.post_in_memory(oversized, 'text/plain')[0], 413)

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

    #393
    def test_only_disconnects_are_silent_when_replying(self):
        handler = Mock()
        handler.wfile.write.side_effect = [ConnectionAbortedError(), OSError('write failed')]
        reply = ingest_server.IngestHandler._send_json
        reply(handler, 201, {})
        with self.assertRaisesRegex(OSError, 'write failed'):
            reply(handler, 201, {})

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
        self.assertEqual(status_of(post(b'{this is plain text', b'text/plain')), 201)
        self.assertEqual(len(self.notes()), 1)
        self.assertEqual(self.request(server, path='/health')[0], 200)

    def test_plain_text_that_also_reads_as_json_is_saved_as_written(self):
        for body in ('2026', '[1, 2, 3]', 'true', '"Hayal gücü bilgiden önemlidir"', '7' * 5000,
                     '{"mcpServers": {"örnek": {"command": "py"}}}'):
            status, answer = self.post_in_memory(body.encode(), 'text/plain; charset=utf-8')
            self.assertEqual(status, 201)
            self.assertTrue((self.vault / answer['file']).read_bytes().endswith(b'\n' + body.encode() + b'\n'))

    def test_a_json_request_without_a_saved_field_is_never_accepted_as_an_empty_note(self):
        for body in ('{"metin": "Randevu salı 14:30"}', '{}', '{"text": null, "content": "süt al"}', '{"text": " "}'):
            with self.subTest(body=body):
                status, response = self.post_in_memory(body.encode('utf-8'))
                self.assertEqual((status, response['error']), (400, 'missing_fields'))
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.post_in_memory(b'{"url":"https://example.com/a"}')[0], 201)
        _, response = self.post_in_memory(b'{"title": null, "text": "merhaba dunya"}')
        content = (self.vault / response['file']).read_text(encoding='utf-8')
        self.assertIn('# merhaba dunya', content)
        self.assertNotIn('None', content)
        self.assertNotIn('None', self.save({'title': 'Baslik', 'text': None}).read_text(encoding='utf-8'))

    def test_json_falsy_scalars_zero_and_false_are_accepted(self):
        cases = (
            (b'{"text": 0}', '# 0', '0'),
            (b'{"text": false}', '# False', 'False'),
            (b'{"title": 0}', '# 0', ''),
            (b'{"title": false}', '# False', ''),
        )
        for body, expected_heading, expected_body in cases:
            with self.subTest(body=body):
                status, response = self.post_in_memory(body)
                self.assertEqual(status, 201, response)
                content = (self.vault / response['file']).read_text(encoding='utf-8')
                self.assertIn(expected_heading, content)
                if expected_body:
                    self.assertTrue(content.endswith('\n' + expected_body + '\n'), content)
        status, response = self.post_in_memory(b'{"text": 0}', 'text/plain; charset=utf-8')
        self.assertEqual(status, 201, response)
        plain_content = (self.vault / response['file']).read_text(encoding='utf-8')
        self.assertTrue(plain_content.endswith('\n0\n'), plain_content)
        for body in (b'{"url": 0}', b'{"url": false}'):
            with self.subTest(url_body=body):
                status, response = self.post_in_memory(body)
                self.assertEqual((status, response['error']), (400, 'missing_fields'))

    def test_media_type_controls_decoding_and_fallback(self):
        for kind, expected in [('Application/JSON; charset=utf-8', 'capture'),
                               ('text/plain; profile="application/json"', '"capture"')]:
            _, response = self.post_in_memory(b'"capture"', kind)
            self.assertEqual(self.shown(self.vault / response['file'])[-1], expected)
        body = b'{"text":"capture"}'
        for error in (ValueError, RecursionError):
            with patch.object(ingest_server.json, 'loads', side_effect=error):
                status, response = self.post_in_memory(body)
                self.assertEqual((status, response['error']), (400, 'invalid_json'))
                status, response = self.post_in_memory(body, 'text/plain')
                self.assertEqual((status, self.shown(self.vault / response['file'])[-1].encode()), (201, body))

    def test_a_port_in_use_is_refused(self):
        server = self.serve()
        self.assertEqual(bool(server.socket.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR)),
                         sys.platform not in ('win32', 'cygwin'))
        with self.assertRaises(OSError):
            ingest_server.create_server(self.vault, host='127.0.0.1', port=server.server_address[1]).server_close()

CLI = ROOT / 'scripts/beyin_v3.py'
cli = module(CLI, 'v3_ingest_token_cli')

def token_args(vault, *args):
    return cli.parser(embedded=True).parse_args(['--vault', str(vault), 'ingest-server', *args])

class CommandLineTokenTest(IngestCase):
    def test_help_lists_the_connection_options(self):
        with contextlib.redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit):
            token_args(self.vault, '--help')
        for option in ('--host', '--port', '--token'):
            self.assertIn(option, output.getvalue())

    def start_cli(self, *token_args):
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
        self.assertGreaterEqual(len(token), 40)
        if os.name != 'nt':
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(token_args(self.vault, '--token-file', str(path)).token, token)
        with patch.object(ingest_server, 'IngestServer', no_bind):
            ingest_server.create_server(self.vault, host='0.0.0.0', port=8484, token=token)

    def test_new_token_notice_survives_a_file_name_that_is_not_utf8(self):
        # Only Linux reliably passes these uninterpreted bytes through argv.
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

    def test_the_command_line_token_still_works_and_warns(self):
        marker = 'ARGV-MARKER-' + secrets.token_hex(8)
        port, output = self.start_cli('--token', marker)
        self.assertEqual([self.post(port, 'not-' + marker), self.post(port, marker)], [401, 201])
        out, err = output()
        self.assertNotIn(marker, out + err)
        for stream in (out, err):
            self.assertEqual(stream.count(ingest_server.COMMAND_LINE_TOKEN_WARNING), 1)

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

    def refused(self, path, *options):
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

def no_bind(address, handler):
    # Exercise LAN policy without opening a port.
    server = Mock(server_address=address, RequestHandlerClass=handler)
    server.serve_forever.side_effect = KeyboardInterrupt
    return server

class TokenStrengthTest(IngestCase):
    PLACEHOLDERS = ('COK_GIZLI_PAROLANIZ', 'cok_gizli_parolaniz-2026-telefon-icin',
                    'COK GIZLI PAROLANIZ', 'Cok-Gizli-Parolaniz', 'ÇOK_GIZLI_PAROLANIZ',
                    # The docs show `Bearer <token>`: the bare word is no token either.
                    '<token>', 'TOKEN')
    WEAK = ('1', '0000', 'a' * 40, 'ab' * 20, 'kisa-ama-karisik-9')

    def lan_servers(self, token):
        yield lambda: ingest_server.create_server(self.vault, host='0.0.0.0', port=8484, token=token)
        with patch.dict(os.environ, {'BEYIN_INGEST_TOKEN': token}):
            yield lambda: ingest_server.create_server(self.vault, host='0.0.0.0', port=8484)

    def one_warning(self, token, loopback):
        [warning] = ingest_server.token_warnings(token, loopback=loopback)
        if len(token) >= 4:
            self.assertNotIn(token, warning)
        return warning

    def send_raw(self, server, header):
        auth = [] if header is None else ['Authorization: ' + header.decode('latin-1')]
        with self.connect(server, *auth, 'Content-Type: application/json', 'Content-Length: 21') as client:
            client.sendall(b'{"text": "ham soket"}')
            return status_of(read_to_end(client))

    def test_non_loopback_bind_refuses_placeholder_tokens(self):
        with patch.object(ingest_server, 'IngestServer', no_bind):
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
        with patch.object(ingest_server, 'IngestServer', no_bind):
            for weak in self.WEAK:
                with self.subTest(token=weak):
                    for start in self.lan_servers(weak):
                        self.assertEqual(start().RequestHandlerClass.token, weak)
                    self.assertIn('--token-file', self.one_warning(weak, loopback=False))
                    self.assertEqual(ingest_server.token_warnings(weak, loopback=True), [])

    def test_start_banner_and_stderr_carry_each_warning_once_without_the_token(self):
        token = cli.ingest_token_on_argv('kisa 0000')
        out, err = io.StringIO(), io.StringIO()
        with patch.object(ingest_server, 'IngestServer', no_bind), \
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
                with patch.object(ingest_server, 'IngestServer', no_bind):
                    for start in self.lan_servers(token):
                        start()
                server = self.serve(token)
                self.assertEqual(self.send_raw(server, b'Bearer ' + token.encode('latin-1')), 201)
                self.assertEqual(self.send_raw(server, b'Bearer x' + token.encode('latin-1')), 401)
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

def item(ident, text='A', source='knowledge/kaynak.md'):
    return dict(id=ident, source=source, text=text)

class IngestBatchTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.source = self.vault / 'knowledge/kaynak.md'
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(b'Synthetic source.\n')
        self.env = dict(isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1')
        self.args = ['--vault', str(self.vault), '--state', str(self.state), '--json', 'ingest']

    def ingest(self, payload, fails=False):
        done = run_here(CLI, self.args, self.root, self.env, payload)
        self.assertEqual(done.returncode, int(fails), done.stderr)
        if fails:
            self.assertEqual(done.stdout.strip(), b'')
        return json.loads(done.stderr if fails else done.stdout)

    def stored_ids(self):
        database = self.state / 'memory.sqlite3'
        if not database.is_file():
            return []
        with contextlib.closing(sqlite3.connect(database)) as db:
            return [row[0] for row in db.execute('SELECT id FROM records ORDER BY id')]

    def test_bad_second_item_never_commits_the_first(self):
        for second, reason in (({'id': 'invalid'}, 'ValueError'), (item('new', 'B'), 'RevisionConflict'),
                               (item('already', 'B'), 'RevisionConflict')):
            with self.subTest(second=second):
                existing = second['id'] == 'already'
                if existing:
                    self.assertEqual(self.ingest(item('already'))['id'], 'already')
                error = self.ingest([item('new'), second], fails=True)
                self.assertEqual((error['error'], error['failed_index'], error['written_ids']), (reason, 1, []))
                if reason == 'ValueError':
                    self.assertEqual(error['message'], 'record text required')
                self.assertEqual(self.stored_ids(), ['already'] if existing else [])

    def test_valid_batch_writes_every_item_in_order(self):
        result = self.ingest([item('two'), item('one')])
        self.assertEqual([row['id'] for row in result], ['two', 'one'])
        self.assertEqual(self.stored_ids(), ['one', 'two'])

    def test_source_removed_after_preflight_reports_committed_prefix(self):
        second = self.vault / 'second.md'
        second.write_bytes(b'Synthetic second source.\n')
        batch = self.root / 'batch.json'
        data = json.dumps([item('first'), item('second', source=second.name)]).encode()
        batch.write_bytes(data)
        with fresh_runtime(self.root, self.env, CLI.parent):
            cli = module(CLI, 'batch_cli')
            engine = cli.load_engine()
            write = engine.MemoryStore.ingest

            def ingest(store, record):
                result = write(store, record)
                second.unlink()
                return result

            with patch.object(cli, 'load_engine', return_value=engine), patch.object(engine.MemoryStore, 'ingest', ingest):
                error, code = cli.main([*self.args, '--file', str(batch)], return_result=True)
        self.assertEqual((code, error['error'], error['failed_index'], error['written_ids']), (1, 'ValueError', 1, ['first']))
        self.assertEqual(error['message'], 'source missing or outside vault')
        self.assertEqual(self.stored_ids(), ['first'])
        with contextlib.closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            self.assertEqual(list(db.execute('SELECT event_type,record_id FROM events')), [('ingest', 'first')])
        self.assertEqual(self.source.read_bytes(), b'Synthetic source.\n')
        self.assertEqual(batch.read_bytes(), data)
        self.assertFalse(second.exists())
        self.assertEqual(list((self.state / 'journal').glob('*')), [])


def _handler_threads():
    return [t for t in threading.enumerate() if 'process_request_thread' in t.name]


class _WinsockShutdownSocket(socket.socket):
    # Winsock sends FIN without waking a local thread blocked in recv().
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
    def slow(self, server):
        return self.connect(server, end=False)

    def upload(self, server, length):
        return self.connect(server, 'Content-Type: text/plain', f'Authorization: Bearer {TOKEN}',
                            f'Content-Length: {length}')

    @staticmethod
    def _closed_by_server(sock):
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
        try:
            return self.request(server, b'yakalama', token, timeout=3)[0]
        except OSError as error:
            return f'{type(error).__name__}: {error}'

    def test_a_drip_of_headers_or_body_is_cut_at_its_deadline(self):
        with patch.multiple(ingest_server, HEADER_DEADLINE_SECONDS=0.5, REQUEST_DEADLINE_SECONDS=1.0):
            server = self.serve(TOKEN)
            self.assertLess(self.seconds_until_closed(self.slow(server), b'X-a: b\r\n'), 5)
            self.assertLess(self.seconds_until_closed(self.upload(server, 1000), b'a'), 5)
        self.assertEqual(self.notes(), [])

    def test_a_flood_is_capped_and_a_capture_lands_during_it(self):
        flood_ports = set()
        one_address = {
            '_address_key': staticmethod(lambda address: 'lan-peer' if address[1] in flood_ports else 'phone')}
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
                    self.assertTrue(wait_until(lambda: sum(not self._closed_by_server(c) for c in flood) == cap))
                    self.assertLessEqual(len(_handler_threads()) - baseline, cap)
                    held = [client for client in flood if not self._closed_by_server(client)]
                    self.assertEqual(len(held), cap)
                    self.assertEqual(self.capture(server), 201)
                    flood_ports.clear()

    def test_same_address_reconnecting_slow_clients_do_not_block_captures(self):
        def attack(server, stop):
            while not stop.is_set():
                with contextlib.suppress(OSError), \
                        contextlib.closing(socket.create_connection(server.server_address, timeout=5)) as client:
                    client.sendall(b'POST /ingest HTTP/1.1\r\nHost: x\r\n')
                    client.settimeout(0.5)
                    while not stop.is_set():
                        try:
                            client.recv(1)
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
                    self.assertTrue(wait_until(lambda: len(server._slots) >= 8))
                    for number in range(4):
                        outcomes = []
                        while len(outcomes) < 3 and 201 not in outcomes:
                            outcomes.append(self.capture(server, token))
                        self.assertEqual(outcomes[-1], 201, f'capture {number} during the attack: {outcomes}')
                finally:
                    stop.set()
                    for thread in threads:
                        thread.join(timeout=5)

    def test_full_server_closes_oldest_slow_connection_for_a_capture(self):
        with patch.object(ingest_server, 'MAX_CONNECTIONS', 4):
            server = self.serve(TOKEN)
            slow = [self.slow(server) for _ in range(4)]
            self.assertTrue(wait_until(lambda: len(server._pending) == 4))
            self.assertFalse(any(self._closed_by_server(client) for client in slow))
            self.assertEqual(self.capture(server), 201)
            self.assertTrue(wait_until(lambda: self._closed_by_server(slow[0])),
                            'oldest slow connection was not closed')
            self.assertFalse(self._closed_by_server(slow[-1]), 'newest slow connection was closed')

    def test_connection_past_its_headers_is_not_closed_for_a_newcomer(self):
        with patch.object(ingest_server, 'MAX_CONNECTIONS', 2):
            server = self.serve(TOKEN)
            upload = self.upload(server, 11)
            slow = self.slow(server)
            self.assertEqual(self.capture(server), 201)
            self.assertTrue(wait_until(lambda: self._closed_by_server(slow)), 'slow connection kept its slot')
            self.assertFalse(self._closed_by_server(upload), 'upload in progress was closed')
            upload.sendall(b'kept upload')
            self.assertEqual(status_of(upload.recv(4096)), 201)

    def test_full_server_without_slow_connections_answers_busy(self):
        with patch.object(ingest_server, 'MAX_CONNECTIONS', 1):
            server = self.serve(TOKEN)
            upload = self.upload(server, 5)
            self.assertTrue(wait_until(lambda: server._slots and not server._pending))
            extra = socket.create_connection(server.server_address, timeout=5)
            self.addCleanup(extra.close)
            reply = read_to_end(extra)
            self.assertTrue(reply.startswith(b'HTTP/1.0 503'), reply[:60])
            self.assertIn(b'Retry-After: 5', reply)
            upload.sendall(b'hello')
            self.assertEqual(status_of(upload.recv(4096)), 201)

    def test_a_connection_whose_read_fails_unexpectedly_does_not_stop_the_server(self):
        server = self.serve(TOKEN)
        real_read = ingest_server.IngestServer._read_headers
        failed = []

        def read_headers(srv, conn):
            if not failed:
                failed.append(conn)
                raise RuntimeError('unexpected failure while reading one connection')
            return real_read(srv, conn)

        with patch.object(ingest_server.IngestServer, '_read_headers', read_headers):
            unlucky = self.slow(server)
            self.assertTrue(wait_until(lambda: failed), 'the first connection never reached the header reader')
            self.assertTrue(wait_until(lambda: self._closed_by_server(unlucky)), 'the failed connection was left open')
            self.assertEqual(self.capture(server), 201)


class RefusalDeliveryTest(IngestCase):
    def status(self, server, *headers, path='/ingest'):
        client = self.connect(server, *headers, path=path)
        try:
            status = status_of(read_to_end(client))
            client.sendall(b'x' * 15)
            client.sendall(b'x' * 15)
            return status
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
        with patch.multiple(ingest_server, REFUSED_BODY_SECONDS=60.0, READ_TIMEOUT_SECONDS=60.0):
            server = self.serve(TOKEN)
            refused = self.connect(server, 'Content-Length: 30')
            self.assertEqual(status_of(read_to_end(refused)), 401)
            self.assertEqual(len(server._slots), 1)
            refused.close()
            accepted = self.connect(server, f'Authorization: Bearer {TOKEN}', 'Content-Length: 5')
            accepted.sendall(b'selam')
            self.assertEqual(status_of(read_to_end(accepted)), 201)
            wait_until(lambda: not server._slots)
            self.assertEqual(server._slots, {})

    def test_refused_clients_that_stay_open_do_not_take_the_place_of_a_capture(self):
        limits = {'total': patch.object(ingest_server, 'MAX_CONNECTIONS', 8),
                  'per address': patch.object(ingest_server.IngestServer, '_per_address_limited',
                                              staticmethod(lambda key: True))}
        for name, limit in limits.items():
            with self.subTest(name), limit, \
                    patch.multiple(ingest_server, REFUSED_BODY_SECONDS=60.0, READ_TIMEOUT_SECONDS=60.0):
                server = self.serve(TOKEN)
                refused = [self.connect(server, 'Content-Length: 30') for _ in range(12)]
                for client in refused:
                    with contextlib.suppress(ConnectionError):
                        client.recv(4096)
                wait_until(lambda: len(server._slots) <= 4)
                client = self.connect(server, f'Authorization: Bearer {TOKEN}', 'Content-Length: 5')
                client.sendall(b'selam')
                self.assertEqual(status_of(client.recv(4096)), 201)


if __name__ == '__main__':
    unittest.main()
