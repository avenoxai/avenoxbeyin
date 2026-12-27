"""Both local proxies must reject strangers and keep the helper login out of argv."""
import base64
import json
import os
import socket
import socketserver
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

from v3_yakala_egress_test import Pages, Upstream, exchange, without_proxies
from v3_yakala_helpers import PUBLIC, YakalaCase, yakala

USER_LOGIN = 'kullanici:Parola-7731'

def basic(text):
    return 'Basic ' + base64.b64encode(text.encode()).decode()

class EgressGuardCredentialTest(YakalaCase):
    """The guard of a helper run, with the user's authenticated proxy behind it."""

    def setUp(self):
        self.pages = Pages(self)
        self.upstream = Upstream(self)
        self.start(without_proxies())
        proxy = 'http://%s@127.0.0.1:%d' % (USER_LOGIN, self.upstream.port)
        os.environ.update(HTTPS_PROXY=proxy, HTTP_PROXY=proxy)

    def test_a_local_client_without_the_run_credential_never_reaches_the_users_proxy(self):
        dns, dial = self.pages.network()
        with dns, dial, yakala._HelperNetwork() as guard:
            url = urlparse(guard.url)
            self.assertEqual(url.hostname, '127.0.0.1')
            self.assertTrue(url.username and len(url.password or '') >= 32, 'no per-run credential')
            own = basic(url.username + ':' + url.password)
            connect = b'CONNECT ornek.example:443 HTTP/1.1\r\nHost: ornek.example:443\r\n'
            strangers = {
                'none': b'',
                'wrong password': ('Proxy-Authorization: %s\r\n' % basic(url.username + ':' + 'x' * len(url.password))).encode(),
                "the user's own proxy login": ('Proxy-Authorization: %s\r\n' % basic(USER_LOGIN)).encode(),
                'another scheme': ('Proxy-Authorization: Bearer %s\r\n' % url.password).encode(),
                'two headers': ('Proxy-Authorization: %s\r\nProxy-Authorization: %s\r\n' % (basic('a:b'), own)).encode(),
                'not ascii': b'Proxy-Authorization: Basic \xff\xfe\r\n',
            }
            for name, header in strangers.items():
                with self.subTest(client=name):
                    reply = exchange(url.port, connect + header + b'\r\n')
                    self.assertTrue(reply.startswith(b'HTTP/1.1 407'), reply[:80])
                    self.assertIn(b'Proxy-Authenticate: Basic', reply)
                    reply = exchange(url.port, b'GET http://ornek.example/duz HTTP/1.1\r\nHost: ornek.example\r\n' + header + b'\r\n')
                    self.assertTrue(reply.startswith(b'HTTP/1.1 407'), reply[:80])
            self.assertEqual(self.upstream.asked, [])
            self.assertEqual(self.pages.hits, {'public': [], 'secret': []})

            # The helper itself: the run's credential opens the tunnel through the user's proxy.
            tunnel = exchange(url.port, connect + ('Proxy-Authorization: %s\r\n\r\n' % own).encode(),
                              b'GET /acik HTTP/1.1\r\nHost: ornek.example\r\nConnection: close\r\n\r\n')
            plain = exchange(url.port, ('GET http://ornek.example/duz HTTP/1.1\r\nHost: ornek.example\r\n'
                                        'proxy-authorization: basic %s\r\n\r\n' % own.split(' ', 1)[1]).encode())
        self.assertIn(b'Acik makale metni.', tunnel)
        self.assertIn(b'Acik makale metni.', plain)
        self.assertEqual(self.upstream.asked, [('http', 'CONNECT', PUBLIC + ':443', basic(USER_LOGIN)),
                                               ('http', 'CONNECT', PUBLIC + ':80', basic(USER_LOGIN))])
        self.assertTrue(all('Proxy-Authorization' not in h for h in self.pages.headers))  # never to the site

    def test_each_run_has_its_own_credential(self):
        with yakala._HelperNetwork() as first, yakala._HelperNetwork() as second:
            self.assertNotEqual(urlparse(first.url).password, urlparse(second.url).password)

# Executed by both child processes. Report the checks, never the login or the command line.
CHECK_CONFIG = r"""
import base64, json, os, shlex, socket, stat, sys
from pathlib import Path
from urllib.parse import urlparse

argv = sys.argv[1:]
config = Path(argv[argv.index('--config-locations') + 1])
options = shlex.split(config.read_text(encoding='utf-8'), comments=True)
url = options[options.index('--proxy') + 1]
proxy = urlparse(url)
safe = (proxy.hostname == '127.0.0.1' and bool(proxy.password)
        and '--proxy' not in argv and '--geo-verification-proxy' not in argv
        and all(proxy.password not in arg for arg in argv))
if os.name != 'nt':
    safe = safe and stat.S_IMODE(config.stat().st_mode) == 0o600
report = dict(config=str(config), safe=safe)
"""

