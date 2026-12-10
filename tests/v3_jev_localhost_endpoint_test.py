"""A plain-http Jev endpoint must be a literal loopback address, never the name localhost.

The name is resolved by getaddrinfo, which often returns ::1 before 127.0.0.1. A local bridge that
listens on 127.0.0.1 only leaves [::1] on the same port free for another local account, so a
localhost endpoint would hand that account the API key and the note excerpts. Offline: loopback
servers only.
"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from v3_package_helpers import windows_runtime_env

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_jev_client as client

KEY = 'MARKERLOCALHOSTKEY'
NOTE = 'MARKERLOCALHOSTNOTE'


def serve(test, family, host, port, hits, label):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers.get('Content-Length') or 0)
            body = json.loads(self.rfile.read(size) or b'{}')
            hits.append(dict(who=label, auth=self.headers.get('Authorization', ''), body=json.dumps(body)))
            data = json.dumps(dict(answers={name: dict(type='score', score=1.5) for name in body.get('questions', {})},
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

    def assert_refused(self, advice):
        self.assertTrue(advice['degraded'])
        self.assertIn('endpoint_invalid', advice['diagnostics'])
        self.assertEqual(advice['scores'], {})
        # Nothing reached any listener: neither the key nor the note text left the process.
        self.assertEqual(self.hits, [])

    def test_localhost_base_url_in_jev_json_is_refused(self):
        self.assert_refused(self.evaluate(base_url='http://localhost:%d' % self.port))

    def test_localhost_in_typesafe_base_url_is_refused(self):
        self.assert_refused(self.evaluate(env_url='http://localhost:%d/v1' % self.port))

    def test_uppercase_localhost_is_refused(self):
        self.assert_refused(self.evaluate(base_url='http://LocalHost:%d' % self.port))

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
        for base in ('http://localhost:8765', 'http://localhost.:8765', 'http://LOCALHOST', 'http://127.1:8765',
                     'http://[::ffff:127.0.0.1]:8765', 'http://example.com', 'ftp://127.0.0.1'):
            with self.assertRaises(ValueError, msg=base):
                client._endpoint(base)
        for base in ('http://127.0.0.1:8765', 'http://[::1]:8765', 'https://localhost:8443', 'https://api.typesafe.ai'):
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


class KapakApiUrlTest(unittest.TestCase):
    """Same rule for the cover pack, which sends OPENAI_API_KEY to its --api-url."""

    def run_api(self, url):
        import contextlib
        import importlib.util
        import io
        root = Path(__file__).resolve().parents[1]
        previous = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            spec = importlib.util.spec_from_file_location('kapak_uretimi_uret_localhost', root / 'extras/kapak-uretimi/uret.py')
            uret = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(uret)
        finally:
            sys.dont_write_bytecode = previous
        hits = []
        port = serve(self, socket.AF_INET, '127.0.0.1', 0, hits, 'bridge')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        (folder / 'temel.txt').write_text('Sakin bir masa.\n', encoding='utf-8')
        err = io.StringIO()
        with patch.dict(os.environ, {'OPENAI_API_KEY': KEY, **windows_runtime_env()}, clear=True), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            try:
                code = uret.main(['api', '--prompts', str(folder / 'temel.txt'), '--out', str(folder / 'o'),
                                  '--api-url', url % port, '--paralel', '1'])
            except SystemExit as exc:
                code = exc.code
        return code, err.getvalue(), hits

    def test_localhost_api_url_is_refused_before_any_call(self):
        code, err, hits = self.run_api('http://localhost:%d/v1')
        self.assertEqual(code, 2)
        self.assertIn('https', err)
        self.assertEqual(hits, [])


if __name__ == '__main__':
    unittest.main()
