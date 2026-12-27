"""#299: Defuddle and yt-dlp reach only public addresses, through a loopback guard proxy; the plain-HTTP
fallback of `yakala isle` has a total deadline."""
import base64
from email.message import Message
from http.server import BaseHTTPRequestHandler
import io
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlparse

from local_server import ThreadingHTTPServer
from v3_yakala_defuddle_consent_test import approved_test_state
from v3_package_helpers import inherited_env, isolate_user_state

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_yakala as yakala  # noqa: E402
isolate_user_state(yakala)  # card locks stay out of the real user state root

NO_TOOLS = {key: None for key in ('npx', 'yt_dlp', 'whisper', 'pdftotext', 'ffmpeg')}
PUBLIC = '8.8.8.8'  # the address the fake resolver gives a "public" test name


def without_proxies():
    """os.environ for a helper run: the suite's environment with no proxy or bypass list of its own."""
    env = {key: value for key, value in inherited_env().items()
           if key.upper() not in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
                                  'NPM_CONFIG_NOPROXY', 'NPM_CONFIG_PROXY', 'NPM_CONFIG_HTTPS_PROXY')}
    return patch.dict(os.environ, env, clear=True)


class Pages:
    """Two loopback HTTP servers: `public` stands in for a site on the internet, `secret` is the
    local service a redirect or a rebound name must never reach."""

    def __init__(self, test):
        self.hits = {'public': [], 'secret': []}
        self.headers = []
        self.public = self._serve(test, 'public')
        self.secret = self._serve(test, 'secret')

    def _serve(self, test, name):
        pages = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                pages.hits[name].append(self.path)
                pages.headers.append(dict(self.headers.items()))
                if name == 'public' and self.path.startswith('/yonlendir'):
                    self.send_response(302)
                    self.send_header('Location', 'http://127.0.0.1:%d/gizli' % pages.secret)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                text = ('GIZLI-YEREL-ICERIK ' if name == 'secret' else 'Acik makale metni. ') * 20
                body = ('<html><head><title>Sayfa</title></head><body><p>' + text + '</p></body></html>').encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        worker.start()
        test.addCleanup(worker.join, 5)
        test.addCleanup(server.server_close)
        test.addCleanup(server.shutdown)
        return server.server_port

    def network(self, private=(), rebound=()):
        """Resolver and dialer: `*.example` names are public (8.8.8.8, dialled to the public test page),
        names in `private` answer 10.0.0.5, names in `rebound` answer public once and loopback after."""
        dns, connect, asked = socket.getaddrinfo, socket.create_connection, {}

        def answer(host, port, *args, **kwargs):
            if host in rebound:
                asked[host] = asked.get(host, 0) + 1
                address = PUBLIC if asked[host] == 1 else '127.0.0.1'
            elif host in private:
                address = '10.0.0.5'
            elif str(host).endswith('.example'):
                address = PUBLIC
            else:
                return dns(host, port, *args, **kwargs)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, port))]

        def dial(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
            if address[0] == PUBLIC:
                return connect(('127.0.0.1', self.public), timeout, source_address)
            return connect(address, timeout, source_address)
        return patch.object(socket, 'getaddrinfo', side_effect=answer), patch.object(socket, 'create_connection', side_effect=dial)


class Upstream:
    """The user's own proxy, like a local proxy client: HTTP (CONNECT, absolute-form GET) and SOCKS4/5.
    It connects wherever it is asked, loopback included, and records what it was asked."""

    def __init__(self, test):
        self.asked, self.refuse = [], False
        self.server = socket.socket()
        self.server.bind(('127.0.0.1', 0))
        self.server.listen(16)
        self.port = self.server.getsockname()[1]
        test.addCleanup(self.server.close)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    @staticmethod
    def _exact(sock, size):
        data = b''
        while len(data) < size:
            chunk = sock.recv(size - len(data))
            if not chunk:
                raise OSError('closed')
            data += chunk
        return data

    @staticmethod
    def _until(sock, end):
        data = b''
        while not data.endswith(end):
            chunk = sock.recv(1)
            if not chunk:
                raise OSError('closed')
            data += chunk
        return data[:-len(end)]

    @staticmethod
    def _dial(host, port):
        """Resolves as a proxy client does (the test resolver), then dials (the test dialer)."""
        address = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0][4][0]
        return socket.create_connection((address, port), 10)

    def _serve(self, client):
        try:
            first = client.recv(1, socket.MSG_PEEK)
            if first == b'\x05':
                target = self._socks5(client)
            elif first == b'\x04':
                target = self._socks4(client)
            else:
                target = self._http(client)
            if target is not None:
                self._relay(client, target)
        except OSError:
            pass
        finally:
            client.close()

    def _http(self, client):
        head = self._until(client, b'\r\n\r\n').decode('latin-1').split('\r\n')
        method, target, _ = head[0].split(' ')
        login = next((line.split(':', 1)[1].strip() for line in head[1:]
                      if line.lower().startswith('proxy-authorization:')), None)
        self.asked.append(('http', method, target, login))
        if self.refuse:
            client.sendall(b'HTTP/1.1 407 Proxy Authentication Required\r\nContent-Length: 0\r\n\r\n')
            return None
        if method == 'CONNECT':
            host, port = target.rsplit(':', 1)
            upstream = self._dial(host.strip('[]'), int(port))
            client.sendall(b'HTTP/1.1 200 Connection established\r\n\r\n')
            return upstream
        parsed = urlparse(target)
        upstream = self._dial(parsed.hostname, parsed.port or 80)
        path = (parsed.path or '/') + ('?' + parsed.query if parsed.query else '')
        upstream.sendall(('%s %s HTTP/1.0\r\nHost: %s\r\n\r\n' % (method, path, parsed.netloc)).encode())
        return upstream

    def _socks5(self, client):
        methods = self._exact(client, self._exact(client, 2)[1])
        method = 2 if 2 in methods else 0
        client.sendall(bytes([5, method]))
        login = None
        if method == 2:
            self._exact(client, 1)
            user = self._exact(client, self._exact(client, 1)[0])
            password = self._exact(client, self._exact(client, 1)[0])
            login = (user + b':' + password).decode()
            client.sendall(b'\x01\x00')
        _, _, _, kind = self._exact(client, 4)
        if kind == 3:
            host = self._exact(client, self._exact(client, 1)[0]).decode()
        else:
            host = socket.inet_ntop(socket.AF_INET if kind == 1 else socket.AF_INET6, self._exact(client, 4 if kind == 1 else 16))
        port = int.from_bytes(self._exact(client, 2), 'big')
        self.asked.append(('socks5', kind, host, port, login))
        upstream = self._dial(host, port)
        client.sendall(b'\x05\x00\x00\x01' + bytes(6))
        return upstream

    def _socks4(self, client):
        header = self._exact(client, 8)
        port, address = int.from_bytes(header[2:4], 'big'), header[4:]
        user = self._until(client, b'\x00').decode()
        host = self._until(client, b'\x00').decode() if address[:3] == bytes(3) else socket.inet_ntoa(address)
        self.asked.append(('socks4', host, port, user))
        upstream = self._dial(host, port)
        client.sendall(b'\x00\x5a' + bytes(6))
        return upstream

    @staticmethod
    def _relay(client, upstream):
        def back():
            try:
                while True:
                    data = upstream.recv(65536)
                    if not data:
                        break
                    client.sendall(data)
            except OSError:
                pass
            finally:
                try:
                    client.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
        reader = threading.Thread(target=back, daemon=True)
        reader.start()
        try:
            while True:
                data = client.recv(65536)
                if not data:
                    break
                upstream.sendall(data)
        except OSError:
            pass
        reader.join(10)
        upstream.close()


