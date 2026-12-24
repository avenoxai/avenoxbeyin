"""Ingest server token hardening: safe forms keep the Bearer token off the command line, a token
that could never authenticate or a known one on a LAN bind is refused, weaker setups that worked on
3.25.0 start with a warning, and failed Bearer attempts are throttled. Synthetic tokens only."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_bytecode = sys.dont_write_bytecode
sys.dont_write_bytecode = True
try:
    import beyin_v3_ingest_server as ingest_server  # noqa: E402
    _spec = importlib.util.spec_from_file_location('v3_ingest_token_cli', ROOT / 'scripts/beyin_v3.py')
    cli = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(cli)
finally:
    sys.dont_write_bytecode = _bytecode

CLI = ROOT / 'scripts/beyin_v3.py'


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def post_raw(port, header):
    """POST with the Authorization header as the given wire bytes (None: no header)."""
    body = b'{"text": "ham soket"}'
    auth = b'' if header is None else b'Authorization: ' + header + b'\r\n'
    request = (b'POST /ingest HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n' + auth +
               b'Content-Length: ' + str(len(body)).encode() + b'\r\nConnection: close\r\n\r\n' + body)
    with socket.create_connection(('127.0.0.1', port), timeout=30) as conn:
        conn.sendall(request)
        data = b''
        while chunk := conn.recv(65536):
            data += chunk
    return int(data.split(b' ', 2)[1])


def post(port, token, text='mobil not'):
    body = json.dumps({'text': text}).encode('utf-8')
    headers = {'Content-Type': 'application/json'}
    if token is not None:
        headers['Authorization'] = f'Bearer {token}'
    request = urllib.request.Request(f'http://127.0.0.1:{port}/ingest', data=body, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status
    except urllib.error.HTTPError as error:
        error.close()
        return error.code


class NoBind:
    """Stands in for the listening socket so a non-loopback check never opens a LAN port."""

    def __init__(self, address, handler):
        self.server_address = address
        self.RequestHandlerClass = handler


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-ingest-token-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.env = inherited_env(BEYIN_UPDATES_OFF='1', BEYIN_V3_NO_SPAWN='1')
        self.env.pop('BEYIN_INGEST_TOKEN', None)
        saved = os.environ.pop('BEYIN_INGEST_TOKEN', None)
        if saved is not None:
            self.addCleanup(os.environ.__setitem__, 'BEYIN_INGEST_TOKEN', saved)

    def inbox_files(self):
        inbox = self.vault / '000-Inbox'
        return sorted(inbox.iterdir()) if inbox.is_dir() else []

    def token_file(self, token, mode=0o600):
        path = self.root / 'ingest-token'
        path.write_text(token + '\n', encoding='utf-8')
        os.chmod(path, mode)
        return path


class CommandLineTokenTest(Base):
    def start_cli(self, *token_args):
        port = free_port()
        out = (self.root / 'server.out').open('w', encoding='utf-8')
        err = (self.root / 'server.err').open('w', encoding='utf-8')
        self.addCleanup(out.close)
        self.addCleanup(err.close)
        # A redirected Windows console uses the ANSI code page; force one so every platform sees it.
        env = dict(self.env, PYTHONIOENCODING='cp1254')
        proc = subprocess.Popen([sys.executable, str(CLI), '--vault', str(self.vault), 'ingest-server',
                                 '--host', '127.0.0.1', '--port', str(port), *token_args],
                                stdout=out, stderr=err, env=env, cwd=self.root)

        def stop():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=30)
        self.addCleanup(stop)
        deadline = time.monotonic() + 90
        while True:
            self.assertIsNone(proc.poll(), (self.root / 'server.err').read_text(encoding='utf-8'))
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=5) as response:
                    self.assertEqual(response.status, 200)
                break
            except OSError:
                if time.monotonic() > deadline:
                    self.fail('server did not start')
                time.sleep(0.1)
        return port, stop

    def test_redirected_banner_is_utf8_and_starts_for_a_path_outside_the_code_page(self):
        self.vault = self.root / 'kasa-\U0001F9E0'
        self.vault.mkdir()
        _, stop = self.start_cli()
        stop()
        out = (self.root / 'server.out').read_text(encoding='utf-8')
        self.assertIn('İkinci Beyin Ingest', out)
        self.assertIn(f'Kasa: {self.vault}', out)

    def test_redirected_new_token_notice_is_utf8(self):
        folder = self.root / 'anahtar-\u0130\u015f-\U0001F9E0'
        folder.mkdir()
        _, stop = self.start_cli('--token-file', str(folder / 'ingest-token'))
        stop()
        err = (self.root / 'server.err').read_text(encoding='utf-8')
        self.assertIn(f"Yeni ingest token'i olusturuldu: {folder / 'ingest-token'}", err)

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
        # Launch entries and scripts written for 3.25.0 pass --token <value>: the server must
        # still start and authenticate, and say once that the value shows in the process list.
        marker = 'ARGV-MARKER-' + secrets.token_hex(8)
        port, stop = self.start_cli('--token', marker)
        self.assertEqual(post(port, 'not-' + marker), 401)
        self.assertEqual(post(port, marker), 201)
        self.assertEqual(len(self.inbox_files()), 1)
        stop()
        out = (self.root / 'server.out').read_text(encoding='utf-8')
        err = (self.root / 'server.err').read_text(encoding='utf-8')
        self.assertNotIn(marker, out + err)
        warning = ingest_server.COMMAND_LINE_TOKEN_WARNING
        self.assertIn('--token-file', warning)
        self.assertIn('BEYIN_INGEST_TOKEN', warning)
        self.assertIn('surec listesinde', warning)
        self.assertEqual(err.count(warning), 1, err)
        self.assertEqual(out.count('Uyari: ' + warning), 1, out)

    def test_token_from_a_file_or_the_environment_gets_no_command_line_warning(self):
        # URL-safe values can start with a dash. Exercise that case on every run.
        token = "-" + secrets.token_urlsafe(32)
        path = self.token_file(token)
        args = cli.parser(embedded=True).parse_args(
            ['--vault', str(self.vault), 'ingest-server', '--token-file', str(path)])
        self.assertEqual(ingest_server.token_warnings(args.token, loopback=False), [])
        self.assertEqual(ingest_server.token_warnings(token, loopback=True), [])
        argv = cli.parser(embedded=True).parse_args(
            ['--vault', str(self.vault), 'ingest-server', '--token=' + token])
        self.assertEqual(argv.token, token)
        self.assertEqual(ingest_server.token_warnings(argv.token, loopback=True),
                         [ingest_server.COMMAND_LINE_TOKEN_WARNING])

    def test_token_file_authenticates_the_real_server(self):
        token = secrets.token_urlsafe(32)
        path = self.token_file(token)
        port = free_port()
        log = (self.root / 'server.log').open('w', encoding='utf-8')
        self.addCleanup(log.close)
        proc = subprocess.Popen([sys.executable, str(CLI), '--vault', str(self.vault), 'ingest-server',
                                 '--host', '127.0.0.1', '--port', str(port), '--token-file', str(path)],
                                stdout=log, stderr=subprocess.STDOUT, env=self.env, cwd=self.root)

        def stop():
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=30)
        self.addCleanup(stop)
        deadline = time.monotonic() + 90
        while True:
            self.assertIsNone(proc.poll(), (self.root / 'server.log').read_text(encoding='utf-8'))
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=5) as response:
                    self.assertEqual(response.status, 200)
                break
            except OSError:
                if time.monotonic() > deadline:
                    self.fail('server did not start')
                time.sleep(0.1)
        self.assertEqual(post(port, 'not-' + token), 401)
        self.assertEqual(post(port, token), 201)
        self.assertEqual(len(self.inbox_files()), 1)

    def test_missing_token_file_is_created_with_a_strong_private_token(self):
        path = self.root / 'yeni' / 'ingest-token'
        path.parent.mkdir()
        notice = io.StringIO()
        with contextlib.redirect_stderr(notice):
            args = cli.parser(embedded=True).parse_args(
                ['--vault', str(self.vault), 'ingest-server', '--token-file', str(path)])
        self.assertIn(str(path), notice.getvalue())
        self.assertNotIn(args.token, notice.getvalue())
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_text(encoding='utf-8').strip(), args.token)
        self.assertGreaterEqual(len(args.token), 40)
        if os.name != 'nt':
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        with patch.object(ingest_server, 'IngestServer', NoBind):
            ingest_server.create_server(self.vault, host='0.0.0.0', port=8484, token=args.token)
        again = cli.parser(embedded=True).parse_args(
            ['--vault', str(self.vault), 'ingest-server', '--token-file', str(path)])
        self.assertEqual(again.token, args.token)

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits; Windows uses ACLs')
    def test_token_file_readable_by_other_accounts_is_refused(self):
        token = secrets.token_urlsafe(32)
        path = self.token_file(token, mode=0o644)
        proc = subprocess.run([sys.executable, str(CLI), '--vault', str(self.vault), 'ingest-server',
                               '--port', str(free_port()), '--token-file', str(path)],
                              capture_output=True, text=True, encoding='utf-8', env=self.env, cwd=self.root,
                              timeout=90)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertNotIn(token, proc.stdout + proc.stderr)
        self.assertIn('chmod 600', proc.stderr)

    def test_directory_as_token_file_is_refused_without_traceback(self):
        folder = self.root / 'token-klasoru'
        folder.mkdir()
        for json_mode in (False, True):
            with self.subTest(json=json_mode):
                command = [sys.executable, str(CLI)] + (['--json'] if json_mode else []) + [
                    '--vault', str(self.vault), 'ingest-server', '--port', str(free_port()),
                    '--token-file', str(folder)]
                proc = subprocess.run(command, capture_output=True, text=True, encoding='utf-8',
                                      env=self.env, cwd=self.root, timeout=90)
                output = proc.stdout + proc.stderr
                self.assertEqual(proc.returncode, 2, output)
                self.assertNotIn('Traceback', output)
                self.assertIn('token dosyasi', output)
                self.assertEqual(list(folder.iterdir()), [])
                self.assertEqual(self.inbox_files(), [])


class TokenStrengthTest(Base):
    PLACEHOLDERS = ('COK_GIZLI_PAROLANIZ', 'cok_gizli_parolaniz-2026-telefon-icin',
                    # Retyped rather than copied: case, separators and Turkish letters do not hide it.
                    'COK GIZLI PAROLANIZ', 'Cok-Gizli-Parolaniz', 'ÇOK_GIZLI_PAROLANIZ',
                    # The docs show `Bearer <token>`: the bare word is no token either.
                    '<token>', 'TOKEN')
    # Short or low-variety tokens started on 3.25.0; they now start with a warning, and the
    # lockout bounds online guessing.
    WEAK = ('1', '0000', 'a' * 40, 'ab' * 20, 'kisa-ama-karisik-9')

    def test_non_loopback_bind_refuses_placeholder_tokens(self):
        with patch.object(ingest_server, 'IngestServer', NoBind):
            for placeholder in self.PLACEHOLDERS:
                with self.subTest(token=placeholder):
                    with self.assertRaises(ValueError) as caught:
                        ingest_server.create_server(self.vault, host='0.0.0.0', port=8484, token=placeholder)
                    self.assertIn('belgelerdeki ornek token', str(caught.exception))
                    if len(placeholder) > 5:  # 'token' is part of the message itself
                        self.assertNotIn(placeholder.lower(), str(caught.exception).lower())
                    # Loopback is reachable only from this computer: unchanged from 3.25.0.
                    ingest_server.create_server(self.vault, host='127.0.0.1', port=8484, token=placeholder)
                with self.subTest(env=placeholder), patch.dict(os.environ, {'BEYIN_INGEST_TOKEN': placeholder}):
                    with self.assertRaises(ValueError):
                        ingest_server.create_server(self.vault, host='0.0.0.0', port=8484)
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
                    server = ingest_server.create_server(self.vault, host='0.0.0.0', port=8484, token=weak)
                    self.assertEqual(server.RequestHandlerClass.token, weak)
                    warnings = ingest_server.token_warnings(weak, loopback=False)
                    self.assertEqual(len(warnings), 1)
                    self.assertIn('--token-file', warnings[0])
                    if len(weak) >= 4:
                        self.assertNotIn(weak, warnings[0])
                    self.assertEqual(ingest_server.token_warnings(weak, loopback=True), [])
                with self.subTest(env=weak), patch.dict(os.environ, {'BEYIN_INGEST_TOKEN': weak}):
                    server = ingest_server.create_server(self.vault, host='0.0.0.0', port=8484)
                    self.assertEqual(server.RequestHandlerClass.token, weak)

    def test_token_with_a_space_starts_with_a_warning_and_authenticates(self):
        token = 'iki kelime ' + secrets.token_urlsafe(24)
        warnings = ingest_server.token_warnings(token, loopback=True)
        self.assertEqual(len(warnings), 1)
        self.assertIn('bosluk', warnings[0])
        self.assertNotIn(token, warnings[0])
        with patch.object(ingest_server, 'IngestServer', NoBind):
            ingest_server.create_server(self.vault, host='0.0.0.0', port=8484, token=token)
        server = ingest_server.create_server(self.vault, host='127.0.0.1', port=0, token=token)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(5)))
        self.assertEqual(post(server.server_address[1], token), 201)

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
        # browsers, Python or Android clients could send: these tokens got 401 from every client on
        # 3.25.0, so refusing them at start breaks no setup that worked.
        for never in ('GİZLİ-şifre-2026-telefon-anahtari-uzun', 'yumuşak-ğ-' + secrets.token_hex(12),
                      'satir\nsonu-' + secrets.token_hex(12), 'satir\rbasi-' + secrets.token_hex(12)):
            with self.subTest(token=never):
                with self.assertRaises(ValueError) as caught:
                    ingest_server.create_server(self.vault, host='127.0.0.1', port=0, token=never)
                self.assertIn('tasinamayan bir karakter', str(caught.exception))
                self.assertIn('--token-file', str(caught.exception))
                self.assertNotIn(never, str(caught.exception))
                with patch.dict(os.environ, {'BEYIN_INGEST_TOKEN': never}):
                    with self.assertRaises(ValueError):
                        ingest_server.create_server(self.vault, host='127.0.0.1', port=0)

    def serve(self, host_token):
        server = ingest_server.create_server(self.vault, host='127.0.0.1', port=0, token=host_token)
        server.RequestHandlerClass.auth_failures = None  # many wrong tries below; the lockout has its own test
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(5)))
        return server.server_address[1]

    def test_latin1_turkish_letters_keep_working_after_an_update(self):
        # u, o, c with Turkish marks (and a, i, u with a circumflex) are Latin-1: on 3.25.0 a browser
        # fetch or a Python client sent them as one byte each and authenticated. They must still start
        # and authenticate; curl and Termux, which send UTF-8 bytes, now authenticate too.
        token = 'Güçlü-Anahtar-Öykü-Çâîû-' + secrets.token_hex(6)
        with patch.object(ingest_server, 'IngestServer', NoBind):
            ingest_server.create_server(self.vault, host='0.0.0.0', port=8484, token=token)
            with patch.dict(os.environ, {'BEYIN_INGEST_TOKEN': token}):
                ingest_server.create_server(self.vault, host='0.0.0.0', port=8484)
        for loopback in (True, False):
            warnings = ingest_server.token_warnings(token, loopback=loopback)
            self.assertEqual(len(warnings), 1, warnings)
            self.assertIn('OkHttp', warnings[0])
            self.assertNotIn(token, warnings[0])
        port = self.serve(token)
        self.assertEqual(post(port, token), 201)  # urllib: Latin-1 bytes, as a browser sends them
        self.assertEqual(post_raw(port, b'Bearer ' + token.encode('latin-1')), 201)
        self.assertEqual(post_raw(port, b'Bearer ' + token.encode('utf-8')), 201)  # curl, Termux
        self.assertEqual(post(port, token.replace('ü', 'u')), 401)
        self.assertEqual(post_raw(port, b'Bearer ' + token.encode('utf-8')[:-1]), 401)
        self.assertEqual(post_raw(port, None), 401)
        self.assertEqual(len(self.inbox_files()), 3)

    def test_control_character_token_starts_with_a_warning_and_authenticates(self):
        # A tab or another control character (not a line break) reached the server on 3.25.0 from
        # a raw or Python client and authenticated.
        for token in ('sekme\tli-' + secrets.token_hex(12), 'zil\x07-' + secrets.token_hex(12),
                      'c1\x85-' + secrets.token_hex(12)):
            with self.subTest(token=token):
                warnings = ingest_server.token_warnings(token, loopback=True)
                self.assertEqual(len(warnings), 1, warnings)
                self.assertIn('kontrol karakteri', warnings[0])
                self.assertNotIn(token, warnings[0])
                port = self.serve(token)
                self.assertEqual(post_raw(port, b'Bearer ' + token.encode('latin-1')), 201)
                self.assertEqual(post_raw(port, b'Bearer x' + token.encode('latin-1')), 401)


class ThrottleTest(Base):
    def serve(self, token):
        server = ingest_server.create_server(self.vault, host='127.0.0.1', port=0, token=token)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(5)))
        return server.server_address[1]

    def test_failed_bearer_attempts_lock_the_client_out_for_a_while(self):
        token = secrets.token_urlsafe(32)
        clock = [1000.0]
        with patch.object(ingest_server, '_now', lambda: clock[0]):
            port = self.serve(token)
            self.assertEqual(post(port, None), 401)  # no credential presented: not a guess
            statuses = [post(port, f'tahmin-{n:04d}') for n in range(12)]
            self.assertEqual(statuses[:5], [401] * 5)
            self.assertEqual(set(statuses[5:]), {429})
            self.assertEqual(post(port, token), 429)  # a lucky guess during the lockout is not tried
            self.assertEqual(self.inbox_files(), [])
            clock[0] += 3600
            self.assertEqual(post(port, token), 201)
            self.assertEqual(post(port, 'tahmin-yeni'), 401)
        self.assertEqual(len(self.inbox_files()), 1)

    def test_bearer_header_is_compared_as_wire_bytes(self):
        token = secrets.token_urlsafe(32)
        port = self.serve(token)
        body = b'{"text": "ham soket"}'
        for header, expected in ((b'Bearer ' + token.encode('ascii'), b' 201 '),
                                 (b'Bearer ' + token.encode('ascii') + 'ç'.encode('utf-8'), b' 401 '),
                                 (b'Bearer ' + token.encode('ascii') + 'ç'.encode('latin-1'), b' 401 ')):
            request = (b'POST /ingest HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n'
                       b'Authorization: ' + header + b'\r\nContent-Length: ' + str(len(body)).encode() +
                       b'\r\nConnection: close\r\n\r\n' + body)
            with socket.create_connection(('127.0.0.1', port), timeout=30) as conn:
                conn.sendall(request)
                data = b''
                while chunk := conn.recv(65536):
                    data += chunk
            self.assertIn(expected, data.split(b'\r\n', 1)[0])


if __name__ == '__main__':
    unittest.main()
