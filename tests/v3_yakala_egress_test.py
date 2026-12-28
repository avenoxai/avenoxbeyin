"""#299: Defuddle and yt-dlp reach only public addresses, through a loopback guard proxy."""
import base64
import json
import io
import os
import socket
import select
import unittest
from unittest.mock import patch
from urllib.parse import urlparse

from v3_package_helpers import inherited_env
from v3_yakala_helpers import (NO_TOOLS, PUBLIC, PageHandler, YakalaCase, approved_test_state, dns_rows, fake_dns,
                               helper_starts, internet, serve, yakala)

def without_proxies():
    """os.environ for a helper run: the suite's environment with no proxy or bypass list of its own."""
    env = {key: value for key, value in inherited_env().items()
           if key.upper() not in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
                                  'NPM_CONFIG_NOPROXY', 'NPM_CONFIG_PROXY', 'NPM_CONFIG_HTTPS_PROXY')}
    return patch.dict(os.environ, env, clear=True)

class Pages:
    def __init__(self, test):
        self.hits = {'public': [], 'secret': []}
        self.headers = []
        self.public = self._serve(test, 'public')
        self.secret = self._serve(test, 'secret')

    def _serve(self, test, name):
        pages = self

        class Handler(PageHandler):
            def do_GET(self):
                pages.hits[name].append(self.path)
                pages.headers.append(dict(self.headers.items()))
                if name == 'public' and self.path.startswith('/yonlendir'):
                    return self.answer(status=302, location='http://127.0.0.1:%d/gizli' % pages.secret)
                text = ('GIZLI-YEREL-ICERIK ' if name == 'secret' else 'Acik makale metni. ') * 20
                self.answer(('<html><head><title>Sayfa</title></head><body><p>' + text + '</p></body></html>').encode())
        return serve(test, Handler)

    def network(self, **names):
        return internet(self.public, **names)

class Upstream:
    def __init__(self, test):
        self.asked, self.refuse = [], False
        self.port = serve(test, lambda sock, *_: self._serve(sock))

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
            data += Upstream._exact(sock, 1)
        return data[:-len(end)]

    @staticmethod
    def _dial(host, port):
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
        with upstream:
            peers = {client: upstream, upstream: client}
            while True:
                ready, _, _ = select.select(list(peers), [], [], 10)
                if not ready:
                    return
                for source in ready:
                    chunk = source.recv(65536)
                    if not chunk:
                        return
                    peers[source].sendall(chunk)

def as_helper(proxy, request):
    parsed = urlparse(proxy)
    login = base64.b64encode(('%s:%s' % (parsed.username, parsed.password)).encode()).decode()
    line, rest = request.split(b'\r\n', 1)
    return parsed.port, line + b'\r\nProxy-Authorization: Basic ' + login.encode() + b'\r\n' + rest

def exchange(port, request, follow=b''):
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

def ask(proxy, request, follow=b''):
    return exchange(*as_helper(proxy, request), follow)