def as_helper(proxy, request):
    """`request` as the guard's own helper sends it: with the run's login from the guard URL `proxy`."""
    parsed = urlparse(proxy)
    login = base64.b64encode(('%s:%s' % (parsed.username, parsed.password)).encode()).decode()
    line, rest = request.split(b'\r\n', 1)
    return parsed.port, line + b'\r\nProxy-Authorization: Basic ' + login.encode() + b'\r\n' + rest


def ask(proxy, request, follow=b''):
    """Send one raw proxy request as the helper and return the whole answer (the connection is closed after it)."""
    port, request = as_helper(proxy, request)
    with socket.create_connection(('127.0.0.1', port), 10) as client:
        client.sendall(request)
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


class EgressGuardTest(unittest.TestCase):
    def setUp(self):
        self.pages = Pages(self)
        self.guard = yakala._EgressGuard()
        self.addCleanup(self.guard.close)
        self.proxy = self.guard.url

    def test_guard_tunnels_public_targets_and_refuses_local_ones(self):
        dns, dial = self.pages.network(private=('ic-ag.example',))
        with dns, dial:
            tunnel = ask(self.proxy, b'CONNECT ornek.example:443 HTTP/1.1\r\nHost: ornek.example:443\r\n\r\n',
                         b'GET /acik HTTP/1.1\r\nHost: ornek.example\r\nConnection: close\r\n\r\n')
            forward = ask(self.proxy, b'GET http://ornek.example/duz?a=1 HTTP/1.1\r\nHost: ornek.example\r\n'
                                     b'Proxy-Connection: keep-alive\r\n\r\n')
            refused = [ask(self.proxy, request) for request in (
                b'CONNECT 127.0.0.1:%d HTTP/1.1\r\n\r\n' % self.pages.secret,
                b'GET http://127.0.0.1:%d/gizli HTTP/1.1\r\n\r\n' % self.pages.secret,
                b'CONNECT localhost:443 HTTP/1.1\r\n\r\n',
                b'CONNECT [::1]:443 HTTP/1.1\r\n\r\n',
                b'CONNECT ic-ag.example:443 HTTP/1.1\r\n\r\n',
                b'GET file:///etc/passwd HTTP/1.1\r\n\r\n',
                b'POST http://ornek.example/ HTTP/1.1\r\nContent-Length: 0\r\n\r\n',
                b'CONNECT ornek.example@127.0.0.1:443 HTTP/1.1\r\n\r\n')]
        self.assertIn(b'HTTP/1.1 200 Connection established', tunnel)
        self.assertIn(b'Acik makale metni.', tunnel)
        self.assertIn(b'Acik makale metni.', forward)
        self.assertEqual(self.pages.hits['public'], ['/acik', '/duz?a=1'])
        self.assertEqual([h['Host'] for h in self.pages.headers], ['ornek.example', 'ornek.example'])
        self.assertTrue(all('Proxy-Authorization' not in h for h in self.pages.headers))
        for reply in refused:
            self.assertTrue(reply.startswith(b'HTTP/1.1 403'), reply[:80])
        self.assertEqual(self.pages.hits['secret'], [])
        self.assertIn('https://ic-ag.example:443/', self.guard.blocked)
        self.assertIn('http://127.0.0.1:%d/gizli' % self.pages.secret, self.guard.blocked)

    def test_plain_http_forward_keeps_path_parameters(self):
        """A `;param` segment is part of the path: urlparse splits it off, the guard must still send it."""
        dns, dial = self.pages.network()
        with dns, dial:
            for target in ('/a;sid=1?x=1', '/a;b'):
                ask(self.proxy, b'GET http://ornek.example' + target.encode() + b' HTTP/1.1\r\nHost: ornek.example\r\n\r\n')
        self.assertEqual(self.pages.hits['public'], ['/a;sid=1?x=1', '/a;b'])

    def test_a_name_rebound_after_the_check_never_reaches_a_local_target(self):
        """The first answer passes _safe_network_url; the guard asks again and refuses the loopback one."""
        dns, dial = self.pages.network(rebound=('rebind.example',))
        with dns, dial:
            yakala._safe_network_url('https://rebind.example/')
            reply = ask(self.proxy, b'CONNECT rebind.example:%d HTTP/1.1\r\n\r\n' % self.pages.secret,
                        b'GET /gizli HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n')
        self.assertTrue(reply.startswith(b'HTTP/1.1 403'), reply[:80])
        self.assertEqual(self.pages.hits, {'public': [], 'secret': []})

    def test_closing_the_guard_ends_open_tunnels(self):
        dns, dial = self.pages.network()
        with dns, dial:
            port, request = as_helper(self.proxy, b'CONNECT ornek.example:443 HTTP/1.1\r\n\r\n')
            client = socket.create_connection(('127.0.0.1', port), 10)
            self.addCleanup(client.close)
            client.sendall(request)
            self.assertTrue(client.recv(4096).startswith(b'HTTP/1.1 200'))
            self.guard.close()
            client.settimeout(5)
            self.assertEqual(client.recv(4096), b'')  # the idle tunnel was ended, not left behind


