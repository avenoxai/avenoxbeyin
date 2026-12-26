"""Optional local web view (#371, #423): loopback-only guards, sessions, CSRF and core paths.

Every read is checked against real index rows (a private note, a private task, an untrusted
note and a kasa-class folder), and every write against the files and records the core CLI
produced, so a gate that only filtered fake rows would fail here.
"""
import contextlib
import hashlib
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beyin_v3_web as web  # noqa: E402
import beyin_v3_web_ui as ui  # noqa: E402
from v3_package_helpers import ScratchDirectory, clean_environ, install, isolated_env  # noqa: E402

CLI = web.load_cli()
PRIVATE_NOTE = 'PRIVNOTE7731'
PRIVATE_TASK = 'PRIVTASK7731'
UNTRUSTED = 'UNTRUSTED7731'
SENSITIVE = 'SENSITIVE7731'
PUBLIC = 'ACIKNOT7731'


class WebFixture(unittest.TestCase):
    read_only = False

    def setUp(self):
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        temp = ScratchDirectory()
        self.addCleanup(temp.cleanup)
        self.vault = Path(temp.name) / 'vault'
        self.state = Path(temp.name) / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.write('notes/acik.md', f'---\ntitle: Açık not\n---\nHerkese açık {PUBLIC} içerik.\n')
        self.write('notes/gizli.md', f'---\nvisibility: private\n---\nGizli {PRIVATE_NOTE} banka notu.\n')
        self.write('notes/disaridan.md', f'---\ntrust: untrusted\n---\nDışarıdan {UNTRUSTED} metin.\n')
        # A kasa-class folder in decomposed form: sync must never index it, whatever the normal form.
        self.write(unicodedata.normalize('NFD', 'Müşteri Kasası') + '/m.md', f'Müşteri {SENSITIVE} notu.\n')
        self.core = web.Core(self.vault, self.state, CLI)
        self.core.run('sync')
        self.public_task = self.core.run_json('task-create', {
            'source': 'tasks/acik-gorev.md', 'text': 'Açık görev gövdesi.',
            'metadata': {'id': 'acik-gorev', 'title': 'Açık görev', 'status': 'active', 'owner': 'ben', 'project': 'deneme'}})
        self.private_task = self.core.run_json('task-create', {
            'source': 'tasks/gizli-gorev.md', 'text': f'{PRIVATE_TASK} gövdesi.',
            'metadata': {'id': 'gizli-gorev', 'title': f'Gizli {PRIVATE_TASK}', 'status': 'active', 'owner': 'ben',
                         'visibility': 'private'}})
        self.ids = self.record_ids()
        self.server = web.WebServer(0, self.core, read_only=self.read_only)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.host = f'127.0.0.1:{self.server.port}'

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def write(self, relative, text):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def record_ids(self):
        import sqlite3
        db = sqlite3.connect(self.state / 'memory.sqlite3')
        try:
            rows = db.execute('SELECT id, payload FROM records').fetchall()
        finally:
            db.close()
        return {json.loads(payload)['source']: ident for ident, payload in rows}

    def request(self, method, path, headers=None, body=None, raw=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.port, timeout=10)
        try:
            sent = {'Host': self.host}
            sent.update(headers or {})
            if 'Cookie' in sent and path not in web.STATIC:
                path = self.server.app_path + path[1:]
            data = raw if raw is not None else (json.dumps(body).encode('utf-8') if body is not None else None)
            if method == 'POST' and 'Content-Length' not in sent:
                sent['Content-Length'] = str(len(data or b''))
            connection.request(method, path, body=data, headers=sent)
            response = connection.getresponse()
            return response, response.read()
        finally:
            connection.close()

    def login(self):
        response, _ = self.request('GET', '/?token=' + self.server.new_launch_token())
        self.assertEqual(response.status, 303)
        cookie = response.getheader('Set-Cookie').split(';')[0]
        response, page = self.request('GET', '/', {'Cookie': cookie})
        self.assertEqual(response.status, 200)
        csrf = re.search(rb'name="beyin-csrf" content="([^"]+)"', page).group(1).decode()
        return cookie, csrf

    def write_headers(self, cookie, csrf, **extra):
        headers = {'Cookie': cookie, 'Origin': 'http://' + self.host, 'Content-Type': 'application/json',
                   'X-Beyin-CSRF': csrf}
        headers.update(extra)
        return {key: value for key, value in headers.items() if value is not None}

    def get_json(self, path, cookie):
        response, body = self.request('GET', path, {'Cookie': cookie})
        return response.status, json.loads(body)

    def task_files(self):
        return sorted(path.name for path in (self.vault / 'tasks').glob('*.md'))


class WebGuardTest(WebFixture):
    def test_foreign_host_origin_and_site_are_rejected_before_anything_is_served(self):
        for headers in ({'Host': f'evil.example:{self.server.port}'}, {'Host': '127.0.0.1:1'},
                        {'Origin': 'http://evil.example'}, {'Origin': 'null'}, {'Sec-Fetch-Site': 'cross-site'},
                        {'Sec-Fetch-Site': 'same-site'}):
            for path in ('/app.css', '/', '/?token=' + self.server.launch_token, '/api/durum'):
                response, body = self.request('GET', path, headers)
                self.assertEqual(response.status, 403, (headers, path))
                self.assertNotIn(b'Set-Cookie', body)
                self.assertIsNone(response.getheader('Set-Cookie'))
        # localhost is the same listener; the Host check is case-insensitive.
        response, _ = self.request('GET', '/app.css', {'Host': f'LOCALHOST:{self.server.port}'})
        self.assertEqual(response.status, 200)

    def test_two_host_headers_are_rejected(self):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.port, timeout=5)
        try:
            connection.putrequest('GET', '/app.css', skip_host=True)
            connection.putheader('Host', self.host)
            connection.putheader('Host', 'evil.example')
            connection.endheaders()
            self.assertEqual(connection.getresponse().status, 403)
        finally:
            connection.close()

    def test_token_opens_a_separate_http_only_session_and_leaves_the_address(self):
        response, _ = self.request('GET', '/?token=wrong')
        self.assertEqual(response.status, 401)
        self.assertIsNone(response.getheader('Set-Cookie'))
        token = self.server.launch_token
        response, _ = self.request('GET', '/?token=' + token)
        self.assertEqual(response.status, 303)
        self.assertEqual(response.getheader('Location'), self.server.app_path)
        self.assertRegex(self.server.app_path, r'^/s/[A-Za-z0-9_-]{16,}/$')
        cookie = response.getheader('Set-Cookie')
        self.assertIn('Path=' + self.server.app_path, cookie)
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=Strict', cookie)
        self.assertNotIn(self.server.token, cookie)
        self.assertNotIn('Max-Age', cookie)
        response, _ = self.request('GET', '/?token=' + token)
        self.assertEqual(response.status, 401)
        response, _ = self.request('GET', '/?token=' + self.server.token)
        self.assertEqual(response.status, 401)
        # Without the cookie the page is the unlock form, never the app or its CSRF token.
        response, page = self.request('GET', '/')
        self.assertEqual(response.status, 401)
        self.assertNotIn(b'beyin-csrf', page)

    def test_api_needs_a_session_and_the_launch_token_is_not_a_query_credential(self):
        for path in ('/api/durum', '/api/gorevler', '/api/durum?token=' + self.server.launch_token):
            response, _ = self.request('GET', path)
            self.assertEqual(response.status, 401, path)
        response, _ = self.request('GET', '/api/durum', {'Cookie': f'beyin_web_{self.server.port}=forged'})
        self.assertEqual(response.status, 401)

    def test_every_response_is_strict_and_sends_no_cors(self):
        cookie, _ = self.login()
        for path in ('/', '/app.js', '/app.css', '/api/durum', '/nope'):
            response, _ = self.request('GET', path, {'Cookie': cookie})
            csp = response.getheader('Content-Security-Policy')
            self.assertIn("default-src 'none'", csp, path)
            self.assertIn("script-src 'self';", csp)
            self.assertNotIn('unsafe', csp)
            self.assertNotIn('http', csp)
            self.assertEqual(response.getheader('X-Frame-Options'), 'DENY')
            self.assertEqual(response.getheader('Referrer-Policy'), 'no-referrer')
            self.assertFalse([name for name, _ in response.getheaders() if name.lower().startswith('access-control-')])
        response, _ = self.request('OPTIONS', '/api/gorev', {'Origin': 'http://evil.example',
                                                             'Access-Control-Request-Method': 'POST'})
        self.assertNotEqual(response.status, 200)
        self.assertIsNone(response.getheader('Access-Control-Allow-Origin'))

    def test_writes_need_session_origin_json_and_the_session_csrf_token(self):
        cookie, csrf = self.login()
        other_cookie, other_csrf = self.login()
        before = self.task_files()
        body = {'baslik': 'Yazılmamalı', 'sorumlu': 'ben'}
        for headers, status in (
                (self.write_headers(None, csrf), 401),
                (self.write_headers(cookie, None), 403),
                (self.write_headers(cookie, 'yanlis'), 403),
                (self.write_headers(cookie, other_csrf), 403),
                (self.write_headers(cookie, csrf, Origin=None), 403),
                (self.write_headers(cookie, csrf, Origin='http://evil.example'), 403),
                (self.write_headers(cookie, csrf, **{'Content-Type': 'text/plain'}), 415)):
            response, _ = self.request('POST', '/api/gorev', headers, body)
            self.assertEqual(response.status, status, headers)
        self.assertEqual(self.task_files(), before)
        self.assertNotEqual(cookie, other_cookie)

    def test_request_bodies_are_bounded_and_the_server_survives(self):
        cookie, csrf = self.login()
        headers = self.write_headers(cookie, csrf)
        for length, status in (('x', 400), ('-1', 400), (str(web.MAX_BODY + 1), 413)):
            response, _ = self.request('POST', '/api/gorev', dict(headers, **{'Content-Length': length}), raw=b'')
            self.assertEqual(response.status, status, length)
        response, _ = self.request('POST', '/api/gorev', headers, raw=b'[1, 2]')
        self.assertEqual(response.status, 400)
        response, _ = self.request('GET', '/api/durum', {'Cookie': cookie})
        self.assertEqual(response.status, 200)

    def test_idle_clock_moves_on_use_not_on_static_files(self):
        cookie, _ = self.login()
        self.server.last_activity = 0.0
        self.request('GET', '/app.js')
        self.request('GET', '/app.css')
        self.assertTrue(web._proven({'port': self.server.port, 'token': self.server.token}))
        self.assertEqual(self.server.last_activity, 0.0)
        self.assertTrue(self.server.idle_expired(now=web.IDLE_SECONDS + 1))
        self.request('GET', '/api/durum', {'Cookie': cookie})
        self.assertFalse(self.server.idle_expired())


