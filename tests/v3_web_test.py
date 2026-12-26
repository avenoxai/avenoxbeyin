"""Optional local web view: loopback-only guards, sessions, CSRF and core paths.

Every read is checked against real index rows (a private note, a private task, an untrusted
note and a kasa-class folder), and every write against the files and records the core CLI
produced, so a gate that only filtered fake rows would fail here.
"""
import base64
import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import types
import unicodedata
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beyin_v3_web as web  # noqa: E402
from beyin_v3_index import save as save_index_exclusions  # noqa: E402
from beyin_v3_web_inventory import client_root, inventory, preview  # noqa: E402
from v3_package_helpers import ScratchDirectory, clean_environ, inherited_env  # noqa: E402

CLI = web.load_cli()
PRIVATE_NOTE = 'PRIVNOTE7731'
PRIVATE_TASK = 'PRIVTASK7731'
UNTRUSTED = 'UNTRUSTED7731'
SENSITIVE = 'SENSITIVE7731'
PUBLIC = 'ACIKNOT7731'


class VaultFixture(unittest.TestCase):
    """An empty vault and state in the clean environment of this process."""

    def setUp(self):
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        temp = ScratchDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()

    def write(self, relative, text):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')


class WebFixture(VaultFixture):
    read_only = False

    def setUp(self):
        super().setUp()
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

    def record_ids(self):
        with contextlib.closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            rows = db.execute('SELECT id, payload FROM records').fetchall()
        return {json.loads(payload)['source']: ident for ident, payload in rows}

    def request(self, method, path, headers=None, body=None, raw=None):
        with contextlib.closing(http.client.HTTPConnection('127.0.0.1', self.server.port, timeout=10)) as connection:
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

    def read(self, path, cookie):
        status, data = self.get_json(path, cookie)
        self.assertEqual(status, 200, path)
        return data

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
        with contextlib.closing(http.client.HTTPConnection('127.0.0.1', self.server.port, timeout=5)) as connection:
            connection.putrequest('GET', '/app.css', skip_host=True)
            connection.putheader('Host', self.host)
            connection.putheader('Host', 'evil.example')
            connection.endheaders()
            self.assertEqual(connection.getresponse().status, 403)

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
        self.assertEqual(self.request('GET', '/app.js')[1], web.ui.APP_JS.encode())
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
        self.assertTrue(web.alive({'port': self.server.port, 'token': self.server.token}))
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
        result = self.read('/api/kullanim', cookie)
        self.assertTrue(result['kurulu'])
        self.assertIn(str(folder / 'panel.py'), result['komut'])
        self.assertIn('--state', result['komut'])
        self.assertIn(str(self.state.resolve()), result['komut'])
        self.assertEqual(Path(result['ambar']), self.state.resolve() / 'kullanim-paneli.sqlite3')
        self.assertFalse(Path(result['ambar']).exists())

    def test_inventory_omits_shared_files_from_names_configuration_and_previews(self):
        self.write('.agents/skills/shared/SKILL.md', 'Fixture text')
        source = self.vault.resolve() / '.agents/skills/shared/SKILL.md'
        self.write('.claude/settings.json', '{"hooks":{"SharedFixture":[]}}')
        try:
            os.link(source, self.vault.parent / 'second-name.md')
            os.link(self.vault / '.claude/settings.json', self.vault.parent / 'second-config.json')
        except OSError as exc:
            self.skipTest('Fixture needs a filesystem with hardlink support: ' + str(exc))
        cookie, _ = self.login()
        result = self.read('/api/envanter', cookie)
        self.assertNotIn(str(source), str(result))
        self.assertNotIn('SharedFixture', str(result))
        query = urlencode({'yol': str(source)})
        self.assertEqual(self.get_json('/api/envanter/onizle?' + query, cookie), (200, {'metin': None}))

    def test_inventory_authentication_sources_and_withheld_previews(self):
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
            result = self.read('/api/envanter', cookie)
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
                response = self.read('/api/envanter/onizle?' + query, cookie)
                self.assertEqual(response['metin'], expected)
            links = self.read('/api/envanter/baglantilar', cookie)
            self.assertGreaterEqual(links['kirik'], 1)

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
        record = self.read('/api/kayit?id=' + self.ids['notes/acik.md'], cookie)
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
        self.assertIsNone(self.core.visible_task('terapi-ara'))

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
            found = self.read('/api/ara?q=' + query, cookie)
            hit = next((item for item in found['sonuclar'] if item['id'] == expected_id), None)
            self.assertIsNotNone(hit, query)
            self.assertIn(expected_text, hit['ozet'], query)

    def test_record_detail_rechecks_supersession_after_search_result_was_displayed(self):
        cookie, _ = self.login()
        self.write('notes/old.md', '---\nid: old\ntitle: Zirkon old rule\n---\nZirkon obsolete instruction.\n')
        self.core.run('sync')
        status, found = self.get_json('/api/ara?q=Zirkon', cookie)
        self.assertEqual((status, [r['id'] for r in found['sonuclar']]), (200, ['old']))
        record = self.read('/api/kayit?id=old', cookie)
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
        record = self.read('/api/kayit?id=new', cookie)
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
        data = self.read('/api/makbuzlar', cookie)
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