class PinnedProxyWireTest(unittest.TestCase):
    class Wire:
        def __init__(self, replies=b'HTTP/1.1 200 Connection established\r\n\r\n'):
            self.replies, self.sent, self.closed = replies, b'', False

        def sendall(self, value):
            self.sent += value

        def recv(self, size):
            value, self.replies = self.replies[:size], self.replies[size:]
            return value

        def close(self):
            self.closed = True

    def answer(self, address):
        family = socket.AF_INET6 if ':' in address else socket.AF_INET
        return (family, socket.SOCK_STREAM, 6, '', (address, 443))

    def test_ipv6_numeric_tunnel_and_socks_wire(self):
        address = '2606:4700:4700::1111'
        for scheme in ('http', 'socks5', 'socks5h'):
            with self.subTest(scheme=scheme):
                wire = self.Wire() if scheme == 'http' else self.Wire(b'\x05\x00\x05\x00\x00\x01' + bytes(6))
                with patch.object(socket, 'create_connection', return_value=wire) as dial:
                    result, early = yakala._proxy_open((scheme, 'proxy.example', 1234, '', ''),
                                                       'origin.example:443', 'origin.example', 443,
                                                       [self.answer(address)], timeout=7)
                self.assertIs(result, wire)
                self.assertEqual(early, b'')
                dial.assert_called_once_with(('proxy.example', 1234), 7)
                if scheme == 'http':
                    self.assertIn(b'CONNECT [2606:4700:4700::1111]:443 HTTP/1.1', wire.sent)
                else:
                    self.assertEqual(wire.sent, b'\x05\x01\x00\x05\x01\x00\x04'
                                     + socket.inet_pton(socket.AF_INET6, address) + (443).to_bytes(2, 'big'))
                self.assertNotIn(b'origin.example', wire.sent)

    def test_socks4a_with_only_ipv6_fails_before_proxy_dial(self):
        with patch.object(socket, 'create_connection') as dial:
            with self.assertRaises(OSError):
                yakala._proxy_open(('socks4a', 'proxy.example', 1234, '', ''), None,
                                   'origin.example', 80, [self.answer('2606:4700:4700::1111')])
        dial.assert_not_called()

    def test_rejected_numeric_tunnels_try_only_other_validated_addresses(self):
        first, second = self.Wire(b'HTTP/1.1 403 Denied\r\n\r\n'), self.Wire()
        with patch.object(socket, 'create_connection', side_effect=[first, second]) as dial:
            result, _ = yakala._proxy_open(('http', 'proxy.example', 1234, '', ''), None,
                                           'origin.example', 80,
                                           [self.answer(PUBLIC), self.answer('1.1.1.1')])
        self.assertIs(result, second)
        self.assertTrue(first.closed)
        self.assertEqual(dial.call_count, 2)
        self.assertIn(b'CONNECT 8.8.8.8:80 ', first.sent)
        self.assertIn(b'CONNECT 1.1.1.1:80 ', second.sent)
        self.assertNotIn(b'origin.example', first.sent + second.sent)

    def test_plain_http_refused_tunnel_has_no_forward_or_direct_fallback(self):
        wire = self.Wire(b'HTTP/1.1 403 Denied\r\n\r\n')
        with patch.object(socket, 'create_connection', return_value=wire) as dial:
            with self.assertRaises(OSError):
                yakala._proxy_open(('http', 'proxy.example', 1234, '', ''), None,
                                   'origin.example', 80, [self.answer(PUBLIC)])
        self.assertTrue(wire.closed)
        dial.assert_called_once()
        self.assertNotIn(b'GET ', wire.sent)
        self.assertNotIn(b'origin.example', wire.sent)