class WebPrivacyTest(WebFixture):
    def test_usage_tab_discovers_installed_extra_without_loading_it(self):
        cookie, _ = self.login()
        status, page = self.request('GET', '/', {'Cookie': cookie})
        self.assertEqual(status.status, 200)
        self.assertIn(b'data-gorunum="kullanim"', page)
        self.assertIn(b'data-gorunum="envanter"', page)
        self.assertEqual(self.request('GET', '/api/kullanim')[0].status, 401)
        folder = self.vault.resolve() / 'scripts/kullanim-paneli'
        self.assertEqual(self.get_json('/api/kullanim', cookie), (200, {'kurulu': False, 'hedef': str(folder)}))
        for name in ('panel.py', 'usage.py', 'jev.py', 'static/panel.css', 'static/panel.js'):
            self.write('scripts/kullanim-paneli/' + name, "raise RuntimeError('must never import')")
        status, result = self.get_json('/api/kullanim', cookie)
        self.assertEqual(status, 200)
        self.assertTrue(result['kurulu'])
        self.assertIn(str(folder / 'panel.py'), result['komut'])
        self.assertIn('--state', result['komut'])
        self.assertIn(str(self.state.resolve()), result['komut'])
        self.assertEqual(Path(result['ambar']), self.state.resolve() / 'kullanim-paneli.sqlite3')
        self.assertFalse(Path(result['ambar']).exists())

    def test_inventory_omits_shared_files_from_names_configuration_and_previews(self):
        from urllib.parse import urlencode
        self.write('.agents/skills/shared/SKILL.md', 'Fixture text')
        source = self.vault.resolve() / '.agents/skills/shared/SKILL.md'
        self.write('.claude/settings.json', '{"hooks":{"SharedFixture":[]}}')
        try:
            os.link(source, self.vault.parent / 'second-name.md')
            os.link(self.vault / '.claude/settings.json', self.vault.parent / 'second-config.json')
        except OSError as exc:
            self.skipTest('Fixture needs a filesystem with hardlink support: ' + str(exc))
        cookie, _ = self.login()
        status, result = self.get_json('/api/envanter', cookie)
        self.assertEqual(status, 200)
        self.assertNotIn(str(source), str(result))
        self.assertNotIn('SharedFixture', str(result))
        query = urlencode({'yol': str(source)})
        self.assertEqual(self.get_json('/api/envanter/onizle?' + query, cookie), (200, {'metin': None}))

    def test_inventory_preview_says_when_the_text_is_cut(self):
        from beyin_v3_web_inventory import preview
        for length, cut in ((2000, False), (2001, True)):
            with self.subTest(length=length):
                text = ('satır \n' * length)[:length - 1] + 'x'
                self.write('.agents/skills/uzun/SKILL.md', text)
                source = self.vault.resolve() / '.agents/skills/uzun/SKILL.md'
                shown = preview(self.vault.resolve(), self.state, str(source))
                self.assertEqual(shown, text[:2000] + '\n\n[Kısaltıldı]' if cut else text)

    def test_inventory_lists_vault_scoped_mcp_servers_from_claude_json(self):
        """Claude Code keys ~/.claude.json projects by a forward-slash path on Windows too
        (D:/notes/vault). The lookup used str(vault), so a Windows vault lost its MCP servers."""
        from beyin_v3_web_inventory import inventory
        home = self.vault.parent / 'home'
        home.mkdir()
        vault = self.vault.resolve()
        (home / '.claude.json').write_text(json.dumps({
            'mcpServers': {'user-mcp': {}},
            'projects': {vault.as_posix(): {'mcpServers': {'vault-mcp': {}}},
                         (vault.parent / 'other').as_posix(): {'mcpServers': {'other-mcp': {}}}}}),
            encoding='utf-8')
        environment = {key: value for key, value in os.environ.items() if key != 'CLAUDE_CONFIG_DIR'}
        environment.update(HOME=str(home), USERPROFILE=str(home))
        with patch.dict(os.environ, environment, clear=True):
            rows = inventory(vault, self.state)['kategoriler']['MCP']
        self.assertEqual(sorted((row['grup'], row['ad']) for row in rows),
                         [('Claude Code', 'user-mcp'), ('Kasa', 'vault-mcp')])

    def test_inventory_lists_commands_agents_and_rules_in_subfolders(self):
        from beyin_v3_web_inventory import inventory
        for path in ('commands/kok.md', 'commands/git/commit.md', 'agents/ekip/inceleyici.md',
                     'rules/on yuz/stil.md', 'skills/ara/SKILL.md', 'skills/ara/docs/SKILL.md'):
            self.write('.claude/' + path, 'Fixture text')
        self.write('.claude/commands/git/gizli.md', '---\nvisibility: private\n---\nFixture text')
        client = self.vault.parent / 'client'
        client.mkdir()
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(client)}):
            categories = inventory(self.vault.resolve(), self.state)['kategoriler']
        names = {key: sorted(row['ad'] for row in categories[key] if row['grup'] == 'Kasa')
                 for key in ('Komutlar', 'Alt ajanlar', 'Kurallar', 'Skill’ler')}
        self.assertEqual(names['Komutlar'], ['git/commit.md', 'kok.md'])
        self.assertEqual(names['Alt ajanlar'], ['ekip/inceleyici.md'])
        self.assertIn('on yuz/stil.md', names['Kurallar'])
        self.assertEqual([name for name in names['Skill’ler'] if name.startswith('ara')], ['ara'])

    def test_inventory_skips_the_machinery_of_a_cloned_collection(self):
        from beyin_v3_web_inventory import inventory
        for path in ('agents/koleksiyon/inceleyici.md', 'agents/koleksiyon/.github/ISSUE_TEMPLATE/bug.md',
                     'agents/koleksiyon/node_modules/paket/README.md', 'commands/.git/not.md'):
            self.write('.claude/' + path, 'Fixture text')
        client = self.vault.parent / 'client'
        client.mkdir()
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(client)}):
            categories = inventory(self.vault.resolve(), self.state)['kategoriler']
        names = [row['ad'] for key in ('Komutlar', 'Alt ajanlar') for row in categories[key] if row['grup'] == 'Kasa']
        self.assertEqual(names, ['koleksiyon/inceleyici.md'])

    def test_inventory_authentication_sources_and_withheld_previews(self):
        from urllib.parse import urlencode
        client = self.vault.parent / 'client'
        client.mkdir()
        (client / 'settings.json').write_text(json.dumps({
            'hooks': {'Stop': [{'command': 'private-hook-argument'}]},
            'mcpServers': {'fixture-mcp': {'env': {'KEY': 'private-key-value'}}},
            'enabledPlugins': {'fixture-plugin': True}}), encoding='utf-8')
        self.write('.agents/skills/demo/SKILL.md', '')
        (self.vault / '.agents/skills/demo/SKILL.md').write_bytes(b'# Demo\r\nSkill preview.')
        self.write('.claude/commands/private.md', '---\nvisibility: private\n---\nsecret command')
        self.write('notes/acik.md', 'A broken [[missing target]].')
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(client)}):
            cookie, _ = self.login()
            self.assertEqual(self.request('GET', '/api/envanter')[0].status, 401)
            status, result = self.get_json('/api/envanter', cookie)
            self.assertEqual(status, 200)
            self.assertEqual(len(result['kategoriler']), 9)
            text = json.dumps(result)
            for word in ('Stop', 'fixture-mcp', 'fixture-plugin', 'demo'):
                self.assertIn(word, text)
            for word in ('private-hook-argument', 'private-key-value', 'secret command', 'private.md'):
                self.assertNotIn(word, text)
            demo, = [row for row in result['kategoriler']['Skill’ler'] if row['ad'] == 'demo']
            vault = self.vault.resolve()
            for path, expected in ((demo['yol'], '# Demo\nSkill preview.'),
                                   (vault / '.agents/skills/demo/../demo/SKILL.md', None),
                                   (vault / '.claude/commands/private.md', None), (vault / 'notes/acik.md', None),
                                   (vault / '../client/settings.json', None)):
                query = urlencode({'yol': str(path)})
                status, response = self.get_json('/api/envanter/onizle?' + query, cookie)
                self.assertEqual(status, 200)
                self.assertEqual(response['metin'], expected)
            status, links = self.get_json('/api/envanter/baglantilar', cookie)
            self.assertEqual(status, 200)
            self.assertGreaterEqual(links['kirik'], 1)


    def test_inventory_lists_skills_whose_header_only_the_client_can_read(self):
        from beyin_v3_web_inventory import inventory, preview
        listed = {'katlanan': 'description: >\n  Birinci satır.\n\n  İkinci: satır.',
                  'harfi-harfine': 'description: |-\n  Birinci satır.\n  # başlık',
                  'devam-satiri': 'description: Uzun açıklama\n  devam ediyor\nvisibility: internal',
                  'ipucu': 'description: x\nargument-hint: [pr] [öncelik]',
                  'kancali': 'description: x\nhooks:\n  Stop:\n    - hooks:\n        - type: command\n          command: ./x.sh'}
        withheld = {'gizli-blok': 'description: >\n  Metin.\nvisibility: private',
                    'ozel-bayrak': 'description: |\n  Metin.\nPrivate: true',
                    'guvensiz': 'trust: untrusted\ndescription: Metin\n  devam',
                    'ic-gizli': 'description:\n  visibility: private',
                    'ic-guvensiz': 'description: >\n  Metin.\n  untrusted: true',
                    'ic-ozel': 'description: |\n  Metin.\n  özel: true', 'ic-gizlilik': 'description: |\n  gizlilik: evet',
                    'girintili-cizgi': 'description: |\n  Metin\n  ---\nvisibility: private',
                    'bilinmeyen': 'description: >\n  Metin.\nnot: >\n  gizli', 'kapanmamis': None, 'fatura-takip': 'description: x'}
        for name, header in {**listed, **withheld}.items():
            closing = '' if header is None else '\n---'
            self.write(f'.claude/skills/{name}/SKILL.md', f'---\nname: {name}\n{header or "description: >"}{closing}\n# Gövde {name}\n')
        client = self.vault.parent / 'client'
        client.mkdir()
        vault = self.vault.resolve()
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(client)}):
            result = inventory(vault, self.state)
            texts = {name: preview(vault, self.state, str(vault / '.claude/skills' / name / 'SKILL.md'))
                     for name in (*listed, *withheld)}
        names = {row['ad'] for row in result['kategoriler']['Skill’ler'] if row['grup'] == 'Kasa'}
        self.assertEqual(names, set(listed))
        self.assertEqual(result['gizlenen'], len(withheld))  # a number, never a name
        self.assertNotIn('gizli-blok', json.dumps(result))
        self.assertEqual(texts, {**{name: f'# Gövde {name}\n' for name in listed}, **dict.fromkeys(withheld)})

    def test_inventory_withholds_a_kasa_class_folder_not_a_file_name_and_counts_a_file_once(self):
        from beyin_v3_web_inventory import inventory
        listed = {'Alt ajanlar': 'agents/fatura-takip.md', 'Komutlar': 'commands/sifre-yenile.md', 'Kurallar': 'rules/musteri.md'}
        for path in listed.values():
            self.write('.claude/' + path, '# Gövde\n')
        self.write('.claude/skills/fatura-takip/SKILL.md', '# Gövde\n')
        self.write('🔮 850-Companion/Kurallar.md', '---\nvisibility: private\n---\nGizli\n')  # memory layer and rule
        client = self.vault.parent / 'client'
        client.mkdir()
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(client)}):
            result = inventory(self.vault.resolve(), self.state)
        names = {category: [row['ad'] for row in result['kategoriler'][category]] for category in (*listed, 'Skill’ler')}
        self.assertEqual(names, {**{category: [Path(path).name] for category, path in listed.items()}, 'Skill’ler': []})
        self.assertEqual(result['gizlenen'], 2)
        # The page and the guide say the same: the folder's name counts.
        self.assertIn('adı kasa sınıfı (fatura, şifre, müşteri gibi) bir klasörde', ui.APP_JS)
        self.assertIn('`.claude/agents/fatura-takip.md` listelenir', (ROOT / 'docs/v3/WEB.md').read_text(encoding='utf-8'))

    def test_private_untrusted_and_kasa_class_content_is_never_served(self):
        cookie, csrf = self.login()
        self.assertIn('notes/gizli.md', self.ids)  # the private rows really are in the index
        self.assertIn('notes/disaridan.md', self.ids)
        self.assertIn('tasks/gizli-gorev.md', self.ids)
        self.assertFalse([source for source in self.ids if 'Kasas' in unicodedata.normalize('NFC', source)])
        status, found = self.get_json('/api/ara?q=' + PUBLIC, cookie)
        self.assertEqual((status, [r['kaynak'] for r in found['sonuclar']]), (200, ['notes/acik.md']))
        for secret in (PRIVATE_NOTE, PRIVATE_TASK, UNTRUSTED, SENSITIVE, 'Gizli', 'banka'):
            status, found = self.get_json('/api/ara?q=' + secret, cookie)
            self.assertEqual((status, found['sonuclar']), (200, []), secret)
        status, tasks = self.get_json('/api/gorevler', cookie)
        self.assertEqual([t['id'] for t in tasks['gorevler']], ['acik-gorev'])
        for source in ('notes/gizli.md', 'notes/disaridan.md', 'tasks/gizli-gorev.md'):
            status, body = self.get_json('/api/kayit?id=' + self.ids[source], cookie)
            self.assertEqual(status, 404, source)
            self.assertNotIn('metin', body)
        status, record = self.get_json('/api/kayit?id=' + self.ids['notes/acik.md'], cookie)
        self.assertEqual(status, 200)
        self.assertIn(PUBLIC, record['metin'])
        # A private task cannot be changed blind either, even with its id and revision.
        response, _ = self.request('POST', '/api/gorev/durum', self.write_headers(cookie, csrf),
                                   {'id': 'gizli-gorev', 'revizyon': 1, 'durum': 'done'})
        self.assertEqual(response.status, 404)
        self.assertIn('status": "active"', (self.vault / 'tasks/gizli-gorev.md').read_text(encoding='utf-8'))

    def test_a_folder_excluded_since_the_last_sync_is_hidden_at_once(self):
        self.write('Terapi/seans.md', '---\nid: seans\ntitle: Seans\n---\nZambak konusmasi\n')
        self.write('Bahce/sula.md', '---\nid: sula\ntitle: Bahce\n---\nZambak sulama\n')
        self.core.run_json('task-create', {
            'source': 'tasks/Terapi/ara.md', 'text': 'Zambak randevusu.',
            'metadata': {'id': 'terapi-ara', 'title': 'Terapisti ara', 'status': 'active', 'owner': 'ben'}})
        self.core.run('sync')

        def seen():
            return ({item['id'] for item in self.core.search('zambak')['sonuclar']},
                    {item['id'] for item in self.core.tasks()['gorevler']})

        self.assertEqual(seen(), ({'seans', 'sula', 'terapi-ara'}, {'acik-gorev', 'terapi-ara'}))
        self.core.run('preferences', '--index-exclude-dir', 'Terapi')  # no sync yet
        self.assertEqual(seen(), ({'sula'}, {'acik-gorev'}))
        for ident in ('seans', 'terapi-ara'):
            with self.assertRaises(web.WebError):
                self.core.record(ident)
        self.assertIsNone(self.core._visible('terapi-ara'))

    def test_an_excluded_folder_does_not_use_up_the_result_list(self):
        for number in range(web.SEARCH_LIMIT + 5):
            self.write(f'Terapi/s{number}.md', f'---\ntitle: Kiraz {number}\n---\nKiraz kiraz\n')
        self.write('notes/m.md', '---\nid: m\ntitle: Bahce\n---\nAksam kiraz toplandi, sonra eve donuldu.\n')
        self.core.run('sync')
        self.assertEqual(len(self.core.search('kiraz')['sonuclar']), web.SEARCH_LIMIT)
        self.core.run('preferences', '--index-exclude-dir', 'Terapi')  # no sync yet
        self.assertEqual([item['id'] for item in self.core.search('kiraz')['sonuclar']], ['m'])

    def test_search_snippet_centers_on_turkish_folded_matches(self):
        cookie, _ = self.login()
        intro = 'Giris paragrafi genel bilgi icerir. ' * 15
        self.write('notes/isik.md', f'---\nid: tr-isik\ntitle: Sensor\n---\n{intro}Işık sensörü ayarı burada yazılıdır.\n')
        self.write('notes/sehir.md', f'---\nid: tr-sehir\ntitle: Sube\n---\n{intro}Şehir merkezi şubesi açılış saati 09:00.\n')
        self.write('notes/ozet.md', f'---\nid: tr-ozet\ntitle: Rapor\n---\n{intro}Öğle özeti ve güncelleme planı burada.\n')
        self.write('notes/istanbul.md', f'---\nid: tr-istanbul\ntitle: Ofis\n---\n' + ('İstanbul ' * 40) + 'Kızıltoprak şubesi.\n')
        self.core.run('sync')
        for query, expected_id, expected_text in (
            ('ISIK', 'tr-isik', 'Işık sensörü'),
            ('isik', 'tr-isik', 'Işık sensörü'),
            ('sehir', 'tr-sehir', 'Şehir merkezi'),
            ('ozet', 'tr-ozet', 'Öğle özeti'),
            ('guncelleme', 'tr-ozet', 'güncelleme planı'),
            ('kiziltoprak', 'tr-istanbul', 'Kızıltoprak şubesi'),
        ):
            status, found = self.get_json('/api/ara?q=' + query, cookie)
            self.assertEqual(status, 200, query)
            hit = next((item for item in found['sonuclar'] if item['id'] == expected_id), None)
            self.assertIsNotNone(hit, query)
            self.assertIn(expected_text, hit['ozet'], query)

    def test_record_detail_rechecks_supersession_after_search_result_was_displayed(self):
        cookie, _ = self.login()
        self.write('notes/old.md', '---\nid: old\ntitle: Zirkon old rule\n---\nZirkon obsolete instruction.\n')
        self.core.run('sync')
        status, found = self.get_json('/api/ara?q=Zirkon', cookie)
        self.assertEqual((status, [r['id'] for r in found['sonuclar']]), (200, ['old']))
        status, record = self.get_json('/api/kayit?id=old', cookie)
        self.assertEqual(status, 200)
        self.assertIn('obsolete instruction', record['metin'])

        self.write('notes/new.md', '---\nid: new\ntitle: Zirkon current rule\nsupersedes: [old]\n'
                   '---\nZirkon current instruction.\n')
        self.core.run('sync')
        status, found = self.get_json('/api/ara?q=Zirkon', cookie)
        self.assertEqual((status, [r['id'] for r in found['sonuclar']]), (200, ['new']))
        status, record = self.get_json('/api/kayit?id=old', cookie)
        self.assertEqual(status, 404)
        self.assertNotIn('metin', record)
        self.assertNotIn('obsolete instruction', json.dumps(record))
        status, record = self.get_json('/api/kayit?id=new', cookie)
        self.assertEqual(status, 200)
        self.assertIn('current instruction', record['metin'])

    def test_record_detail_uses_canonical_private_and_untrusted_superseder_gates(self):
        cookie, _ = self.login()
        for name, metadata, retired in (('private', 'visibility: private', True),
                                        ('untrusted', 'trust: untrusted', False)):
            with self.subTest(replacement=name):
                old, new = name + '-old', name + '-new'
                self.write('notes/' + old + '.md', f'---\nid: {old}\n---\nZirkon {old} instruction.\n')
                self.write('notes/' + new + '.md', f'---\nid: {new}\n{metadata}\nsupersedes: [{old}]\n'
                           f'---\nHIDDENREPLACEMENT {new} instruction.\n')
                self.core.run('sync')
                status, record = self.get_json('/api/kayit?id=' + old, cookie)
                self.assertEqual(status, 404 if retired else 200)
                if retired:
                    self.assertNotIn('metin', record)
                else:
                    self.assertIn(old + ' instruction', record['metin'])
                self.assertNotIn('HIDDENREPLACEMENT', json.dumps(record))
                status, record = self.get_json('/api/kayit?id=' + new, cookie)
                self.assertEqual(status, 404)
                self.assertNotIn('metin', record)
                self.assertNotIn('HIDDENREPLACEMENT', json.dumps(record))

    def test_a_note_made_private_after_indexing_is_withheld_until_and_after_sync(self):
        cookie, _ = self.login()
        self.write('notes/acik.md', f'---\ntitle: Açık not\nvisibility: private\n---\nHerkese açık {PUBLIC} içerik.\n')
        status, record = self.get_json('/api/kayit?id=' + self.ids['notes/acik.md'], cookie)
        self.assertEqual(status, 404)  # stale index row: source hash no longer matches
        self.core.run('sync')
        status, found = self.get_json('/api/ara?q=' + PUBLIC, cookie)
        self.assertEqual(found['sonuclar'], [])

    def test_receipts_enforce_live_privacy_exclusions_and_missing_sources_before_sync(self):
        from beyin_v3_index import save as save_index_exclusions
        cookie, _ = self.login()
        self.write('notes/sonra-gizli.md', '---\ntitle: Sonra gizli\n---\nAçık başlangıç.\n')
        self.write('notes/sonra-guvensiz.md', '---\ntitle: Sonra güvensiz\n---\nAçık başlangıç.\n')
        self.write('notes/sonra-silinecek.md', '---\ntitle: Sonra silinecek\n---\nAçık başlangıç.\n')
        self.write('proje/sonra-haric.md', '---\ntitle: Sonra hariç\n---\nAçık başlangıç.\n')
        self.core.run('sync')
        for payload in (
            {'event_id': 'ev-visible', 'summary': 'VISIBLE_CANARY özeti', 'refs': ['notes/acik.md']},
            {'event_id': 'ev-ext', 'summary': 'EXTERNAL_CANARY özeti', 'evidence': 'none', 'reason': 'kod deposu'},
            {'event_id': 'ev-priv', 'summary': 'PRIV_AFTER_SYNC_CANARY özeti', 'refs': ['notes/sonra-gizli.md']},
            {'event_id': 'ev-untrusted', 'summary': 'UNTRUSTED_AFTER_SYNC_CANARY özeti',
             'refs': ['notes/sonra-guvensiz.md']},
            {'event_id': 'ev-deleted', 'summary': 'DELETED_AFTER_SYNC_CANARY özeti',
             'refs': ['notes/sonra-silinecek.md']},
            {'event_id': 'ev-excluded', 'summary': 'EXCLUDED_AFTER_SYNC_CANARY özeti',
             'refs': ['proje/sonra-haric.md']},
            {'event_id': 'ev-own-priv', 'summary': 'OWN_PRIV_AFTER_SYNC_CANARY özeti', 'refs': ['notes/acik.md']},
        ):
            self.core.run_json('receipt', payload)
        # Mutate live files and index exclusions without running sync.
        self.write('notes/sonra-gizli.md', '---\ntitle: Sonra gizli\nvisibility: private\n---\nGizli oldu.\n')
        self.write('notes/sonra-guvensiz.md', '---\ntitle: Sonra güvensiz\ntrust: untrusted\n---\nGüvensiz oldu.\n')
        (self.vault / 'notes/sonra-silinecek.md').unlink()
        save_index_exclusions(self.state, self.vault, add=('proje',))
        own_receipt = self.vault / 'receipts' / (hashlib.sha256(b'ev-own-priv').hexdigest() + '.md')
        own_receipt.write_text(own_receipt.read_text(encoding='utf-8').replace('"internal"', '"private"'),
                               encoding='utf-8')
        status, data = self.get_json('/api/makbuzlar', cookie)
        self.assertEqual(status, 200)
        raw = json.dumps(data, ensure_ascii=False)
        for leaked in ('PRIV_AFTER_SYNC_CANARY', 'UNTRUSTED_AFTER_SYNC_CANARY', 'DELETED_AFTER_SYNC_CANARY',
                       'EXCLUDED_AFTER_SYNC_CANARY', 'OWN_PRIV_AFTER_SYNC_CANARY',
                       'notes/sonra-gizli.md', 'notes/sonra-guvensiz.md',
                       'notes/sonra-silinecek.md', 'proje/sonra-haric.md'):
            self.assertNotIn(leaked, raw)
        self.assertEqual(data['toplam'], 6)
        visible = [item for item in data['makbuzlar'] if not item['ozet_gizli']]
        withheld = [item for item in data['makbuzlar'] if item['ozet_gizli']]
        self.assertEqual(len(visible), 2)
        self.assertEqual(len(withheld), 4)
        self.assertTrue(any('VISIBLE_CANARY' in item['ozet'] and item['kaynaklar'] == ['notes/acik.md']
                            for item in visible))
        self.assertTrue(any('EXTERNAL_CANARY' in item['ozet'] and item['kaynaklar'] == []
                            for item in visible))
        self.assertEqual(sorted((item['gizlenen'].get('private', 0), item['gizlenen'].get('missing', 0))
                                for item in withheld),
                         [(0, 1), (1, 0), (1, 0), (1, 0)])
        # Damaged index privacy settings must fail closed instead of serving receipts.
        (self.state / 'index.json').write_text('{broken', encoding='utf-8')
        status, err = self.get_json('/api/makbuzlar', cookie)
        self.assertEqual(status, 503)
        self.assertNotIn('VISIBLE_CANARY', json.dumps(err, ensure_ascii=False))
        self.assertNotIn('makbuzlar', err)


