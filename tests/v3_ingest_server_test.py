"""Unit tests for mobile / external ingest server (Issue #288 Item 4)."""
from datetime import datetime, timedelta, timezone
from http.client import HTTPMessage
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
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
from v3_package_helpers import ScratchDirectory, inherited_env, install, run_python


class IngestServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-ingest-')
        self.addCleanup(self.tmp.cleanup)
        self.vault = (Path(self.tmp.name) / 'vault').resolve()
        self.vault.mkdir()

    def test_save_capture_creates_inbox_markdown_with_frontmatter(self):
        payload = {
            "title": "SQLite Kilitleri ve Çözümleri",
            "url": "https://example.com/sqlite-locks",
            "text": "Windows üzerinde dosya kilitleme ve closing() kullanımı.",
            "tags": ["sqlite", "windows", "mimari"]
        }
        target, nbytes = ingest_server.save_capture(self.vault, payload)
        self.assertTrue(target.is_file())
        self.assertTrue(target.resolve().is_relative_to((self.vault / "000-Inbox").resolve()))
        self.assertIn("sqlite-kilitleri-ve-cozumleri", target.name)

        content = target.read_text(encoding="utf-8")
        self.assertIn('source: "mobile-ingest"', content)
        self.assertIn("untrusted: true", content)
        self.assertIn('url: "https://example.com/sqlite-locks"', content)
        self.assertIn("Windows üzerinde dosya kilitleme", content)

    def test_capture_file_name_carries_the_local_day_across_new_year(self):
        class Istanbul(datetime):  # UTC+3 whatever zone the test machine is in
            def astimezone(self, tz=None):
                return super().astimezone(tz or timezone(timedelta(hours=3)))

        target, _ = ingest_server.save_capture(self.vault, "Yeni yil notu", Istanbul(2026, 12, 31, 22, tzinfo=timezone.utc))
        self.assertEqual(target.name, "20270101-010000-yeni-yil-notu.md")
        self.assertIn("created_at: 2026-12-31T22:00:00+00:00", target.read_text(encoding="utf-8"))

    def test_save_capture_resolves_existing_custom_inbox(self):
        custom_inbox = (self.vault / "📥 000-Inbox").resolve()
        custom_inbox.mkdir()
        target, _ = ingest_server.save_capture(self.vault, "Özel gelen kutusu testi")
        self.assertTrue(target.resolve().is_relative_to(custom_inbox))

    def test_an_inbox_told_by_word_receives_the_note_and_no_second_one_is_created(self):
        from beyin_v3_yakala_notice import find_inbox
        state = Path(self.tmp.name) / 'state'  # no saved Yakala folder
        cases = ((['📥 Gelen Kutusu'], '📥 Gelen Kutusu'), (['00_INBOX', 'Projeler'], '00_INBOX'),
                 (['01 Inbox', 'Inbox Arşivi'], '01 Inbox'),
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

    def test_yaml_frontmatter_sanitization_prevents_injection(self):
        malicious = {
            "title": "Başlık\ninjected_field: true\n---\nMalicious content",
            "url": "https://evil.com/a\nb: c",
            "source": "mobile\nevil: 1",
            "text": "Normal içerik"
        }
        target, _ = ingest_server.save_capture(self.vault, malicious)
        content = target.read_text(encoding="utf-8")
        # Ensure frontmatter only has one closing ---
        parts = content.split("---\n")
        self.assertEqual(len(parts), 3, "Frontmatter should not have injected separators")
        self.assertNotIn("\ninjected_field:", parts[1])

    def test_http_server_lifecycle_and_endpoints(self):
        server = ingest_server.create_server(self.vault, host="127.0.0.1", port=0, token="test-secret-token")
        port = server.server_address[1]
        base_url = f"http://127.0.0.1:{port}"

        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()

        def cleanup_server():
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.addCleanup(cleanup_server)

        # 1. GET /health -> 200 OK
        req = urllib.request.Request(f"{base_url}/health")
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode('utf-8'))
            self.assertEqual(data.get("service"), "beyin-ingest-server")
            self.assertEqual(data.get("status"), "ok")

        # 2. GET /vault-file -> 404 (strictly rejected, zero data leakage)
        try:
            with urllib.request.urlopen(f"{base_url}/000-Inbox/something.md"):
                self.fail("Expected 404")
        except urllib.error.HTTPError as err:
            self.assertEqual(err.code, 404)
            err.close()

        # 3. POST /ingest without auth -> 401 Unauthorized
        post_data = json.dumps({"text": "İzinsiz fırlatma"}).encode("utf-8")
        req_unauth = urllib.request.Request(f"{base_url}/ingest", data=post_data,
                                           headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req_unauth):
                self.fail("Expected 401")
        except urllib.error.HTTPError as err:
            self.assertEqual(err.code, 401)
            err.close()

        # 4. POST /ingest with wrong token -> 401 Unauthorized
        req_wrong = urllib.request.Request(f"{base_url}/ingest", data=post_data,
                                          headers={"Content-Type": "application/json",
                                                   "Authorization": "Bearer wrong-token"})
        try:
            with urllib.request.urlopen(req_wrong):
                self.fail("Expected 401")
        except urllib.error.HTTPError as err:
            self.assertEqual(err.code, 401)
            err.close()

        # 5. POST /ingest with valid Bearer token -> 201 Created
        req_valid = urllib.request.Request(f"{base_url}/ingest", data=post_data,
                                          headers={"Content-Type": "application/json",
                                                   "Authorization": "Bearer test-secret-token"})
        with urllib.request.urlopen(req_valid) as resp:
            self.assertEqual(resp.status, 201)
            result = json.loads(resp.read().decode('utf-8'))
            self.assertEqual(result.get("status"), "accepted")
            file_path = self.vault / result["file"]
            self.assertTrue(file_path.is_file())
            content = file_path.read_text(encoding="utf-8")
            self.assertIn("İzinsiz fırlatma", content)
            self.assertIn("untrusted: true", content)

        # 6. Query strings cannot carry credentials
        req_query = urllib.request.Request(f"{base_url}/ingest?token=test-secret-token", data=post_data,
                                           headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(req_query)
        self.assertEqual(error.exception.code, 401)
        error.exception.close()

        # 7. OPTIONS /ingest -> 204 No Content with CORS
        req_options = urllib.request.Request(f"{base_url}/ingest", method="OPTIONS")
        with urllib.request.urlopen(req_options) as resp:
            self.assertEqual(resp.status, 204)
            self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "*")

        # 8. Payload too large -> 413
        oversized = b"x" * (ingest_server.MAX_PAYLOAD_BYTES + 10)
        req_oversized = urllib.request.Request(f"{base_url}/ingest", data=oversized,
                                               headers={"Content-Type": "text/plain",
                                                        "Authorization": "Bearer test-secret-token"})
        try:
            with urllib.request.urlopen(req_oversized):
                self.fail("Expected 413 Payload Too Large")
        except urllib.error.HTTPError as err:
            self.assertEqual(err.code, 413)
            err.close()
        except (urllib.error.URLError, ConnectionError) as err:
            # If underlying TCP socket was reset by kernel before response body was read
            reason = getattr(err, "reason", err)
            self.assertIsInstance(reason, ConnectionError)

    def test_json_response_tolerates_disconnects_at_each_write_stage(self):
        for stage in ('headers', 'body', 'flush'):
            for error in (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                with self.subTest(stage=stage, error=error.__name__):
                    handler = object.__new__(ingest_server.IngestHandler)
                    handler.send_response = Mock()
                    handler.send_header = Mock()
                    handler.end_headers = Mock()
                    handler.wfile = Mock()
                    write = {'headers': handler.end_headers, 'body': handler.wfile.write,
                             'flush': handler.wfile.flush}[stage]
                    write.side_effect = error('client disconnected')
                    handler._send_json(413, {'error': 'payload_too_large'})
                    write.assert_called_once()

    def test_json_response_does_not_hide_unrelated_io_errors(self):
        handler = object.__new__(ingest_server.IngestHandler)
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.wfile = Mock()
        handler.wfile.write.side_effect = OSError('unrelated I/O failure')
        with self.assertRaisesRegex(OSError, 'unrelated I/O failure'):
            handler._send_json(200, {'status': 'ok'})

    def test_utf8_bom_is_not_part_of_the_capture(self):
        server = ingest_server.create_server(self.vault, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_address[1]}/ingest'
        note = '{"title":"Liste","text":"süt al"}'
        for media_type, sent, heading in (('application/json', note, '# Liste'),
                                          ('text/plain', note, '# Liste'),
                                          ('text/plain', '# Toplantı notu\r\nsüt al', '# Toplantı notu'),
                                          ('text/plain', 'süt \ufeff al', '# süt \ufeff al')):
            with self.subTest(media_type=media_type, sent=sent):
                request = urllib.request.Request(url, data=('\ufeff' + sent).encode('utf-8'),
                                                 headers={'Content-Type': media_type})
                with urllib.request.urlopen(request, timeout=10) as response:
                    saved = (self.vault / json.load(response)['file']).read_text(encoding='utf-8')
                body = saved.split('---\n', 2)[2].strip()
                self.assertEqual(body.splitlines()[0], heading)
                self.assertIn('süt', body)
                # Only the leading mark goes; one inside the text stays (title line and body).
                self.assertEqual(body.count('\ufeff'), 2 * sent.count('\ufeff'))

    def test_symlink_default_inbox_cannot_create_external_file(self):
        outside = Path(self.tmp.name) / 'outside'
        outside.mkdir()
        try:
            (self.vault / '000-Inbox').symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable on host')
        with self.assertRaises(ValueError):
            ingest_server.save_capture(self.vault, 'capture')
        self.assertEqual(list(outside.iterdir()), [])

    def test_inbox_junction_to_another_disk_does_not_lose_the_capture(self):
        outside = Path(self.tmp.name) / 'outside'
        outside.mkdir()
        try:
            (self.vault / 'Inbox').symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable on host')
        with patch.object(Path, 'is_symlink', lambda path: False):  # as for a junction
            target, _ = ingest_server.save_capture(self.vault, 'capture')
        self.assertEqual(target.parent, self.vault / '000-Inbox')
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_linked_folder_named_like_an_inbox_is_not_used(self):
        outside = Path(self.tmp.name) / 'outside'
        outside.mkdir()
        try:
            (self.vault / '📥 Gelen Kutusu').symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        target, _ = ingest_server.save_capture(self.vault, 'Telefondan gelen not')
        self.assertEqual(target.parent, self.vault / '000-Inbox')
        self.assertEqual(list(outside.iterdir()), [])

    def test_concurrent_captures_are_append_only(self):
        from concurrent.futures import ThreadPoolExecutor
        from datetime import datetime, timezone
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with ThreadPoolExecutor(max_workers=8) as pool:
            paths = list(pool.map(lambda _: ingest_server.save_capture(self.vault, 'same', now)[0], range(12)))
        self.assertEqual(len(set(paths)), 12)

    def test_non_loopback_requires_auth_and_scalars_are_strings(self):
        with self.assertRaises(ValueError):
            ingest_server.create_server(self.vault, host='0.0.0.0', port=0)
        from beyin_v3_sync import parse
        target, _ = ingest_server.save_capture(self.vault, {'text': 'capture', 'source': r'\evil: true', 'url': 'false'})
        fields, _ = parse(target.read_text())
        self.assertEqual(fields['source'], r'\evil: true')
        self.assertEqual(fields['url'], 'false')
        self.assertTrue(fields['untrusted'])
        from beyin_v3_sync import SyncEngine
        engine = SyncEngine(self.vault, Path(self.tmp.name) / 'state')
        engine.sync()
        with engine.store._connect() as db:
            rows = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records')]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['trust'], 'untrusted')

    def test_installed_capture_trust_is_enforced_by_real_index(self):
        state = Path(self.tmp.name) / 'installed-state'
        env = inherited_env(BEYIN_UPDATES_OFF='1', BEYIN_V3_NO_SPAWN='1')
        result = install(self.vault, state, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        script = Path(self.tmp.name) / 'capture.py'
        script.write_text("import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(sys.argv[1]) / '.claude/scripts'))\nfrom beyin_v3_ingest_server import save_capture\nsave_capture(Path(sys.argv[1]), {'text': 'INSTALLED_INGEST_CANARY'})\n")
        result = run_python(script, [self.vault], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = run_python(self.vault / 'beyin.py', ['sync', '--json'], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(state / 'memory.sqlite3')) as db:
            rows = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records')]
        captured = [row for row in rows if 'INSTALLED_INGEST_CANARY' in json.dumps(row)]
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]['trust'], 'untrusted')
        result = run_python(self.vault / 'beyin.py', ['context', 'INSTALLED_INGEST_CANARY', '--json'], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['records'], [])

    def test_tokenless_loopback_refuses_browser_writes_but_accepts_native(self):
        server = ingest_server.create_server(self.vault, port=0)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(2)))
        url = f'http://127.0.0.1:{server.server_address[1]}/ingest'
        for headers in ({'Origin': 'https://attacker.example'}, {'Origin': 'null'},
                        {'Sec-Fetch-Site': 'cross-site'}):
            request = urllib.request.Request(url, data=b'capture', headers=headers)
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request)
            self.assertEqual(caught.exception.code, 403)
            self.assertIsNone(caught.exception.headers.get('Access-Control-Allow-Origin'))
            caught.exception.close()
        self.assertFalse((self.vault / '000-Inbox').exists())
        with urllib.request.urlopen(urllib.request.Request(url, data=b'native capture')) as response:
            self.assertEqual(response.status, 201)
            self.assertIsNone(response.headers.get('Access-Control-Allow-Origin'))

    def test_cli_ingest_server_help(self):
        import subprocess
        proc = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                               'ingest-server', '--help'], capture_output=True, text=True, check=True, env=inherited_env(), timeout=60)
        self.assertIn("--host", proc.stdout)
        self.assertIn("--port", proc.stdout)
        self.assertIn("--token", proc.stdout)

    @unittest.skipUnless(os.name == 'posix' and shutil.which('bash') and shutil.which('curl'), 'needs bash and curl')
    def test_documented_phone_recipes_save_any_text(self):
        guide = (ROOT / 'docs/v3/INGEST-SERVER.md').read_text(encoding='utf-8')
        token = 'deneme-' + 'q9Zr' * 6
        server = ingest_server.create_server(self.vault, port=0, token=token)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        recipe = re.search(r'^yakala\(\) \{$.*?^\}$', guide, re.S | re.M)[0]
        for shown, value in (('BILGISAYAR_ADRESI:8484', f'127.0.0.1:{server.server_address[1]}'), ('TOKEN', token)):
            self.assertIn(shown, recipe)
            recipe = recipe.replace(shown, value)
        for text in ('yarın ekmek al', 'Alışveriş\n\nsüt al', 'Ali "salı gel" dedi', r'C:\yeni\not.txt', '@ahmet aradı'):
            with self.subTest(text=text):
                sent = subprocess.run(['bash', '-c', recipe + '\nyakala "$1"', 'bash', text], capture_output=True, timeout=30,
                                      env={'PATH': os.environ['PATH'], 'HOME': self.tmp.name, 'NO_PROXY': '*'})
                answer = json.loads(sent.stdout)
                self.assertEqual(answer.get('status'), 'accepted', answer)
                self.assertIn(text, (self.vault / answer['file']).read_text(encoding='utf-8'))
        # Shared text pasted into hand-written JSON breaks at the first quote or line break in the same way.
        self.assertNotIn('"[Kestirme Girdisi]"', guide)

    def test_stress_http_socket_resilience(self):
        import socket
        import struct
        import threading
        import time
        server = ingest_server.create_server(self.vault, port=0)
        port = server.server_address[1]
        # The server already survived a dropped client before #393; what changed is that the
        # drop no longer reaches handle_error, which prints a traceback for every request.
        errors, accepted, closed = [], [], []
        server.handle_error = lambda request, address: errors.append(address)
        process_request = server.process_request
        server.process_request = lambda request, address: (accepted.append(1), process_request(request, address))
        shutdown_request = server.shutdown_request
        server.shutdown_request = lambda request: (closed.append(1), shutdown_request(request))
        t = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        t.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), t.join(2)))

        # Winsock linger uses two shorts; POSIX uses two native ints.
        linger = struct.pack('hh' if sys.platform == 'win32' else 'ii', 1, 0)

        # 1. Connection reset during read
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.connect(("127.0.0.1", port))
        s.sendall(b"POST /ingest HTTP/1.1\r\nContent-Length: 100\r\n\r\n")
        s.sendall(b"half data")
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
        s.close()
        time.sleep(0.05)

        # 2. Connection closed immediately after connect
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.connect(("127.0.0.1", port))
        s.close()
        time.sleep(0.05)

        # 3. Connection reset during OPTIONS
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.connect(("127.0.0.1", port))
        s.sendall(b"OPTIONS /ingest HTTP/1.1\r\n\r\n")
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
        s.close()
        time.sleep(0.05)

        # 4. Connection reset during GET
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.connect(("127.0.0.1", port))
        s.sendall(b"GET /health HTTP/1.1\r\n\r\n")
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
        s.close()
        time.sleep(0.05)

        # 5. Server remains healthy and accepts new normal requests
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health") as resp:
            self.assertEqual(resp.status, 200)
        # A reset that lands before accept() may never reach the server (ECONNABORTED), so wait
        # for every accepted request, the /health one included, instead of a fixed count.
        deadline = time.monotonic() + 10
        while len(closed) < len(accepted) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(closed), len(accepted))
        self.assertEqual(errors, [])

    def test_invalid_unicode_json_returns_400_and_server_remains_healthy(self):
        server = ingest_server.create_server(self.vault, port=0)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(2)))
        base = f'http://127.0.0.1:{server.server_address[1]}'
        request = urllib.request.Request(base + '/ingest', data=b'{"text":"\\ud800"}',
                                         headers={'Content-Type': 'application/json'})
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request)
        error = raised.exception
        try:
            self.assertEqual(error.code, 400)
            self.assertEqual(json.loads(error.read())['error'], 'bad_request')
        finally:
            error.close()
        self.assertEqual(list(self.vault.rglob('*.md')), [])
        with urllib.request.urlopen(base + '/health') as response:
            self.assertEqual(response.status, 200)

    def test_allow_reuse_address_is_enabled(self):
        server = ingest_server.create_server(self.vault, port=0)
        try:
            self.assertEqual(server.allow_reuse_address, os.name not in ("nt", "cygwin"))
        finally:
            server.server_close()

    def test_daemon_survives_bad_request_unicode(self):
        import socket
        import threading
        server = ingest_server.create_server(self.vault, port=0)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        t.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), t.join(2)))

        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.connect(("127.0.0.1", port))
        # Send raw invalid bytes at the HTTP request boundary to trigger unhandled exceptions
        s.sendall(b"\xff\xfe\xfa\r\n\r\n")
        try:
            s.recv(1024)
        except OSError:
            pass
        finally:
            s.close()
        
        # Server must still be responsive
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health") as resp:
            self.assertEqual(resp.status, 200)



    def raw_http_client(self):
        import socket
        server = ingest_server.create_server(self.vault, port=0)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(2)))

        def exchange(payload):
            with socket.create_connection(('127.0.0.1', server.server_address[1]), timeout=5) as connection:
                connection.sendall(payload)
                connection.shutdown(socket.SHUT_WR)
                response = bytearray()
                while True:
                    chunk = connection.recv(4096)
                    if not chunk:
                        return bytes(response)
                    response.extend(chunk)
        return exchange

    def test_malformed_utf8_request_line_returns_400(self):
        # BaseHTTPRequestHandler decodes request lines as Latin-1. Its syntax
        # validation already rejects these bytes; no UnicodeError catch is needed.
        response = self.raw_http_client()(b'\xff\xfe\xfa\r\n\r\n')
        self.assertIn(b'400', response)
        self.assertFalse(any(self.vault.rglob('*.md')))

    def test_malformed_requests_and_content_length_resilience(self):
        exchange = self.raw_http_client()
        for length, status, message in ((b'not-a-number', b'400', b'Invalid Content-Length'),
                                        (b'-50', b'400', b'Negative Content-Length'),
                                        (b'2000000', b'413', b'Payload exceeds')):
            with self.subTest(length=length):
                response = exchange(b'POST /ingest HTTP/1.1\r\nContent-Length: ' + length + b'\r\n\r\n')
                self.assertIn(status, response.split(b'\r\n')[0])
                self.assertIn(message, response)
        for payload, message in ((b'{"text": "incomplete', b'Malformed JSON'),
                                 (b'\xff', b'Invalid UTF-8 payload')):
            with self.subTest(payload=payload):
                response = exchange(b'POST /ingest HTTP/1.1\r\nContent-Type: application/json\r\n'
                                    b'Content-Length: ' + str(len(payload)).encode() + b'\r\n\r\n' + payload)
                self.assertIn(b'400', response.split(b'\r\n')[0])
                self.assertIn(message, response)
        self.assertFalse(any(self.vault.rglob('*.md')))
        # Explicit plain text remains a supported ingest format.
        payload = b'{this is plain text'
        response = exchange(b'POST /ingest HTTP/1.1\r\nContent-Type: text/plain\r\n'
                            b'Content-Length: ' + str(len(payload)).encode() + b'\r\n\r\n' + payload)
        self.assertIn(b'201', response.split(b'\r\n')[0])
        self.assertEqual(len(list(self.vault.rglob('*.md'))), 1)

    def test_tags_arrive_as_the_client_sent_them(self):
        from beyin_v3_sync import parse

        def saved(tags):
            target, _ = ingest_server.save_capture(self.vault, {'text': 'gövde', 'tags': tags})
            return parse(target.read_text(encoding='utf-8'))[0].get('tags')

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
        from datetime import datetime, timedelta, timezone
        # 40 minutes past midnight in Turkey, still the old year in UTC.
        class IstanbulNow(datetime):
            def astimezone(self, tz=None):
                return super().astimezone(tz or timezone(timedelta(hours=3)))
        now = IstanbulNow(2026, 12, 31, 21, 40, 1, tzinfo=timezone.utc)
        target, _ = ingest_server.save_capture(self.vault, {'title': 'Dağıtık Sistemlerde SQLite Kilitleri',
                                                            'text': 'gövde'}, now)
        self.assertEqual(target.name, '20270101-004001-dagitik-sistemlerde-sqlite-kilitleri.md')
        # The instant keeps its own offset.
        self.assertIn('\ncreated_at: 2026-12-31T21:40:01+00:00\n', target.read_text(encoding='utf-8'))
        target, _ = ingest_server.save_capture(self.vault, {'title': 'IĞDIR İLİ ığdır', 'text': 'gövde'}, now)
        self.assertEqual(target.name, '20270101-004001-igdir-ili-igdir.md')

    def test_a_tag_line_is_not_a_heading(self):
        # An Obsidian tag (#alisveris) is not an ATX heading: a heading needs a space after its #.
        for text, heading in (('#alisveris süt al', '# #alisveris süt al'), ('#1 öncelik: fatura', '# #1 öncelik: fatura')):
            with self.subTest(text=text):
                target, _ = ingest_server.save_capture(self.vault, text)
                body = target.read_text(encoding='utf-8').split('---\n', 2)[2]
                self.assertEqual([line for line in body.splitlines() if line][:2], [heading, text])
                target, _ = ingest_server.save_capture(self.vault, {'text': text})
                body = target.read_text(encoding='utf-8').split('---\n', 2)[2]
                self.assertEqual([line for line in body.splitlines() if line][:2], [heading, text])
        # A real heading still names the capture and is not repeated.
        target, _ = ingest_server.save_capture(self.vault, '## Başlık\nmetin')
        self.assertIn('-baslik', target.name)
        body = target.read_text(encoding='utf-8').split('---\n', 2)[2]
        self.assertEqual([line for line in body.splitlines() if line], ['## Başlık', 'metin'])

    def test_a_capture_is_named_by_its_text_not_by_the_tags_above_it(self):
        for text, first, slug in (
                ('#görev #acil\n\n# Faturayı öde\nmetin', '#görev #acil', 'faturayi-ode'),  # its own heading, once
                ('#market\nSüt, ekmek al', '# Süt, ekmek al', 'sut-ekmek-al'),
                ('#market #ev', '# #market #ev', 'market-ev')):  # only tags: there is nothing else to show
            for data in (text, {'text': text}):
                with self.subTest(data=data):
                    target, _ = ingest_server.save_capture(self.vault, data)
                    body = target.read_text(encoding='utf-8').split('---\n', 2)[2].strip()
                    self.assertEqual(body.splitlines()[0], first)
                    self.assertTrue(body.endswith(text))
                    self.assertEqual(sum(line.startswith('# ') for line in body.splitlines()), 1)
                    self.assertIn('-' + slug, target.stem)
        # A title the client sends is shown above a text that opens with tags.
        for text in ('#ev süt al', '#ev\n# Süt'):
            target, _ = ingest_server.save_capture(self.vault, {'title': 'Market', 'text': text})
            body = target.read_text(encoding='utf-8').split('---\n', 2)[2]
            self.assertEqual(body.strip().split('\n\n', 1), ['# Market', text])
        target, _ = ingest_server.save_capture(self.vault, {'title': 'Market', 'text': '# Süt\nal'})
        self.assertEqual(target.read_text(encoding='utf-8').split('---\n', 2)[2].strip(), '# Süt\nal')
        target, _ = ingest_server.save_capture(self.vault, '#ev\n' + 'a' * 100)
        self.assertIn('\n# ' + 'a' * 60 + '\n', target.read_text(encoding='utf-8'))

    def test_plain_text_that_also_reads_as_json_is_saved_as_written(self):
        server = ingest_server.create_server(self.vault, port=0)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(2)))
        url = f'http://127.0.0.1:{server.server_address[1]}/ingest'
        # A year, a list or a quoted line is valid JSON, but text/plain asks for the text itself.
        for body in ('2026', '[1, 2, 3]', 'true', '"Hayal gücü bilgiden önemlidir"'):
            with self.subTest(body=body):
                request = urllib.request.Request(url, data=body.encode('utf-8'),
                                                 headers={'Content-Type': 'text/plain; charset=utf-8'})
                with urllib.request.urlopen(request) as response:
                    self.assertEqual(response.status, 201)
                    saved = self.vault / json.loads(response.read().decode('utf-8'))['file']
                self.assertEqual(saved.read_text(encoding='utf-8').rstrip().splitlines()[-1], body)
        # A JSON object keeps its fields whatever the header says, as before.
        request = urllib.request.Request(url, data=json.dumps({'title': 'Başlık', 'text': 'gövde'}).encode('utf-8'),
                                         headers={'Content-Type': 'text/plain'})
        with urllib.request.urlopen(request) as response:
            saved = self.vault / json.loads(response.read().decode('utf-8'))['file']
        self.assertIn('# Başlık', saved.read_text(encoding='utf-8'))

    def post_in_memory(self, body, content_type):
        handler = object.__new__(ingest_server.IngestHandler)
        handler.path = '/ingest'
        handler.vault = self.vault
        handler.headers = HTTPMessage()
        handler.headers['Content-Type'] = content_type
        handler.headers['Content-Length'] = str(len(body))
        handler._send_json = Mock()
        with BytesIO(body) as handler.rfile:
            handler.do_POST()

        handler._send_json.assert_called_once()
        return handler._send_json.call_args.args

    def test_long_plain_text_number_is_saved_without_json_conversion(self):
        body = b'7' * 5000
        status, response = self.post_in_memory(body, 'text/plain')
        self.assertEqual(status, 201)
        self.assertTrue((self.vault / response['file']).read_bytes().endswith(body + b'\n'))

    def test_an_object_without_a_saved_field_is_never_accepted_as_an_empty_note(self):
        # Plain text that happens to be a JSON object (a shared config snippet) is kept as written.
        body = '{"mcpServers": {"örnek": {"command": "py"}}}'.encode('utf-8')
        status, response = self.post_in_memory(body, 'text/plain; charset=utf-8')
        self.assertEqual(status, 201)
        self.assertEqual((self.vault / response['file']).read_bytes().splitlines()[-1], body)
        # A JSON request with a wrong key hears about it instead of an "accepted" for nothing.
        before = sorted(self.vault.rglob('*.md'))
        for body in ('{"metin": "Randevu salı 14:30"}', '{}', '{"text": null, "content": "süt al"}', '{"text": " "}'):
            with self.subTest(body=body):
                status, response = self.post_in_memory(body.encode('utf-8'), 'application/json')
                self.assertEqual((status, response['error']), (400, 'missing_fields'))
        self.assertEqual(sorted(self.vault.rglob('*.md')), before)
        # One known field is enough.
        status, _ = self.post_in_memory(b'{"url": "https://example.com/a"}', 'application/json')
        self.assertEqual(status, 201)

    def test_json_null_title_and_text_are_not_saved_as_the_word_none(self):
        status, response = self.post_in_memory(b'{"title": null, "text": "merhaba dunya"}', 'application/json')
        self.assertEqual(status, 201)
        content = (self.vault / response['file']).read_text(encoding="utf-8")
        self.assertIn("# merhaba dunya", content)
        self.assertNotIn("None", content)
        target, _ = ingest_server.save_capture(self.vault, {"title": "Baslik", "text": None})
        self.assertNotIn("None", target.read_text(encoding="utf-8"))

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

    def test_windows_port_binding_collision_fails(self):
        server1 = ingest_server.create_server(self.vault, host="127.0.0.1", port=0)
        port = server1.server_address[1]
        try:
            self.assertEqual(server1.allow_reuse_address, os.name not in ("nt", "cygwin"))
            if os.name in ("nt", "cygwin"):
                with self.assertRaises(OSError):
                    server2 = ingest_server.create_server(self.vault, host="127.0.0.1", port=port)
                    server2.server_close()
        finally:
            server1.server_close()


if __name__ == '__main__':
    unittest.main()