class UserProxyChainTest(unittest.TestCase):
    """#299 review: with the user's own proxy set the guard stays in front of it. The public-address
    gate runs first, then the user's proxy carries the connection; a local target never reaches it."""

    def setUp(self):
        self.pages = Pages(self)
        self.upstream = Upstream(self)

    def guard(self, proxies):
        guard = yakala._EgressGuard(proxies)
        self.addCleanup(guard.close)
        return guard.url, guard

    def test_http_proxy_carries_public_targets_and_never_sees_local_ones(self):
        proxy, guard = self.guard({'http': 'http://kullanici:p%%40ss@127.0.0.1:%d' % self.upstream.port})
        dns, dial = self.pages.network(private=('ic-ag.example',))
        with dns, dial:
            tunnel = ask(proxy, b'CONNECT ornek.example:443 HTTP/1.1\r\nHost: ornek.example:443\r\n\r\n',
                         b'GET /tunel HTTP/1.1\r\nHost: ornek.example\r\nConnection: close\r\n\r\n')
            forward = ask(proxy, b'GET http://ornek.example/duz?a=1 HTTP/1.1\r\nHost: ornek.example\r\n\r\n')
            refused = [ask(proxy, request) for request in (
                b'CONNECT 127.0.0.1:%d HTTP/1.1\r\n\r\n' % self.pages.secret,
                b'GET http://127.0.0.1:%d/gizli HTTP/1.1\r\n\r\n' % self.pages.secret,
                b'CONNECT ic-ag.example:443 HTTP/1.1\r\n\r\n',
                b'GET http://localhost/ HTTP/1.1\r\n\r\n')]
        self.assertIn(b'HTTP/1.1 200 Connection established', tunnel)
        self.assertIn(b'Acik makale metni.', tunnel)
        self.assertIn(b'Acik makale metni.', forward)
        login = 'Basic ' + base64.b64encode(b'kullanici:p@ss').decode()  # the user's proxy login goes along
        self.assertEqual(self.upstream.asked, [('http', 'CONNECT', PUBLIC + ':443', login),
                                               ('http', 'CONNECT', PUBLIC + ':80', login)])
        self.assertEqual([h['Host'] for h in self.pages.headers], ['ornek.example', 'ornek.example'])
        self.assertTrue(all('Proxy-Authorization' not in h for h in self.pages.headers))
        for reply in refused:
            self.assertTrue(reply.startswith(b'HTTP/1.1 403'), reply[:80])
        self.assertEqual(self.pages.hits, {'public': ['/tunel', '/duz?a=1'], 'secret': []})
        self.assertIn('https://ic-ag.example:443/', guard.blocked)

    def test_socks_proxies_always_get_the_checked_address(self):
        """Remote-DNS settings also receive a numeric destination, never a second name lookup."""
        cases = (('socks5://127.0.0.1:%d', ('socks5', 1, PUBLIC, 443, None)),
                 ('socks5h://127.0.0.1:%d', ('socks5', 1, PUBLIC, 443, None)),
                 ('socks5h://kim:gizli@127.0.0.1:%d', ('socks5', 1, PUBLIC, 443, 'kim:gizli')),
                 ('socks4://127.0.0.1:%d', ('socks4', PUBLIC, 443, '')),
                 ('socks4a://127.0.0.1:%d', ('socks4', PUBLIC, 443, '')))
        for proxy, expected in cases:
            with self.subTest(proxy=proxy.split(':')[0]):
                del self.upstream.asked[:], self.pages.hits['public'][:]
                proxy, guard = self.guard({'all': proxy % self.upstream.port})
                dns, dial = self.pages.network(private=('ic-ag.example',))
                with dns, dial:
                    tunnel = ask(proxy, b'CONNECT ornek.example:443 HTTP/1.1\r\n\r\n',
                                 b'GET /socks HTTP/1.1\r\nHost: ornek.example\r\nConnection: close\r\n\r\n')
                    plain = ask(proxy, b'GET http://ornek.example/duz HTTP/1.1\r\n\r\n')
                    refused = ask(proxy, b'CONNECT ic-ag.example:443 HTTP/1.1\r\n\r\n')
                self.assertIn(b'Acik makale metni.', tunnel)
                self.assertIn(b'Acik makale metni.', plain)
                self.assertTrue(refused.startswith(b'HTTP/1.1 403'), refused[:80])
                self.assertEqual(self.upstream.asked, [expected, expected[:-2] + (80, expected[-1])])
                self.assertEqual((self.pages.hits['public'], guard.blocked), (['/socks', '/duz'], ['https://ic-ag.example:443/']))
        self.assertEqual(self.pages.hits['secret'], [])

    def test_remote_dns_proxies_never_resolve_rebound_target_again(self):
        """Real proxy sockets: a second hostname resolution would hit the secret server."""
        for scheme in ('http', 'socks4a', 'socks5h'):
            for method in ('GET', 'CONNECT'):
                with self.subTest(scheme=scheme, method=method):
                    self.upstream.asked.clear()
                    self.pages.hits['public'].clear()
                    self.pages.hits['secret'].clear()
                    proxy, _ = self.guard({'all': '%s://127.0.0.1:%d' % (scheme, self.upstream.port)})
                    dns, dial = self.pages.network(rebound=('rebind.example',))
                    authority = 'rebind.example:%d' % self.pages.secret
                    request = ('GET http://%s/rebind HTTP/1.1\r\n\r\n' % authority).encode()
                    follow = b''
                    if method == 'CONNECT':
                        request = ('CONNECT %s HTTP/1.1\r\n\r\n' % authority).encode()
                        follow = b'GET /rebind HTTP/1.1\r\nHost: rebind.example\r\nConnection: close\r\n\r\n'
                    with dns, dial:
                        reply = ask(proxy, request, follow)
                    self.assertEqual(self.pages.hits['secret'], [], self.upstream.asked)
                    self.assertIn(b'Acik makale metni.', reply)
                    self.assertEqual(self.pages.hits['public'], ['/rebind'])

    def test_bypass_list_goes_direct_and_still_through_the_gate(self):
        proxy, _ = self.guard({'http': 'http://127.0.0.1:%d' % self.upstream.port, 'no': 'ornek.example,127.0.0.1'})
        dns, dial = self.pages.network()
        with dns, dial:
            direct = ask(proxy, b'GET http://ornek.example/dogrudan HTTP/1.1\r\n\r\n')
            refused = ask(proxy, b'GET http://127.0.0.1:%d/gizli HTTP/1.1\r\n\r\n' % self.pages.secret)
        self.assertIn(b'Acik makale metni.', direct)
        self.assertTrue(refused.startswith(b'HTTP/1.1 403'), refused[:80])
        self.assertEqual((self.upstream.asked, self.pages.hits), ([], {'public': ['/dogrudan'], 'secret': []}))

    def test_a_proxy_the_guard_cannot_use_fails_closed(self):
        """An https:// or unknown proxy, or one that refuses the tunnel: 502, and no address counts as refused."""
        values = ('https://127.0.0.1:%d' % self.upstream.port, 'ftp://127.0.0.1:%d' % self.upstream.port,
                  'http://[oops', 'http://127.0.0.1:%d' % self.upstream.port)
        self.upstream.refuse = True
        for value in values:
            with self.subTest(proxy=value.split(':')[0]):
                proxy, guard = self.guard({'https': value, 'http': value})
                dns, dial = self.pages.network()
                with dns, dial:
                    reply = ask(proxy, b'CONNECT ornek.example:443 HTTP/1.1\r\n\r\n')
                self.assertTrue(reply.startswith(b'HTTP/1.1 502'), reply[:80])
                self.assertEqual(guard.blocked, [])
        self.assertEqual(self.upstream.asked, [('http', 'CONNECT', PUBLIC + ':443', None)])  # only the refusing one
        self.assertEqual(self.pages.hits, {'public': [], 'secret': []})


