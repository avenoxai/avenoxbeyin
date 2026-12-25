"""Web view and usage panel: the launch token never rides on a process command line, and a
running record is believed only when its listener proves it holds the record's token.

- `web ac` / `panel.py ac` open the browser on a private 0600 redirect file under the state
  folder, never on `?token=` (a launcher's argv is readable by other local users on Linux).
- A record whose writer is gone, or whose port now belongs to another program, is stale: no
  bearer token is sent to that listener and its answers never reach the browser.
- A live server that resets a status probe (a full listen backlog on macOS) is busy, not dead.
- A server left behind by an update or rollback is not running: its proof probe stops it, so
  `web ac` starts the new code instead of opening a page that shuts down on its first request.
- On Linux the human output names the manual path, since a confined browser (snap) cannot read
  a file under a hidden folder and a Windows browser under WSL cannot reach file:///home.
"""
import contextlib
import errno
from http.server import BaseHTTPRequestHandler
import http.client
import io
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from unittest.mock import patch

from local_server import HTTPServer

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(PACK))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beyin_v3_web as web  # noqa: E402
import panel  # noqa: E402
from v3_package_helpers import clean_environ, inherited_env  # noqa: E402

CLI = web.load_cli()
NAVIGATION = {'Sec-Fetch-Mode': 'navigate', 'Sec-Fetch-Dest': 'document'}


