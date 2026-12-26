"""The local servers themselves: the web view (beyin_v3_web), the usage panel (extras/kullanim-paneli) and the
HTTP base they share with the capture server.

- `web ac` / `panel.py ac` open the browser on a private 0600 redirect file under the state
  folder, never on `?token=` (a launcher's argv is readable by other local users on Linux).
- A running record is believed only when its listener proves it holds the record's token. A record
  whose writer is gone, or whose port now belongs to another program, is stale: no bearer token is
  sent to that listener and its answers never reach the browser.
- A live server that resets a status probe (a full listen backlog on macOS) is busy, not dead.
- A server left behind by an update or rollback is not running: its proof probe stops it, so
  `web ac` starts the new code instead of opening a page that shuts down on its first request.
- Reading a request (request line, headers, body) has one absolute deadline and happens beside other
  requests. The work itself still runs one request at a time, and closing lets running work finish.
"""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import errno
import http.client
import http.cookiejar
from http.server import BaseHTTPRequestHandler
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import select
import socket
import socketserver
import struct
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
import urllib.parse
import urllib.request
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / 'extras/kullanim-paneli'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beyin_v3_ingest_server as ingest  # noqa: E402
import beyin_v3_web as web  # noqa: E402
from local_server import HTTPServer  # noqa: E402
import panel  # noqa: E402
import usage  # noqa: E402
from v3_package_helpers import ScratchDirectory, clean_environ, inherited_env, install, isolated_env  # noqa: E402

CLI = web.load_cli()
NAVIGATION = {'Sec-Fetch-Mode': 'navigate', 'Sec-Fetch-Dest': 'document'}


def request(port, method, path, headers=None, body=None, timeout=15):
    with contextlib.closing(http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)) as connection:
        sent = {'Host': f'127.0.0.1:{port}'}
        sent.update(headers or {})
        if method == 'POST':
            sent.setdefault('Content-Length', str(len(body or b'')))
        connection.request(method, path, body=body, headers=sent)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()