# Stands in for `npx defuddle` as a real child process. Like Defuddle 0.19.4 (src/fetch.ts) it picks
# its proxy per request from HTTP(S)_PROXY/ALL_PROXY unless NO_PROXY names the host, and follows each
# redirect itself; without a proxy it connects directly.
HELPER = textwrap.dedent('''
    import json, os, socket, sys, urllib.error, urllib.request
    from urllib.parse import urljoin, urlparse

    PUBLIC_PORT = os.environ.get('YAKALA_TEST_PUBLIC_PORT')
    if PUBLIC_PORT:  # the test's internet: `*.example` names reach its public page, as in the parent
        real_getaddrinfo = socket.getaddrinfo

        def getaddrinfo(host, port, *args, **kwargs):
            if str(host).endswith('.example'):
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', int(PUBLIC_PORT)))]
            return real_getaddrinfo(host, port, *args, **kwargs)
        socket.getaddrinfo = getaddrinfo

    class Manual(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    def proxy_for(url):
        host = urlparse(url).hostname or ''
        for pattern in (os.environ.get('NO_PROXY') or os.environ.get('no_proxy') or '').split(','):
            pattern = pattern.strip().lstrip('.')
            if pattern == '*' or (pattern and (host == pattern or host.endswith('.' + pattern))):
                return None
        return (os.environ.get('HTTPS_PROXY') or os.environ.get('HTTP_PROXY') or os.environ.get('ALL_PROXY')
                or os.environ.get('all_proxy'))

    url = sys.argv[sys.argv.index('--') + 1]
    for _hop in range(5):
        proxy = proxy_for(url)
        handler = urllib.request.ProxyHandler({'http': proxy, 'https': proxy} if proxy else {})
        try:
            body = urllib.request.build_opener(handler, Manual()).open(url, timeout=20).read().decode('utf-8')
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308) and exc.headers.get('Location'):
                url = urljoin(url, exc.headers['Location'])
                continue
            print(json.dumps({'error': exc.code}))
            sys.exit(1)
        except Exception as exc:
            print(json.dumps({'error': str(exc)}))
            sys.exit(1)
        print(json.dumps({'content': body, 'title': 'Sayfa'}))
        sys.exit(0)
    sys.exit(1)
''')