class WebInventoryTest(VaultFixture):
    def setUp(self):
        super().setUp()
        client = self.root / 'client'
        client.mkdir()
        os.environ['CLAUDE_CONFIG_DIR'] = str(client)

    def names(self, *categories):
        """The names listed for this vault, by category, and the whole answer."""
        result = inventory(self.vault, self.state)
        return {key: sorted(row['ad'] for row in result['kategoriler'][key] if row['grup'] == 'Kasa')
                for key in categories}, result

    def test_client_root_expands_a_tilde(self):
        os.environ.update(HOME=str(self.root), USERPROFILE=str(self.root), CLAUDE_CONFIG_DIR='~/client')
        self.assertEqual(client_root(), self.root / 'client')

    def test_a_preview_says_when_the_text_is_cut(self):
        for length, cut in ((2000, False), (2001, True)):
            with self.subTest(length=length):
                text = ('satır \n' * length)[:length - 1] + 'x'
                self.write('.agents/skills/uzun/SKILL.md', text)
                shown = preview(self.vault, self.state, str(self.vault / '.agents/skills/uzun/SKILL.md'))
                self.assertEqual(shown, text[:2000] + '\n\n[Kısaltıldı]' if cut else text)

    def test_vault_scoped_mcp_servers_from_claude_json(self):
        # Claude Code keys ~/.claude.json projects by a forward-slash path on Windows too (D:/notes/vault).
        (self.root / '.claude.json').write_text(json.dumps({
            'mcpServers': {'user-mcp': {}},
            'projects': {self.vault.as_posix(): {'mcpServers': {'vault-mcp': {}}},
                         (self.root / 'other').as_posix(): {'mcpServers': {'other-mcp': {}}}}}), encoding='utf-8')
        os.environ.update(HOME=str(self.root), USERPROFILE=str(self.root))
        del os.environ['CLAUDE_CONFIG_DIR']
        rows = inventory(self.vault, self.state)['kategoriler']['MCP']
        self.assertEqual(sorted((row['grup'], row['ad']) for row in rows),
                         [('Claude Code', 'user-mcp'), ('Kasa', 'vault-mcp')])

    def test_commands_agents_and_rules_in_subfolders_without_the_machinery_of_a_clone(self):
        for path in ('commands/kok.md', 'commands/git/commit.md', 'agents/ekip/inceleyici.md',
                     'rules/on yuz/stil.md', 'skills/ara/SKILL.md', 'skills/ara/docs/SKILL.md',
                     'agents/ekip/.github/ISSUE_TEMPLATE/bug.md', 'agents/ekip/node_modules/paket/README.md',
                     'commands/.git/not.md'):
            self.write('.claude/' + path, 'Fixture text')
        self.write('.claude/commands/git/gizli.md', '---\nvisibility: private\n---\nFixture text')
        self.assertEqual(self.names('Komutlar', 'Alt ajanlar', 'Kurallar', 'Skill’ler')[0], {
            'Komutlar': ['git/commit.md', 'kok.md'], 'Alt ajanlar': ['ekip/inceleyici.md'],
            'Kurallar': ['on yuz/stil.md'], 'Skill’ler': ['ara']})

    def test_skills_whose_header_only_the_client_can_read(self):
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
            self.write(f'.claude/skills/{name}/SKILL.md',
                       f'---\nname: {name}\n{header or "description: >"}{closing}\n# Gövde {name}\n')
        names, result = self.names('Skill’ler')
        self.assertEqual(names['Skill’ler'], sorted(listed))
        self.assertEqual(result['gizlenen'], len(withheld))  # a number, never a name
        self.assertNotIn('gizli-blok', json.dumps(result))
        for name in (*listed, *withheld):
            text = preview(self.vault, self.state, str(self.vault / '.claude/skills' / name / 'SKILL.md'))
            self.assertEqual(text, f'# Gövde {name}\n' if name in listed else None, name)

    def test_a_kasa_class_folder_is_withheld_not_a_file_name_and_a_file_counts_once(self):
        for path in ('agents/fatura-takip.md', 'commands/sifre-yenile.md', 'rules/musteri.md',
                     'skills/fatura-takip/SKILL.md'):
            self.write('.claude/' + path, '# Gövde\n')
        self.write('🔮 850-Companion/Kurallar.md', '---\nvisibility: private\n---\nGizli\n')  # memory layer and rule
        names, result = self.names('Alt ajanlar', 'Komutlar', 'Kurallar', 'Skill’ler')
        self.assertEqual(names, {'Alt ajanlar': ['fatura-takip.md'], 'Komutlar': ['sifre-yenile.md'],
                                 'Kurallar': ['musteri.md'], 'Skill’ler': []})
        self.assertEqual(result['gizlenen'], 2)


