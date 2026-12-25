"""A plain-http Jev endpoint reaches loopback only, and the name localhost is never resolved.

Resolving it would follow a hosts file, a search domain or a resolver (and getaddrinfo often returns
::1 before 127.0.0.1: a bridge that listens on 127.0.0.1 only leaves [::1] on the same port free for
another local account). http://localhost is therefore dialed as 127.0.0.1, then [::1] when nothing
listens there; any other name is refused. Offline: loopback servers only, and name resolution is
faked so that a lookup of localhost would answer with a documentation (TEST-NET-3) address.
"""
import base64
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import zlib

from local_server import HTTPServer
from v3_package_helpers import windows_runtime_env

PUBLIC = '203.0.113.7'  # TEST-NET-3: what a hijacked lookup of localhost answers here

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_jev_client as client

KEY = 'MARKERLOCALHOSTKEY'
NOTE = 'MARKERLOCALHOSTNOTE'


def tiny_png(width=4, height=2):
    """A valid RGB PNG, so the cover pack can finish a run against the stub bridge."""
    def chunk(kind, data):
        return len(data).to_bytes(4, 'big') + kind + data + zlib.crc32(kind + data).to_bytes(4, 'big')
    header = width.to_bytes(4, 'big') + height.to_bytes(4, 'big') + bytes([8, 2, 0, 0, 0])
    raw = b''.join(b'\x00' + b'\x80\x40\x20' * width for _ in range(height))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(raw))
            + chunk(b'IEND', b''))


def serve(test, family, host, port, hits, label):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers.get('Content-Length') or 0)
            body = json.loads(self.rfile.read(size) or b'{}')
            hits.append(dict(who=label, auth=self.headers.get('Authorization', ''), body=json.dumps(body),
                             host=self.headers.get('Host', '')))
            if '/images/' in self.path:  # the cover pack's API call: answer with an image
                data = json.dumps(dict(data=[dict(b64_json=base64.b64encode(tiny_png()).decode())], size='4x2')).encode()
            else:
                data = json.dumps(dict(answers={name: dict(type='score', score=1.5)
                                                for name in body.get('questions', {})},
                                       usage=dict(input_tokens=4, output_tokens=1))).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    class Server(HTTPServer):
        address_family = family

        def server_bind(self):
            if family == socket.AF_INET6 and hasattr(socket, 'IPV6_V6ONLY'):
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            self.socket.bind(self.server_address)
            self.server_address = self.socket.getsockname()

    server = Server((host, port), Handler)
    threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return server.server_address[1]


def hijack_resolution(test):
    """Any lookup of a name answers PUBLIC; connects off loopback fail without leaving the host.

    Returns (lookups, dials): the names that were resolved and the addresses that were dialed.
    """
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

    for patcher in (patch('socket.getaddrinfo', getaddrinfo), patch.object(socket.socket, 'connect', connect)):
        patcher.start()
        test.addCleanup(patcher.stop)
    return lookups, dials


class LocalhostEndpointTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.env = {'TYPESAFE_API_KEY': KEY, **windows_runtime_env()}
        patcher = patch.dict(os.environ, self.env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.hits = []
        # The user's bridge on IPv4 loopback, and, where the host has IPv6 loopback, another
        # listener on [::1] with the same port number.
        self.port = serve(self, socket.AF_INET, '127.0.0.1', 0, self.hits, 'bridge')
        self.squatter = False
        if socket.has_ipv6:
            try:
                serve(self, socket.AF_INET6, '::1', self.port, self.hits, 'squatter')
                self.squatter = True
            except OSError:
                pass

    def card(self):
        return dict(id='one', title='Banka notu', statement='Ozel ' + NOTE + ' icerik.', scope='user', domains=['demo'])

    def evaluate(self, base_url=None, env_url=None):
        if base_url:
            (self.state / 'jev.json').write_text(json.dumps(dict(mode='shadow', base_url=base_url)), encoding='utf-8')
        else:
            client.set_mode(self.state, 'shadow')
        if env_url:
            os.environ['TYPESAFE_BASE_URL'] = env_url
        return client.evaluate(self.state, 'banka', [self.card()])

    def assert_bridge_only(self, advice):
        # The user's bridge on 127.0.0.1 answers; the [::1] listener on the same port gets nothing.
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual(advice['scores'], {'one': 1.5})
        self.assertEqual([hit['who'] for hit in self.hits], ['bridge'])
        self.assertIn(KEY, self.hits[0]['auth'])

    def assert_refused(self, advice):
        self.assertTrue(advice['degraded'])
        self.assertIn('endpoint_invalid', advice['diagnostics'])
        self.assertEqual(advice['scores'], {})
        # Nothing reached any listener: neither the key nor the note text left the process.
        self.assertEqual(self.hits, [])

    def test_localhost_base_url_in_jev_json_reaches_the_bridge_not_the_squatter(self):
        self.assert_bridge_only(self.evaluate(base_url='http://localhost:%d' % self.port))
        # The server sees the name the user wrote.
        self.assertEqual(self.hits[0]['host'], 'localhost:%d' % self.port)

    def test_localhost_in_typesafe_base_url_reaches_the_bridge_not_the_squatter(self):
        self.assert_bridge_only(self.evaluate(env_url='http://localhost:%d/v1' % self.port))

    def test_uppercase_and_trailing_dot_localhost_reach_the_bridge(self):
        self.assert_bridge_only(self.evaluate(base_url='http://LocalHost:%d' % self.port))
        self.hits.clear()
        self.assert_bridge_only(self.evaluate(base_url='http://localhost.:%d' % self.port))

    def test_localhost_is_never_resolved_and_dials_loopback(self):
        # A hosts file or resolver that answers a public address for localhost changes nothing.
        lookups, dials = hijack_resolution(self)
        self.assertEqual(socket.getaddrinfo('localhost', 80)[0][4][0], PUBLIC)  # the fake is live
        lookups.clear()
        for base in ('http://localhost:%d', 'http://LOCALHOST.:%d/v1'):
            self.hits.clear()
            self.assert_bridge_only(self.evaluate(base_url=base % self.port))
        self.assertEqual(lookups, [])
        self.assertTrue(dials)
        self.assertEqual(set(dials), {'127.0.0.1'})

    def test_localhost_falls_back_to_ipv6_loopback_when_ipv4_refuses(self):
        if not socket.has_ipv6:
            self.skipTest('IPv6 loopback is not available on this host')
        hits = []
        try:
            port = serve(self, socket.AF_INET6, '::1', 0, hits, 'v6-bridge')
        except OSError:
            self.skipTest('IPv6 loopback is not available on this host')
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if probe.connect_ex(('127.0.0.1', port)) == 0:
                self.skipTest('the same IPv4 port is taken on this host')
        finally:
            probe.close()
        lookups, dials = hijack_resolution(self)
        advice = self.evaluate(base_url='http://localhost:%d' % port)
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual([hit['who'] for hit in hits], ['v6-bridge'])
        self.assertEqual(lookups, [])
        self.assertEqual(dials, ['127.0.0.1', '::1'])

    def test_other_local_names_are_refused(self):
        for base in ('http://sub.localhost:%d', 'http://localhost.localdomain:%d', 'http://localhost..:%d'):
            self.hits.clear()
            self.assert_refused(self.evaluate(base_url=base % self.port))

    def test_redirect_off_loopback_is_not_followed(self):
        class Redirect(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get('Content-Length') or 0))
                self.send_response(307)
                self.send_header('Location', 'http://%s:%d/v1/systemone' % (PUBLIC, 80))
                self.send_header('Content-Length', '0')
                self.end_headers()

            def log_message(self, *args):
                pass
        server = HTTPServer(('127.0.0.1', 0), Redirect)
        threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        lookups, dials = hijack_resolution(self)
        advice = self.evaluate(base_url='http://localhost:%d' % server.server_address[1])
        self.assertTrue(advice['degraded'])
        self.assertEqual(advice['scores'], {})
        self.assertNotIn(PUBLIC, dials)

    def test_plain_http_connection_dials_loopback_only(self):
        # Even a URL that got past _endpoint cannot make the Jev opener dial another address.
        lookups, dials = hijack_resolution(self)
        import urllib.error
        import urllib.request
        for url in ('http://%s:%d/v1/systemone' % (PUBLIC, self.port), 'http://example.invalid:%d/' % self.port):
            with self.assertRaises(urllib.error.URLError, msg=url):
                client._opener('http://localhost:%d' % self.port).open(
                    urllib.request.Request(url, data=b'{}', method='POST'), timeout=2)
        self.assertEqual(lookups, [])
        self.assertEqual(dials, [])
        self.assertEqual(self.hits, [])

    def test_literal_ipv4_loopback_reaches_the_bridge(self):
        advice = self.evaluate(base_url='http://127.0.0.1:%d' % self.port)
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual(advice['scores'], {'one': 1.5})
        self.assertEqual([hit['who'] for hit in self.hits], ['bridge'])

    def test_literal_ipv6_loopback_is_accepted(self):
        if not self.squatter:
            self.skipTest('IPv6 loopback is not available on this host')
        advice = self.evaluate(base_url='http://[::1]:%d' % self.port)
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual([hit['who'] for hit in self.hits], ['squatter'])

    def test_endpoint_rule(self):
        for base in ('http://127.1:8765', 'http://[::ffff:127.0.0.1]:8765', 'http://example.com', 'ftp://127.0.0.1',
                     'http://localhost..:8765', 'http://sub.localhost:8765', 'http://localhost.localdomain:8765',
                     'http://LocalHost.localdomain', 'http://localhost.example.com', 'http://\u217clocalhost:8765',
                     'http://\u217cocalhost:8765', 'http://localhost\u3002:8765', 'http://user@localhost:8765',
                     'http://localhost:8765?x=1', 'http://localhost:99999', 'http://localhost%2e:8765'):
            with self.assertRaises(ValueError, msg=base):
                client._endpoint(base)
        for base in ('http://127.0.0.1:8765', 'http://[::1]:8765', 'https://localhost:8443', 'https://api.typesafe.ai',
                     'http://localhost:8765', 'http://localhost.:8765', 'http://LOCALHOST', 'HTTP://LocalHost.:1/v1'):
            self.assertTrue(client._endpoint(base).endswith('/v1/systemone'), base)

    def test_localhost_still_skips_the_proxy(self):
        # An HTTPS localhost bridge is still allowed and must not go through a configured proxy.
        import urllib.request
        proxy = 'http://127.0.0.1:%d' % self.port
        os.environ.update(HTTPS_PROXY=proxy, https_proxy=proxy, ALL_PROXY=proxy, all_proxy=proxy)

        def proxies(endpoint):
            handlers = [h for h in client._opener(endpoint).handlers if isinstance(h, urllib.request.ProxyHandler)]
            return handlers[0].proxies if handlers else {}
        self.assertEqual(proxies('https://localhost:8443/v1/systemone'), {})
        self.assertEqual(proxies('https://api.typesafe.ai/v1/systemone').get('https'), proxy)

    def test_plain_http_localhost_never_goes_through_the_proxy(self):
        hits = []
        proxy = 'http://127.0.0.1:%d' % serve(self, socket.AF_INET, '127.0.0.1', 0, hits, 'proxy')
        for name in ('HTTP_PROXY', 'http_proxy', 'ALL_PROXY', 'all_proxy'):
            os.environ[name] = proxy
        for base in ('http://localhost:%d', 'http://localhost.:%d'):
            self.hits.clear()
            self.assert_bridge_only(self.evaluate(base_url=base % self.port))
        self.assertEqual([hit for hit in hits if hit['who'] == 'proxy'], [])