class GuardedHelperTest(unittest.TestCase):
    """A real helper process through `_run`: what Defuddle does with ALL_PROXY, end to end."""

    def setUp(self):
        self.state = approved_test_state(self)
        self.pages = Pages(self)
        tmp = tempfile.TemporaryDirectory(prefix='yakala-egress-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'defuddle_helper.py').write_text(HELPER, encoding='utf-8')
        real_run = yakala._run

        def run(command, timeout, cwd=None):  # the real _run (env, guard), aimed at the stand-in
            return real_run([sys.executable, str(self.root / 'defuddle_helper.py'), *command[1:]], timeout, cwd)
        for patcher in (patch.object(yakala, '_run', run), without_proxies(),
                        patch.dict(os.environ, {'YAKALA_TEST_PUBLIC_PORT': str(self.pages.public)}),
                        patch('urllib.request.getproxies', return_value={})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def fetch(self, path, info):
        """What the stand-in brings back through the guard from the public test site."""
        dns, dial = self.pages.network()
        with dns, dial:
            return yakala.via_defuddle('http://ornek.example' + path, dict(NO_TOOLS, npx='npx'), info, state=self.state)

    def test_redirect_to_a_local_service_is_refused_and_named_on_the_card(self):
        dns, dial = self.pages.network()
        vault = self.root / 'vault'
        vault.mkdir()
        card = yakala.find_card(vault, yakala.capture(vault, url='http://ornek.example/yonlendir')['id'])
        with dns, dial:
            text, method, note = yakala.extract(vault, card, dict(NO_TOOLS, npx='npx'), state=self.state)
        self.assertEqual((text, method), (None, None))
        self.assertIn('yerel veya ozel bir ag adresine yonlendirdi', note)
        self.assertEqual(self.pages.hits['secret'], [])
        self.assertEqual(self.pages.hits['public'], ['/yonlendir', '/yonlendir'])  # Defuddle, then the stdlib fallback

    def test_public_page_still_comes_through_the_guard(self):
        info = {}
        self.assertIn('Acik makale metni.', self.fetch('/acik', info))
        self.assertEqual((self.pages.hits['public'], info.get('ag_engeli')), (['/acik'], None))

    def test_the_users_own_proxy_stays_behind_the_guard(self):
        """#299 review: HTTP_PROXY set (a local proxy client that connects anywhere) used to switch the
        guard off, and the redirect hop reached the local service through that proxy."""
        upstream = Upstream(self)
        info = {}
        with patch.dict(os.environ, {'HTTP_PROXY': 'http://127.0.0.1:%d' % upstream.port}):
            self.assertIsNone(self.fetch('/yonlendir', info))
            text = self.fetch('/acik', {})
        self.assertEqual((self.pages.hits['secret'], info.get('ag_engeli')), ([], True))
        self.assertIn('Acik makale metni.', text)
        self.assertEqual([item[2] for item in upstream.asked], [PUBLIC + ':80', PUBLIC + ':80'])

    def test_no_proxy_list_cannot_send_the_helper_around_the_guard(self):
        # Kept, NO_PROXY would send the redirect hop to 127.0.0.1 straight past the guard.
        info = {}
        with patch.dict(os.environ, {'NO_PROXY': 'localhost,127.0.0.1'}):
            self.assertIsNone(self.fetch('/yonlendir', info))
        self.assertEqual((self.pages.hits, info.get('ag_engeli')), ({'public': ['/yonlendir'], 'secret': []}, True))


class HelperEnvironmentTest(unittest.TestCase):
    def test_guard_preserves_explicit_npm_settings(self):
        # The fixture must be isolated; production still gives explicit npm settings precedence.
        for spell in (str.lower, str.upper):
            with self.subTest(spelling=spell.__name__):
                npm = {spell('npm_config_proxy'): 'http://npm-proxy.example:3128',
                       spell('npm_config_https_proxy'): 'http://npm-proxy.example:8080',
                       spell('npm_config_noproxy'): '.npm.example'}
                original = dict(npm, HTTP_PROXY='http://user-proxy.example:3128',
                                HTTPS_PROXY='http://user-proxy.example:8080', NO_PROXY='.user.example')
                guarded = yakala._guarded_env(dict(original), 'http://127.0.0.1:12345')
                self.assertEqual({key: guarded[key] for key in npm}, npm)
                self.assertEqual(sorted((key.lower(), value) for key, value in guarded.items() if key.lower().startswith('npm_config_')),
                                 sorted((key.lower(), value) for key, value in npm.items()))
                self.assertEqual(guarded['ALL_PROXY'], 'http://127.0.0.1:12345')
                self.assertFalse(any(key.upper() in ('HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY') for key in guarded))

    def helper_envs(self, extra=None):
        """The environment each network helper is started with, without running one."""
        work = tempfile.TemporaryDirectory(prefix='yakala-env-')
        self.addCleanup(work.cleanup)
        video = 'https://www.youtube.com/watch?v=x'
        calls = ((yakala.via_defuddle, ('https://example.com/x', {'npx': 'npx'})),
                 (yakala.youtube_tracks, (video, {'yt_dlp': 'yt-dlp'}, work.name)),
                 (yakala.via_audio, (video, {'yt_dlp': 'yt-dlp', 'whisper': 'whisper'}, work.name)))
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (PUBLIC, 443))]
        state = approved_test_state(self)
        envs = {}
        with without_proxies(), patch.dict(os.environ, extra or {}), \
                patch('urllib.request.getproxies', return_value={}), \
                patch.object(socket, 'getaddrinfo', return_value=public):
            for function, args in calls:
                if os.name == 'nt' and sys.platform == 'win32':
                    with patch.object(yakala, '_windows_run', return_value=(1, '', '')) as run:
                        function(*args, **({'state': state} if function is yakala.via_defuddle else {}))
                    envs[function.__name__] = run.call_args_list[0].args[3]
                else:
                    with patch('subprocess.run', side_effect=subprocess.TimeoutExpired(cmd='cmd', timeout=1)) as run:
                        function(*args, **({'state': state} if function is yakala.via_defuddle else {}))
                    envs[function.__name__] = run.call_args_list[0].kwargs['env']
        return envs

    def test_every_network_helper_gets_the_guard_as_its_only_proxy(self):
        user = {'NO_PROXY': 'localhost,127.0.0.1,.internal', 'HTTPS_PROXY': 'http://kurum-proxy.example:8080',
                'HTTP_PROXY': 'http://kurum-proxy.example:3128'}
        for name, env in self.helper_envs(user).items():
            with self.subTest(helper=name):
                upper = {key.upper(): value for key, value in env.items()}
                # The guard, with the run's login: the helper's environment is the one place it travels.
                self.assertRegex(upper['ALL_PROXY'], r'^http://yakala:[0-9a-f]{48}@127\.0\.0\.1:\d+$')
                for key in ('NO_PROXY', 'HTTPS_PROXY', 'HTTP_PROXY'):
                    self.assertNotIn(key, upper)
                # npm reads its own settings for its registry; Defuddle and yt-dlp do not.
                self.assertEqual((upper['NPM_CONFIG_NOPROXY'], upper['NPM_CONFIG_HTTPS_PROXY'], upper['NPM_CONFIG_PROXY']),
                                 ('localhost,127.0.0.1,.internal', 'http://kurum-proxy.example:8080',
                                  'http://kurum-proxy.example:3128'))

    def test_the_users_proxies_sit_behind_the_guard(self):
        """yt-dlp honours the OS proxy (urllib.getproxies); Defuddle reads only the environment."""
        kurum = 'http://kurum-proxy.example:8080'
        with without_proxies():
            with patch('urllib.request.getproxies', return_value={'https': kurum, 'ftp': 'ftp://x.example'}):
                self.assertEqual(yakala._user_proxies(system=True), {'https': kurum})
                self.assertEqual(yakala._user_proxies(system=False), {})
            with patch.dict(os.environ, {'https_proxy': kurum, 'NO_PROXY': '.kurum.example'}), \
                    yakala._HelperNetwork() as guard:
                self.assertEqual(guard.proxies, {'https': kurum, 'no': '.kurum.example'})
                self.assertEqual(guard._upstream('https', 'ornek.example')[:3], ('http', 'kurum-proxy.example', 8080))
                self.assertIsNone(guard._upstream('https', 'wiki.kurum.example'))
                self.assertIsNone(guard._upstream('http', 'ornek.example'))  # HTTPS_PROXY is for HTTPS only

    def test_only_helpers_inside_the_block_are_routed(self):
        seen = []
        with without_proxies(), patch('urllib.request.getproxies', return_value={}):
            with yakala._HelperNetwork(system=True) as guard:
                self.assertIsNotNone(guard)
                seen.append(getattr(yakala._HELPER_NETWORK, 'guard', None))
            seen.append(getattr(yakala._HELPER_NETWORK, 'guard', None))
        self.assertIs(seen[0], guard)
        self.assertIsNone(seen[1])  # nothing outside the block (Whisper, pdftotext) is routed


