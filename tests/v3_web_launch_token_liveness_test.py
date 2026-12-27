"""Launch links stay off command lines. Only a listener proving possession may receive a token."""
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
import threading
import unittest
import urllib.parse
import urllib.request
from unittest.mock import patch

from local_server import HTTPServer

from v3_web_test import CLI, ROOT, SCRIPTS, WebCase, dead_pid, exchange, web, wait_for
from v3_package_helpers import inherited_env

PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(PACK))
import panel

NAVIGATION = {'Sec-Fetch-Mode': 'navigate', 'Sec-Fetch-Dest': 'document'}


def request(port, method, path, headers=None, body=None):
    response, data = exchange(port, method, path, headers, body, timeout=15)
    return response.status, dict(response.getheaders()), data


class Impostor:
    """The process on the saved port either returns its own token or resets each connection."""

    def __init__(self, reset=False):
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

        class ResetServer(HTTPServer):
            def process_request(self, request, client_address):
                # Close without shutdown so the client sees a reset, like a full macOS backlog.
                linger = struct.pack('hh' if os.name == 'nt' else 'ii', 1, 0)
                request.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
                self.close_request(request)

        server = ResetServer if reset else HTTPServer
        self.server = server(('127.0.0.1', 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(10)

    def bearers(self):
        return [auth for _, _, auth in self.seen if auth]


class Base(WebCase):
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


class WebLaunchTokenTest(Base):
    def test_web_and_panel_open_private_redirect_files(self):
        for module, folder, marker in ((web, 'web', b'beyin-csrf'), (panel, 'kullanim-paneli', b'panel-csrf')):
            with self.subTest(folder=folder):
                running, opened, output = self.start(module=module)
                address = json.loads(output.getvalue().splitlines()[0])['adres']
                token = urllib.parse.parse_qs(urllib.parse.urlsplit(address).query)['token'][0]
                (url,), _ = opened.call_args
                self.assertNotIn(token, url)
                path = Path(urllib.request.url2pathname(urllib.parse.urlsplit(url).path))
                self.assertIn(token, path.read_text('utf-8'))
                page = self.follow_launch_file(url, self.state / folder, running['port'])
                self.assertIn(marker, page)
                if module is web:
                    self.reopen(running)
                self.assertEqual(module.stop(self.state)['durum'], 'durduruldu')
                self.assertEqual(list((self.state / folder).glob('ac-*.html')), [])

    def reopen(self, running):
        stream = io.StringIO()
        with patch.object(web.webbrowser, 'open') as reopened, contextlib.redirect_stdout(stream):
            code = web.main(['--json', 'ac'], vault=self.vault, state=self.state, cli=CLI)
        self.assertEqual((code, json.loads(stream.getvalue())['durum']), (0, 'zaten_calisiyor'))
        (url,), _ = reopened.call_args
        self.follow_launch_file(url, self.state / 'web', running['port'])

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
        running, _, output = self.start('--no-browser')
        self.assertNotEqual(running['port'], impostor.port)
        self.assertNotIn('IMPOSTOR', output.getvalue())
        self.assertEqual(json.loads(output.getvalue().splitlines()[0])['durum'], 'basladi')
        self.assertEqual(web.server_state(running), 'running')
        self.assertEqual(web.stop(self.state)['durum'], 'durduruldu')
        self.assertEqual(impostor.bearers(), [])

    def test_a_live_owner_that_resets_the_probe_is_busy_and_keeps_its_record(self):
        resetter = Impostor(reset=True)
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
        running, _, output = self.start('--no-browser')
        self.assertEqual(json.loads(output.getvalue().splitlines()[0])['durum'], 'basladi')
        return running, self.serving

    def test_a_server_left_behind_by_an_update_is_not_running(self):
        running, serving = self.serve()
        self.assertEqual(web.server_state(running), 'running')
        (self.vault / '.beyin-version').write_text('9.9.9\n', encoding='utf-8')  # an update replaced the code
        self.assertEqual(web.server_state(running), 'dead')
        serving.join(30)
        self.assertFalse(serving.is_alive())  # the probe stopped it, as any request from the old code does
        self.assertIsNone(web.read_running(self.state))
        self.assertEqual(self.call('durum')[1][0]['durum'], 'calismiyor')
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
    def test_linux_names_manual_route_for_confined_browsers(self):
        for linux in (True, False):
            for module in (web, panel):
                with self.subTest(linux=linux, module=module.__name__), patch.object(module, 'LINUX', linux):
                    _, _, output = self.start(module=module, human=True)
                    self.assertNotIn('token=', output.getvalue())
                    self.assertEqual('--no-browser --json' in output.getvalue(), linux)
                    if module is web:
                        stream = io.StringIO()
                        with patch.object(web.webbrowser, 'open') as opened, contextlib.redirect_stdout(stream):
                            web.main(['ac'], vault=self.vault, state=self.state, cli=CLI)
                        opened.assert_called_once()
                        self.assertEqual('--no-browser --json' in stream.getvalue(), linux)
                    self.assertEqual(module.stop(self.state)['durum'], 'durduruldu')
                    self.serving.join(20)


class PanelLaunchTokenTest(Base):
    def test_a_listener_that_cannot_prove_the_token_is_never_the_panel(self):
        impostor = Impostor()
        self.addCleanup(impostor.close)
        folder = self.state / 'kullanim-paneli'
        folder.mkdir()
        (folder / panel.RUNNING).write_text(json.dumps({'schema': 1, 'port': impostor.port, 'pid': os.getpid(),
                                                        'token': 'STALE-BEARER', 'started_at': 1}), encoding='utf-8')
        self.assertFalse(panel.alive(panel.read_running(self.state)))
        self.assertEqual(panel.status(self.state), {'durum': 'calismiyor', 'eski_kayit': True})
        running, _, output = self.start('--no-browser', module=panel)
        self.assertNotEqual(running['port'], impostor.port)
        self.assertEqual(json.loads(output.getvalue().splitlines()[0])['durum'], 'basladi')
        self.assertTrue(panel.alive(running))
        self.assertEqual(panel.stop(self.state)['durum'], 'durduruldu')
        self.assertEqual(impostor.bearers(), [])


if __name__ == '__main__':
    unittest.main()