class WebReceiptsCoreTest(unittest.TestCase):
    def setUp(self):
        temp = ScratchDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        (self.vault / 'acik.md').write_text('Açık not.\n', encoding='utf-8', newline='\n')
        environment = patch.dict(os.environ, isolated_env(root / 'home'), clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.core = web.Core(self.vault, self.state, CLI)
        self.core.run('sync')
        self.core.run_json('receipt', {'event_id': 'ev-builtin-skip', 'summary': 'Açık makbuz',
                                       'refs': ['acik.md']})

    def test_receipts_keep_builtin_index_exclusions_as_noops(self):
        from beyin_v3_index import save as save_index_exclusions

        visible = self.core.receipts()
        self.assertEqual(visible['toplam'], 1)
        self.assertEqual(visible['makbuzlar'][0]['ozet'], 'Açık makbuz')
        save_index_exclusions(self.state, self.vault, add=('RECEIPTS',))
        self.assertEqual(self.core.receipts(), visible)

    def test_receipts_honor_exclusions_for_non_builtin_directory_spellings(self):
        from beyin_v3_index import save as save_index_exclusions

        note = self.vault / 'nested' / 'receıpts' / 'not.md'
        note.parent.mkdir(parents=True)
        note.write_text('Açık not.\n', encoding='utf-8', newline='\n')
        self.core.run_json('receipt', {'event_id': 'ev-local-dir', 'summary': 'Yerel makbuz',
                                       'refs': ['nested/receıpts/not.md']})
        self.assertTrue(all(not item['ozet_gizli'] for item in self.core.receipts()['makbuzlar']))
        save_index_exclusions(self.state, self.vault, add=('RECEIPTS',))
        result = self.core.receipts()
        self.assertEqual(result['toplam'], 2)
        self.assertEqual([item['ozet'] for item in result['makbuzlar'] if not item['ozet_gizli']], ['Açık makbuz'])
        self.assertNotIn('nested/receıpts/not.md', json.dumps(result, ensure_ascii=False))

    def test_receipts_withhold_notes_marked_untrusted_by_live_turkish_status(self):
        note = self.vault / 'acik.md'
        note.write_text('---\ndurum: Untrusted\n---\nNot.\n', encoding='utf-8', newline='\n')
        result = self.core.receipts()
        self.assertEqual(result['toplam'], 1)
        self.assertTrue(result['makbuzlar'][0]['ozet_gizli'])
        self.assertEqual(result['makbuzlar'][0]['kaynaklar'], [])

    def test_receipts_return_503_if_index_settings_are_nested_too_deeply(self):
        nested = '[' * 10000 + '0' + ']' * 10000
        (self.state / 'index.json').write_text(nested, encoding='utf-8')
        with self.assertRaises(web.WebError) as raised:
            self.core.receipts()
        self.assertEqual(raised.exception.status, 503)


class WebWriteTest(WebFixture):
    def test_web_task_display_name_does_not_become_project_identity(self):
        self.core.create_task({'baslik': 'identity test', 'proje': 'Same Name', 'sorumlu': 'user'})
        paths = list((self.vault / 'tasks').glob('identity-test-*.md'))
        self.assertEqual(len(paths), 1)
        metadata = json.loads(paths[0].read_text().split('---')[1])
        self.assertEqual(metadata['project'], 'Same Name')
        self.assertNotIn('project_id', metadata)

    def test_task_create_and_status_change_use_the_core_task_commands(self):
        cookie, csrf = self.login()
        headers = self.write_headers(cookie, csrf)
        response, body = self.request('POST', '/api/gorev', headers, {
            'baslik': 'Şifre değil, İstanbul planı', 'sorumlu': 'ben', 'proje': 'deneme',
            'aciklama': unicodedata.normalize('NFD', 'Müşteri ziyareti için Çarşamba'), 'durum': 'active'})
        self.assertEqual(response.status, 200, body)
        task = json.loads(body)['gorev']
        self.assertRegex(task['id'], r'^web-\d{8}-[0-9a-f]{6}$')
        self.assertRegex(task['kaynak'], r'^tasks/sifre-degil-istanbul-plani-[0-9a-f]{6}\.md$')
        text = (self.vault / task['kaynak']).read_text(encoding='utf-8')
        self.assertIn('"kind": "task"', text)
        self.assertIn('"owner": "ben"', text)
        self.assertIn('"revision": 1', text)
        self.assertIn('Şifre değil, İstanbul planı', text)
        self.assertIn('Müşteri ziyareti için Çarşamba', text)  # NFC, Turkish letters kept
        store = self.core.store()
        row = self.core._row(store, task['id'])
        self.assertEqual((row['kind'], row['revision'], row['status']), ('task', 1, 'active'))
        self.assertEqual(row['source_sha256'], hashlib.sha256((self.vault / task['kaynak']).read_bytes()).hexdigest())
        response, body = self.request('POST', '/api/gorev/durum', headers,
                                      {'id': task['id'], 'revizyon': 1, 'durum': 'done'})
        self.assertEqual(response.status, 200, body)
        self.assertEqual(self.core._row(self.core.store(), task['id'])['revision'], 2)
        response, body = self.request('POST', '/api/gorev/durum', headers,
                                      {'id': task['id'], 'revizyon': 1, 'durum': 'active'})
        self.assertEqual(response.status, 409, body)
        for bad in ({'baslik': '', 'sorumlu': 'ben'}, {'baslik': 'x', 'sorumlu': ''},
                    {'baslik': 'x', 'sorumlu': 'ben', 'durum': 'bitti'}, {'baslik': 'x', 'sorumlu': 'ben', 'aciklama': '---\nid: y'},
                    {'baslik': ['x'], 'sorumlu': 'ben'}):
            response, _ = self.request('POST', '/api/gorev', headers, bad)
            self.assertEqual(response.status, 400, bad)
        self.assertFalse(list((self.state / 'web').glob('istek-*')))  # request files never linger

    def test_hand_written_task_statuses_reach_the_board_as_the_core_reads_them(self):
        # task-create always writes a canonical status; a task file written by hand or by another tool
        # may use any case, the Turkish `durum` alias, or a word the board has no column for.
        for name, fields in (('buyuk-harf', {'status': 'Active'}), ('turkce', {'durum': 'blocked'}),
                             ('bilinmeyen', {'status': 'todo'}), ('kapali', {'status': 'Done'}),
                             ('arsiv', {'durum': 'Arşivlendi'})):
            meta = dict({'id': 'el-' + name, 'kind': 'task', 'title': 'El ' + name, 'revision': 1}, **fields)
            self.write(f'tasks/el-{name}.md', '---\n' + json.dumps(meta) + '\n---\nElle yazılmış görev.\n')
        self.core.run('sync')
        cookie, csrf = self.login()
        status, data = self.get_json('/api/gorevler', cookie)
        self.assertEqual(status, 200)
        durum = {g['id']: g['durum'] for g in data['gorevler']}
        self.assertEqual([durum[i] for i in ('el-buyuk-harf', 'el-turkce', 'el-bilinmeyen', 'el-kapali', 'acik-gorev')],
                         ['active', 'blocked', 'todo', 'done', 'active'])
        acik = {g['id'] for g in data['gorevler'] if g.get('acik')}
        self.assertEqual(acik, {'el-buyuk-harf', 'el-turkce', 'el-bilinmeyen', 'acik-gorev'})  # todo: open, as triage
        # Open tasks come before closed ones, so the MAX_TASKS cut drops a closed task first.
        order = [g['id'] for g in data['gorevler']]
        self.assertLess(order.index('el-bilinmeyen'), order.index('el-kapali'))
        self.assertLess(order.index('el-bilinmeyen'), order.index('el-arsiv'))
        # The board can move a task that only had the alias into a column of its own.
        response, body = self.request('POST', '/api/gorev/durum', self.write_headers(cookie, csrf),
                                      {'id': 'el-turkce', 'revizyon': 1, 'durum': 'active'})
        self.assertEqual(response.status, 200, body)
        self.assertEqual(json.loads(body)['gorev']['durum'], 'active')

    def test_the_status_of_a_task_file_without_id_or_revision_can_change_here(self):
        for name, fields in (('hicbiri', ''), ('yalniz-id', 'id: el-id\n'), ('yalniz-revision', 'revision: 1\n')):
            self.write(f'tasks/{name}.md', f'---\n{fields}kind: task\ntitle: {name}\nstatus: active\n---\nKira.\n')
        self.core.run('sync')
        cookie, csrf = self.login()
        headers = self.write_headers(cookie, csrf)
        tasks = {g['kaynak']: g for g in self.get_json('/api/gorevler', cookie)[1]['gorevler']}
        for name in ('hicbiri', 'yalniz-id', 'yalniz-revision'):
            with self.subTest(name=name):
                source = f'tasks/{name}.md'
                response, body = self.request('POST', '/api/gorev/durum', headers, {
                    'id': tasks[source]['id'], 'revizyon': tasks[source]['revizyon'], 'durum': 'done'})
                self.assertEqual((response.status, json.loads(body)['gorev']['durum']), (200, 'done'), body)
                self.assertRegex((self.vault / source).read_text(encoding='utf-8'), r'(?s)done.*Kira\.')
        # A real conflict keeps the core's own message.
        response, body = self.request('POST', '/api/gorev/durum', headers, {'id': 'acik-gorev', 'revizyon': 7, 'durum': 'done'})
        self.assertEqual((response.status, json.loads(body)['mesaj']), (
            409, 'revision conflict: the current revision is 1. Reread the task, then use the current revision as '
                 'expected_revision'))

    def test_a_write_from_the_page_is_not_the_launching_agent_sessions_edit(self):
        # Started from a Claude Code Bash tool, the server inherits that session's id (#212).
        cookie, csrf = self.login()
        with patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': 'ajan-oturumu-1'}):
            response, body = self.request('POST', '/api/gorev', self.write_headers(cookie, csrf),
                                          {'baslik': 'Sayfadan görev', 'sorumlu': 'ben'})
            self.assertEqual(response.status, 200, body)
            self.assertEqual(os.environ.get('CLAUDE_CODE_SESSION_ID'), 'ajan-oturumu-1')
        self.assertEqual(list((self.state / 'receipt-reminders').glob('*.edited')), [])
        # The CLI itself still marks the session it runs for.
        with patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': 'ajan-oturumu-1'}):
            self.assertEqual(CLI.main(['--vault', str(self.vault), '--state', str(self.state), 'task-create',
                                       '--file', str(self.request_file())], return_result=True)[1], 0)
        self.assertEqual(len(list((self.state / 'receipt-reminders').glob('*.edited'))), 1)

    def test_a_write_from_the_page_is_not_the_launching_pi_sessions_edit(self):
        # Pi's shell tool exports PI_SESSION_ID, which the CLI also marks (#212 with Pi, PR #385).
        cookie, csrf = self.login()
        with patch.dict(os.environ, {'PI_SESSION_ID': 'pi-oturumu-1'}):
            os.environ.pop('CLAUDE_CODE_SESSION_ID', None)
            os.environ.pop('ANTIGRAVITY_CONVERSATION_ID', None)
            response, body = self.request('POST', '/api/gorev', self.write_headers(cookie, csrf),
                                          {'baslik': 'Sayfadan Pi görevi', 'sorumlu': 'ben'})
            self.assertEqual(response.status, 200, body)
            self.assertEqual(os.environ.get('PI_SESSION_ID'), 'pi-oturumu-1')
        self.assertEqual(list((self.state / 'receipt-reminders').glob('*.edited')), [])
        with patch.dict(os.environ, {'PI_SESSION_ID': 'pi-oturumu-1'}):
            os.environ.pop('CLAUDE_CODE_SESSION_ID', None)
            os.environ.pop('ANTIGRAVITY_CONVERSATION_ID', None)
            self.assertEqual(CLI.main(['--vault', str(self.vault), '--state', str(self.state), 'task-create',
                                       '--file', str(self.request_file())], return_result=True)[1], 0)
        self.assertEqual(len(list((self.state / 'receipt-reminders').glob('*.edited'))), 1)

    def test_a_write_from_the_page_is_not_the_launching_antigravity_sessions_edit(self):
        # Antigravity's shell tool exports ANTIGRAVITY_CONVERSATION_ID; web writes must scrub it.
        cookie, csrf = self.login()
        seen = []
        original_main = self.core.cli.main
        def observe_env(*args, **kwargs):
            seen.append(os.environ.get('ANTIGRAVITY_CONVERSATION_ID'))
            return original_main(*args, **kwargs)
        with patch.object(self.core.cli, 'main', side_effect=observe_env), \
                patch.dict(os.environ, {'ANTIGRAVITY_CONVERSATION_ID': 'ag-oturumu-1'}):
            os.environ.pop('CLAUDE_CODE_SESSION_ID', None)
            os.environ.pop('PI_SESSION_ID', None)
            response, body = self.request('POST', '/api/gorev', self.write_headers(cookie, csrf),
                                          {'baslik': 'Sayfadan Antigravity görevi', 'sorumlu': 'ben'})
            self.assertEqual(response.status, 200, body)
            self.assertEqual(os.environ.get('ANTIGRAVITY_CONVERSATION_ID'), 'ag-oturumu-1')
        self.assertEqual(seen, [None])
        self.assertEqual(list((self.state / 'receipt-reminders').glob('*.edited')), [])
        self.assertEqual(list((self.state / 'receipt-reminders').glob('*.cli')), [])
        with patch.dict(os.environ, {'ANTIGRAVITY_CONVERSATION_ID': 'ag-oturumu-1'}):
            os.environ.pop('CLAUDE_CODE_SESSION_ID', None)
            os.environ.pop('PI_SESSION_ID', None)
            self.assertEqual(CLI.main(['--vault', str(self.vault), '--state', str(self.state), 'task-create',
                                       '--file', str(self.request_file())], return_result=True)[1], 0)
        self.assertEqual(len(list((self.state / 'receipt-reminders').glob('*.edited'))), 1)
        self.assertEqual(len(list((self.state / 'receipt-reminders').glob('*.cli'))), 1)

    def test_a_write_from_the_page_is_not_the_launching_opencode_sessions_write(self):
        # OpenCode's shell tool exports OPENCODE_SESSION_ID, which the CLI logs as that session's write.
        cookie, csrf = self.login()
        seen = []
        original_main = self.core.cli.main
        def observe_env(*args, **kwargs):
            seen.append(os.environ.get('OPENCODE_SESSION_ID'))
            return original_main(*args, **kwargs)
        with patch.object(self.core.cli, 'main', side_effect=observe_env), \
                patch.dict(os.environ, {'OPENCODE_SESSION_ID': 'ses_web'}):
            for name in ('CLAUDE_CODE_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'PI_SESSION_ID',
                         'CODEX_THREAD_ID'):
                os.environ.pop(name, None)
            response, body = self.request('POST', '/api/gorev', self.write_headers(cookie, csrf),
                                          {'baslik': 'Sayfadan OpenCode görevi', 'sorumlu': 'ben'})
            self.assertEqual(response.status, 200, body)
            self.assertEqual(os.environ.get('OPENCODE_SESSION_ID'), 'ses_web')
        self.assertEqual(seen, [None])
        self.assertFalse((self.state / 'writes.sqlite3').exists())

    def test_a_write_from_the_page_is_not_the_launching_codex_sessions_write(self):
        # Codex's shell tool exports CODEX_THREAD_ID, which the CLI logs as that session's write.
        cookie, csrf = self.login()
        seen = []
        original_main = self.core.cli.main
        def observe_env(*args, **kwargs):
            seen.append(os.environ.get('CODEX_THREAD_ID'))
            return original_main(*args, **kwargs)
        with patch.object(self.core.cli, 'main', side_effect=observe_env), \
                patch.dict(os.environ, {'CODEX_THREAD_ID': 'codex-oturumu-1'}):
            for name in ('CLAUDE_CODE_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'PI_SESSION_ID',
                         'OPENCODE_SESSION_ID'):
                os.environ.pop(name, None)
            response, body = self.request('POST', '/api/gorev', self.write_headers(cookie, csrf),
                                          {'baslik': 'Sayfadan Codex görevi', 'sorumlu': 'ben'})
            self.assertEqual(response.status, 200, body)
            self.assertEqual(os.environ.get('CODEX_THREAD_ID'), 'codex-oturumu-1')
        self.assertEqual(seen, [None])
        self.assertFalse((self.state / 'writes.sqlite3').exists())

    def request_file(self):
        path = self.state / 'cli-istek.json'
        path.write_text(json.dumps({'source': 'tasks/cli-gorev.md', 'text': 'CLI görevi.',
                                    'metadata': {'id': 'cli-gorev', 'title': 'CLI görevi', 'status': 'inbox',
                                                 'owner': 'ben'}}), encoding='utf-8')
        return path

    def test_sync_and_compact_are_the_cli_commands(self):
        cookie, csrf = self.login()
        headers = self.write_headers(cookie, csrf)
        response, body = self.request('POST', '/api/esitle', headers, {})
        self.assertEqual((response.status, json.loads(body)['durum']), (200, 'succeeded'))
        response, body = self.request('POST', '/api/hafiza/sikistir', headers, {})
        self.assertEqual(response.status, 200, body)
        status, memory = self.get_json('/api/hafiza', cookie)
        self.assertEqual(status, 200)


class WebRuntimeChangeTest(WebFixture):
    def test_an_update_or_rollback_under_a_running_server_stops_it_before_any_write(self):
        cookie, csrf = self.login()
        self.assertEqual(self.get_json('/api/gorevler', cookie)[0], 200)
        tasks = sorted(path.name for path in (self.vault / 'tasks').iterdir())
        # `beyin.py update` and `beyin.py rollback` both rewrite the version stamp.
        (self.vault / '.beyin-version').write_text('9.9.9\n', encoding='utf-8')
        response, body = self.request('POST', '/api/gorev', self.write_headers(cookie, csrf),
                                      {'baslik': 'Sürüm değişince', 'sorumlu': 'ben'})
        self.assertEqual(response.status, 409, body)
        self.assertIn('beyin.py web ac', json.loads(body)['mesaj'])
        self.assertEqual(sorted(path.name for path in (self.vault / 'tasks').iterdir()), tasks)
        self.thread.join(timeout=10)
        self.assertFalse(self.thread.is_alive())  # the server shut itself down

    def test_unfinished_update_stops_reads_before_version_stamp_changes(self):
        cookie, _ = self.login()
        (self.state / 'update-journal.json').write_text('{}', encoding='utf-8')
        status, data = self.get_json('/api/gorevler', cookie)
        self.assertEqual(status, 409)
        self.assertIn('beyin.py recover', data['mesaj'])
        self.thread.join(timeout=10)
        self.assertFalse(self.thread.is_alive())

    def test_reads_stop_too_and_an_unchanged_stamp_keeps_serving(self):
        (self.vault / '.beyin-version').write_text('', encoding='utf-8')  # empty reads as no version
        cookie, _ = self.login()
        self.assertEqual(self.get_json('/api/gorevler', cookie)[0], 200)
        (self.vault / '.beyin-version').write_text('3.12.0\n', encoding='utf-8')
        status, data = self.get_json('/api/gorevler', cookie)
        self.assertEqual(status, 409, data)
        self.thread.join(timeout=10)
        self.assertFalse(self.thread.is_alive())


class WebReadOnlyTest(WebFixture):
    read_only = True

    def test_read_only_mode_refuses_every_write_and_keeps_reads(self):
        cookie, csrf = self.login()
        headers = self.write_headers(cookie, csrf)
        before = self.task_files()
        for path, body in (('/api/gorev', {'baslik': 'x', 'sorumlu': 'ben'}),
                           ('/api/gorev/durum', {'id': 'acik-gorev', 'revizyon': 1, 'durum': 'done'}),
                           ('/api/esitle', {}), ('/api/hafiza/sikistir', {})):
            response, _ = self.request('POST', path, headers, body)
            self.assertEqual(response.status, 403, path)
        self.assertEqual(self.task_files(), before)
        status, tasks = self.get_json('/api/gorevler', cookie)
        self.assertEqual((status, [t['id'] for t in tasks['gorevler']]), (200, ['acik-gorev']))
        response, page = self.request('GET', '/', {'Cookie': cookie})
        self.assertIn(b'name="beyin-salt-okunur" content="1"', page)


class WebAssetTest(unittest.TestCase):
    def test_page_script_and_style_load_nothing_from_the_network(self):
        assets = ui.index_page('csrf', False) + ui.unlock_page(True) + ui.APP_JS + ui.APP_CSS
        self.assertNotRegex(assets, r'(?i)https?://|//[a-z0-9.-]+\.[a-z]{2,}/|@import|url\(')
        self.assertNotIn('innerHTML', ui.APP_JS)
        self.assertNotIn('insertAdjacentHTML', ui.APP_JS)
        self.assertNotRegex(ui.APP_JS, r'\beval\(|new Function|document\.write')
        for page in (ui.index_page('csrf', False), ui.unlock_page(False)):
            self.assertNotRegex(page, r'<script>|<style|\sstyle=|\son[a-z]+=')  # CSP has no unsafe-inline

    def test_the_lock_page_does_not_promise_a_printed_token(self):
        page = ui.unlock_page(True)
        self.assertIn('beyin.py web ac', page)
        self.assertNotIn('yazdırdığı', page)  # the terminal hides it on purpose

    def test_csrf_value_is_escaped_into_the_page(self):
        self.assertIn('content="a&quot;b"', ui.index_page('a"b', False))

    @unittest.skipUnless(shutil.which('node'), 'Node.js is only needed for this browser-side test')
    def test_receipt_row_does_not_call_a_missing_source_private(self):
        row = re.search(r'  function makbuzSatiri.*?\n  }\n', ui.APP_JS, re.S).group(0)
        script = ("""
            const zaman = v => v;
            const el = (tag, props, ...kids) => ({ text: (props || {}).text || '', kids: kids.filter(Boolean),
              append(k) { this.kids.push(k); } });
            const all = n => [n.text, ...n.kids.flatMap(all)].filter(Boolean);
        """ + row + """
            const cases = [{ missing: 1, private: 0 }, { private: 2, missing: 0 }, { private: 1, missing: 1 }, {}];
            console.log(JSON.stringify(cases.map(g => all(makbuzSatiri({ ozet_gizli: true, kaynaklar: [], gizlenen: g })))));
        """)
        completed = subprocess.run(['node', '-'], input=script, encoding='utf-8', capture_output=True, timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        private = 'Özet gizli bir kaynağa bağlı; gösterilmiyor.'
        self.assertEqual(json.loads(completed.stdout), [
            ['1 kaynak dosyası bulunamıyor', 'Özet artık bulunamayan bir kaynağa bağlı; gösterilmiyor.'],
            ['2 gizli kaynak gösterilmiyor', private],
            ['1 gizli kaynak gösterilmiyor', '1 kaynak dosyası bulunamıyor', private],
            [private],
        ])

    def test_turkish_interface_text(self):
        page = ui.index_page('x', False)
        for text in ('Görevler', 'Hafıza', 'Eşitle', 'Sunucuyu kapat', 'Başlık', 'Açıklama', 'Sıkıştır', 'Önizleme'):
            self.assertIn(text, page)
        for text in ("'İptal'", "'Engellendi'", "'Bekliyor'", 'Görev oluşturuldu'):
            self.assertIn(text, ui.APP_JS)
        self.assertNotRegex(page + ui.APP_JS, '[–—â]')
        # Every status `beyin.py doctor` and `beyin.py sync` report has a Turkish label.
        doctor = re.search(r'const DOKTOR = \{(.*?)\};', ui.APP_JS, re.S).group(1)
        self.assertEqual(sorted(re.findall(r'(\w+): \[', doctor)),
                         ['needs_attention', 'never_seen', 'observed_metadata', 'pending'])
        self.assertIn("observed_metadata: ['Sağlıklı', 'iyi']", doctor)
        sync = re.search(r'const ESITLEME = \{(.*?)\};', ui.APP_JS, re.S).group(1)
        self.assertEqual(sorted(re.findall(r'(\w+): ', sync)), ['conflict', 'degraded', 'succeeded'])

    def test_hidden_elements_stay_hidden_whatever_their_display_rule(self):
        # The new-task form is hidden in read-only mode, and `form.form` sets its own display.
        self.assertIn('form.form { display: grid;', ui.APP_CSS)
        self.assertIn("$('yeni-gorev').hidden = SALT_OKUNUR;", ui.APP_JS)
        self.assertIn('[hidden] { display: none !important; }', ui.APP_CSS)

    def test_compact_header_keeps_vault_and_write_mode_visible(self):
        # With two vaults side by side, these are the only labels identifying each window.
        for selectors in re.findall(r'([^{}]+)\{[^{}]*\bdisplay:\s*none\b', ui.APP_CSS):
            self.assertNotRegex(selectors, r'#kasa-adi\b|#mod-rozeti\b|\.yan\b[^,]*\.(?:marka|rozet)\b')

    @unittest.skipUnless(shutil.which('node'), 'Node.js is only needed for this browser-side test')
    def test_a_date_without_a_time_is_shown_as_that_day(self):
        function = re.search(r'  function zaman\(value\).*?\n  }\n', ui.APP_JS, re.S).group(0)
        values = ['2026-12-24', '2026-12-24T12:30:00+00:00', 'bir ara', '']
        for zone, clock in (('Europe/Istanbul', '15:30'), ('America/New_York', '07:30')):
            with self.subTest(zone=zone):
                # Set inside the script: Windows shells do not all pass TZ through to Node.
                script = (f'process.env.TZ = {zone!r};\n' + function
                          + f'console.log(JSON.stringify({json.dumps(values)}.map(zaman)));')
                completed = subprocess.run(['node', '-'], input=script, encoding='utf-8', capture_output=True, timeout=60)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(json.loads(completed.stdout), ['24 Ara 2026', f'24 Ara 2026 {clock}', 'bir ara', ''])


class WebLifecycleTest(unittest.TestCase):
    def setUp(self):
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        temp = ScratchDirectory()
        self.addCleanup(temp.cleanup)
        self.vault = Path(temp.name) / 'vault'
        self.state = Path(temp.name) / 'state'
        self.vault.mkdir()

    def call(self, *argv):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = web.main(['--json', *argv], vault=self.vault, state=self.state, cli=CLI)
        return code, [json.loads(line) for line in output.getvalue().splitlines() if line.strip()]

    def test_start_status_stop_and_stale_record(self):
        self.assertEqual(self.call('durum'), (0, [{'durum': 'calismiyor', 'eski_kayit': False}]))
        output = io.StringIO()
        with patch.object(web.webbrowser, 'open') as opened, patch('sys.stdout', output):
            thread = threading.Thread(target=web.main, args=(['--json', 'ac', '--no-browser'],),
                                      kwargs={'vault': self.vault, 'state': self.state, 'cli': CLI}, daemon=True)
            thread.start()
            deadline = time.monotonic() + 30
            while thread.is_alive() and web.read_running(self.state) is None and time.monotonic() < deadline:
                time.sleep(0.05)
            running = web.read_running(self.state)
            self.assertIsNotNone(running)
            self.assertEqual(web.server_state(running), 'running')
            reopened = web.launch_url(running)
            self.assertNotIn(running['token'], reopened)
            self.assertTrue(reopened.startswith(f"http://127.0.0.1:{running['port']}/?token="))
            if os.name != 'nt':
                self.assertEqual((self.state / 'web' / web.RUNNING).stat().st_mode & 0o777, 0o600)
            self.assertEqual(web.status(self.state)['durum'], 'calisiyor')
            self.assertNotIn('token', json.dumps(web.status(self.state)))
            self.assertEqual(web.stop(self.state)['durum'], 'durduruldu')
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
            opened.assert_not_called()
        started = json.loads(output.getvalue().splitlines()[0])
        self.assertEqual(started['durum'], 'basladi')
        self.assertTrue(started['adres'].startswith('http://127.0.0.1:'))
        self.assertIsNone(web.read_running(self.state))
        # A record left by a killed server is stale: status says so, stop clears it.
        (self.state / 'web').mkdir(parents=True, exist_ok=True)
        (self.state / 'web' / web.RUNNING).write_text(json.dumps({'port': 1, 'token': 'x'}), encoding='utf-8')
        self.assertEqual(web.status(self.state), {'durum': 'calismiyor', 'eski_kayit': True})
        self.assertEqual(web.stop(self.state), {'durum': 'calismiyor', 'eski_kayit_temizlendi': True})
        self.assertIsNone(web.read_running(self.state))

    def test_a_busy_server_is_not_read_as_dead(self):
        with patch.object(web, '_request', return_value=(503, b'')), patch.object(web, '_owner_alive', return_value=True):
            self.assertEqual(web.server_state({'pid': 1, 'token': 'test'}), 'busy')
        with patch.object(web, '_request', side_effect=TimeoutError), patch.object(web, '_owner_alive', return_value=True):
            self.assertEqual(web.server_state({'pid': 1}), 'busy')

    def test_stop_keeps_the_record_while_a_server_turns_busy_during_shutdown(self):
        output = io.StringIO()
        with patch.object(web.webbrowser, 'open'), patch('sys.stdout', output):
            serving = threading.Thread(target=web.main, args=(['--json', 'ac', '--no-browser'],),
                                       kwargs={'vault': self.vault, 'state': self.state, 'cli': CLI}, daemon=True)
            serving.start()
            deadline = time.monotonic() + 30
            while serving.is_alive() and web.read_running(self.state) is None and time.monotonic() < deadline:
                time.sleep(0.05)
        running = web.read_running(self.state)
        self.assertEqual(web.server_state(running), 'running')
        done, held, working = threading.Event(), [], threading.Event()
        serve_get = web.Handler.do_GET

        def long_get(handler):
            if handler.path == '/uzun-is':
                working.set()
                done.wait(30)
            return serve_get(handler)
        get_patch = patch.object(web.Handler, 'do_GET', long_get)
        get_patch.start()
        self.addCleanup(get_patch.stop)
        self.addCleanup(done.set)
        stop_handled, stop_asked = threading.Event(), threading.Event()
        serve_post, serve_stop_soon = web.Handler.do_POST, web.WebServer.stop_soon

        def noted_post(handler):
            try:
                return serve_post(handler)
            finally:
                if handler.path.split('?')[0] == '/api/kapat':
                    stop_handled.set()

        def noted_stop_soon(server):
            stop_asked.set()
            return serve_stop_soon(server)
        for target, name, replacement in ((web.Handler, 'do_POST', noted_post),
                                          (web.WebServer, 'stop_soon', noted_stop_soon)):
            noted = patch.object(target, name, replacement)
            noted.start()
            self.addCleanup(noted.stop)

        def trickle():
            # A request whose work runs long: the server stays inside one request. (A client that
            # only drips its request line no longer holds the server; v3_web_slow_client_test.)
            held.append(socket.create_connection(('127.0.0.1', running['port'])))
            held[0].sendall(f"GET /uzun-is HTTP/1.1\r\nHost: 127.0.0.1:{running['port']}\r\n\r\n".encode())
            working.wait(10)
        original = web.server_state

        def answer_then_turn_busy(record):
            # The first probe answers; a long request starts before the stop request arrives.
            result = original(record)
            if not held:
                threading.Thread(target=trickle, daemon=True).start()
                while not held:
                    time.sleep(0.01)
                working.wait(10)
                time.sleep(0.2)
            return result
        try:
            with patch.object(web, 'server_state', answer_then_turn_busy):
                stopped = web.stop(self.state)
            self.assertNotEqual(stopped['durum'], 'durduruldu')
            self.assertEqual(web.read_running(self.state), running)
        finally:
            done.set()
            if held:
                held[0].close()
        # The stop request that timed out was read in full and waits its turn, so it runs once the
        # long request ends. Let it settle first: a second stop while the server closes would probe
        # a half-closed server and could read it as busy or already gone.
        self.assertTrue(stop_handled.wait(15), 'the stop request that timed out never reached the server')
        if not stop_asked.is_set():
            # Its answer could not be written, so the server stays up; the kept record lets a
            # later stop find and stop it.
            self.assertEqual(web.stop(self.state)['durum'], 'durduruldu')
        serving.join(timeout=20)
        self.assertFalse(serving.is_alive())
        self.assertIsNone(web.read_running(self.state))

    def test_a_dead_owner_record_on_a_port_that_never_answers_is_stale(self):
        # After a crash another program can take the port, accept and never answer HTTP.
        child = subprocess.run([sys.executable, '-c', 'import os; print(os.getpid())'], capture_output=True,
                               text=True, check=True)
        with contextlib.closing(socket.socket()) as squatter:
            squatter.bind(('127.0.0.1', 0))
            squatter.listen(8)
            (self.state / 'web').mkdir(parents=True)
            record = {'schema': 1, 'port': squatter.getsockname()[1], 'pid': int(child.stdout), 'token': 'x',
                      'read_only': False, 'started_at': 1}
            (self.state / 'web' / web.RUNNING).write_text(json.dumps(record), encoding='utf-8')
            self.assertEqual(web.status(self.state), {'durum': 'calismiyor', 'eski_kayit': True})
            self.assertEqual(web.stop(self.state), {'durum': 'calismiyor', 'eski_kayit_temizlendi': True})
        self.assertIsNone(web.read_running(self.state))

    def test_read_only_request_never_opens_a_running_write_enabled_server(self):
        output = io.StringIO()
        with patch.object(web.webbrowser, 'open'), patch('sys.stdout', output):
            serving = threading.Thread(target=web.main, args=(['--json', 'ac', '--no-browser'],),
                                       kwargs={'vault': self.vault, 'state': self.state, 'cli': CLI}, daemon=True)
            serving.start()
            self.addCleanup(serving.join, 10)  # runs after tearDown has stopped the server
            deadline = time.monotonic() + 30
            # The running record appears before the server prints its first JSON line.
            # Keep stdout here until that line is complete, or self.call can capture both replies.
            while (serving.is_alive() and time.monotonic() < deadline
                   and (web.read_running(self.state) is None or not output.getvalue().endswith('\n'))):
                time.sleep(0.05)
            self.assertTrue(output.getvalue().endswith('\n'), 'server did not finish its startup message')
        running = web.read_running(self.state)
        self.assertFalse(running['read_only'])
        with patch.object(web.webbrowser, 'open') as opened:
            code, lines = self.call('ac', '--read-only')
        opened.assert_not_called()
        self.assertEqual(code, 1)
        self.assertEqual([line['durum'] for line in lines], ['hata'])
        self.assertNotIn('adres', lines[0])
        self.assertEqual(web.read_running(self.state), running)
        # The refusal issued no new launch link: the first one still opens the page once.
        first = json.loads(output.getvalue().splitlines()[0])['adres']
        connection = http.client.HTTPConnection('127.0.0.1', running['port'], timeout=5)
        try:
            connection.request('GET', first[first.index('/?token='):])
            self.assertEqual(connection.getresponse().status, 303)
        finally:
            connection.close()
        # The same mode still reopens the running server.
        code, lines = self.call('ac', '--no-browser')
        self.assertEqual((code, lines[0]['durum'], lines[0]['salt_okunur']), (0, 'zaten_calisiyor', False))

    def test_rejects_bad_port_and_state_inside_vault(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            web.main(['ac', '--port', '80'], vault=self.vault, state=self.state, cli=CLI)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = web.main(['--json', 'ac', '--no-browser'], vault=self.vault, state=self.vault / 'state', cli=CLI)
        self.assertEqual((code, json.loads(output.getvalue())['durum']), (1, 'hata'))
        self.assertFalse((self.vault / 'state').exists())

    def test_a_legacy_windows_code_page_never_fails_the_command(self):
        # A piped or redirected Windows stdout writes cp1252 (no ı or ş); agent shells always pipe.
        def legacy(*argv, newline=None):
            buffer = io.BytesIO()
            stream = io.TextIOWrapper(buffer, encoding='cp1252', errors='strict', newline=newline)
            with patch('sys.stdout', stream):
                try:
                    code = web.main(list(argv), vault=self.vault, state=self.state, cli=CLI)
                except SystemExit as exc:
                    code = exc.code
                stream.flush()
            return code, buffer.getvalue()

        # Check the native default plus both line endings on every platform. Encoding
        # fallback must preserve the stream's newline policy, not force POSIX bytes.
        for newline in (None, '\n', '\r\n'):
            with self.subTest(newline=newline):
                code, output = legacy('durum', newline=newline)
                self.assertEqual((code, output.decode('cp1252')),
                                 (0, 'Web görünümü çal??m?yor.' + (newline or os.linesep)))
        code, output = legacy('--help')
        self.assertEqual(code, 0)
        self.assertIn('?ste?e ba?l? yerel web görünümü', output.decode('cp1252'))
        # A Turkish error in JSON mode stays ASCII, so it decodes the same under any code page.
        with contextlib.closing(socket.socket()) as taken:
            taken.bind(('127.0.0.1', 0))
            taken.listen(1)
            port = taken.getsockname()[1]
            code, output = legacy('--json', 'ac', '--no-browser', '--port', str(port))
        self.assertEqual(code, 1)
        self.assertTrue(output.isascii())
        self.assertEqual(json.loads(output), {'durum': 'hata', 'mesaj': f'Port kullanılamıyor: {port}'})
        self.assertIsNone(web.read_running(self.state))

    def test_a_start_that_cannot_announce_itself_leaves_no_listener_or_record(self):
        class ClosedPipe(io.TextIOBase):
            def write(self, text):
                raise BrokenPipeError(32, 'Broken pipe')

        bound, original = [], web.bind

        def capture(*args, **kwargs):
            bound.append(original(*args, **kwargs))
            return bound[-1]

        with patch.object(web, 'bind', capture), patch('sys.stdout', ClosedPipe()), \
                patch.object(web.webbrowser, 'open') as opened:
            with self.assertRaises(BrokenPipeError):
                web.main(['ac', '--no-browser'], vault=self.vault, state=self.state, cli=CLI)
        opened.assert_not_called()
        self.assertEqual(len(bound), 1)
        self.assertEqual(bound[0].socket.fileno(), -1)  # the port is released
        self.assertIsNone(web.read_running(self.state))
        self.assertEqual(web.status(self.state), {'durum': 'calismiyor', 'eski_kayit': False})

    def tearDown(self):
        running = web.read_running(self.state)
        if running:
            web.stop(self.state)


class WebInstalledEntryTest(unittest.TestCase):
    def test_standalone_web_status_follows_a_bom_runtime_pin(self):
        with ScratchDirectory(prefix='v3-web-pin-') as tmp:
            root = Path(tmp)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            running = state / 'web' / web.RUNNING
            running.parent.mkdir(parents=True)
            running.write_text(json.dumps({'port': 1, 'token': 'synthetic'}), encoding='utf-8')
            pin = vault / '.beyin-runtime.json'
            config = json.dumps({'state': str(state)})
            command = [sys.executable, str(SCRIPTS / 'beyin_v3_web.py'), '--vault', str(vault), '--json', 'durum']
            env = isolated_env(root / 'home')
            for encoding in ('utf-8', 'utf-8-sig'):
                with self.subTest(encoding=encoding):
                    pin.write_text(config, encoding=encoding)
                    result = subprocess.run(command, cwd=vault, env=env, capture_output=True, timeout=25)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout), {'durum': 'calismiyor', 'eski_kayit': True})
                    self.assertTrue(running.is_file())

    def test_installed_entry_runs_web_and_install_never_starts_or_wires_it(self):
        with ScratchDirectory() as temp:
            root = Path(temp)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            env = isolated_env(root / 'home')
            env['BEYIN_UPDATES_OFF'] = '1'
            result = install(vault, state, env)
            self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))
            for name in ('beyin_v3_web.py', 'beyin_v3_web_ui.py'):
                self.assertEqual((vault / '.claude/scripts' / name).read_bytes(), (SCRIPTS / name).read_bytes())
            self.assertFalse((state / 'web').exists())  # install started nothing
            for hooks in ('.claude/settings.local.json', '.codex/hooks.json', '.kiro/hooks/beyin-v3.json'):
                self.assertNotIn('beyin_v3_web', (vault / hooks).read_text(encoding='utf-8'))
            for launcher in vault.iterdir():
                if launcher.is_file() and launcher.suffix in ('.command', '.cmd', '.bat', '.sh', '.desktop', '.lnk'):
                    self.assertNotIn(b' web', launcher.read_bytes())
            run = subprocess.run([sys.executable, str(vault / 'beyin.py'), 'web', 'durum', '--json'], cwd=vault,
                                 env=env, capture_output=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr.decode('utf-8', 'replace'))
            self.assertEqual(json.loads(run.stdout), {'durum': 'calismiyor', 'eski_kayit': False})

    def test_installed_web_commands_work_through_a_legacy_code_page_pipe(self):
        # A piped stdout is cp1252 on an English Windows, which has no ı or ş: the entry writes UTF-8 there.
        with ScratchDirectory() as temp:
            root = Path(temp)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            env = isolated_env(root / 'home')
            env['BEYIN_UPDATES_OFF'] = '1'
            result = install(vault, state, env)
            self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))
            env['PYTHONIOENCODING'] = 'cp1252'
            command = [sys.executable, str(vault / 'beyin.py'), 'web']

            def run(*argv):
                done = subprocess.run(command + list(argv), cwd=vault, env=env, capture_output=True, timeout=60)
                return done.returncode, done.stdout.decode('utf-8'), done.stderr.decode('utf-8')

            self.assertEqual(run('durum')[:2], (0, 'Web görünümü çalışmıyor.' + os.linesep))
            server = subprocess.Popen(command + ['ac', '--no-browser'], cwd=vault, env=env,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.addCleanup(lambda: server.poll() is None and server.kill())
            deadline = time.monotonic() + 30
            while not (web.read_running(state) and web.server_state(web.read_running(state)) == 'running'):
                if server.poll() is not None:
                    self.fail(server.communicate()[1].decode('utf-8', 'replace'))
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.1)
            code, output, error = run('durum')
            self.assertEqual(code, 0, error)
            self.assertTrue(output.startswith('Web görünümü çalışıyor: http://127.0.0.1:'), output)
            # Explicit JSON is the opt-in manual bootstrap. It must remain usable and one-use.
            code, manual, error = run('ac', '--no-browser', '--json')
            self.assertEqual(code, 0, error)
            from urllib.parse import urlsplit
            address = urlsplit(json.loads(manual)['adres'])
            for expected in (303, 401):
                connection = http.client.HTTPConnection(address.hostname, address.port, timeout=5)
                try:
                    connection.request('GET', address.path + '?' + address.query)
                    response = connection.getresponse()
                    self.assertEqual(response.status, expected)
                    response.read()
                finally:
                    connection.close()
            code, manual_help, error = run('ac', '--no-browser')
            self.assertEqual(code, 0, error)
            self.assertIn('beyin.py web ac --no-browser --json', manual_help)
            self.assertNotIn('token=', manual_help)
            self.assertEqual(run('durdur')[:2], (0, 'Web görünümü durduruldu.' + os.linesep))
            output, error = server.communicate(timeout=30)
            self.assertEqual(server.returncode, 0, error.decode('utf-8', 'replace'))
            lines = output.decode('utf-8').splitlines()
            self.assertEqual(lines[0], 'Beyin web görünümü açıldı (yalnız bu bilgisayar).')
            # Line 1 should mention the URL but NOT the launch token (single-use, not shown in terminal)
            self.assertIn('http://127.0.0.1:', lines[1])
            self.assertNotIn('token=', lines[1])
            self.assertNotIn('Tarayıcıda açılıyor', lines[1])
            self.assertIn('beyin.py web ac --no-browser --json', output.decode('utf-8'))
            self.assertEqual(lines[-1], 'Web görünümü kapandı.')
            self.assertIsNone(web.read_running(state))
            # JSON stays ASCII under the legacy code page, Turkish messages included.
            with contextlib.closing(socket.socket()) as taken:
                taken.bind(('127.0.0.1', 0))
                taken.listen(1)
                port = taken.getsockname()[1]
                code, output, error = run('ac', '--no-browser', '--port', str(port), '--json')
            self.assertEqual(code, 1, error)
            self.assertTrue(output.isascii())
            self.assertEqual(json.loads(output), {'durum': 'hata', 'mesaj': f'Port kullanılamıyor: {port}'})
            self.assertIsNone(web.read_running(state))

    def test_release_package_carries_the_web_files_through_the_updater_allowlist(self):
        spec = importlib.util.spec_from_file_location('beyin_web_release_builder', ROOT / 'scripts/build_v3_release.py')
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        spec = importlib.util.spec_from_file_location('beyin_web_release_updater', SCRIPTS / 'beyin_v3_update.py')
        updater = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(updater)
        with ScratchDirectory() as temp:
            package = Path(temp) / 'beyin-v3.zip'
            builder.build(package, '9.9.9')
            manifest, files = updater.validate_package(package)
            for name in ('template/.claude/scripts/beyin_v3_web.py', 'template/.claude/scripts/beyin_v3_web_ui.py'):
                self.assertIn(name, files)
            with zipfile.ZipFile(package) as archive:
                self.assertFalse([n for n in archive.namelist() if '/web/' in n or n.endswith(('.html', '.css', '.png'))])

    def test_no_runtime_path_imports_the_web_view(self):
        offenders = []
        for path in [ROOT / 'scripts/install_v3.py', ROOT / 'scripts/beyin_v3.py'] + sorted(SCRIPTS.glob('beyin_v3*.py')):
            if path.name in ('beyin_v3_web.py', 'beyin_v3_web_ui.py'):
                continue
            if re.search(r'beyin_v3_web\b', path.read_text(encoding='utf-8')):
                offenders.append(path.name)
        self.assertEqual(offenders, [])
        entry = (ROOT / 'scripts/beyin_entry.py').read_text(encoding='utf-8')
        self.assertEqual(entry.count('import beyin_v3_web'), 1)
        self.assertIn("argv[0] == 'web'", entry)