YTDLP = CHECK_CONFIG + r"""
import urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({'http': url, 'https': url}))
with opener.open('http://ornek.example/acik', timeout=20) as response:
    report['ok'] = (b'Acik makale metni.' in response.read() and os.environ.get('ALL_PROXY') == url
                    and argv.index('--ignore-config') < argv.index('--config-locations')
                    and (os.name == 'nt' or stat.S_IMODE(config.parent.stat().st_mode) == 0o700))
Path(os.environ['YAKALA_TEST_REPORT']).write_text(json.dumps(report), encoding='utf-8')
print(json.dumps({'id': 'dQw4w9WgXcQ', 'language': 'en', 'subtitles': {}, 'automatic_captions': {}}))
"""

MUSIC_YTDLP = CHECK_CONFIG + r"""
login = base64.b64encode(f'{proxy.username}:{proxy.password}'.encode())
with socket.create_connection(('127.0.0.1', proxy.port), 5) as client:
    client.sendall(b'CONNECT youtube.com:443 HTTP/1.1\r\nHost: youtube.com:443\r\n'
                   b'Proxy-Authorization: Basic ' + login + b'\r\n\r\n')
    reply = client.recv(1000)
    client.sendall(b'fixture payload')
    report['ok'] = (reply.startswith(b'HTTP/1.1 200') and client.recv(1000) == b'fixture payload'
                    and options[options.index('--geo-verification-proxy') + 1] == url)
print(json.dumps({'id': 'abcdefghijk', '_type': 'video', 'report': report}))
"""

class YtDlpCredentialTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.pages = Pages(self)
        self.report = self.root / 'report.json'
        script = self.file('yt_dlp_stub.py', YTDLP)
        real_run = yakala._run

        def run(command, timeout, cwd=None, limit=None):  # the real _run (env, guard), aimed at the stand-in
            return real_run([sys.executable, str(script), *command[1:]], timeout, cwd)
        self.start(without_proxies(), patch.object(yakala, '_run', run), patch.object(yakala, '_safe_network_url'),
                   patch('urllib.request.getproxies', return_value={}))
        os.environ['YAKALA_TEST_REPORT'] = str(self.report)

    def test_isle_ytdlp_gets_the_guard_credential_from_a_private_file_not_from_argv(self):
        workdir = self.root / 'is'
        workdir.mkdir()
        dns, dial = self.pages.network()
        with dns, dial:
            tracks = yakala.youtube_tracks('https://www.youtube.com/watch?v=dQw4w9WgXcQ', {'yt_dlp': 'yt-dlp'}, workdir)
        self.assertIsNotNone(tracks)
        report = json.loads(self.report.read_text(encoding='utf-8'))
        self.assertTrue(report['safe'] and report['ok'])
        self.assertFalse(Path(report['config']).exists())

class MusicGatewayCredentialTest(YakalaCase):
    def test_music_gateway_secret_reaches_ytdlp_only_through_a_private_file(self):
        root, stub = self.root, self.file('stub.py', MUSIC_YTDLP)
        folder = root / 'job'
        folder.mkdir()
        real_run = yakala._agent_music_run

        def run(command, where, timeout, limit, input_bytes=None):  # the real launcher, aimed at the stand-in
            return real_run([sys.executable, '-I', str(stub), *command[1:]], where, timeout, limit, input_bytes)

        class Echo(socketserver.BaseRequestHandler):
            def handle(self):
                self.request.sendall(self.request.recv(1000))
        with socketserver.TCPServer(('127.0.0.1', 0), Echo) as origin:
            worker = threading.Thread(target=origin.handle_request, daemon=True)
            worker.start()
            job = {'id': '11111111-1111-4111-8111-111111111111'}
            with patch.object(yakala, '_agent_load_job', return_value=job), \
                    patch.object(yakala, '_agent_require_live_job'), \
                    patch.object(yakala, '_agent_job_folder', return_value=folder), \
                    patch.object(yakala, '_agent_music_executable', return_value=str(root / 'yt-dlp')), \
                    patch.object(yakala, '_agent_music_run', side_effect=run), \
                    patch.object(yakala, '_agent_music_connect', side_effect=lambda *_a, **_k:
                                 socket.create_connection(origin.server_address, timeout=2)):
                value = yakala._agent_music_ytdlp(root / 'vault', root / 'state', job, 'youtube',
                                                  'https://www.youtube.com/watch?v=abcdefghijk', time.monotonic() + 20)
            worker.join(2)
        report = value['report']
        self.assertTrue(report['safe'] and report['ok'])
        self.assertFalse(Path(report['config']).exists())

if __name__ == '__main__':
    unittest.main()