class WebReceiptsCoreTest(VaultFixture):
    def setUp(self):
        super().setUp()
        self.write('acik.md', 'Açık not.\n')
        self.core = web.Core(self.vault, self.state, CLI)
        self.core.run('sync')
        self.core.run_json('receipt', {'event_id': 'ev-builtin-skip', 'summary': 'Açık makbuz',
                                       'refs': ['acik.md']})

    def test_receipts_keep_builtin_index_exclusions_as_noops(self):
        visible = self.core.receipts()
        self.assertEqual(visible['toplam'], 1)
        self.assertEqual(visible['makbuzlar'][0]['ozet'], 'Açık makbuz')
        save_index_exclusions(self.state, self.vault, add=('RECEIPTS',))
        self.assertEqual(self.core.receipts(), visible)

    def test_receipts_honor_exclusions_for_non_builtin_directory_spellings(self):
        self.write('nested/receıpts/not.md', 'Açık not.\n')
        self.core.run_json('receipt', {'event_id': 'ev-local-dir', 'summary': 'Yerel makbuz',
                                       'refs': ['nested/receıpts/not.md']})
        self.assertTrue(all(not item['ozet_gizli'] for item in self.core.receipts()['makbuzlar']))
        save_index_exclusions(self.state, self.vault, add=('RECEIPTS',))
        result = self.core.receipts()
        self.assertEqual(result['toplam'], 2)
        self.assertEqual([item['ozet'] for item in result['makbuzlar'] if not item['ozet_gizli']], ['Açık makbuz'])
        self.assertNotIn('nested/receıpts/not.md', json.dumps(result, ensure_ascii=False))

    def test_receipts_withhold_notes_marked_untrusted_by_live_turkish_status(self):
        self.write('acik.md', '---\ndurum: Untrusted\n---\nNot.\n')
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
        headers = self.write_headers(*self.login())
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
        data = self.read('/api/gorevler', cookie)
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

    def test_a_write_from_the_page_is_not_the_launching_agent_sessions_write(self):
        # The shell tool of each client exports its session id, and a server started there inherits it (#212).
        sessions = {name: 'oturum-' + name for name in (
            'CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'OPENCODE_SESSION_ID',
            'CODEX_THREAD_ID')}
        headers, reminders = self.write_headers(*self.login()), self.state / 'receipt-reminders'
        original_main = self.core.cli.main
        for name, session in sessions.items():
            seen = []

            def observe_env(*args, **kwargs):
                seen.append(os.environ.get(name))
                return original_main(*args, **kwargs)
            with self.subTest(name=name), patch.dict(os.environ, {name: session}), \
                    patch.object(self.core.cli, 'main', side_effect=observe_env):
                response, body = self.request('POST', '/api/gorev', headers,
                                              {'baslik': 'Sayfadan görev', 'sorumlu': 'ben'})
                self.assertEqual(response.status, 200, body)
                self.assertEqual((seen, os.environ.get(name)), ([None], session))
                self.assertEqual([*reminders.glob('*.edited'), *reminders.glob('*.cli')], [])
                self.assertFalse((self.state / 'writes.sqlite3').exists())
        # The CLI itself still marks the session it runs for (.cli not for Pi).
        for count, name in enumerate(('ANTIGRAVITY_CONVERSATION_ID', 'CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID'), 1):
            with self.subTest(cli=name), patch.dict(os.environ, {name: sessions[name]}):
                request = self.state / 'cli-istek.json'
                request.write_text(json.dumps({'source': f'tasks/cli-{count}.md', 'text': 'CLI görevi.', 'metadata': {
                    'id': f'cli-{count}', 'title': 'CLI görevi', 'status': 'inbox', 'owner': 'ben'}}), encoding='utf-8')
                self.assertEqual(CLI.main(['--vault', str(self.vault), '--state', str(self.state), 'task-create',
                                           '--file', str(request)], return_result=True)[1], 0)
                self.assertEqual(len(list(reminders.glob('*.edited'))), count)
                self.assertEqual(len(list(reminders.glob('*.cli'))), min(count, 2))

    def test_sync_and_compact_are_the_cli_commands(self):
        cookie, csrf = self.login()
        headers = self.write_headers(cookie, csrf)
        response, body = self.request('POST', '/api/esitle', headers, {})
        self.assertEqual((response.status, json.loads(body)['durum']), (200, 'succeeded'))
        response, body = self.request('POST', '/api/hafiza/sikistir', headers, {})
        self.assertEqual(response.status, 200, body)
        self.read('/api/hafiza', cookie)