class EgressGuardTest(unittest.TestCase):
    def setUp(self):
        self.pages = Pages(self)
        self.guard = yakala._EgressGuard()
        self.addCleanup(self.guard.close)
        self.proxy = self.guard.url

    def test_a_name_rebound_after_the_check_never_reaches_a_local_target(self):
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
    class Wire(io.BytesIO):
        def __init__(self, replies=b'HTTP/1.1 200 Connection established\r\n\r\n'):
            super().__init__(replies)
            self.sent = b''

        recv = io.BytesIO.read
        def sendall(self, value):
            self.sent += value

    def test_ipv6_numeric_tunnel_and_socks_wire(self):
        address = '2606:4700:4700::1111'
        for scheme in ('http', 'socks5', 'socks5h'):
            with self.subTest(scheme=scheme):
                wire = self.Wire() if scheme == 'http' else self.Wire(b'\x05\x00\x05\x00\x00\x01' + bytes(6))
                with patch.object(socket, 'create_connection', return_value=wire) as dial:
                    result, early = yakala._proxy_open((scheme, 'proxy.example', 1234, '', ''),
                                                       443, dns_rows(address), timeout=7)
                self.assertIs(result, wire)
                self.assertEqual(early, b'')
                dial.assert_called_once_with(('proxy.example', 1234), 7)
                if scheme == 'http':
                    self.assertIn(b'CONNECT [2606:4700:4700::1111]:443 HTTP/1.1', wire.sent)
                else:
                    self.assertEqual(wire.sent, b'\x05\x01\x00\x05\x01\x00\x04'
                                     + socket.inet_pton(socket.AF_INET6, address) + (443).to_bytes(2, 'big'))

    def test_socks4a_with_only_ipv6_fails_before_proxy_dial(self):
        with patch.object(socket, 'create_connection') as dial:
            with self.assertRaises(OSError):
                yakala._proxy_open(('socks4a', 'proxy.example', 1234, '', ''), 80, dns_rows('2606:4700:4700::1111'))
        dial.assert_not_called()

    def test_rejected_numeric_tunnels_try_only_other_validated_addresses(self):
        first, second = self.Wire(b'HTTP/1.1 403 Denied\r\n\r\n'), self.Wire()
        with patch.object(socket, 'create_connection', side_effect=[first, second]) as dial:
            result, _ = yakala._proxy_open(('http', 'proxy.example', 1234, '', ''), 80, dns_rows(PUBLIC, '1.1.1.1'))
        self.assertIs(result, second)
        self.assertTrue(first.closed)
        self.assertEqual(dial.call_count, 2)
        self.assertIn(b'CONNECT 8.8.8.8:80 ', first.sent)
        self.assertIn(b'CONNECT 1.1.1.1:80 ', second.sent)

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

    def test_proxy_gets_only_checked_destinations_and_login_stops_there(self):
        login = 'Basic ' + base64.b64encode(b'kullanici:p@ss').decode()
        cases = (('', None),
                 ('http://kullanici:p%40ss@', lambda p: ('http', 'CONNECT', f'{PUBLIC}:{p}', login)),
                 ('socks5://', lambda p: ('socks5', 1, PUBLIC, p, None)),
                 ('socks5h://', lambda p: ('socks5', 1, PUBLIC, p, None)),
                 ('socks5h://kim:gizli@', lambda p: ('socks5', 1, PUBLIC, p, 'kim:gizli')),
                 ('socks4://', lambda p: ('socks4', PUBLIC, p, '')),
                 ('socks4a://', lambda p: ('socks4', PUBLIC, p, '')))
        for prefix, address in cases:
            dns, dial = self.pages.network(private=('ic-ag.example',))
            with self.subTest(scheme=prefix.split(':')[0]), dns, dial:
                self.upstream.asked.clear()
                self.pages.hits['public'].clear()
                self.pages.headers.clear()
                proxy, guard = self.guard({'all': f'{prefix}127.0.0.1:{self.upstream.port}'} if prefix else {})
                tunnel = ask(proxy, b'CONNECT ornek.example:443 HTTP/1.1\r\n\r\n',
                             b'GET /tunel HTTP/1.1\r\nHost: ornek.example\r\nConnection: close\r\n\r\n')
                plain = ask(proxy, b'GET http://ornek.example/duz;sid=1?a=1 HTTP/1.1\r\nHost: ornek.example\r\n\r\n')
                for reply in (plain, tunnel):
                    self.assertIn(b'Acik makale metni.', reply)
                for request in (b'CONNECT 127.0.0.1:%d' % self.pages.secret, b'GET http://localhost/',
                                b'CONNECT ic-ag.example:443', b'GET http://127.0.0.1:%d/gizli' % self.pages.secret):
                    self.assertTrue(ask(proxy, request + b' HTTP/1.1\r\n\r\n').startswith(b'HTTP/1.1 403'))
                if not prefix:
                    for request in (b'CONNECT localhost:443', b'CONNECT [::1]:443', b'GET file:///etc/passwd',
                                    b'POST http://ornek.example/', b'CONNECT ornek.example@127.0.0.1:443'):
                        self.assertTrue(ask(proxy, request + b' HTTP/1.1\r\n\r\n').startswith(b'HTTP/1.1 403'))
                self.assertEqual(self.upstream.asked, [address(443), address(80)] if prefix else [])
                self.assertEqual([h['Host'] for h in self.pages.headers], ['ornek.example'] * 2)
                self.assertFalse(any('Proxy-Authorization' in h for h in self.pages.headers))
                self.assertEqual(self.pages.hits, {'public': ['/tunel', '/duz;sid=1?a=1'], 'secret': []})
                self.assertIn('https://ic-ag.example:443/', guard.blocked)
                self.assertIn(f'http://127.0.0.1:{self.pages.secret}/gizli', guard.blocked)

    def test_remote_dns_proxies_never_resolve_rebound_target_again(self):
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

class GuardedHelperTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.state = approved_test_state(self)
        self.pages = Pages(self)
        self.start(without_proxies(), helper_starts(self.fetch_as_helper),
                   patch('urllib.request.getproxies', return_value={}))

    def fetch_as_helper(self, argv, cwd, env):
        # Follow real redirects using just the proxies delivered to the helper.
        from urllib import request
        proxies = {k[:-6].lower(): v for k, v in env.items() if k.lower().endswith('_proxy')}
        proxy = proxies.get('http', proxies.get('all'))
        opener = request.build_opener(request.ProxyHandler({'http': proxy} if proxy else {}))
        url = argv[argv.index('--') + 1]
        bypass = lambda host: request.proxy_bypass_environment(host, proxies)
        with patch.object(request, 'proxy_bypass', bypass):
            try:
                with opener.open(url, timeout=10) as answer:
                    return 0, json.dumps({'content': answer.read().decode()}), ''
            except OSError:
                return 1, '', ''

    def fetch(self, path, **environment):
        info = {}
        dns, dial = self.pages.network()
        with dns, dial, patch.dict(os.environ, environment):
            return yakala.via_defuddle('http://ornek.example' + path, dict(NO_TOOLS, npx='npx'), info, state=self.state), info

    def test_redirect_to_a_local_service_is_refused_and_named_on_the_card(self):
        dns, dial = self.pages.network()
        card = yakala.find_card(self.vault, yakala.capture(self.vault, url='http://ornek.example/yonlendir')['id'])
        with dns, dial:
            text, method, note = yakala.extract(self.vault, card, dict(NO_TOOLS, npx='npx'), state=self.state)
        self.assertEqual((text, method), (None, None))
        self.assertIn('yerel veya ozel bir ag adresine yonlendirdi', note)
        self.assertEqual(self.pages.hits['secret'], [])
        self.assertEqual(self.pages.hits['public'], ['/yonlendir', '/yonlendir'])  # Defuddle, then the stdlib fallback

    def test_the_users_own_proxy_stays_behind_the_guard(self):
        upstream = Upstream(self)
        proxy = 'http://127.0.0.1:%d' % upstream.port
        text, info = self.fetch('/yonlendir', HTTP_PROXY=proxy)
        self.assertEqual((text, self.pages.hits['secret'], info.get('ag_engeli')), (None, [], True))
        self.assertIn('Acik makale metni.', self.fetch('/acik', HTTP_PROXY=proxy)[0])
        self.assertEqual([item[2] for item in upstream.asked], [PUBLIC + ':80', PUBLIC + ':80'])

    def test_no_proxy_list_cannot_send_the_helper_around_the_guard(self):
        text, info = self.fetch('/yonlendir', NO_PROXY='localhost,127.0.0.1')
        self.assertEqual((text, self.pages.hits, info.get('ag_engeli')), (None, {'public': ['/yonlendir'], 'secret': []}, True))

class HelperEnvironmentTest(YakalaCase):
    def test_guard_preserves_explicit_npm_settings(self):
        for spell in (str.lower, str.upper):
            with self.subTest(spelling=spell.__name__):
                npm = {spell('npm_config_proxy'): 'http://npm-proxy.example:3128',
                       spell('npm_config_https_proxy'): 'http://npm-proxy.example:8080',
                       spell('npm_config_noproxy'): '.npm.example'}
                original = dict(npm, HTTP_PROXY='http://user-proxy.example:3128',
                                HTTPS_PROXY='http://user-proxy.example:8080', NO_PROXY='.user.example')
                guarded = yakala._guarded_env(dict(original), 'http://127.0.0.1:12345')
                self.assertEqual({k: v for k, v in guarded.items() if k.lower().startswith('npm_config_')}, npm)
                self.assertEqual(guarded['ALL_PROXY'], 'http://127.0.0.1:12345')
                self.assertFalse(any(key.upper() in ('HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY') for key in guarded))

    def test_every_network_helper_gets_the_guard_as_its_only_proxy(self):
        """The user's proxy stays the way out (#98), behind the guard; npm keeps its settings for its registry."""
        with without_proxies(), patch('urllib.request.getproxies', return_value={'https': 'http://proxy.example'}):
            self.assertEqual(yakala._user_proxies(system=True), {'https': 'http://proxy.example'})
            self.assertEqual(yakala._user_proxies(system=False), {})
        proxy, socks, bypass = 'http://proxy.example:3128', 'socks5://proxy.example:1080', 'localhost,127.0.0.1,.internal'
        user = dict(HTTP_PROXY=proxy, http_proxy=proxy, HTTPS_PROXY=proxy + '0', https_proxy=proxy + '0',
                    ALL_PROXY=socks, all_proxy=socks, NO_PROXY=bypass)
        page, seen = 'https://example.com/x', []
        def started(argv, cwd, env):  # the helper is never run; its environment and what its guard chains to
            seen.append(({key.upper(): value for key, value in env.items()}, yakala._HELPER_NETWORK.guard.proxies))
            return 1, '', ''
        for helper, call in (
                ('Defuddle', lambda: yakala.via_defuddle(page, {'npx': 'npx'}, state=approved_test_state(self))),
                ('metadata', lambda: yakala.youtube_tracks(page, {'yt_dlp': 'yt-dlp'}, self.root)),
                ('audio', lambda: yakala.via_audio(page, {'yt_dlp': 'yt-dlp', 'whisper': 'whisper'}, self.root))):
            with self.subTest(helper=helper), without_proxies(), patch.dict(os.environ, user), fake_dns() as dns, \
                    helper_starts(started):
                seen.clear()
                call()
                dns.assert_called_once_with('example.com', 443, type=socket.SOCK_STREAM)
                env, chained = seen[0]
                self.assertEqual(chained, {'http': proxy, 'https': proxy + '0', 'all': socks, 'no': bypass})
                self.assertRegex(env['ALL_PROXY'], r'^http://yakala:[0-9a-f]{48}@127\.0\.0\.1:\d+$')
                self.assertFalse({'NO_PROXY', 'HTTPS_PROXY', 'HTTP_PROXY'} & set(env))
                self.assertEqual((env['NPM_CONFIG_NOPROXY'], env['NPM_CONFIG_HTTPS_PROXY'], env['NPM_CONFIG_PROXY']),
                                 (bypass, proxy + '0', proxy))