class KapakApiUrlTest(unittest.TestCase):
    """Same rule for the cover pack, which sends OPENAI_API_KEY to its --api-url."""

    def run_api(self, url, env=None):
        import contextlib
        import importlib.util
        import io
        root = Path(__file__).resolve().parents[1]
        # uret.py builds its openers at import time and urllib reads *_PROXY then, as in the real CLI;
        # so the module is imported under the same environment the run uses.
        run_env = {'OPENAI_API_KEY': KEY, **windows_runtime_env(), **(env or {})}
        previous = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            spec = importlib.util.spec_from_file_location('kapak_uretimi_uret_localhost', root / 'extras/kapak-uretimi/uret.py')
            uret = importlib.util.module_from_spec(spec)
            with patch.dict(os.environ, run_env, clear=True):
                spec.loader.exec_module(uret)
        finally:
            sys.dont_write_bytecode = previous
        hits = []
        port = serve(self, socket.AF_INET, '127.0.0.1', 0, hits, 'bridge')
        if socket.has_ipv6:
            try:
                serve(self, socket.AF_INET6, '::1', port, hits, 'squatter')
            except OSError:
                pass
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        (folder / 'temel.txt').write_text('Sakin bir masa.\n', encoding='utf-8')
        err = io.StringIO()
        with patch.dict(os.environ, run_env, clear=True), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            try:
                code = uret.main(['api', '--prompts', str(folder / 'temel.txt'), '--out', str(folder / 'o'),
                                  '--api-url', url % port, '--paralel', '1'])
            except SystemExit as exc:
                code = exc.code
        return code, err.getvalue(), hits

    def test_localhost_api_url_is_dialed_as_loopback_without_a_lookup(self):
        lookups, dials = hijack_resolution(self)
        code, err, hits = self.run_api('http://localhost:%d/v1')
        self.assertEqual(code, 0, err)
        self.assertEqual(lookups, [])
        self.assertTrue(dials)
        self.assertEqual(set(dials), {'127.0.0.1'})
        self.assertEqual([hit['who'] for hit in hits], ['bridge'])
        self.assertIn(KEY, hits[0]['auth'])
        self.assertTrue(hits[0]['host'].startswith('localhost:'), hits[0]['host'])

    def test_localhost_api_url_skips_a_configured_proxy(self):
        proxy_hits = []
        proxy = 'http://127.0.0.1:%d' % serve(self, socket.AF_INET, '127.0.0.1', 0, proxy_hits, 'proxy')
        code, err, hits = self.run_api('http://localhost:%d/v1', env=dict(HTTP_PROXY=proxy, http_proxy=proxy,
                                                                         ALL_PROXY=proxy, all_proxy=proxy))
        self.assertEqual(proxy_hits, [])
        self.assertEqual([hit['who'] for hit in hits], ['bridge'])
        self.assertEqual(code, 0, err)

    def test_other_local_names_are_refused_before_any_call(self):
        for url in ('http://sub.localhost:%d/v1', 'http://localhost.localdomain:%d/v1'):
            code, err, hits = self.run_api(url)
            self.assertEqual(code, 2, url)
            self.assertIn('https', err)
            self.assertEqual(hits, [])


if __name__ == '__main__':
    unittest.main()