class WebRuntimeChangeTest(WebFixture):
    def assert_server_shut_itself_down(self):
        self.thread.join(timeout=10)
        self.assertFalse(self.thread.is_alive())

    def test_an_update_or_rollback_under_a_running_server_stops_it_before_any_write(self):
        cookie, csrf = self.login()
        self.read('/api/gorevler', cookie)
        tasks = sorted(path.name for path in (self.vault / 'tasks').iterdir())
        # `beyin.py update` and `beyin.py rollback` both rewrite the version stamp.
        (self.vault / '.beyin-version').write_text('9.9.9\n', encoding='utf-8')
        response, body = self.request('POST', '/api/gorev', self.write_headers(cookie, csrf),
                                      {'baslik': 'Sürüm değişince', 'sorumlu': 'ben'})
        self.assertEqual(response.status, 409, body)
        self.assertIn('beyin.py web ac', json.loads(body)['mesaj'])
        self.assertEqual(sorted(path.name for path in (self.vault / 'tasks').iterdir()), tasks)
        self.assert_server_shut_itself_down()

    def test_unfinished_update_stops_reads_before_version_stamp_changes(self):
        cookie, _ = self.login()
        (self.state / 'update-journal.json').write_text('{}', encoding='utf-8')
        status, data = self.get_json('/api/gorevler', cookie)
        self.assertEqual(status, 409)
        self.assertIn('beyin.py recover', data['mesaj'])
        self.assert_server_shut_itself_down()

    def test_reads_stop_too_and_an_unchanged_stamp_keeps_serving(self):
        (self.vault / '.beyin-version').write_text('', encoding='utf-8')  # empty reads as no version
        cookie, _ = self.login()
        self.read('/api/gorevler', cookie)
        (self.vault / '.beyin-version').write_text('3.12.0\n', encoding='utf-8')
        status, data = self.get_json('/api/gorevler', cookie)
        self.assertEqual(status, 409, data)
        self.assert_server_shut_itself_down()


