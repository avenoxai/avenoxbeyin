"""No DNS on localhost. IPv4 gets first choice even with another listener on ::1."""
import base64
import contextlib
import io
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
import urllib.request
from unittest.mock import patch

from local_server import ThreadingHTTPServer
from v3_line_endings_test import module
from v3_yakala_completion_test import png
from v3_package_helpers import ROOT, windows_runtime_env

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_jev_client as client

PUBLIC = '203.0.113.7'  # TEST-NET-3: what a hijacked lookup of localhost answers here
KEY = 'MARKERLOCALHOSTKEY'
NOTE = 'MARKERLOCALHOSTNOTE'
PROXY_NAMES = ('HTTP_PROXY', 'http_proxy', 'HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy')

def serve(test, label, hits, family=socket.AF_INET, port=0, redirect=None):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
            hits.append(dict(who=label, auth=self.headers.get('Authorization', ''), path=self.path,
                             host=self.headers.get('Host', '')))
            if '/images/' in self.path:  # the cover pack's API call: answer with an image
                reply = dict(data=[dict(b64_json=base64.b64encode(png(4, 2)).decode())], size='4x2')
            else:
                reply = dict(answers={name: dict(type='score', score=1.5) for name in body.get('questions', {})},
                             usage=dict(input_tokens=4, output_tokens=1))
            data = json.dumps(reply).encode()
            self.send_response(307 if redirect else 200)
            if redirect:
                self.send_header('Location', redirect)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        address_family = family

        def server_bind(self):
            if family == socket.AF_INET6 and hasattr(socket, 'IPV6_V6ONLY'):
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            self.socket.bind(self.server_address)
            self.server_address = self.socket.getsockname()

    server = Server(('127.0.0.1' if family == socket.AF_INET else '::1', port), Handler)
    threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return server.server_address[1]

def serve_ipv6(test, label, hits, port=0):
    if socket.has_ipv6:
        try:
            return serve(test, label, hits, socket.AF_INET6, port)
        except OSError:
            pass

def hijack_resolution(test):
    lookups, dials = [], []
    real_getaddrinfo, real_connect = socket.getaddrinfo, socket.socket.connect
    literal = ('127.0.0.1', '::1', PUBLIC)

    def getaddrinfo(host, port, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        if name not in literal and name is not None:
            lookups.append(name)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (PUBLIC, port))]
        return real_getaddrinfo(host, port, *args, **kwargs)

    def connect(sock, address):
        dials.append(address[0])
        if address[0] not in ('127.0.0.1', '::1'):
            raise ConnectionRefusedError('test: off-loopback dial blocked')
        return real_connect(sock, address)

    test.enterContext(patch('socket.getaddrinfo', getaddrinfo))
    test.enterContext(patch.object(socket.socket, 'connect', connect))
    return lookups, dials

class LocalhostEndpointTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'TYPESAFE_API_KEY': KEY, **windows_runtime_env()}, clear=True))
        self.hits = []
        self.port = serve(self, 'bridge', self.hits)
        self.squatter = serve_ipv6(self, 'squatter', self.hits, self.port)

    def evaluate(self, base_url=None, env_url=None):
        if base_url:
            (self.state / 'jev.json').write_text(json.dumps(dict(mode='shadow', base_url=base_url)), encoding='utf-8')
        else:
            client.set_mode(self.state, 'shadow')
        if env_url:
            os.environ['TYPESAFE_BASE_URL'] = env_url
        card = dict(id='one', title='Banka notu', statement='Ozel ' + NOTE + ' icerik.', scope='user', domains=['demo'])
        return client.evaluate(self.state, 'banka', [card])

    def assert_bridge_only(self, advice):
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual(advice['scores'], {'one': 1.5})
        self.assertEqual([(hit['who'], hit['path']) for hit in self.hits], [('bridge', '/v1/systemone')])
        self.assertIn(KEY, self.hits[0]['auth'])

    def test_localhost_reaches_only_the_ipv4_bridge_without_dns_or_proxy(self):
        proxied = []
        proxy = 'http://127.0.0.1:%d' % serve(self, 'proxy', proxied)
        os.environ.update({name: proxy for name in PROXY_NAMES})
        lookups, dials = hijack_resolution(self)
        for host in ('localhost', 'LocalHost', 'localhost.', '127.0.0.1', 'LOCALHOST.'):
            with self.subTest(host=host):
                self.hits.clear()
                self.assert_bridge_only(self.evaluate(base_url=f'http://{host}:{self.port}'))
                if host == 'localhost':
                    self.assertEqual(self.hits[0]['host'], f'localhost:{self.port}')
        self.assertEqual((lookups, proxied, set(dials)), ([], [], {'127.0.0.1'}))

    def test_localhost_in_typesafe_base_url_reaches_the_bridge_not_the_squatter(self):
        self.assert_bridge_only(self.evaluate(env_url='http://localhost:%d/v1' % self.port))

    def test_localhost_falls_back_to_ipv6_loopback_when_ipv4_refuses(self):
        hits = []
        port = serve_ipv6(self, 'v6-bridge', hits)
        if port is None:
            self.skipTest('IPv6 loopback is not available on this host')
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if probe.connect_ex(('127.0.0.1', port)) == 0:
                self.skipTest('the same IPv4 port is taken on this host')
        lookups, dials = hijack_resolution(self)
        advice = self.evaluate(base_url='http://localhost:%d' % port)
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual([hit['who'] for hit in hits], ['v6-bridge'])
        self.assertEqual((lookups, dials), ([], ['127.0.0.1', '::1']))

    def test_redirect_off_loopback_is_not_followed(self):
        port = serve(self, 'redirect', self.hits, redirect='http://%s:%d/v1/systemone' % (PUBLIC, 80))
        lookups, dials = hijack_resolution(self)
        advice = self.evaluate(base_url='http://localhost:%d' % port)
        self.assertEqual([hit['who'] for hit in self.hits], ['redirect'])
        self.assertTrue(advice['degraded'])
        self.assertEqual(advice['scores'], {})
        self.assertNotIn(PUBLIC, dials)

    def test_plain_http_connection_dials_loopback_only(self):
        # Even a URL that got past _endpoint cannot make the Jev opener dial another address.
        lookups, dials = hijack_resolution(self)
        for url in ('http://%s:%d/v1/systemone' % (PUBLIC, self.port), 'http://example.invalid:%d/' % self.port):
            with self.assertRaises(urllib.error.URLError, msg=url):
                client._opener('http://localhost:%d' % self.port).open(
                    urllib.request.Request(url, data=b'{}', method='POST'), timeout=2)
        self.assertEqual((lookups, dials, self.hits), ([], [], []))

    def test_literal_ipv6_loopback_is_accepted(self):
        if not self.squatter:
            self.skipTest('IPv6 loopback is not available on this host')
        advice = self.evaluate(base_url='http://[::1]:%d' % self.port)
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual([hit['who'] for hit in self.hits], ['squatter'])

    def test_loopback_never_goes_through_a_configured_proxy(self):
        proxy = 'http://127.0.0.1:8888'
        os.environ.update(dict.fromkeys(PROXY_NAMES, proxy))
        def proxies(endpoint):
            handlers = [h for h in client._opener(endpoint).handlers if isinstance(h, urllib.request.ProxyHandler)]
            self.assertLessEqual(len(handlers), 1)
            return handlers[0].proxies if handlers else {}
        for endpoint in ('http://127.0.0.1:8765/v1/systemone', 'http://localhost:8765/v1/systemone',
                         'http://[::1]:8765/v1/systemone', 'https://127.0.0.1/v1/systemone',
                         'https://localhost:8443/v1/systemone'):
            self.assertEqual(proxies(endpoint), {}, endpoint)
        self.assertEqual(proxies('https://api.typesafe.ai/v1/systemone').get('https'), proxy)

class KapakApiUrlTest(unittest.TestCase):
    def run_api(self, url, env=None):
        hits = []
        port = serve(self, 'bridge', hits)
        serve_ipv6(self, 'squatter', hits, port)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / 'temel.txt').write_text('Sakin bir masa.\n', encoding='utf-8')
        err = io.StringIO()
        with patch.dict(os.environ, {'OPENAI_API_KEY': KEY, **windows_runtime_env(), **(env or {})}, clear=True), \
                patch.object(sys, 'dont_write_bytecode', True), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            uret = module(ROOT / 'extras/kapak-uretimi/uret.py', 'kapak_uretimi_uret_localhost')
            try:
                code = uret.main(['api', '--prompts', str(folder / 'temel.txt'), '--out', str(folder / 'o'),
                                  '--api-url', url % port, '--paralel', '1'])
            except SystemExit as exc:
                code = exc.code
        return code, err.getvalue(), hits

    def test_localhost_api_url_is_dialed_as_loopback_without_a_lookup(self):
        lookups, dials = hijack_resolution(self)
        proxied = []
        proxy = 'http://127.0.0.1:%d' % serve(self, 'proxy', proxied)
        code, err, hits = self.run_api('http://localhost:%d/v1', env={name: proxy for name in PROXY_NAMES})
        self.assertEqual(proxied, [])
        self.assertEqual(code, 0, err)
        self.assertEqual(lookups, [])
        self.assertTrue(dials)
        self.assertEqual(set(dials), {'127.0.0.1'})
        self.assertEqual([hit['who'] for hit in hits], ['bridge'])
        self.assertIn(KEY, hits[0]['auth'])
        self.assertTrue(hits[0]['host'].startswith('localhost:'), hits[0]['host'])

    def test_other_local_names_are_refused_before_any_call(self):
        for url in ('http://sub.localhost:%d/v1', 'http://localhost.localdomain:%d/v1'):
            code, err, hits = self.run_api(url)
            self.assertEqual(code, 2, url)
            self.assertIn('https', err)
            self.assertEqual(hits, [])

if __name__ == '__main__':
    unittest.main()
