"""Yakala's loopback proxies serve only the helper they were started for.

Loopback is shared by every local account and process. The egress guard carries the user's own
proxy login, and the music gateway spends a per-job budget, so each one requires a per-run
credential. The credential reaches the helper through its environment or a private config file,
never through a command line, which other local accounts can read (`ps`).
"""
import base64
import json
import os
import shlex
import socket
import socketserver
import stat
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

from v3_yakala_egress_test import PUBLIC, Pages, Upstream, without_proxies

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as yakala  # noqa: E402

USER_LOGIN = 'kullanici:Parola-7731'


def basic(text):
    return 'Basic ' + base64.b64encode(text.encode()).decode()


def send(port, head, follow=b''):
    """One raw proxy request; the whole answer. With `follow`, it is sent after a 200 tunnel answer."""
    with socket.create_connection(('127.0.0.1', port), 10) as client:
        client.sendall(head)
        data = b''
        if follow:
            while b'\r\n\r\n' not in data:
                chunk = client.recv(4096)
                if not chunk:
                    return data
                data += chunk
            if not data.startswith(b'HTTP/1.1 200'):
                return data
            client.sendall(follow)
        while True:
            chunk = client.recv(65536)
            if not chunk:
                return data
            data += chunk


class EgressGuardCredentialTest(unittest.TestCase):
    """The guard of a helper run, with the user's authenticated proxy behind it."""

    def setUp(self):
        self.pages = Pages(self)
        self.upstream = Upstream(self)
        env = without_proxies()
        env.start()
        self.addCleanup(env.stop)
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
                    reply = send(url.port, connect + header + b'\r\n')
                    self.assertTrue(reply.startswith(b'HTTP/1.1 407'), reply[:80])
                    self.assertIn(b'Proxy-Authenticate: Basic', reply)
                    reply = send(url.port, b'GET http://ornek.example/duz HTTP/1.1\r\nHost: ornek.example\r\n' + header + b'\r\n')
                    self.assertTrue(reply.startswith(b'HTTP/1.1 407'), reply[:80])
            self.assertEqual(self.upstream.asked, [])
            self.assertEqual(self.pages.hits, {'public': [], 'secret': []})

            # The helper itself: the run's credential opens the tunnel through the user's proxy.
            tunnel = send(url.port, connect + ('Proxy-Authorization: %s\r\n\r\n' % own).encode(),
                          b'GET /acik HTTP/1.1\r\nHost: ornek.example\r\nConnection: close\r\n\r\n')
            plain = send(url.port, ('GET http://ornek.example/duz HTTP/1.1\r\nHost: ornek.example\r\n'
                                    'proxy-authorization: basic %s\r\n\r\n' % own.split(' ', 1)[1]).encode())
        self.assertIn(b'Acik makale metni.', tunnel)
        self.assertIn(b'Acik makale metni.', plain)
        self.assertEqual(self.upstream.asked, [('http', 'CONNECT', PUBLIC + ':443', basic(USER_LOGIN)),
                                               ('http', 'CONNECT', PUBLIC + ':80', basic(USER_LOGIN))])
        self.assertTrue(all('Proxy-Authorization' not in h for h in self.pages.headers))  # never to the site

    def test_each_run_has_its_own_credential(self):
        with yakala._HelperNetwork() as first, yakala._HelperNetwork() as second:
            self.assertNotEqual(urlparse(first.url).password, urlparse(second.url).password)


# Stands in for yt-dlp as a real child process. Like yt-dlp it reads the files named by
# --config-locations even under --ignore-config, takes --proxy from there, and sends the proxy URL's
# login as Basic Proxy-Authorization (urllib). It reports what it saw.
YTDLP = textwrap.dedent('''
    import json, os, shlex, stat, sys, urllib.request
    argv = sys.argv[1:]
    config = argv[argv.index('--config-locations') + 1] if '--config-locations' in argv else None
    options = shlex.split(open(config, encoding='utf-8').read(), comments=True) if config else []
    proxy = options[options.index('--proxy') + 1] if '--proxy' in options else None
    body = None
    if proxy:  # never a direct lookup of the test's made-up name
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({'http': proxy, 'https': proxy}))
        try:
            body = opener.open('http://ornek.example/acik', timeout=20).read().decode('utf-8')
        except Exception as exc:
            body = 'HATA ' + str(exc)
    report = {'argv': argv, 'config': config, 'options': options, 'proxy': proxy, 'body': body,
              'environment': os.environ.get('ALL_PROXY'),
              'mode': stat.S_IMODE(os.stat(config).st_mode) if config else None,
              'folder': stat.S_IMODE(os.stat(os.path.dirname(config)).st_mode) if config else None}
    with open(os.environ['YAKALA_TEST_REPORT'], 'w', encoding='utf-8') as handle:
        json.dump(report, handle)
    print(json.dumps({'id': 'dQw4w9WgXcQ', 'language': 'en', 'subtitles': {}, 'automatic_captions': {}}))
''')


class YtDlpCredentialTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='yakala-vekil-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pages = Pages(self)
        (self.root / 'yt_dlp_stub.py').write_text(YTDLP, encoding='utf-8')
        self.report = self.root / 'report.json'
        real_run = yakala._run

        def run(command, timeout, cwd=None, limit=None):  # the real _run (env, guard), aimed at the stand-in
            return real_run([sys.executable, str(self.root / 'yt_dlp_stub.py'), *command[1:]], timeout, cwd)
        env = without_proxies()
        env.start()
        self.addCleanup(env.stop)
        os.environ['YAKALA_TEST_REPORT'] = str(self.report)
        for patcher in (patch.object(yakala, '_run', run), patch.object(yakala, '_safe_network_url'),
                        patch('urllib.request.getproxies', return_value={})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_isle_ytdlp_gets_the_guard_credential_from_a_private_file_not_from_argv(self):
        workdir = self.root / 'is'
        workdir.mkdir()
        dns, dial = self.pages.network()
        with dns, dial:
            tracks = yakala.youtube_tracks('https://www.youtube.com/watch?v=dQw4w9WgXcQ', {'yt_dlp': 'yt-dlp'}, workdir)
        self.assertIsNotNone(tracks)
        report = json.loads(self.report.read_text(encoding='utf-8'))
        argv = report['argv']
        self.assertNotIn('--proxy', argv)
        self.assertTrue(report['config'], argv)
        self.assertLess(argv.index('--ignore-config'), argv.index('--config-locations'))
        proxy = urlparse(report['proxy'])
        self.assertEqual((proxy.hostname, proxy.username), ('127.0.0.1', urlparse(report['environment']).username))
        self.assertEqual(report['proxy'], report['environment'])  # the same guard, through env and file
        self.assertTrue(proxy.password)
        self.assertFalse(any(proxy.password in part for part in argv), argv)
        self.assertIn('Acik makale metni.', report['body'])  # the credential works: the guard let it through
        if os.name != 'nt':
            self.assertEqual((report['mode'], report['folder']), (0o600, 0o700))
        self.assertFalse(Path(report['config']).exists())  # removed with the guard


# Stands in for yt-dlp in the music path: the proxy URL comes only from the config file; the
# stand-in opens one CONNECT with that login and echoes a payload through the tunnel.
MUSIC_YTDLP = textwrap.dedent('''
    import base64, json, os, shlex, socket, stat, sys
    from urllib.parse import urlparse
    argv = sys.argv[1:]
    config = argv[argv.index('--config-locations') + 1] if '--config-locations' in argv else None
    options = shlex.split(open(config, encoding='utf-8').read(), comments=True) if config else []
    named = {key: options[options.index(key) + 1] for key in ('--proxy', '--geo-verification-proxy') if key in options}
    proxy = urlparse(named.get('--proxy', ''))
    reply = echo = b''
    if proxy.port:
        login = base64.b64encode(('%s:%s' % (proxy.username, proxy.password)).encode()).decode()
        with socket.create_connection(('127.0.0.1', proxy.port), 5) as client:
            client.sendall(('CONNECT youtube.com:443 HTTP/1.1\\r\\nHost: youtube.com:443\\r\\n'
                            'Proxy-Authorization: Basic %s\\r\\n\\r\\n' % login).encode())
            reply = client.recv(1000)
            if reply.startswith(b'HTTP/1.1 200'):
                client.sendall(b'fixture payload')
                echo = client.recv(1000)
    print(json.dumps({'id': 'abcdefghijk', '_type': 'video', 'report': {
        'argv': argv, 'named': named, 'reply': reply.decode('latin-1'), 'echo': echo.decode('latin-1'), 'config': config,
        'mode': stat.S_IMODE(os.stat(config).st_mode) if config else None}}))
''')


class MusicGatewayCredentialTest(unittest.TestCase):
    def test_music_gateway_secret_reaches_ytdlp_only_through_a_private_file(self):
        tmp = tempfile.TemporaryDirectory(prefix='yakala-muzik-vekil-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / 'stub.py').write_text(MUSIC_YTDLP, encoding='utf-8')
        folder = root / 'job'
        folder.mkdir()
        real_run = yakala._agent_music_run

        def run(command, where, timeout, limit, input_bytes=None):  # the real launcher, aimed at the stand-in
            return real_run([sys.executable, '-I', str(root / 'stub.py'), *command[1:]], where, timeout, limit, input_bytes)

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
        argv = report['argv']
        self.assertNotIn('--proxy', argv)
        self.assertNotIn('--geo-verification-proxy', argv)
        proxy = urlparse(report['named'].get('--proxy', ''))
        self.assertEqual(report['named'].get('--geo-verification-proxy'), report['named'].get('--proxy'))
        self.assertEqual(proxy.hostname, '127.0.0.1')
        self.assertTrue(proxy.password)
        self.assertFalse(any(proxy.password in part for part in argv), argv)
        self.assertTrue(report['reply'].startswith('HTTP/1.1 200'), report['reply'])
        self.assertEqual(report['echo'], 'fixture payload')
        if os.name != 'nt':
            self.assertEqual(report['mode'], 0o600)
        self.assertFalse(Path(report['config']).exists())


if __name__ == '__main__':
    unittest.main()