class WebReviewTest(WebFixture):
    read_only = True

    def test_review_triage_links_only_existing_eligible_records(self):
        topic = '🔮 850-Companion/Threads.md'
        task = 'tasks/eski.md'
        replaced_task = 'tasks/replaced.md'
        self.write(topic, '# Threads\n\n## Active Threads\n\n### Thread: Old thread\nOpened 2020-01-01\n')
        self.write('000-Inbox/first.md', '---\ncreated: 2020-01-01\n---\nFirst capture\n')
        for source, ident in ((task, 'review-old-task'), (replaced_task, 'review-replaced-task')):
            self.write(source, f'---\nid: {ident}\nkind: task\ntitle: Old task\nstatus: active\nupdated_at: 2020-01-01\n---\nTask body\n')
        self.write('notes/successor.md', '---\nsupersedes: [review-replaced-task]\n---\nSuccessor\n')
        self.core.run('sync')
        cookie, _ = self.login()
        status, data = self.get_json('/api/gozden-gecir', cookie)
        self.assertEqual(status, 200)
        self.assertEqual(data['inbox']['folders'][0]['notes'], 1)
        [thread] = data['bayat_konular']
        self.assertEqual((thread['path'], thread['last_date']), (topic, '2020-01-01'))
        stale = {row['path']: row for row in data['gorevler']['stale_tasks']}
        self.assertGreater(stale[task]['age_days'], 14)
        self.assertEqual(stale[task]['record_id'], 'review-old-task')
        self.assertNotIn('record_id', stale[replaced_task])
        self.assertEqual(self.get_json('/api/kayit?id=review-replaced-task', cookie)[0], 404)
        self.assertEqual(thread['record_id'], self.record_ids()[topic])
        preview_status, preview = self.get_json('/api/kayit?id=review-old-task', cookie)
        self.assertEqual(preview_status, 200)
        self.assertEqual(preview['kaynak'], task)

    def test_review_endpoint_read_only_and_draft_sorting_and_privacy(self):
        self.write('notes/taslak1.md', '---\ntitle: İkinci taslak\nstatus: draft\ncreated_at: 2026-11-18T12:00:00\n---\nDraft body\n')
        self.write('notes/taslak2.md', '---\ntitle: Birinci taslak\nstatus: taslak\ncreated_at: 2026-11-18T10:00:00\n---\nTaslak body\n')
        self.write('notes/gizli-taslak.md', '---\ntitle: Gizli taslak\nstatus: draft\nvisibility: private\n---\nPrivate draft\n')
        self.core.run('sync')

        cookie, _ = self.login()
        status, data = self.get_json('/api/gozden-gecir', cookie)
        self.assertEqual(status, 200)
        self.assertIn('inbox', data)
        self.assertIn('bayat_konular', data)
        self.assertIn('gorevler', data)
        self.assertIn('taslaklar', data)

        taslaklar = data['taslaklar']
        self.assertEqual(len(taslaklar), 2)
        self.assertEqual(taslaklar[0]['baslik'], 'Birinci taslak')
        self.assertEqual(taslaklar[1]['baslik'], 'İkinci taslak')

        basliklar = [t['baslik'] for t in taslaklar]
        self.assertNotIn('Gizli taslak', basliklar)

        response, _ = self.request('GET', '/api/gozden-gecir')
        self.assertEqual(response.status, 401)

        response, page = self.request('GET', '/', {'Cookie': cookie})
        self.assertEqual(response.status, 200)
        self.assertIn(b'G\xc3\xb6zden ge\xc3\xa7ir', page)

        response, js = self.request('GET', '/app.js', {'Cookie': cookie})
        self.assertEqual(response.status, 200)
        self.assertIn(b'/api/gozden-gecir', js)

    def test_review_lists_undated_tasks_and_topics_behind_the_privacy_gates(self):
        topic = '🔮 850-Companion/Threads.md'
        threads = '# Threads\n\n## Active Threads\n\n### Thread: Undated topic\nNo date here.\n'

        def task(ident, extra=''):
            return f'---\nid: {ident}\nkind: task\ntitle: {ident}\nstatus: active\n{extra}---\nTask body\n'
        self.write(topic, threads)
        self.write('tasks/undated.md', task('undated'))
        self.write('tasks/dated.md', task('dated', 'updated_at: 2020-01-01\n'))
        self.write('tasks/replaced.md', task('replaced'))
        self.write('notes/successor.md', '---\nsupersedes: [replaced]\n---\nSuccessor\n')
        self.write('tasks/private.md', task('hidden-private', 'visibility: private\n'))
        self.write('tasks/untrusted.md', task('hidden-untrusted', 'trust: untrusted\n'))
        self.write('tasks/Müşteri/sensitive.md', task('hidden-sensitive'))
        self.write('tasks/vendor/excluded.md', task('hidden-excluded'))
        self.write('tasks/later.md', task('hidden-later'))
        self.core.run('sync')
        # Settings and marks changed after the last sync count at once.
        (self.state / 'index.json').write_text(json.dumps({'schema': 1, 'excluded_dirs': ['vendor']}), encoding='utf-8')
        self.write('tasks/later.md', task('hidden-later', 'visibility: private\n'))

        cookie, _ = self.login()
        status, data = self.get_json('/api/gozden-gecir', cookie)
        self.assertEqual(status, 200)
        undated = {row['path']: row for row in data['gorevler']['undated_tasks']}
        self.assertEqual(set(undated), {'tasks/undated.md', 'tasks/replaced.md'})
        self.assertEqual(data['gorevler']['undated_count'], 2)
        self.assertEqual(undated['tasks/undated.md']['record_id'], 'undated')
        self.assertNotIn('record_id', undated['tasks/replaced.md'])
        [thread] = data['tarihsiz_konular']
        self.assertEqual((thread['path'], thread['title']), (topic, 'Thread: Undated topic'))
        self.assertEqual(thread['record_id'], self.record_ids()[topic])
        self.assertNotIn('hidden-', json.dumps(data))

        self.write(topic, '---\nvisibility: private\n---\n' + threads)
        status, data = self.get_json('/api/gozden-gecir', cookie)
        self.assertEqual((status, data['tarihsiz_konular']), (200, []))
        self.assertNotIn('Undated topic', json.dumps(data))

    def test_review_orders_undated_tasks_by_path(self):
        rows = [{'path': f'tasks/{name}.md', 'title': name, 'status': 'active', 'age_days': None} for name in 'cab']
        with patch.object(self.core, 'run', return_value={'tasks': {'undated_tasks': rows}}):
            listed = self.core.review()['gorevler']['undated_tasks']
        self.assertEqual([row['path'] for row in listed], ['tasks/a.md', 'tasks/b.md', 'tasks/c.md'])

    def test_review_drafts_read_the_turkish_durum_field(self):
        # The core reads `durum` when `status` is missing (_status_value); the draft list must too.
        self.write('notes/durum-taslak.md', '---\ntitle: Durum taslağı\ndurum: Taslak\n---\nGövde\n')
        self.write('notes/durum-aktif.md', '---\ntitle: Aktif not\nstatus: active\ndurum: taslak\n---\nGövde\n')
        self.core.run('sync')
        taslaklar = self.core.review()['taslaklar']
        self.assertEqual([(t['baslik'], t['durum']) for t in taslaklar], [('Durum taslağı', 'Taslak')])


