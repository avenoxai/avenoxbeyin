"""#670: stdlib fallback pins destinations through the user's proxy, too."""
from http.server import BaseHTTPRequestHandler
import shutil
import socket
import ssl
import subprocess
import unittest
from unittest.mock import patch

from v3_yakala_egress_test import Pages, Upstream, without_proxies
from v3_yakala_helpers import SCRIPTS, InstalledCase, PageHandler, PUBLIC, YakalaCase, serve, yakala


class StdlibProxyPinningTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.pages = Pages(self)
        self.upstream = Upstream(self)

    def fetch(self, path='/page', scheme='http', proxy_scheme='http', host='ornek.example'):
        proxy = '%s://user:secret@127.0.0.1:%d' % (proxy_scheme, self.upstream.port)
        with without_proxies(), patch('urllib.request.getproxies', return_value={scheme: proxy}):
            return yakala.via_stdlib('%s://%s%s' % (scheme, host, path))

    def test_a_proxy_receives_only_the_checked_ip_and_the_original_host_reaches_the_origin(self):
        for scheme, expected in (('http', ('http', 'CONNECT', PUBLIC + ':80')),
                                 ('socks4a', ('socks4', PUBLIC, 80)),  # this and the next ask for remote DNS
                                 ('socks5h', ('socks5', 1, PUBLIC))):
            with self.subTest(scheme=scheme):
                self.upstream.asked.clear()
                dns, dial = self.pages.network()
                with dns, dial:
                    self.assertIn('Acik makale', self.fetch('/page?q=1', proxy_scheme=scheme))
                self.assertEqual([asked[:3] for asked in self.upstream.asked], [expected])
        self.assertEqual(self.pages.hits['public'], ['/page?q=1'] * 3)
        self.assertEqual({page['Host'] for page in self.pages.headers}, {'ornek.example'})

    def test_tls_keeps_original_verification_context_and_hostname(self):
        # Use real tunnel sockets and an instrumented TLS boundary (no external network/cert).
        # Verification settings stay enabled; only the final encryption is stubbed to let the
        # synthetic HTTP endpoint observe the origin Host and absence of proxy credentials.
        context = ssl.create_default_context()
        observed = []
        parse = BaseHTTPRequestHandler.parse_request
        def record(handler):
            result = parse(handler)
            observed.append((handler.headers.get('Host'), handler.headers.get('Proxy-Authorization')))
            return result
        dns, dial = self.pages.network()
        with dns, dial, patch.object(ssl, '_create_default_https_context', return_value=context), \
                patch.object(context, 'wrap_socket', side_effect=lambda sock, **kwargs: sock) as tls, \
                patch.object(BaseHTTPRequestHandler, 'parse_request', record):
            self.assertIn('Acik makale', self.fetch('/tls', scheme='https'))
        self.assertEqual(tls.call_args.kwargs, {'server_hostname': 'ornek.example'})
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(observed, [('ornek.example', None)])
        self.assertEqual(self.upstream.asked[0][:3], ('http', 'CONNECT', PUBLIC + ':443'))
        self.assertIsNotNone(self.upstream.asked[0][3])

    def test_no_proxy_stays_direct_and_still_pins_checked_ip(self):
        dns, dial = self.pages.network()
        proxy = 'http://127.0.0.1:%d' % self.upstream.port
        with without_proxies(), dns, dial, patch('urllib.request.getproxies',
                return_value={'http': proxy, 'no': 'ornek.example'}), \
                patch('urllib.request.proxy_bypass', return_value=True):
            self.assertIn('Acik makale', yakala.via_stdlib('http://ornek.example/direct'))
        self.assertEqual(self.upstream.asked, [])
        self.assertEqual(self.pages.hits['secret'], [])

    def test_unsupported_tls_proxy_fails_closed(self):
        dns, dial = self.pages.network()
        with dns, dial:
            self.assertIsNone(self.fetch(proxy_scheme='https'))
        self.assertEqual(self.upstream.asked, [])
        self.assertEqual(self.pages.hits, {'public': [], 'secret': []})

    def test_rebinding_at_proxy_cannot_reach_private_service(self):
        # The local guard sees a public DNS answer. A separate upstream resolver gets loopback.
        # Real sockets still carry the traffic: the old hostname proxy path reaches the secret.
        original_dial = Upstream._dial
        connect = socket.create_connection
        def proxy_dns(host, port):
            if host == 'ornek.example':
                return connect(('127.0.0.1', self.pages.secret), 10)
            return original_dial(host, port)
        dns, dial = self.pages.network()
        with dns, dial, patch.object(Upstream, '_dial', staticmethod(proxy_dns)):
            text = self.fetch()
        self.assertEqual(self.pages.hits['secret'], [])
        self.assertIn('Acik makale', text)
        self.assertEqual(self.upstream.asked[0][:3], ('http', 'CONNECT', PUBLIC + ':80'))

    @unittest.skipUnless(shutil.which('openssl'), 'openssl required only to generate ephemeral TLS fixture')
    def test_real_tls_verification_and_sni_survive_numeric_proxy_tunnel(self):
        key, cert = self.root / 'key.pem', self.root / 'cert.pem'
        subprocess.run([shutil.which('openssl'), 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=ornek.example', '-addext', 'subjectAltName=DNS:ornek.example',
                        '-keyout', str(key), '-out', str(cert)], capture_output=True, check=True, timeout=30)
        seen, names = [], []

        class Handler(PageHandler):
            def do_GET(self):
                seen.append((self.headers.get('Host'), self.headers.get('Proxy-Authorization')))
                self.answer(b'<html><p>' + b'Verified TLS origin content. ' * 30 + b'</p></html>')
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        context.set_servername_callback(lambda sock, name, ctx: names.append(name))
        self.pages.public = serve(self, Handler, tls=context)
        trusted = ssl.create_default_context(cafile=str(cert))
        dns, dial = self.pages.network()
        with dns, dial, patch.object(ssl, '_create_default_https_context', return_value=trusted):
            for proxy_scheme in ('http', 'socks5h', 'socks4a'):
                with self.subTest(proxy=proxy_scheme):
                    self.assertIn('Verified TLS origin content', self.fetch(scheme='https', proxy_scheme=proxy_scheme))
            self.assertIsNone(self.fetch(scheme='https', host='wrong.example'))
        self.assertEqual(names, ['ornek.example'] * 3 + ['wrong.example'])
        self.assertEqual(seen, [('ornek.example', None)] * 3)
        self.assertTrue(trusted.check_hostname)
        self.assertEqual(trusted.verify_mode, ssl.CERT_REQUIRED)

    def test_redirect_to_private_target_is_blocked_before_proxy_request(self):
        dns, dial = self.pages.network()
        with dns, dial:
            text = self.fetch('/yonlendir')
        self.assertIsNone(text)
        self.assertEqual(len(self.upstream.asked), 1)
        self.assertEqual(self.pages.hits['secret'], [])

    def test_refused_proxy_tunnel_never_falls_back_direct(self):
        self.upstream.refuse = True
        dns, dial = self.pages.network()
        with dns, dial:
            self.assertIsNone(self.fetch())
        self.assertEqual(self.pages.hits, {'public': [], 'secret': []})
        self.assertEqual(self.upstream.asked[0][:3], ('http', 'CONNECT', PUBLIC + ':80'))


class InstalledModuleTest(InstalledCase):
    def test_an_installation_runs_the_module_these_tests_load(self):
        self.assertEqual((self.vault / '.claude/scripts/beyin_v3_yakala.py').read_bytes(),
                         (SCRIPTS / 'beyin_v3_yakala.py').read_bytes())


if __name__ == '__main__':
    unittest.main()