BUDGET = 1  # seconds, patched in for FETCH_BUDGET so the test stays short
WAIT = 20  # seconds the test waits for `isle` before calling it stuck; generous for a loaded machine


class FetchDeadlineTest(unittest.TestCase):
    """A page that sends its headers or its body one byte at a time, each byte well inside the per-read
    timeout, cannot hold the queue."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault, self.state = Path(self.tmp.name) / 'vault', Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        self.stop = threading.Event()
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen(8)
        self.addCleanup(self.listener.close)
        self.addCleanup(self.stop.set)
        self.dripped = []

    def serve(self, head, tail):
        """Loopback stub for a public site: sends `head` at once, then `tail` one byte at a time."""
        def drip(client):
            try:
                client.recv(65536)
                client.sendall(head)
                for byte in tail:
                    if self.stop.wait(0.05):
                        break
                    client.sendall(bytes([byte]))
                    self.dripped.append(byte)
                self.stop.wait()  # the request never completes on its own
            except OSError:
                pass
            finally:
                client.close()

        def accept():
            while not self.stop.is_set():
                try:
                    client, _ = self.listener.accept()
                except OSError:
                    return
                threading.Thread(target=drip, args=(client,), daemon=True).start()
        threading.Thread(target=accept, daemon=True).start()

    def network(self):
        return Pages.network(types.SimpleNamespace(public=self.listener.getsockname()[1]))

    def isle_returns_within_budget(self):
        dns, dial = self.network()
        outcome = {}
        with dns, dial, patch('urllib.request.getproxies', return_value={}), \
                patch.object(yakala, 'tools', return_value=NO_TOOLS), \
                patch.object(yakala, 'FETCH_BUDGET', BUDGET, create=True):
            hostile = yakala.capture(self.vault, url='http://yavas.example/makale', state=self.state)
            later = yakala.capture(self.vault, text='Kullanicinin sonraki notu. ' * 20, title='Sonraki not',
                                   state=self.state)

            def run():
                outcome['result'] = yakala.process(self.vault, state=self.state)
            worker = threading.Thread(target=run, daemon=True)
            started = time.monotonic()
            worker.start()
            worker.join(WAIT)
            elapsed = time.monotonic() - started
            stuck = worker.is_alive()
            if stuck:  # end the stub so the stuck run finishes before the vault is removed
                self.stop.set()
                worker.join(WAIT)
        self.assertFalse(stuck, 'isle still running after %.0f s (%d bytes dripped)' %
                         (elapsed, len(self.dripped)))
        self.assertLess(elapsed, BUDGET + 10)
        states = {entry['id']: entry['durum'] for entry in outcome['result']['kartlar']}
        self.assertEqual(set(states), {hostile['id'], later['id']})  # the queue goes on past the slow page
        self.assertNotEqual(states[hostile['id']], 'cikarildi')  # no partial page is stored as the source text
        self.assertEqual(states[later['id']], 'cikarildi')
        self.assertTrue(self.dripped)  # the stub really was dripping when the deadline hit

    def test_body_dripped_under_the_read_timeout_stops_at_the_budget(self):
        self.serve(b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 10000000\r\n\r\n<html><body>',
                   b'a' * 100000)
        self.isle_returns_within_budget()

    def test_headers_dripped_under_the_read_timeout_stop_at_the_budget(self):
        self.serve(b'HTTP/1.1 200 OK\r\n', b'X-Yavas: ' + b'a' * 60000)
        self.isle_returns_within_budget()

    def test_a_body_cut_short_of_its_length_is_not_stored_as_the_page(self):
        body = b'<html><body><p>' + b'Uzun makale metni. ' * 40 + b'</p></body></html>'
        for name, length, expected in (('cut', len(body) + 500, 'hata'), ('whole', len(body), 'cikarildi')):
            with self.subTest(name):
                head = b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: %d\r\n\r\n' % length

                def answer(listener=self.listener, reply=head + body):
                    client, _ = listener.accept()
                    with client:
                        client.recv(65536)
                        client.sendall(reply)
                server = threading.Thread(target=answer, daemon=True)
                server.start()
                dns, dial = self.network()
                with dns, dial, patch('urllib.request.getproxies', return_value={}), \
                        patch.object(yakala, 'tools', return_value=NO_TOOLS):
                    card = yakala.capture(self.vault, url='http://yavas.example/' + name, state=self.state)
                    entry, = yakala.process(self.vault, card_ids=[card['id']], state=self.state)['kartlar']
                server.join(WAIT)
                self.assertEqual(entry['durum'], expected, entry)

    def test_fallback_still_keeps_the_first_5_mb_of_a_larger_page(self):
        page = ('<html><head><title>Buyuk sayfa</title></head><body><p>' + 'Uzun makale metni. ' * 20 +
                '</p><p>' + 'x' * 5_100_000 + '</p></body></html>').encode()

        class Response(io.BytesIO):
            headers = Message()
            headers['Content-Type'] = 'text/html; charset=utf-8'

        opener = Mock()
        opener.open.return_value = Response(page)
        with patch.object(yakala, '_safe_network_url', side_effect=lambda url: url), \
                patch.object(yakala, '_public_opener', return_value=opener):
            text = yakala.via_stdlib('https://example.com/buyuk')
        self.assertTrue(text.startswith('# Buyuk sayfa\n\nUzun makale metni.'))
        self.assertLess(len(text), 5_000_000)


if __name__ == '__main__':
    unittest.main()