class WebTaskSummaryTest(unittest.TestCase):
    def test_task_summary_counts_all_visible_open_tasks_before_truncation(self):
        with ScratchDirectory() as temp:
            root = Path(temp)
            vault = root / 'vault'
            (vault / 'tasks').mkdir(parents=True)
            for ident, status, visibility in (
                ('active', 'Active', 'public'), ('blocked', 'blocked', 'public'),
                ('custom', 'todo', 'public'), ('closed', 'Done', 'public'),
                ('retired', 'superseded', 'public'), ('hidden', 'blocked', 'private'),
            ):
                metadata = {'id': ident, 'kind': 'task', 'title': ident, 'revision': 1,
                            'status': status, 'visibility': visibility}
                (vault / 'tasks' / (ident + '.md')).write_text(
                    '---\n' + json.dumps(metadata) + '\n---\nSynthetic task.\n',
                    encoding='utf-8', newline='\n',
                )
            with patch.dict(os.environ, isolated_env(root / 'home'), clear=True), patch.object(web, 'MAX_TASKS', 1):
                core = web.Core(vault, root / 'state', CLI)
                core.run('sync')
                data = core.tasks()
            self.assertTrue(data['kisaltildi'])
            self.assertEqual(data['toplam'], 5)
            self.assertEqual([row['id'] for row in data['gorevler']], ['active'])
            self.assertEqual(data['acik_sayilari'], {'toplam': 3, 'aktif': 1, 'engellenmis': 1})

    def test_a_dated_open_task_survives_the_cut_also_when_written_with_due(self):
        with ScratchDirectory() as temp:
            root = Path(temp)
            vault = root / 'vault'
            (vault / 'tasks').mkdir(parents=True)
            for name, fields in (('a', 'status: active'), ('b', 'status: active\ndue_at: 2026-12-28'), ('c', 'status: waiting\ndue: 2026-12-25')):
                (vault / 'tasks' / (name + '.md')).write_text(f'---\nid: {name}\nkind: task\n{fields}\n---\n# {name}\n', encoding='utf-8')
            with patch.dict(os.environ, isolated_env(root / 'home'), clear=True), patch.object(web, 'MAX_TASKS', 1):
                core = web.Core(vault, root / 'state', CLI)
                core.run('sync')
                self.assertEqual([(row['id'], row['bitis']) for row in core.tasks()['gorevler']], [('c', '2026-12-25')])

    def test_tasks_of_one_day_follow_the_turkish_alphabet(self):
        words = ['Ada', 'Çilek', 'Demir', 'Işık', 'İzmir', 'Öneri', 'Zeytin']
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vault = root / 'vault'
            (vault / 'tasks').mkdir(parents=True)
            for number, word in enumerate(reversed(words)):
                metadata = {'id': f'g{number}', 'kind': 'task', 'title': word, 'revision': 1, 'status': 'active',
                            'due_at': '2026-12-25'}
                (vault / 'tasks' / f'g{number}.md').write_text(
                    '---\n' + json.dumps(metadata) + '\n---\nSynthetic task.\n', encoding='utf-8', newline='\n')
            with patch.dict(os.environ, isolated_env(root / 'home'), clear=True):
                core = web.Core(vault, root / 'state', CLI)
                core.run('sync')
                self.assertEqual([row['baslik'] for row in core.tasks()['gorevler']], words)