def request(port, method, path, headers=None, body=None):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
    try:
        sent = {'Host': f'127.0.0.1:{port}'}
        sent.update(headers or {})
        if method == 'POST':
            sent.setdefault('Content-Length', str(len(body or b'')))
        connection.request(method, path, body=body, headers=sent)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def wait_for(predicate, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError('timed out')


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
        self.sock.close()
        self.thread.join(10)


class Base(unittest.TestCase):
    def setUp(self):
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()

    def follow_launch_file(self, opened, folder, port, scoped=False):
        """What a browser does with the file the CLI opened: load it, follow its refresh.
        scoped: the session cookie is bound to a random app path instead of the root (panel)."""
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
        if scoped:  # cookies are not split by port, so the panel's cookie never covers the root
            self.assertRegex(hop, r'^/s/[A-Za-z0-9_-]{16,}/$')
            self.assertIn('Path=' + hop, cookie)
        else:
            self.assertEqual(hop, '/')
        status, _, page = request(port, 'GET', hop, {'Cookie': cookie.split(';')[0], 'Sec-Fetch-Site': 'same-origin',
                                                     **NAVIGATION})
        self.assertEqual(status, 200)
        self.assertFalse(path.exists())  # redeemed: the file is gone
        status, _, _ = request(port, 'GET', '/?' + split.query, {'Sec-Fetch-Site': 'cross-site', **NAVIGATION})
        self.assertEqual(status, 401)  # single use
        status, _, _ = request(port, 'GET', '/', {'Sec-Fetch-Site': 'cross-site', **NAVIGATION})
        self.assertEqual(status, 403)  # no other cross-site page load
        return page


class WebLaunchTokenTest(Base):
    def start(self, *argv):
        output = io.StringIO()
        with patch.object(web.webbrowser, 'open') as opened, patch('sys.stdout', output):
            thread = threading.Thread(target=web.main, args=(['--json', 'ac', *argv],),
                                      kwargs={'vault': self.vault, 'state': self.state, 'cli': CLI}, daemon=True)
            thread.start()
            wait_for(lambda: output.getvalue().strip() and (opened.called or '--no-browser' in argv))
        self.addCleanup(thread.join, 20)
        self.addCleanup(lambda: web.read_running(self.state) and web.stop(self.state))
        return web.read_running(self.state), opened, output

    def test_the_browser_gets_a_private_redirect_file_never_the_token(self):
        running, opened, output = self.start()
        started = json.loads(output.getvalue().splitlines()[0])
        token = urllib.parse.parse_qs(urllib.parse.urlsplit(started['adres']).query)['token'][0]
        (url,), _ = opened.call_args
        self.assertNotIn(token, url)
        self.assertIn(token, Path(urllib.request.url2pathname(urllib.parse.urlsplit(url).path)).read_text('utf-8'))
        self.assertIn(b'beyin-csrf', self.follow_launch_file(url, self.state / 'web', running['port']))
        # Reopening a running server mints a new link and hands it over the same way.
        code, lines = 0, None
        stream = io.StringIO()
        with patch.object(web.webbrowser, 'open') as reopened, contextlib.redirect_stdout(stream):
            code = web.main(['--json', 'ac'], vault=self.vault, state=self.state, cli=CLI)
        lines = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertEqual((code, lines[0]['durum']), (0, 'zaten_calisiyor'))
        (url,), _ = reopened.call_args
        self.follow_launch_file(url, self.state / 'web', running['port'])
        self.assertEqual(web.stop(self.state)['durum'], 'durduruldu')
        self.assertEqual(list((self.state / 'web').glob('ac-*.html')), [])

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


class WebLivenessTest(Base):
    def record(self, port, pid):
        (self.state / 'web').mkdir(parents=True, exist_ok=True)
        data = {'schema': 1, 'port': port, 'pid': pid, 'token': 'STALE-BEARER', 'read_only': False, 'started_at': 1}
        (self.state / 'web' / web.RUNNING).write_text(json.dumps(data), encoding='utf-8')
        return data

    def call(self, *argv):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch.object(web.webbrowser, 'open') as opened:
            code = web.main(['--json', *argv], vault=self.vault, state=self.state, cli=CLI)
        opened.assert_not_called()
        return code, [json.loads(line) for line in output.getvalue().splitlines() if line.strip()]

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
        self.assertEqual(impostor.bearers(), [])
        # `web ac` over a stale record starts the real view instead of opening the other program.
        self.record(impostor.port, dead_pid())
        output = io.StringIO()
        with patch('sys.stdout', output):
            serving = threading.Thread(target=web.main, args=(['--json', 'ac', '--no-browser'],),
                                       kwargs={'vault': self.vault, 'state': self.state, 'cli': CLI}, daemon=True)
            serving.start()
            self.addCleanup(serving.join, 20)
            # serve() writes the running record before it prints the JSON line; wait for both so a
            # slow thread cannot leave the captured output empty when the record already points to it.
            running = wait_for(lambda: output.getvalue().strip()
                               and (web.read_running(self.state) or {}).get('port') not in (None, impostor.port)
                               and web.read_running(self.state))
        self.assertNotIn('IMPOSTOR', output.getvalue())
        self.assertEqual(json.loads(output.getvalue().splitlines()[0])['durum'], 'basladi')
        self.assertTrue(web.alive(running))
        self.assertEqual(web.stop(self.state)['durum'], 'durduruldu')
        self.assertEqual(impostor.bearers(), [])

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


class WebRuntimeChangeTest(Base):
    def serve(self):
        output = io.StringIO()
        with patch('sys.stdout', output):
            serving = threading.Thread(target=web.main, args=(['--json', 'ac', '--no-browser'],),
                                       kwargs={'vault': self.vault, 'state': self.state, 'cli': CLI}, daemon=True)
            serving.start()
            running = wait_for(lambda: output.getvalue().strip() and web.read_running(self.state))
        self.addCleanup(serving.join, 20)
        self.addCleanup(lambda: web.read_running(self.state) and web.stop(self.state))
        self.assertEqual(json.loads(output.getvalue().splitlines()[0])['durum'], 'basladi')
        return running, serving

    def test_a_server_left_behind_by_an_update_is_not_running(self):
        running, serving = self.serve()
        self.assertEqual(web.server_state(running), 'running')
        (self.vault / '.beyin-version').write_text('9.9.9\n', encoding='utf-8')  # an update replaced the code
        self.assertEqual(web.server_state(running), 'dead')
        serving.join(30)
        self.assertFalse(serving.is_alive())  # the probe stopped it, as any request from the old code does
        self.assertIsNone(web.read_running(self.state))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(web.main(['--json', 'durum'], vault=self.vault, state=self.state, cli=CLI), 0)
        self.assertEqual(json.loads(output.getvalue())['durum'], 'calismiyor')
        # `web ac` then starts the new code; a bearer may not mint a launch link on a stale server.
        fresh, serving = self.serve()
        (self.vault / '.beyin-version').write_text('9.9.10\n', encoding='utf-8')
        status, _, body = request(fresh['port'], 'POST', '/api/ac', {'Authorization': 'Bearer ' + fresh['token'],
                                                                      'Content-Type': 'application/json'}, b'{}')
        self.assertEqual(status, 409)
        self.assertNotIn('token', json.loads(body))
        serving.join(30)
        self.assertFalse(serving.is_alive())


class ConfinedBrowserHintTest(Base):
    """A snap browser (Ubuntu's default) reads no hidden folder under $HOME, and the state folder
    is ~/.local/state on Linux; the human output names the manual path there."""

    def human(self, main, args, module):
        output = io.StringIO()
        self.enterContext(patch('sys.stdout', output))
        opened = self.enterContext(patch.object(module.webbrowser, 'open'))
        thread = threading.Thread(target=main, args=(args,), kwargs=self.kwargs, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 20)
        self.addCleanup(lambda: module.read_running(self.state) and module.stop(self.state))
        wait_for(lambda: opened.called and module.read_running(self.state))
        return output.getvalue()

    def test_linux_names_the_manual_path_for_a_browser_that_cannot_read_the_file(self):
        for linux in (True, False):
            for module, main, args, kwargs in (
                    (web, web.main, ['ac'], {'vault': self.vault, 'state': self.state, 'cli': CLI}),
                    (panel, panel.main, ['ac', '--vault', str(self.vault), '--state', str(self.state),
                                         '--projects-dir', str(self.root / 'projects')], {})):
                with self.subTest(linux=linux, module=module.__name__):
                    self.kwargs, expected = kwargs, linux
                    with patch.object(module, 'LINUX', linux):
                        text = self.human(main, args, module)
                        self.assertNotIn('token=', text)
                        self.assertEqual('--no-browser --json' in text, expected, text)
                        if module is web:  # reopening a running view hands over a file the same way
                            reopen = io.StringIO()
                            with patch.object(web.webbrowser, 'open') as opened, contextlib.redirect_stdout(reopen):
                                web.main(['ac'], vault=self.vault, state=self.state, cli=CLI)
                            opened.assert_called_once()
                            self.assertEqual('--no-browser --json' in reopen.getvalue(), expected, reopen.getvalue())
                    self.assertEqual(module.stop(self.state)['durum'], 'durduruldu')


class PanelLaunchTokenTest(Base):
    def start(self, *argv):
        output = io.StringIO()
        args = ['ac', '--json', '--vault', str(self.vault), '--state', str(self.state),
                '--projects-dir', str(self.root / 'projects'), *argv]
        with patch.object(panel.webbrowser, 'open') as opened, patch('sys.stdout', output):
            thread = threading.Thread(target=panel.main, args=(args,), daemon=True)
            thread.start()
            wait_for(lambda: output.getvalue().strip() and (opened.called or '--no-browser' in argv))
        self.addCleanup(thread.join, 20)
        self.addCleanup(lambda: panel.read_running(self.state) and panel.stop(self.state))
        return panel.read_running(self.state), opened, output

    def test_the_browser_gets_a_private_redirect_file_never_the_token(self):
        running, opened, output = self.start()
        started = json.loads(output.getvalue().splitlines()[0])
        token = urllib.parse.parse_qs(urllib.parse.urlsplit(started['adres']).query)['token'][0]
        (url,), _ = opened.call_args
        self.assertNotIn(token, url)
        self.assertIn(b'panel-csrf', self.follow_launch_file(url, self.state / 'kullanim-paneli', running['port'], scoped=True))
        self.assertEqual(panel.stop(self.state)['durum'], 'durduruldu')
        self.assertEqual(list((self.state / 'kullanim-paneli').glob('ac-*.html')), [])

    def test_a_listener_that_cannot_prove_the_token_is_never_the_panel(self):
        impostor = Impostor()
        self.addCleanup(impostor.close)
        folder = self.state / 'kullanim-paneli'
        folder.mkdir()
        (folder / panel.RUNNING).write_text(json.dumps({'schema': 1, 'port': impostor.port, 'pid': os.getpid(),
                                                        'token': 'STALE-BEARER', 'started_at': 1}), encoding='utf-8')
        self.assertFalse(panel.alive(panel.read_running(self.state)))
        self.assertEqual(panel.status(self.state), {'durum': 'calismiyor', 'eski_kayit': True})
        running, _, output = self.start('--no-browser')
        self.assertNotEqual(running['port'], impostor.port)
        self.assertEqual(json.loads(output.getvalue().splitlines()[0])['durum'], 'basladi')
        self.assertTrue(panel.alive(running))
        self.assertEqual(panel.stop(self.state)['durum'], 'durduruldu')
        self.assertEqual(impostor.bearers(), [])


if __name__ == '__main__':
    unittest.main()