def wait_for(predicate, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError('timed out')


@contextlib.contextmanager
def taken_port():
    """A port that another program holds; it accepts and never answers."""
    with contextlib.closing(socket.socket()) as taken:
        taken.bind(('127.0.0.1', 0))
        taken.listen(8)
        yield taken.getsockname()[1]


def dead_pid():
    child = subprocess.run([sys.executable, '-c', 'import os; print(os.getpid())'], capture_output=True,
                           text=True, check=True, env=inherited_env())
    return int(child.stdout)


class Impostor:
    """Another program on a recorded port: answers 200 and a token to everything."""

    def __init__(self):
        seen = self.seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self):
                seen.append((self.command, self.path, self.headers.get('Authorization')))
                if self.command == 'POST':
                    self.rfile.read(int(self.headers.get('Content-Length') or 0))
                body = json.dumps({'token': 'IMPOSTOR-CHOSEN', 'kanit': 'IMPOSTOR', 'durum': 'tamam'}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = reply

        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(10)

    def bearers(self):
        return [auth for _, _, auth in self.seen if auth]


class Resetter:
    """A listener that takes each connection and resets it, as macOS does when a backlog is full."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.stopped = False
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        linger = struct.pack('hh' if os.name == 'nt' else 'ii', 1, 0)
        while not self.stopped:
            try:
                connection, _ = self.sock.accept()
            except OSError:
                return
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            connection.close()

    def close(self):
        self.stopped = True
        with contextlib.suppress(OSError):  # wake accept(): on Linux closing its socket does not
            socket.create_connection(('127.0.0.1', self.port), timeout=5).close()
        self.thread.join(10)
        self.sock.close()


class Base(unittest.TestCase):
    def setUp(self):
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        temp = ScratchDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()

    def command(self, module, *argv):
        """`beyin.py web ...` or `panel.py ...` for this vault, in this thread."""
        if module is web:
            return web.main(list(argv), vault=self.vault, state=self.state, cli=CLI)
        return panel.main([*argv, '--vault', str(self.vault), '--state', str(self.state),
                           '--projects-dir', str(self.root / 'projects')])

    def serve(self, *argv, module=web, json_output=True):
        """Start a server in a thread and wait until it is announced and recorded: its record, the
        thread, what it printed and the opened browser."""
        output = io.StringIO()
        argv = (['--json'] if json_output else []) + ['ac', *argv]
        with patch.object(module.webbrowser, 'open') as opened, patch('sys.stdout', output):
            thread = threading.Thread(target=self.command, args=(module, *argv), daemon=True)
            thread.start()
            self.addCleanup(thread.join, 20)
            self.addCleanup(lambda: module.read_running(self.state) and module.stop(self.state))
            # The record is written before the first line is printed.
            wait_for(lambda: output.getvalue().endswith('\n') and module.read_running(self.state)
                     and (opened.called or '--no-browser' in argv))
        if '--no-browser' in argv:
            opened.assert_not_called()
        return module.read_running(self.state), thread, output.getvalue(), opened

    def call(self, *argv):
        """The exit code and JSON answers of a command that opens no browser."""
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch.object(web.webbrowser, 'open') as opened:
            code = self.command(web, '--json', *argv)
        opened.assert_not_called()
        return code, [json.loads(line) for line in output.getvalue().splitlines() if line.strip()]

    def record(self, port, pid, module=web, folder='web'):
        data = {'schema': 1, 'port': port, 'pid': pid, 'token': 'STALE-BEARER', 'read_only': False, 'started_at': 1}
        (self.state / folder).mkdir(exist_ok=True)
        (self.state / folder / module.RUNNING).write_text(json.dumps(data), encoding='utf-8')
        return data

    def stop_and_wait(self, thread):
        self.assertEqual(web.stop(self.state)['durum'], 'durduruldu')
        thread.join(30)
        self.assertFalse(thread.is_alive())
        self.assertIsNone(web.read_running(self.state))


class WebLifecycleTest(Base):
    def test_start_status_stop_and_stale_record(self):
        self.assertEqual(self.call('durum'), (0, [{'durum': 'calismiyor', 'eski_kayit': False}]))
        running, thread, output, _ = self.serve('--no-browser')
        self.assertTrue(web.alive(running))
        reopened = web.launch_url(running)
        self.assertNotIn(running['token'], reopened)
        self.assertTrue(reopened.startswith(f"http://127.0.0.1:{running['port']}/?token="))
        if os.name != 'nt':
            self.assertEqual((self.state / 'web' / web.RUNNING).stat().st_mode & 0o777, 0o600)
        self.assertEqual(web.status(self.state)['durum'], 'calisiyor')
        self.assertNotIn('token', json.dumps(web.status(self.state)))
        self.stop_and_wait(thread)
        started = json.loads(output.splitlines()[0])
        self.assertEqual(started['durum'], 'basladi')
        self.assertTrue(started['adres'].startswith('http://127.0.0.1:'))
        # A record left by a killed server is stale: status says so, stop clears it.
        (self.state / 'web' / web.RUNNING).write_text(json.dumps({'port': 1, 'token': 'x'}), encoding='utf-8')
        self.assertEqual(web.status(self.state), {'durum': 'calismiyor', 'eski_kayit': True})
        self.assertEqual(web.stop(self.state), {'durum': 'calismiyor', 'eski_kayit_temizlendi': True})
        self.assertIsNone(web.read_running(self.state))

    def test_a_running_record_with_a_bom_is_read(self):
        record = {'port': 41234, 'token': 'tok-ornek', 'read_only': True}
        (self.state / 'web').mkdir()
        (self.state / 'web' / web.RUNNING).write_bytes(b'\xef\xbb\xbf' + json.dumps(record).encode('utf-8'))
        self.assertEqual(web.read_running(self.state), record)

    def test_a_busy_server_is_not_read_as_dead(self):
        for answer in ({'return_value': (503, b'')}, {'side_effect': TimeoutError}):
            with patch.object(web, '_request', **answer), patch.object(web, '_owner_alive', return_value=True):
                self.assertEqual(web.server_state({'pid': 1, 'token': 'test'}), 'busy')

    def test_stop_keeps_the_record_while_a_server_turns_busy_during_shutdown(self):
        running, serving, _, _ = self.serve('--no-browser')
        done, held, working = threading.Event(), [], threading.Event()
        stop_handled, stop_asked = threading.Event(), threading.Event()
        serve_get, serve_post, serve_stop_soon = web.Handler.do_GET, web.Handler.do_POST, web.WebServer.stop_soon

        def long_get(handler):
            if handler.path == '/uzun-is':
                working.set()
                done.wait(30)
            return serve_get(handler)

        def noted_post(handler):
            try:
                return serve_post(handler)
            finally:
                if handler.path.split('?')[0] == '/api/kapat':
                    stop_handled.set()

        def noted_stop_soon(server):
            stop_asked.set()
            return serve_stop_soon(server)
        for target, name, replacement in ((web.Handler, 'do_GET', long_get), (web.Handler, 'do_POST', noted_post),
                                          (web.WebServer, 'stop_soon', noted_stop_soon)):
            noted = patch.object(target, name, replacement)
            noted.start()
            self.addCleanup(noted.stop)
        self.addCleanup(done.set)
        original, request_once = web.server_state, web._request

        def answer_then_turn_busy(record):
            # The first probe answers; a request whose work runs long starts before the stop request
            # arrives, and the server stays inside it.
            result = original(record)
            if not held:
                held.append(socket.create_connection(('127.0.0.1', running['port'])))
                held[0].sendall(f"GET /uzun-is HTTP/1.1\r\nHost: 127.0.0.1:{running['port']}\r\n\r\n".encode())
                self.assertTrue(working.wait(10))
            return result

        def impatient(*args, **options):  # nothing answers while the long request runs
            return request_once(*args, **dict(options, timeout=0.5 if held else 2.0))
        fast_clock = SimpleNamespace(monotonic=lambda: time.monotonic() * 4, sleep=time.sleep, time=time.time)
        try:
            with patch.object(web, 'server_state', answer_then_turn_busy), patch.object(web, '_request', impatient), \
                    patch.object(web, 'time', fast_clock):
                stopped = web.stop(self.state)
            self.assertNotEqual(stopped['durum'], 'durduruldu')
            self.assertEqual(web.read_running(self.state), running)
        finally:
            done.set()
            if held:
                held[0].close()
        # The stop request that timed out was read in full and waits its turn, so it runs once the
        # long request ends. Let it settle first: a second stop while the server closes would probe
        # a half-closed server and could read it as busy or already gone.
        self.assertTrue(stop_handled.wait(15), 'the stop request that timed out never reached the server')
        if not stop_asked.is_set():
            # Its answer could not be written, so the server stays up; the kept record lets a
            # later stop find and stop it.
            self.assertEqual(web.stop(self.state)['durum'], 'durduruldu')
        serving.join(timeout=20)
        self.assertFalse(serving.is_alive())
        self.assertIsNone(web.read_running(self.state))

    def test_read_only_request_never_opens_a_running_write_enabled_server(self):
        running, _, output, _ = self.serve('--no-browser')
        self.assertFalse(running['read_only'])
        code, lines = self.call('ac', '--read-only')
        self.assertEqual((code, [line['durum'] for line in lines]), (1, ['hata']))
        self.assertNotIn('adres', lines[0])
        self.assertEqual(web.read_running(self.state), running)
        # The refusal issued no new launch link: the first one still opens the page once.
        first = json.loads(output.splitlines()[0])['adres']
        self.assertEqual(request(running['port'], 'GET', first[first.index('/?token='):])[0], 303)
        # The same mode still reopens the running server.
        code, lines = self.call('ac', '--no-browser')
        self.assertEqual((code, lines[0]['durum'], lines[0]['salt_okunur']), (0, 'zaten_calisiyor', False))

    def test_rejects_bad_port_and_state_inside_vault(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.command(web, 'ac', '--port', '80')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = web.main(['--json', 'ac', '--no-browser'], vault=self.vault, state=self.vault / 'state', cli=CLI)
        self.assertEqual((code, json.loads(output.getvalue())['durum']), (1, 'hata'))
        self.assertFalse((self.vault / 'state').exists())

    def test_a_legacy_windows_code_page_never_fails_the_command(self):
        # A piped or redirected Windows stdout writes cp1252 (no ı or ş); agent shells always pipe.
        def legacy(*argv, newline=None):
            buffer = io.BytesIO()
            stream = io.TextIOWrapper(buffer, encoding='cp1252', errors='strict', newline=newline)
            with patch('sys.stdout', stream):
                try:
                    code = self.command(web, *argv)
                except SystemExit as exc:
                    code = exc.code
                stream.flush()
            return code, buffer.getvalue()

        # Check the native default plus both line endings on every platform. Encoding
        # fallback must preserve the stream's newline policy, not force POSIX bytes.
        for newline in (None, '\n', '\r\n'):
            with self.subTest(newline=newline):
                code, output = legacy('durum', newline=newline)
                self.assertEqual((code, output.decode('cp1252')),
                                 (0, 'Web görünümü çal??m?yor.' + (newline or os.linesep)))
        code, output = legacy('--help')
        self.assertEqual(code, 0)
        self.assertIn('?ste?e ba?l? yerel web görünümü', output.decode('cp1252'))
        # A Turkish error in JSON mode stays ASCII, so it decodes the same under any code page.
        with taken_port() as port:
            code, output = legacy('--json', 'ac', '--no-browser', '--port', str(port))
        self.assertEqual(code, 1)
        self.assertTrue(output.isascii())
        self.assertEqual(json.loads(output), {'durum': 'hata', 'mesaj': f'Port kullanılamıyor: {port}'})
        self.assertIsNone(web.read_running(self.state))

    def test_a_start_that_cannot_announce_itself_leaves_no_listener_or_record(self):
        class ClosedPipe(io.TextIOBase):
            def write(self, text):
                raise BrokenPipeError(32, 'Broken pipe')

        bound, original = [], web.bind

        def capture(*args, **kwargs):
            bound.append(original(*args, **kwargs))
            return bound[-1]

        with patch.object(web, 'bind', capture), patch('sys.stdout', ClosedPipe()), \
                patch.object(web.webbrowser, 'open') as opened:
            with self.assertRaises(BrokenPipeError):
                self.command(web, 'ac', '--no-browser')
        opened.assert_not_called()
        self.assertEqual(len(bound), 1)
        self.assertEqual(bound[0].socket.fileno(), -1)  # the port is released
        self.assertIsNone(web.read_running(self.state))
        self.assertEqual(web.status(self.state), {'durum': 'calismiyor', 'eski_kayit': False})


class LaunchTokenTest(Base):
    def follow_launch_file(self, opened, folder, port):
        """What a browser does with the file the CLI opened: load it, follow its refresh."""
        self.assertTrue(opened.startswith('file:'), opened)
        self.assertNotIn('token=', opened)
        path = Path(urllib.request.url2pathname(urllib.parse.urlsplit(opened).path))
        self.assertEqual(path.parent, folder)
        if os.name != 'nt':
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        page = path.read_text(encoding='utf-8')
        target = re.search(r'http-equiv="refresh" content="0;url=([^"]+)"', page).group(1).replace('&amp;', '&')
        split = urllib.parse.urlsplit(target)
        self.assertEqual((split.hostname, split.port, split.path), ('127.0.0.1', port, '/'))
        # A page loaded from file:// navigates cross-site; only that one navigation is accepted.
        status, _, _ = request(port, 'GET', '/?' + split.query, {'Sec-Fetch-Site': 'cross-site'})
        self.assertEqual(status, 403)
        status, headers, body = request(port, 'GET', '/?' + split.query, {'Sec-Fetch-Site': 'cross-site', **NAVIGATION})
        self.assertEqual(status, 200)
        cookie = headers['Set-Cookie']
        self.assertIn('SameSite=Strict', cookie)
        # The next hop starts from the server's own page, so the Strict cookie goes with it.
        hop = re.search(rb'http-equiv="refresh" content="0;url=([^"]+)"', body).group(1).decode()
        self.assertRegex(hop, r'^/s/[A-Za-z0-9_-]{16,}/$')
        self.assertIn('Path=' + hop, cookie)
        status, _, page = request(port, 'GET', hop, {'Cookie': cookie.split(';')[0], 'Sec-Fetch-Site': 'same-origin',
                                                     **NAVIGATION})
        self.assertEqual(status, 200)
        self.assertFalse(path.exists())  # redeemed: the file is gone
        status, _, _ = request(port, 'GET', '/?' + split.query, {'Sec-Fetch-Site': 'cross-site', **NAVIGATION})
        self.assertEqual(status, 401)  # single use
        status, _, _ = request(port, 'GET', '/', {'Sec-Fetch-Site': 'cross-site', **NAVIGATION})
        self.assertEqual(status, 403)  # no other cross-site page load
        return page

    def test_the_browser_gets_a_private_redirect_file_never_the_token(self):
        for module, folder, marker in ((web, 'web', b'beyin-csrf'), (panel, 'kullanim-paneli', b'panel-csrf')):
            with self.subTest(module=module.__name__):
                running, thread, output, opened = self.serve(module=module)
                started = json.loads(output.splitlines()[0])
                token = urllib.parse.parse_qs(urllib.parse.urlsplit(started['adres']).query)['token'][0]
                (url,), _ = opened.call_args
                self.assertNotIn(token, url)
                page = Path(urllib.request.url2pathname(urllib.parse.urlsplit(url).path)).read_text('utf-8')
                self.assertIn(token, page)
                self.assertIn(marker, self.follow_launch_file(url, self.state / folder, running['port']))
                if module is web:  # reopening a running server mints a new link and hands it over the same way
                    stream = io.StringIO()
                    with patch.object(web.webbrowser, 'open') as reopened, contextlib.redirect_stdout(stream):
                        code = self.command(web, '--json', 'ac')
                    self.assertEqual((code, json.loads(stream.getvalue())['durum']), (0, 'zaten_calisiyor'))
                    (url,), _ = reopened.call_args
                    self.follow_launch_file(url, self.state / folder, running['port'])
                self.assertEqual(module.stop(self.state)['durum'], 'durduruldu')
                self.assertEqual(list((self.state / folder).glob('ac-*.html')), [])

    @unittest.skipIf(os.name == 'nt', 'Windows does not show another user the command line; '
                                      'the in-process test covers the redirect file there')
    def test_a_launcher_command_line_never_carries_the_token(self):
        # The stdlib starts $BROWSER (as xdg-open, gio or a browser) with the address in argv.
        record = self.root / 'argv.json'
        launcher = self.root / 'launcher.py'
        launcher.write_text(f'#!{sys.executable}\nimport json, sys\n'
                            f'open({str(record)!r}, "w").write(json.dumps(sys.argv[1:]))\n', encoding='utf-8')
        launcher.chmod(0o700)
        env = inherited_env(HOME=str(self.root / 'home'), BROWSER=str(launcher), BEYIN_V3_NO_SPAWN='1',
                            BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1', PYTHONDONTWRITEBYTECODE='1')
        server = subprocess.Popen([sys.executable, str(SCRIPTS / 'beyin_v3_web.py'), '--vault', str(self.vault),
                                   '--state', str(self.state), 'ac'], env=env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            wait_for(record.exists)
            argv = wait_for(lambda: record.read_text(encoding='utf-8') and json.loads(record.read_text('utf-8')))
            self.assertNotIn('token=', ' '.join(argv))
            running = web.read_running(self.state)
            self.follow_launch_file(argv[-1], self.state / 'web', running['port'])
            self.assertEqual(web.stop(self.state)['durum'], 'durduruldu')
            server.wait(30)
        finally:
            if server.poll() is None:
                server.kill()
                server.wait(10)

    def test_linux_names_the_manual_path_for_a_browser_that_cannot_read_the_file(self):
        # A snap browser (Ubuntu's default) reads no hidden folder under $HOME, and the state folder is
        # ~/.local/state on Linux.
        for linux in (True, False):
            for module in (web, panel):
                with self.subTest(linux=linux, module=module.__name__), patch.object(module, 'LINUX', linux):
                    texts = [self.serve(module=module, json_output=False)[2]]
                    self.assertNotIn('token=', texts[0])
                    if module is web:  # reopening a running view hands over a file the same way
                        reopen = io.StringIO()
                        with patch.object(web.webbrowser, 'open') as opened, contextlib.redirect_stdout(reopen):
                            self.command(web, 'ac')
                        opened.assert_called_once()
                        texts.append(reopen.getvalue())
                    for text in texts:
                        self.assertEqual('--no-browser --json' in text, linux, text)
                    self.assertEqual(module.stop(self.state)['durum'], 'durduruldu')


class LivenessTest(Base):
    def test_a_listener_that_cannot_prove_the_token_is_never_the_server(self):
        impostor = Impostor()
        self.addCleanup(impostor.close)
        for pid in (dead_pid(), os.getpid()):  # writer gone, or its pid reused by a live process
            with self.subTest(pid=pid):
                self.record(impostor.port, pid)
                self.assertEqual(web.server_state(web.read_running(self.state)), 'dead')
                self.assertEqual(self.call('durum'), (0, [{'durum': 'calismiyor', 'eski_kayit': True}]))
                self.assertEqual(self.call('durdur'), (0, [{'durum': 'calismiyor', 'eski_kayit_temizlendi': True}]))
                self.assertIsNone(web.read_running(self.state))
        # `ac` over a stale record starts the real view or panel instead of opening the other program.
        self.record(impostor.port, os.getpid(), panel, 'kullanim-paneli')
        self.assertFalse(panel.alive(panel.read_running(self.state)))
        self.assertEqual(panel.status(self.state), {'durum': 'calismiyor', 'eski_kayit': True})
        self.record(impostor.port, dead_pid())
        for module in (web, panel):
            with self.subTest(module=module.__name__):
                running, _, output, _ = self.serve('--no-browser', module=module)
                self.assertNotEqual(running['port'], impostor.port)
                self.assertNotIn('IMPOSTOR', output)
                self.assertEqual(json.loads(output.splitlines()[0])['durum'], 'basladi')
                self.assertTrue(module.alive(running))
                self.assertEqual(module.stop(self.state)['durum'], 'durduruldu')
        self.assertEqual(impostor.bearers(), [])

    def test_a_dead_owner_record_on_a_port_that_never_answers_is_stale(self):
        # After a crash another program can take the port, accept and never answer HTTP.
        with taken_port() as port:
            self.record(port, dead_pid())
            self.assertEqual(web.status(self.state), {'durum': 'calismiyor', 'eski_kayit': True})
            self.assertEqual(web.stop(self.state), {'durum': 'calismiyor', 'eski_kayit_temizlendi': True})
        self.assertIsNone(web.read_running(self.state))

    def test_a_live_owner_that_resets_the_probe_is_busy_and_keeps_its_record(self):
        resetter = Resetter()
        self.addCleanup(resetter.close)
        record = self.record(resetter.port, os.getpid())
        self.assertEqual(web.server_state(record), 'busy')
        self.assertEqual(self.call('durum'), (0, [{'durum': 'mesgul', 'port': resetter.port}]))
        self.assertEqual(self.call('durdur'), (1, [{'durum': 'mesgul', 'port': resetter.port}]))
        self.assertEqual(web.read_running(self.state), record)
        code, lines = self.call('ac', '--no-browser')
        self.assertEqual((code, lines[0]['durum']), (1, 'hata'))
        self.assertEqual(web.read_running(self.state), record)  # no second server took over
        # On macOS a reset that lands while the client sets up the socket reads EINVAL, not a reset.
        with patch.object(http.client.HTTPConnection, 'connect', side_effect=OSError(errno.EINVAL, 'Invalid argument')):
            self.assertEqual(self.call('durum'), (0, [{'durum': 'mesgul', 'port': resetter.port}]))
        # The same reset from a port whose writer is gone is a stale record.
        record = self.record(resetter.port, dead_pid())
        self.assertEqual(web.server_state(record), 'dead')

    def test_a_server_left_behind_by_an_update_is_not_running(self):
        running, serving, _, _ = self.serve('--no-browser')
        self.assertEqual(web.server_state(running), 'running')
        (self.vault / '.beyin-version').write_text('9.9.9\n', encoding='utf-8')  # an update replaced the code
        self.assertEqual(web.server_state(running), 'dead')
        serving.join(30)
        self.assertFalse(serving.is_alive())  # the probe stopped it, as any request from the old code does
        self.assertIsNone(web.read_running(self.state))
        self.assertEqual(self.call('durum'), (0, [{'durum': 'calismiyor', 'eski_kayit': False}]))
        # `web ac` then starts the new code; a bearer may not mint a launch link on a stale server.
        fresh, serving, _, _ = self.serve('--no-browser')
        (self.vault / '.beyin-version').write_text('9.9.10\n', encoding='utf-8')
        status, _, body = request(fresh['port'], 'POST', '/api/ac', {'Authorization': 'Bearer ' + fresh['token'],
                                                                      'Content-Type': 'application/json'}, b'{}')
        self.assertEqual(status, 409)
        self.assertNotIn('token', json.loads(body))
        serving.join(30)
        self.assertFalse(serving.is_alive())


class SlowClientTest(Base):
    def setUp(self):
        super().setUp()
        self.server = web.WebServer(0, web.Core(self.vault, self.state, CLI))
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.host = f'127.0.0.1:{self.server.port}'
        self.dripping = threading.Event()
        self.addCleanup(self.dripping.set)  # runs before stop_server: a stuck server gets free

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=10)

    def get(self, timeout=8):
        status, _, body = request(self.server.port, 'GET', '/app.css', timeout=timeout)
        return status, body

    def drip(self, head, seconds=15.0, step=0.25):
        """A client that sends `head`, then one byte every `step` seconds; returns how long the
        server kept the connection open (None when it never closed it within `seconds`)."""
        connection = socket.create_connection(('127.0.0.1', self.server.port), timeout=5)
        self.addCleanup(connection.close)
        result = {}
        opened = threading.Event()

        def run():
            start = time.monotonic()
            try:
                connection.sendall(head)
                opened.set()
                while not self.dripping.is_set() and time.monotonic() - start < seconds:
                    readable, _, _ = select.select([connection], [], [], step)
                    if readable and not connection.recv(4096):
                        result['closed'] = time.monotonic() - start
                        return
                    connection.sendall(b'X')
            except OSError:
                result['closed'] = time.monotonic() - start
            finally:
                opened.set()
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        opened.wait(5)
        time.sleep(0.3)  # the server has accepted it and is reading
        return worker, result

    def test_a_dripping_request_line_does_not_hold_other_requests(self):
        self.drip(b'GET /app.css HTTP/1.1\r\n')
        for _ in range(2):
            status, body = self.get()
            self.assertEqual(status, 200)
            self.assertIn(b'{', body)

    def test_a_dripping_request_is_cut_at_the_request_deadline(self):
        heads = {'request line': 'GET /app.css HTTP/1.1\r\n',
                 'header block': f'GET /app.css HTTP/1.1\r\nHost: {self.host}\r\nX-Dolgu: '}
        with patch.object(web, 'REQUEST_SECONDS', 1.0):
            clients = {name: self.drip(head.encode(), seconds=12) for name, head in heads.items()}
            for worker, _ in clients.values():
                worker.join(15)
        for name, (_, result) in clients.items():
            self.assertIn('closed', result, f'the server kept a dripping {name} open')
            self.assertLess(result['closed'], 8)

    def test_a_slow_body_neither_holds_other_requests_nor_outlives_the_deadline(self):
        head = (f'POST /api/kapat HTTP/1.1\r\nHost: {self.host}\r\nContent-Type: application/json\r\n'
                'Content-Length: 4000\r\n\r\n').encode()
        with patch.object(web, 'REQUEST_SECONDS', 2.0):
            worker, result = self.drip(head, seconds=12)
            status, _ = self.get(timeout=6)
            self.assertEqual(status, 200)
            worker.join(15)
        self.assertIn('closed', result, 'the server kept a dripping body open')
        self.assertLess(result['closed'], 10)
        self.assertEqual(self.get()[0], 200)  # the server still serves, and was not stopped

    def test_stopping_is_not_held_by_a_dripping_client(self):
        self.drip(b'GET /app.css HTTP/1.1\r\n')
        stopping = threading.Thread(target=self.server.shutdown, daemon=True)
        stopping.start()
        stopping.join(6)
        self.assertFalse(stopping.is_alive(), 'shutdown waited for a client that never finished its request')

    def test_request_work_still_runs_one_at_a_time(self):
        original, lock = web.Handler.do_GET, threading.Lock()
        active, peak = [0], [0]

        def counted(handler):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            try:
                time.sleep(0.2)
                return original(handler)
            finally:
                with lock:
                    active[0] -= 1
        with patch.object(web.Handler, 'do_GET', counted), ThreadPoolExecutor(4) as pool:
            statuses = list(pool.map(lambda _: self.get(timeout=20)[0], range(4)))
        self.assertEqual(statuses, [200] * 4)
        self.assertEqual(peak[0], 1)

    def test_a_request_whose_turn_comes_after_closing_does_no_work(self):
        self.server.closing = True
        with patch.object(web.Handler, 'do_GET') as work, self.assertRaises((OSError, http.client.HTTPException)):
            self.get()
        work.assert_not_called()

    def test_closing_lets_running_work_finish(self):
        original, entered, release = web.Handler.do_GET, threading.Event(), threading.Event()

        def slow(handler):
            entered.set()
            release.wait(20)
            return original(handler)
        answers = []
        with patch.object(web.Handler, 'do_GET', slow):
            client = threading.Thread(target=lambda: answers.append(self.get(timeout=30)[0]), daemon=True)
            client.start()
            self.assertTrue(entered.wait(10))
            self.server.shutdown()
            closing = threading.Thread(target=self.server.server_close, daemon=True)
            closing.start()
            closing.join(0.5)
            self.assertTrue(closing.is_alive(), 'the server closed under running work')
            release.set()
            closing.join(10)
            client.join(10)
        self.assertFalse(closing.is_alive())
        self.assertEqual(answers, [200])


class LocalHTTPTest(Base):
    def start(self, server):
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}'

    def test_browser_preconnections_start_no_workers_until_used(self):
        accepted = threading.Event()
        clients = []

        class Page(web.WebServer):
            count = 0

            def process_request(self, sock, address):
                super().process_request(sock, address)
                self.count += 1
                if self.count == 6:
                    accepted.set()

        server = Page(0, None)
        self.start(server)
        mixin = socketserver.ThreadingMixIn
        with patch.object(mixin, 'process_request', autospec=True, side_effect=mixin.process_request) as dispatch:
            for _ in range(6):
                client = http.client.HTTPConnection(web.HOST, server.port, timeout=5)
                self.addCleanup(client.close)
                client.connect()
                clients.append(client)
            self.assertTrue(accepted.wait(5))
            idle = dispatch.call_count
            clients[0].request('GET', '/app.css')
            with clients[0].getresponse() as response:
                self.assertEqual(response.read(), web.ui.APP_CSS.encode())
            self.assertEqual((idle, dispatch.call_count), (0, 1))

    def test_cookie_jar_keeps_the_session_on_the_app_path(self):
        server = web.WebServer(0, SimpleNamespace(state=self.state))
        base = self.start(server)
        jar = http.cookiejar.CookieJar()
        browser = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))
        with browser.open(base + '/?token=' + server.launch_token, timeout=5) as page:
            self.assertIn(b'beyin-csrf', page.read())
            app = page.geturl()

        def sends_cookie(url):
            request = urllib.request.Request(url)
            jar.add_cookie_header(request)
            return request.has_header('Cookie')

        self.assertTrue(sends_cookie(app + 'api/durum'))
        self.assertEqual(sum(sends_cookie(base + asset) for asset in web.STATIC), 0)
        self.assertFalse(sends_cookie(base + '/'))
        self.assertFalse(sends_cookie(base + '/api/durum'))

    def test_a_tab_from_an_earlier_start_gets_the_login_page(self):
        server = web.WebServer(0, SimpleNamespace(state=self.state))
        self.start(server)
        cookie = {'Cookie': f'beyin_web_{server.port}={server.new_session()}'}
        for path, status, kind in [(server.app_path, 200, 'text/html'), ('/s/earlier-start/', 401, 'text/html'),
                                   ('/s/earlier-start/api/durum', 401, 'application/json'),
                                   (server.app_path + 'yok', 404, 'application/json')]:
            with self.subTest(path=path):
                answer, headers, _ = request(server.port, 'GET', path, cookie, timeout=5)
                self.assertEqual((answer, headers['Content-Type'].split(';')[0]), (status, kind))

    def test_capture_receipt_and_health_are_typed_and_not_cached(self):
        server = ingest.create_server(self.root, port=0, token='synthetic')
        self.start(server)
        # Cross the selector's buffer boundary, preserving every byte of the note.
        note = ('Öğle\n' * 20000 + 'İzmir').encode()
        for method, path, body, status in [('GET', '/health', None, 200), ('POST', '/yakala', note, 201)]:
            with self.subTest(path=path):
                sent = {'Authorization': 'Bearer synthetic', 'Content-Type': 'text/plain'}
                answer, headers, data = request(server.server_port, method, path, sent, body, timeout=5)
                self.assertEqual(answer, status)
                result = json.loads(data)
                if body:
                    self.assertTrue((self.root / result['file']).read_bytes().endswith(body + b'\n'))
                self.assertEqual(headers['Content-Type'].split(';')[0], 'application/json')
                self.assertEqual(headers['Cache-Control'], 'no-store')
                self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')

    def test_one_byte_count_before_either_handler_reads(self):
        for handler in (web.Handler, ingest.IngestHandler):
            for extra in (None, 'Content-Length', 'Transfer-Encoding'):
                with self.subTest(handler=handler.__name__, extra=extra):
                    received = object.__new__(handler)
                    received.headers = http.client.HTTPMessage()
                    received.headers['Content-Length'] = '02'
                    received.rfile = io.BytesIO('ğ'.encode())
                    if extra is None:
                        self.assertEqual(received.read_body(2), 'ğ'.encode())
                    else:
                        received.headers[extra] = '2' if extra == 'Content-Length' else 'identity'
                        with self.assertRaisesRegex(ValueError, 'Invalid Content-Length'):
                            received.read_body(2)
                        self.assertEqual(received.rfile.tell(), 0)


class PanelTildeTest(Base):
    """`~` in the paths the usage panel is given names the home folder, never a folder called `~`."""

    def setUp(self):
        super().setUp()
        self.home, work = self.root / 'home', self.root / 'work'
        self.home.mkdir()
        work.mkdir()
        os.environ.update(HOME=str(self.home), USERPROFILE=str(self.home), APPDATA=str(self.home / 'AppData'))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(work)
        self.addCleanup(lambda: self.assertEqual(list(work.iterdir()), []))

    def test_usage_state(self):
        self.assertEqual(usage.db_path('~/durum-ornek'), self.home / 'durum-ornek' / usage.DB_NAME)
        self.assertEqual(usage.prepare_state('~/durum-ornek'), self.home / 'durum-ornek')
        self.assertTrue((self.home / 'durum-ornek').is_dir())
        (self.root / 'projects').mkdir()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(usage.main(['~/cli-durum', '--projects-dir', str(self.root / 'projects')]), 0)
        self.assertTrue((self.home / 'cli-durum' / usage.DB_NAME).is_file())

    def test_vault_of_the_panel(self):
        cli = self.home / 'kasa-ornek/.claude/scripts/beyin_v3_cli.py'
        cli.parent.mkdir(parents=True)
        cli.write_text("MARKER = 'from-tilde-vault'\n", encoding='utf-8')
        for vault in ('~/kasa-ornek', Path('~/kasa-ornek')):
            self.assertEqual(getattr(panel.load_cli(vault), 'MARKER', None), 'from-tilde-vault')


class WebInstalledEntryTest(Base):
    def installed(self):
        """The environment of a real installation in this vault."""
        env = dict(isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1')
        result = install(self.vault, self.state, env)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))
        return env

    def test_standalone_web_status_follows_a_bom_runtime_pin(self):
        self.record(1, 1)
        command = [sys.executable, str(SCRIPTS / 'beyin_v3_web.py'), '--vault', str(self.vault), '--json', 'durum']
        for encoding in ('utf-8', 'utf-8-sig'):
            with self.subTest(encoding=encoding):
                pin = json.dumps({'state': str(self.state)})
                (self.vault / '.beyin-runtime.json').write_text(pin, encoding=encoding)
                result = subprocess.run(command, cwd=self.vault, env=isolated_env(self.root / 'home'),
                                        capture_output=True, timeout=25)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {'durum': 'calismiyor', 'eski_kayit': True})
                self.assertIsNotNone(web.read_running(self.state))

    def test_install_never_starts_or_wires_the_web_view(self):
        self.installed()
        for name in ('beyin_v3_web.py', 'beyin_v3_web_ui.py'):
            self.assertEqual((self.vault / '.claude/scripts' / name).read_bytes(), (SCRIPTS / name).read_bytes())
        self.assertFalse((self.state / 'web').exists())
        for hooks in ('.claude/settings.local.json', '.codex/hooks.json', '.kiro/hooks/beyin-v3.json'):
            self.assertNotIn('beyin_v3_web', (self.vault / hooks).read_text(encoding='utf-8'))
        for launcher in self.vault.iterdir():
            if launcher.is_file() and launcher.suffix in ('.command', '.cmd', '.bat', '.sh', '.desktop', '.lnk'):
                self.assertNotIn(b' web', launcher.read_bytes())

    def test_installed_web_commands_work_through_a_legacy_code_page_pipe(self):
        # A piped stdout is cp1252 on an English Windows, which has no ı or ş: the entry writes UTF-8 there.
        env = dict(self.installed(), PYTHONIOENCODING='cp1252')
        command = [sys.executable, str(self.vault / 'beyin.py'), 'web']

        def run(*argv):
            done = subprocess.run(command + list(argv), cwd=self.vault, env=env, capture_output=True, timeout=60)
            return done.returncode, done.stdout.decode('utf-8'), done.stderr.decode('utf-8')

        self.assertEqual(run('durum')[:2], (0, 'Web görünümü çalışmıyor.' + os.linesep))
        server = subprocess.Popen(command + ['ac', '--no-browser'], cwd=self.vault, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: server.poll() is None and server.kill())
        wait_for(lambda: server.poll() is not None
                 or web.read_running(self.state) and web.alive(web.read_running(self.state)))
        if server.poll() is not None:
            self.fail(server.communicate()[1].decode('utf-8', 'replace'))
        code, output, error = run('durum')
        self.assertEqual(code, 0, error)
        self.assertTrue(output.startswith('Web görünümü çalışıyor: http://127.0.0.1:'), output)
        # Explicit JSON is the opt-in manual bootstrap. It must remain usable and one-use.
        code, manual, error = run('ac', '--no-browser', '--json')
        self.assertEqual(code, 0, error)
        address = urllib.parse.urlsplit(json.loads(manual)['adres'])
        for expected in (303, 401):
            self.assertEqual(request(address.port, 'GET', address.path + '?' + address.query)[0], expected)
        code, manual_help, error = run('ac', '--no-browser')
        self.assertEqual(code, 0, error)
        self.assertIn('beyin.py web ac --no-browser --json', manual_help)
        self.assertNotIn('token=', manual_help)
        self.assertEqual(run('durdur')[:2], (0, 'Web görünümü durduruldu.' + os.linesep))
        output, error = server.communicate(timeout=30)
        self.assertEqual(server.returncode, 0, error.decode('utf-8', 'replace'))
        lines = output.decode('utf-8').splitlines()
        self.assertEqual(lines[0], 'Beyin web görünümü açıldı (yalnız bu bilgisayar).')
        # The address without its launch token, which is single-use and never shown in a terminal.
        self.assertIn('http://127.0.0.1:', lines[1])
        self.assertNotIn('Tarayıcıda açılıyor', lines[1])
        self.assertNotIn('token=', output.decode('utf-8'))
        self.assertIn('beyin.py web ac --no-browser --json', output.decode('utf-8'))
        self.assertEqual(lines[-1], 'Web görünümü kapandı.')
        self.assertIsNone(web.read_running(self.state))
        # JSON stays ASCII under the legacy code page, Turkish messages included.
        with taken_port() as port:
            code, output, error = run('ac', '--no-browser', '--port', str(port), '--json')
        self.assertEqual(code, 1, error)
        self.assertTrue(output.isascii())
        self.assertEqual(json.loads(output), {'durum': 'hata', 'mesaj': f'Port kullanılamıyor: {port}'})
        self.assertIsNone(web.read_running(self.state))

    def test_release_package_carries_the_web_files_through_the_updater_allowlist(self):
        loaded = []
        for path in (ROOT / 'scripts/build_v3_release.py', SCRIPTS / 'beyin_v3_update.py'):
            spec = importlib.util.spec_from_file_location('beyin_web_' + path.stem, path)
            loaded.append(importlib.util.module_from_spec(spec))
            spec.loader.exec_module(loaded[-1])
        builder, updater = loaded
        package = self.root / 'beyin-v3.zip'
        builder.build(package, '9.9.9')
        _, files = updater.validate_package(package)
        for name in ('template/.claude/scripts/beyin_v3_web.py', 'template/.claude/scripts/beyin_v3_web_ui.py'):
            self.assertIn(name, files)
        with zipfile.ZipFile(package) as archive:
            self.assertFalse([n for n in archive.namelist() if '/web/' in n or n.endswith(('.html', '.css', '.png'))])

    def test_no_runtime_path_imports_the_web_view(self):
        own = ('beyin_v3_web.py', 'beyin_v3_web_ui.py')
        for path in [ROOT / 'scripts/install_v3.py', ROOT / 'scripts/beyin_v3.py', *SCRIPTS.glob('beyin_v3*.py')]:
            if path.name not in own:
                self.assertNotRegex(path.read_text(encoding='utf-8'), r'beyin_v3_web\b', path.name)
        entry = (ROOT / 'scripts/beyin_entry.py').read_text(encoding='utf-8')
        self.assertEqual(entry.count('import beyin_v3_web'), 1)
        self.assertIn("argv[0] == 'web'", entry)


if __name__ == '__main__':
    unittest.main()