class WebTitleTest(unittest.TestCase):
    def test_a_tag_line_is_not_the_title(self):
        # An Obsidian tag line (#gorev #acil) is not a heading: a heading needs a space after its #.
        for text, title in (('#gorev #acil\n\n# Faturayı öde\n', 'Faturayı öde'), ('#etiket\nDüz metin\n', 'Düz metin'),
                            ('## Başlık\nmetin\n', 'Başlık'), ('Düz satır\n', 'Düz satır'),
                            ('#1 öncelik: fatura\n', '#1 öncelik: fatura'), ('#yalniz-etiket\n', 'fatura'),
                            # Only an opening marker is syntax: a # inside the line is the user's text.
                            ('C# notları\n', 'C# notları'), ('Süt al # not\n', 'Süt al # not'),
                            ('# C# ve F#\n', 'C# ve F#'), ('## Kural ##\n', 'Kural'), ('#\nmetin\n', 'metin')):
            with self.subTest(text=text):
                self.assertEqual(web._title({'text': text, 'source': 'tasks/fatura.md'}), title)


# A hang guard, not a speed check: the scripts finish in well under a second, but the first Node
# start on a busy Windows runner has taken longer than 15 seconds.
NODE_TIMEOUT = 60


class WebReviewNavigationTest(unittest.TestCase):
    def test_page_opens_on_the_home_view_only(self):
        page = ui.index_page('x', False)
        sections = re.findall(r'<section id="gorunum-([a-z-]+)" class="[^"]+"( hidden)?>', page)
        self.assertEqual([name for name, hidden in sections if not hidden], ['bugun'])
        self.assertEqual(sorted(name for name, _ in sections), sorted(re.findall(r'data-gorunum="([a-z-]+)"', page)))

    @unittest.skipUnless(shutil.which('node'), 'Node.js is only needed for this browser-side test')
    def test_review_panel_ignores_obsolete_navigation_responses(self):
        script = Path(__file__).with_name('v3_web_review_navigation_test.js')
        completed = subprocess.run(
            ['node', str(script)], input=ui.APP_JS, encoding='utf-8',
            capture_output=True, timeout=NODE_TIMEOUT,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    @unittest.skipUnless(shutil.which('node'), 'Node.js is only needed for this browser-side test')
    def test_home_page_shows_the_next_tasks_and_searches_while_typing(self):
        script = Path(__file__).with_name('v3_web_home_test.js')
        completed = subprocess.run(
            ['node', str(script)], input=ui.APP_JS, encoding='utf-8',
            capture_output=True, timeout=NODE_TIMEOUT,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    @unittest.skipUnless(shutil.which('node'), 'Node.js is only needed for this browser-side test')
    def test_receipt_note_says_when_the_list_is_cut(self):
        script = Path(__file__).with_name('v3_web_receipt_count_test.js')
        completed = subprocess.run(
            ['node', str(script)], input=ui.APP_JS, encoding='utf-8',
            capture_output=True, timeout=NODE_TIMEOUT,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    @unittest.skipUnless(shutil.which('node'), 'Node.js is only needed for this browser-side test')
    def test_board_and_cockpit_show_every_task_the_server_sends(self):
        script = Path(__file__).with_name('v3_web_task_board_test.js')
        completed = subprocess.run(
            ['node', str(script)], input=ui.APP_JS, encoding='utf-8',
            capture_output=True, timeout=NODE_TIMEOUT,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    @unittest.skipUnless(shutil.which('node'), 'Node.js is only needed for this browser-side test')
    def test_the_page_says_what_it_withholds_and_why(self):
        script = Path(__file__).with_name('v3_web_withheld_test.js')
        completed = subprocess.run(
            ['node', str(script)], input=ui.APP_JS, encoding='utf-8',
            capture_output=True, timeout=NODE_TIMEOUT,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)


if __name__ == '__main__':
    unittest.main()