class WebReadOnlyTest(WebFixture):
    read_only = True

    def test_read_only_mode_refuses_every_write_and_keeps_reads(self):
        cookie, csrf = self.login()
        headers, before = self.write_headers(cookie, csrf), self.task_files()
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
        data = self.read('/api/gozden-gecir', cookie)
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
        # The core reads `durum` when `status` is missing (_status_value); the draft list must too.
        self.write('notes/durum-taslak.md', '---\ntitle: Durum taslağı\ndurum: Taslak\n---\nGövde\n')
        self.write('notes/durum-aktif.md', '---\ntitle: Aktif not\nstatus: active\ndurum: taslak\n---\nGövde\n')
        self.core.run('sync')
        cookie, _ = self.login()
        data = self.read('/api/gozden-gecir', cookie)
        self.assertLessEqual({'inbox', 'bayat_konular', 'gorevler', 'taslaklar'}, set(data))
        dated = [row for row in data['taslaklar'] if row['baslik'] != 'Durum taslağı']
        self.assertEqual([row['baslik'] for row in dated], ['Birinci taslak', 'İkinci taslak'])
        self.assertEqual([row['durum'] for row in data['taslaklar'] if row not in dated], ['Taslak'])

        response, _ = self.request('GET', '/api/gozden-gecir')
        self.assertEqual(response.status, 401)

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
        data = self.read('/api/gozden-gecir', cookie)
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


class WebTaskListTest(VaultFixture):
    def listed(self, tasks, limit=web.MAX_TASKS):
        """The page's task list of a vault with these task files, cut at `limit`."""
        for name, metadata in tasks.items():
            header = json.dumps(dict(id=name, kind='task', **metadata))
            self.write(f'tasks/{name}.md', '---\n' + header + '\n---\nGövde.\n')
        with patch.object(web, 'MAX_TASKS', limit):
            core = web.Core(self.vault, self.state, CLI)
            core.run('sync')
            return core.tasks()

    def test_task_summary_counts_all_visible_open_tasks_before_truncation(self):
        data = self.listed({ident: {'title': ident, 'revision': 1, 'status': status, 'visibility': visibility}
                            for ident, status, visibility in (
                                ('active', 'Active', 'public'), ('blocked', 'blocked', 'public'),
                                ('custom', 'todo', 'public'), ('closed', 'Done', 'public'),
                                ('retired', 'superseded', 'public'), ('hidden', 'blocked', 'private'))}, limit=1)
        self.assertTrue(data['kisaltildi'])
        self.assertEqual(data['toplam'], 5)
        self.assertEqual([row['id'] for row in data['gorevler']], ['active'])
        self.assertEqual(data['acik_sayilari'], {'toplam': 3, 'aktif': 1, 'engellenmis': 1})

    def test_a_dated_open_task_survives_the_cut_also_when_written_with_due(self):
        data = self.listed({'a': {'status': 'active'}, 'b': {'status': 'active', 'due_at': '2026-12-28'},
                            'c': {'status': 'waiting', 'due': '2026-12-25'}}, limit=1)
        self.assertEqual([(row['id'], row['bitis']) for row in data['gorevler']], [('c', '2026-12-25')])

    def test_tasks_of_one_day_follow_the_turkish_alphabet(self):
        words = ['Ada', 'Çilek', 'Demir', 'Işık', 'İzmir', 'Öneri', 'Zeytin']
        data = self.listed({f'g{number}': {'title': word, 'status': 'active', 'due_at': '2026-12-25'}
                            for number, word in enumerate(reversed(words))})
        self.assertEqual([row['baslik'] for row in data['gorevler']], words)


class WebReadsTest(VaultFixture):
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

    def test_version_file_with_a_bom_or_broken_bytes(self):
        core = object.__new__(web.Core)
        core.vault = self.vault
        for data, version in ((b'\xef\xbb\xbf3.34.0\r\n', '3.34.0'), (b'\xff\xfe\x80\x81', None)):
            with self.subTest(data=data):
                (self.vault / '.beyin-version').write_bytes(data)
                self.assertEqual(core.version(), version)


# PowerShell ends a single-quoted string at any of these; two of them in a row are one quote inside it.
QUOTE = "['‘’‚‛]"
LITERAL = f"{QUOTE}((?:{QUOTE}{{2}}|[^'‘’‚‛])*){QUOTE}"


@contextlib.contextmanager
def windows_branch():
    """Let beyin_v3_web alone read os.name as 'nt'."""
    proxy = types.SimpleNamespace(**{key: getattr(os, key) for key in dir(os) if not key.startswith('__')})
    proxy.name = 'nt'
    with patch.object(web, 'os', proxy):
        yield


class UsagePanelPowerShellQuoteTest(VaultFixture):
    """The command the usage tab tells a Windows user to paste keeps every vault path as one literal."""
    # A Turkish possessive with a typographic apostrophe, every PowerShell quote, and a name that
    # would run a statement if a quote closed the literal early.
    NAMES = ('Ayşe’nin Beyni', "q ' ‘ ’ ‚ ‛ q", 'Ekip’; New-Item -ItemType File PWNED; & ’x')

    def shown(self, name, panel_source='#\n'):
        """The core of a vault with this name, its command and the arguments the panel should get."""
        core = web.Core.__new__(web.Core)  # usage_panel only reads the two paths
        core.vault, core.state = self.root / name, self.root / ('state ' + name)
        core.state.mkdir()
        self.vault = core.vault
        for file in ('panel.py', 'usage.py', 'jev.py', 'static/panel.css', 'static/panel.js'):
            self.write('scripts/kullanim-paneli/' + file, panel_source)
        result = core.usage_panel()
        self.assertTrue(result['kurulu'])
        self.assertEqual(result['kabuk'], 'PowerShell')
        return result['komut'], [str(core.vault / 'scripts/kullanim-paneli/panel.py'), 'ac', '--state', str(core.state)]

    def test_windows_command_keeps_every_vault_path_one_powershell_literal(self):
        for name in self.NAMES:
            with self.subTest(name=name), windows_branch():
                command, arguments = self.shown(name)
                self.assertRegex(command, f'^& {LITERAL}(?: {LITERAL})*$')
                self.assertEqual([re.sub(f'({QUOTE}){QUOTE}', r'\1', text) for text in re.findall(LITERAL, command)],
                                 [sys.executable, '-I', *arguments])

    @unittest.skipUnless(os.name == 'nt' and (shutil.which('pwsh') or shutil.which('powershell')),
                         'PowerShell runs only on the Windows CI job')
    def test_powershell_passes_the_shown_command_arguments_intact(self):
        shell = shutil.which('pwsh') or shutil.which('powershell')
        out = self.root / 'argv.json'
        probe = ('import json, sys\n'
                 f'open({str(out)!r}, "w", encoding="utf-8").write(json.dumps(sys.argv))\n')
        for name in self.NAMES:
            with self.subTest(name=name):
                command, arguments = self.shown(name, probe)
                encoded = base64.b64encode(command.encode('utf-16-le')).decode('ascii')
                proc = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                                      cwd=self.root, env=inherited_env(), capture_output=True, timeout=120)
                self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', 'replace'))
                self.assertEqual(json.loads(out.read_text(encoding='utf-8')), arguments)
                self.assertFalse((self.root / 'PWNED').exists())


if __name__ == '__main__':
    unittest.main()
