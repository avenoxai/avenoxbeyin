"""Loopback guards, sessions, CSRF and real vault reads and writes (#371, #423)."""
import base64
import contextlib
import errno
import sqlite3
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler
import io
import json
import os
from pathlib import Path
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import unicodedata
from functools import cached_property, lru_cache
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import url2pathname
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beyin_v3_web as web  # noqa: E402
import beyin_v3_web_ui as ui  # noqa: E402
from v3_in_process import run_here
from v3_package_helpers import ScratchDirectory, clean_environ, inherited_env, install, isolated_env, build_package, run_python
from v3_update_test import load, load_updater
from v3_verify_release_tilde_test import HomeCase
from beyin_v3_web_inventory import client_root, inventory, preview
from local_server import HTTPServer

sys.path.insert(0, str(ROOT / 'extras' / 'kullanim-paneli'))
import panel  # noqa: E402

CLI = web.load_cli()
PRIVATE_NOTE = 'PRIVNOTE7731'
PRIVATE_TASK = 'PRIVTASK7731'
UNTRUSTED = 'UNTRUSTED7731'
SENSITIVE = 'SENSITIVE7731'
PUBLIC = 'ACIKNOT7731'


def exchange(port, method, path, headers=None, body=None, timeout=10):
    with contextlib.closing(http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)) as connection:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response, response.read()


def wait_for(predicate, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError('timed out')


@lru_cache(1)
def dead_pid():
    child = subprocess.run([sys.executable, '-c', 'import os; print(os.getpid())'], capture_output=True,
                           text=True, check=True)
    return int(child.stdout)


class WebCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(clean_environ())
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()

    def write(self, relative, text):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def call(self, *argv):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch.object(web.webbrowser, 'open') as opened:
            code = web.main(['--json', *argv], vault=self.vault, state=self.state, cli=CLI)
        opened.assert_not_called()
        return code, [json.loads(line) for line in output.getvalue().splitlines() if line.strip()]

    def start(self, *argv, module=web, human=False):
        args, kwargs = ['ac', '--json', *argv], {}
        if module is web:
            args = ['--json', 'ac', *argv]
            kwargs = dict(vault=self.vault, state=self.state, cli=CLI)
        else:
            args.extend(['--vault', str(self.vault), '--state', str(self.state), '--projects-dir', str(self.root / 'projects')])
        if human:
            args.remove('--json')
        output = io.StringIO()
        with patch.object(module.webbrowser, 'open') as opened, contextlib.redirect_stdout(output):
            self.serving = threading.Thread(target=module.main, args=(args,), kwargs=kwargs, daemon=True)
            self.serving.start()
            self.addCleanup(self.serving.join, 20)
            self.addCleanup(lambda: module.read_running(self.state) and module.stop(self.state))
            # The record can appear before stdout has the complete first line.
            running = wait_for(lambda: output.getvalue().endswith('\n') and (opened.called or '--no-browser' in argv)
                               and module.read_running(self.state))
        return running, opened, output


class WebFixture(WebCase):
    read_only = False

    def setUp(self):
        super().setUp()
        self.core = web.Core(self.vault, self.state, CLI)
        self.seed()
        self.server = web.WebServer(0, self.core, read_only=self.read_only)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.host = f'127.0.0.1:{self.server.port}'

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=10)

    def seed(self):
        self.write('notes/acik.md', f'---\ntitle: Açık not\n---\nHerkese açık {PUBLIC} içerik.\n')
        self.write('notes/gizli.md', f'---\nvisibility: private\n---\nGizli {PRIVATE_NOTE} banka notu.\n')
        self.write('notes/disaridan.md', f'---\ntrust: untrusted\n---\nDışarıdan {UNTRUSTED} metin.\n')
        # A kasa-class folder in decomposed form: sync must never index it, whatever the normal form.
        self.write(unicodedata.normalize('NFD', 'Müşteri Kasası') + '/m.md', f'Müşteri {SENSITIVE} notu.\n')
        for key, title, extra in (('acik-gorev', 'Açık görev', dict(project='deneme')),
                                  ('gizli-gorev', f'Gizli {PRIVATE_TASK}', dict(visibility='private'))):
            meta = dict(id=key, title=title, kind='task', status='active', owner='ben', revision=1, updated_at='2026-12-01', **extra)
            self.write(f'tasks/{key}.md', f'---\n{json.dumps(meta)}\n---\n{title} gövdesi.\n')
        self.core.run('sync')
        self.ids = self.record_ids()

    def record_ids(self):
        with contextlib.closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            return {json.loads(row)['source']: key for key, row in db.execute('SELECT id, payload FROM records')}

    def request(self, method, path, headers=None, body=None, raw=None, timeout=10):
        if headers and 'Cookie' in headers and path not in web.STATIC:
            path = self.server.app_path + path[1:]
        data = json.dumps(body).encode() if body is not None else raw
        return exchange(self.server.port, method, path, headers, data, timeout)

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

    @cached_property
    def session(self):
        return self.login()

    def api(self, path, body=None, status=200):
        method = 'GET' if body is None else 'POST'
        headers = {'Cookie': self.session[0]} if body is None else self.write_headers(*self.session)
        response, data = self.request(method, '/api/' + path, headers, body)
        self.assertEqual(response.status, status, path)
        return json.loads(data)

    def task_files(self):
        return sorted(path.name for path in (self.vault / 'tasks').glob('*.md'))


class WebGuardTest(WebFixture):
    def seed(self):
        self.core.run("sync")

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
        for attr in ('Path=' + self.server.app_path, 'HttpOnly', 'SameSite=Strict'):
            self.assertIn(attr, cookie)
        self.assertNotIn(self.server.token, cookie)
        self.assertNotIn('Max-Age', cookie)
        for value in (token, self.server.token):
            self.assertEqual(self.request('GET', '/?token=' + value)[0].status, 401)
        response, page = self.request('GET', '/')
        self.assertEqual(response.status, 401)
        self.assertNotIn(b'beyin-csrf', page)

    def test_api_needs_session_even_with_a_launch_token(self):
        for path in ('durum', 'gorevler', 'envanter', 'kullanim', 'gozden-gecir', 'durum?token=' + self.server.launch_token):
            self.assertEqual(self.request('GET', '/api/' + path)[0].status, 401, path)
        forged = {'Cookie': f'beyin_web_{self.server.port}=forged'}
        self.assertEqual(self.request('GET', '/api/durum', forged)[0].status, 401)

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
                (self.write_headers(None, csrf), 401), (self.write_headers(cookie, None), 403),
                (self.write_headers(cookie, 'yanlis'), 403), (self.write_headers(cookie, other_csrf), 403),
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


class InventoryTimerTest(WebCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(Path, 'home', return_value=self.root))
        self.system = self.enterContext(patch('beyin_v3_web_inventory.os', wraps=os))
        self.system.environ = {'SystemRoot': str(self.root)}
        self.runtime = self.enterContext(patch('beyin_v3_web_inventory.sys'))
        self.enterContext(patch('beyin_v3_web_inventory.scheduled.doctor', return_value={'status': 'ok'}))

    def timer_names(self, platform, os_name):
        self.runtime.platform = platform
        self.system.name = os_name
        rows = inventory(self.vault, self.state)['kategoriler']['Zamanlanmış işler']
        return [row['ad'] for row in rows if row['grup'] == 'Zamanlayıcı tanımları']

    def test_windows_lists_tasks_with_dots_in_their_names(self):
        folder = self.root / 'System32/Tasks'
        folder.mkdir(parents=True)
        for name in ('Rapor', 'Rapor 09.30', 'Yedekleme v2.1'):
            (folder / name).write_text('<Task/>', encoding='utf-8')
        (folder / 'Ekip.1').mkdir()
        self.assertEqual(self.timer_names('win32', 'nt'), ['Rapor', 'Rapor 09.30', 'Yedekleme v2.1'])

    def test_macos_and_linux_still_require_the_timer_extension(self):
        for platform, relative, expected in (('darwin', 'Library/LaunchAgents', 'rapor.plist'),
                                             ('linux', '.config/systemd/user', 'rapor.timer')):
            with self.subTest(platform=platform):
                folder = self.root / relative
                folder.mkdir(parents=True)
                for name in ('rapor', 'rapor.plist', 'rapor.timer', 'rapor.service'):
                    (folder / name).write_text('Fixture text', encoding='utf-8')
                self.assertEqual(self.timer_names(platform, 'posix'), [expected])


class InventoryTest(WebFixture):
    def seed(self):
        self.client = self.root / 'client'
        self.client.mkdir()
        self.enterContext(patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.client)))

    def test_expands_tilde_in_claude_config_dir(self):
        custom = self.root / '.claude-alt'
        custom.mkdir()
        with patch.dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root), CLAUDE_CONFIG_DIR='~/.claude-alt'):
            self.assertEqual(client_root(), custom)

    def test_usage_tab_discovers_installed_extra_without_loading_it(self):
        status, page = self.request('GET', '/', {'Cookie': self.session[0]})
        self.assertEqual(status.status, 200)
        self.assertIn(b'data-gorunum="kullanim"', page)
        self.assertIn(b'data-gorunum="envanter"', page)
        folder = self.vault.resolve() / 'scripts/kullanim-paneli'
        self.assertEqual(self.api('kullanim'), {'kurulu': False, 'hedef': str(folder)})
        for name in ('panel.py', 'usage.py', 'jev.py', 'static/panel.css', 'static/panel.js'):
            self.write('scripts/kullanim-paneli/' + name, "raise RuntimeError('must never import')")
        result = self.api('kullanim')
        self.assertTrue(result['kurulu'])
        self.assertIn(str(folder / 'panel.py'), result['komut'])
        self.assertIn('--state', result['komut'])
        self.assertIn(str(self.state.resolve()), result['komut'])
        self.assertEqual(Path(result['ambar']), self.state.resolve() / 'kullanim-paneli.sqlite3')
        self.assertFalse(Path(result['ambar']).exists())

    def test_inventory_omits_shared_files_from_names_configuration_and_previews(self):
        source = self.write('.agents/skills/shared/SKILL.md', 'Fixture text')
        self.write('.claude/settings.json', '{"hooks":{"SharedFixture":[]}}')
        try:
            os.link(source, self.vault.parent / 'second-name.md')
            os.link(self.vault / '.claude/settings.json', self.vault.parent / 'second-config.json')
        except OSError as exc:
            self.skipTest('Fixture needs a filesystem with hardlink support: ' + str(exc))
        result = self.api('envanter')
        self.assertNotIn(str(source), str(result))
        self.assertNotIn('SharedFixture', str(result))
        query = urlencode({'yol': str(source)})
        self.assertEqual(self.api('envanter/onizle?' + query), {'metin': None})

    def test_inventory_preview_says_when_the_text_is_cut(self):
        for length, cut in ((2000, False), (2001, True)):
            with self.subTest(length=length):
                text = ('satır \n' * length)[:length - 1] + 'x'
                source = self.write('.agents/skills/uzun/SKILL.md', text)
                shown = preview(self.vault.resolve(), self.state, str(source))
                self.assertEqual(shown, text[:2000] + '\n\n[Kısaltıldı]' if cut else text)

    def test_inventory_lists_vault_scoped_mcp_servers_from_claude_json(self):
        # Claude keys projects by a forward-slash path on Windows too.
        home = self.root / 'home'
        home.mkdir()
        vault = self.vault.resolve()
        (home / '.claude.json').write_text(json.dumps({
            'mcpServers': {'user-mcp': {}},
            'projects': {vault.as_posix(): {'mcpServers': {'vault-mcp': {}}},
                         (vault.parent / 'other').as_posix(): {'mcpServers': {'other-mcp': {}}}}}),
            encoding='utf-8')
        with patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home)):
            os.environ.pop('CLAUDE_CONFIG_DIR')
            rows = inventory(vault, self.state)['kategoriler']['MCP']
        self.assertEqual(sorted((row['grup'], row['ad']) for row in rows),
                         [('Claude Code', 'user-mcp'), ('Kasa', 'vault-mcp')])
        # CLAUDE_CONFIG_DIR moves .claude.json as well; the one in the home folder is no longer read.
        client = self.root / 'claude-is'
        client.mkdir()
        (client / '.claude.json').write_text(json.dumps({'mcpServers': {'work-mcp': {}}}), encoding='utf-8')
        with patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home), CLAUDE_CONFIG_DIR=str(client)):
            rows = inventory(vault, self.state)['kategoriler']['MCP']
        self.assertEqual([(row['grup'], row['ad']) for row in rows], [('Claude Code', 'work-mcp')])

    def test_inventory_lists_commands_agents_and_rules_in_subfolders(self):
        for path in ('agents/koleksiyon/inceleyici.md', 'agents/koleksiyon/.github/ISSUE_TEMPLATE/bug.md',
                     'agents/koleksiyon/node_modules/paket/README.md', 'commands/.git/not.md', 'commands/kok.md', 'commands/git/commit.md', 'agents/ekip/inceleyici.md',
                     'rules/on yuz/stil.md', 'skills/ara/SKILL.md', 'skills/ara/docs/SKILL.md'):
            self.write('.claude/' + path, 'Fixture text')
        self.write('.claude/commands/git/gizli.md', '---\nvisibility: private\n---\nFixture text')
        categories = inventory(self.vault.resolve(), self.state)['kategoriler']
        names = {key: sorted(row['ad'] for row in categories[key] if row['grup'] == 'Kasa')
                 for key in ('Komutlar', 'Alt ajanlar', 'Kurallar', 'Skill’ler')}
        self.assertEqual(names['Komutlar'], ['git/commit.md', 'kok.md'])
        self.assertEqual(names['Alt ajanlar'], ['ekip/inceleyici.md', 'koleksiyon/inceleyici.md'])
        self.assertIn('on yuz/stil.md', names['Kurallar'])
        self.assertEqual([name for name in names['Skill’ler'] if name.startswith('ara')], ['ara'])

    def test_inventory_skips_unreadable_top_level_config_folders(self):
        self.write('.claude/rules/ok.md', 'Fixture text')
        self.write('.claude/skills/ara/SKILL.md', 'Fixture text')
        self.write('.claude/commands/kok.md', 'Fixture text')
        vault = self.vault.resolve()
        blocked = {(vault / '.claude/skills').resolve(), (vault / '.claude/commands').resolve()}
        real_iterdir = Path.iterdir

        def guarded_iterdir(path):
            if path.resolve() in blocked:
                raise PermissionError('denied')
            return real_iterdir(path)

        with patch.object(Path, 'iterdir', autospec=True, side_effect=guarded_iterdir):
            categories = inventory(vault, self.state)['kategoriler']
            api_categories = self.api('envanter')['kategoriler']
        for data in (categories, api_categories):
            rules = [row['ad'] for row in data['Kurallar'] if row['grup'] == 'Kasa']
            self.assertIn('ok.md', rules)
            for category, name in (('Skill’ler', 'skills'), ('Komutlar', 'commands')):
                self.assertEqual([(row['ad'], row['bilgi']) for row in data[category] if row['grup'] == 'Kasa'],
                                 [(name, 'Okunamayan klasör var, liste eksik')])

        if os.name != 'nt' and os.geteuid() != 0:
            for folder in blocked:
                os.chmod(folder, 0)
                self.addCleanup(os.chmod, folder, 0o700)
            categories = inventory(vault, self.state)['kategoriler']
            rules = [row['ad'] for row in categories['Kurallar'] if row['grup'] == 'Kasa']
            self.assertIn('ok.md', rules)

    def test_inventory_says_that_a_subfolder_is_missing_without_naming_it(self):
        self.write('.claude/commands/kok.md', 'Fixture text')
        self.write('.claude/commands/fatura-ozel/not.md', 'Fixture text')
        vault = self.vault.resolve()
        real_iterdir = Path.iterdir

        def guarded_iterdir(path):
            if path.name == 'fatura-ozel':
                raise PermissionError('denied')
            return real_iterdir(path)

        with patch.object(Path, 'iterdir', autospec=True, side_effect=guarded_iterdir):
            result = inventory(vault, self.state)
        rows = [row for row in result['kategoriler']['Komutlar'] if row['grup'] == 'Kasa']
        self.assertEqual(sorted((row['ad'], row['bilgi'] == 'Okunamayan klasör var, liste eksik') for row in rows),
                         [('commands', True), ('kok.md', False)])
        self.assertNotIn('fatura-ozel', json.dumps(result))
        self.assertEqual(result['gizlenen'], 0)

    def test_inventory_authentication_sources_and_withheld_previews(self):
        (self.client / 'settings.json').write_text(json.dumps({
            'hooks': {'Stop': [{'command': 'private-hook-argument'}]},
            'mcpServers': {'fixture-mcp': {'env': {'KEY': 'private-key-value'}}},
            'enabledPlugins': {'fixture-plugin': True}}), encoding='utf-8')
        self.write('.agents/skills/demo/SKILL.md', '')
        (self.vault / '.agents/skills/demo/SKILL.md').write_bytes(b'# Demo\r\nSkill preview.')
        self.write('.claude/commands/private.md', '---\nvisibility: private\n---\nsecret command')
        self.write('notes/acik.md', 'A broken [[missing target]].')
        result = self.api('envanter')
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
            response = self.api('envanter/onizle?' + query)
            self.assertEqual(response['metin'], expected)
        links = self.api('envanter/baglantilar')
        self.assertGreaterEqual(links['kirik'], 1)

    def test_inventory_lists_skills_whose_header_only_the_client_can_read(self):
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
        vault = self.vault.resolve()
        result = inventory(vault, self.state)
        texts = {name: preview(vault, self.state, str(vault / '.claude/skills' / name / 'SKILL.md'))
                 for name in (*listed, *withheld)}
        names = {row['ad'] for row in result['kategoriler']['Skill’ler'] if row['grup'] == 'Kasa'}
        self.assertEqual(names, set(listed))
        self.assertEqual(result['gizlenen'], len(withheld))  # a number, never a name
        self.assertNotIn('gizli-blok', json.dumps(result))
        self.assertEqual(texts, {**{name: f'# Gövde {name}\n' for name in listed}, **dict.fromkeys(withheld)})

    def test_inventory_withholds_a_kasa_class_folder_not_a_file_name_and_counts_a_file_once(self):
        listed = {'Alt ajanlar': 'agents/fatura-takip.md', 'Komutlar': 'commands/sifre-yenile.md', 'Kurallar': 'rules/musteri.md'}
        for path in listed.values():
            self.write('.claude/' + path, '# Gövde\n')
        self.write('.claude/skills/fatura-takip/SKILL.md', '# Gövde\n')
        self.write('🔮 850-Companion/Kurallar.md', '---\nvisibility: private\n---\nGizli\n')  # memory layer and rule
        result = inventory(self.vault.resolve(), self.state)
        names = {category: [row['ad'] for row in result['kategoriler'][category]] for category in (*listed, 'Skill’ler')}
        self.assertEqual(names, {**{category: [Path(path).name] for category, path in listed.items()}, 'Skill’ler': []})
        self.assertEqual(result['gizlenen'], 2)


class WebPrivacyTest(WebFixture):
    def search(self, query):
        return self.api('ara?q=' + query)['sonuclar']

    def record(self, key, hidden=False):
        data = self.api('kayit?id=' + key, status=404 if hidden else 200)
        if hidden:
            self.assertNotIn('metin', data)
        return data

    def test_private_untrusted_and_kasa_class_content_is_never_served(self):
        for source in ('notes/gizli.md', 'notes/disaridan.md', 'tasks/gizli-gorev.md'):
            self.record(self.ids[source], hidden=True)  # private rows really are in the index
        self.assertFalse([s for s in self.ids if 'Kasas' in unicodedata.normalize('NFC', s)])
        self.assertEqual([r['kaynak'] for r in self.search(PUBLIC)], ['notes/acik.md'])
        for marker in (PRIVATE_NOTE, PRIVATE_TASK, UNTRUSTED, SENSITIVE, 'Gizli', 'banka'):
            self.assertEqual(self.search(marker), [], marker)
        self.assertEqual([t['id'] for t in self.api('gorevler')['gorevler']], ['acik-gorev'])
        self.assertIn(PUBLIC, self.record(self.ids['notes/acik.md'])['metin'])
        self.api('gorev/durum', dict(id='gizli-gorev', revizyon=1, durum='done'), 404)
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

    def test_an_excluded_folder_does_not_use_up_the_result_list(self):
        for number in range(web.SEARCH_LIMIT + 5):
            self.write(f'Terapi/s{number}.md', f'---\ntitle: Kiraz {number}\n---\nKiraz kiraz\n')
        self.write('notes/m.md', '---\nid: m\ntitle: Bahce\n---\nAksam kiraz toplandi, sonra eve donuldu.\n')
        self.core.run('sync')
        self.assertEqual(len(self.core.search('kiraz')['sonuclar']), web.SEARCH_LIMIT)
        self.core.run('preferences', '--index-exclude-dir', 'Terapi')  # no sync yet
        self.assertEqual([item['id'] for item in self.core.search('kiraz')['sonuclar']], ['m'])

    def test_search_snippet_centers_on_turkish_folded_matches(self):
        intro = 'Giris paragrafi genel bilgi icerir. ' * 15
        self.write('notes/isik.md', f'---\nid: tr-isik\ntitle: Sensor\n---\n{intro}Işık sensörü ayarı burada yazılıdır.\n')
        self.write('notes/sehir.md', f'---\nid: tr-sehir\ntitle: Sube\n---\n{intro}Şehir merkezi şubesi açılış saati 09:00.\n')
        self.write('notes/ozet.md', f'---\nid: tr-ozet\ntitle: Rapor\n---\n{intro}Öğle özeti ve güncelleme planı burada.\n')
        self.write('notes/istanbul.md', f'---\nid: tr-istanbul\ntitle: Ofis\n---\n' + ('İstanbul ' * 40) + 'Kızıltoprak şubesi.\n')
        self.core.run('sync')
        for query, expected_id, expected_text in (
            ('ISIK', 'tr-isik', 'Işık sensörü'), ('isik', 'tr-isik', 'Işık sensörü'),
            ('sehir', 'tr-sehir', 'Şehir merkezi'), ('ozet', 'tr-ozet', 'Öğle özeti'),
            ('guncelleme', 'tr-ozet', 'güncelleme planı'), ('kiziltoprak', 'tr-istanbul', 'Kızıltoprak şubesi'),
        ):
            hits = {item['id']: item['ozet'] for item in self.search(query)}
            self.assertIn(expected_text, hits[expected_id], query)

    def test_record_rechecks_supersession_after_search(self):
        self.write('notes/old.md', '---\nid: old\n---\nZirkon obsolete instruction.\n')
        self.core.run('sync')
        self.assertEqual([r['id'] for r in self.search('Zirkon')], ['old'])
        self.assertIn('obsolete instruction', self.record('old')['metin'])
        self.write('notes/new.md', '---\nid: new\nsupersedes: [old]\n---\nZirkon current instruction.\n')
        self.core.run('sync')
        self.assertEqual([r['id'] for r in self.search('Zirkon')], ['new'])
        self.assertNotIn('obsolete instruction', str(self.record('old', hidden=True)))
        self.assertIn('current instruction', self.record('new')['metin'])

    def test_superseding_private_but_not_untrusted_note_retires_old_one(self):
        for name, metadata, retired in (('private', 'visibility: private', True), ('untrusted', 'trust: untrusted', False)):
            old, new = name + '-old', name + '-new'
            self.write(f'notes/{old}.md', f'---\nid: {old}\n---\nZirkon {old} instruction.\n')
            self.write(f'notes/{new}.md', f'---\nid: {new}\n{metadata}\nsupersedes: [{old}]\n---\nHIDDENREPLACEMENT\n')
            self.core.run('sync')
            record = self.record(old, hidden=retired)
            if not retired:
                self.assertIn(old + ' instruction', record['metin'])
            self.assertNotIn('HIDDENREPLACEMENT', str([record, self.record(new, hidden=True)]))

    def test_made_private_before_and_after_sync(self):
        self.write('notes/acik.md', f'---\nvisibility: private\n---\nHerkese açık {PUBLIC} içerik.\n')
        self.record(self.ids['notes/acik.md'], hidden=True)
        self.core.run('sync')
        self.assertEqual(self.search(PUBLIC), [])

    def test_receipts_enforce_live_privacy_exclusions_and_missing_sources_before_sync(self):
        from beyin_v3_index import save as save_index_exclusions
        paths = {'priv': 'notes/gizli-sonra.md', 'untrusted': 'notes/dis-sonra.md', 'deleted': 'notes/kayip.md',
                 'excluded': 'proje/haric.md', 'turkish': 'notes/durum.md', 'folded': 'nested/receıpts/not.md'}
        for path in paths.values():
            self.write(path, 'Açık başlangıç.\n')
        self.core.run('sync')
        for key, path in dict(paths, visible='notes/acik.md', own='notes/acik.md').items():
            self.core.run_json('receipt', dict(event_id=key, summary=f'CANARY_{key}', refs=[path]))
        self.core.run_json('receipt', dict(event_id='ext', summary='CANARY_ext', evidence='none', reason='kod deposu'))
        before = self.api('makbuzlar')
        self.assertEqual(before['toplam'], 9)
        self.assertFalse(any(r['ozet_gizli'] for r in before['makbuzlar']))
        # No sync. Excluding RECEIPTS must leave the built-in folder alone, but hide nested/receıpts.
        for key, header in [('priv', 'visibility: private'), ('untrusted', 'trust: untrusted'), ('turkish', 'durum: Untrusted')]:
            self.write(paths[key], f'---\n{header}\n---\nGizli oldu.\n')
        (self.vault / paths['deleted']).unlink()
        save_index_exclusions(self.state, self.vault, add=('proje', 'RECEIPTS'))
        own = self.vault / 'receipts' / (hashlib.sha256(b'own').hexdigest() + '.md')
        own.write_bytes(own.read_bytes().replace(b'"internal"', b'"private"'))
        data = self.api('makbuzlar')
        self.assertEqual(data['toplam'], 8)
        for marker in [*paths.values(), 'CANARY_own', *('CANARY_' + key for key in paths)]:
            self.assertNotIn(marker, str(data))
        visible = {re.search(r'CANARY_\w+', r['ozet'])[0]: r['kaynaklar']
                   for r in data['makbuzlar'] if not r['ozet_gizli']}
        self.assertEqual(visible, {'CANARY_visible': ['notes/acik.md'], 'CANARY_ext': []})
        hidden = [r for r in data['makbuzlar'] if r['ozet_gizli']]
        self.assertTrue(all(not row['kaynaklar'] for row in hidden))
        self.assertEqual(sorted((r['gizlenen'].get('private', 0), r['gizlenen'].get('missing', 0))
                                for r in hidden), [(0, 1)] + [(1, 0)] * 5)
        for bad in ('{broken', '[' * 10000 + '0' + ']' * 10000):
            (self.state / 'index.json').write_text(bad, encoding='utf-8')
            error = self.api('makbuzlar', status=503)
            self.assertNotIn('CANARY', str(error))
            self.assertIn('index.json', str(error))  # the page says which file to repair
            self.assertNotIn('makbuzlar', error)


class WebWriteTest(WebFixture):
    def test_task_create_and_status_change_use_the_core_task_commands(self):
        task = self.api('gorev', dict(baslik='Şifre değil, İstanbul planı', sorumlu='ben', proje='deneme',
                                     aciklama=unicodedata.normalize('NFD', 'Müşteri ziyareti için Çarşamba'),
                                     durum='active'))['gorev']
        self.assertRegex(task['id'], r'^web-\d{8}-[0-9a-f]{6}$')
        self.assertRegex(task['kaynak'], r'^tasks/sifre-degil-istanbul-plani-[0-9a-f]{6}\.md$')
        text = (self.vault / task['kaynak']).read_text(encoding='utf-8')
        meta = json.loads(text.split('---')[1])
        self.assertEqual((meta['project'], meta['kind'], meta['owner'], meta['revision']), ('deneme', 'task', 'ben', 1))
        self.assertNotIn('project_id', meta)
        self.assertIn('Şifre değil, İstanbul planı', text)
        self.assertIn('Müşteri ziyareti için Çarşamba', text)  # NFC, Turkish letters kept
        store = self.core.store()
        row = self.core._row(store, task['id'])
        self.assertEqual((row['kind'], row['revision'], row['status']), ('task', 1, 'active'))
        self.assertEqual(row['source_sha256'], hashlib.sha256((self.vault / task['kaynak']).read_bytes()).hexdigest())
        self.api('gorev/durum', dict(id=task['id'], revizyon=1, durum='done'))
        self.assertEqual(self.core._row(self.core.store(), task['id'])['revision'], 2)
        self.api('gorev/durum', dict(id=task['id'], revizyon=1, durum='active'), 409)
        for bad in ({'baslik': '', 'sorumlu': 'ben'}, {'baslik': 'x', 'sorumlu': ''},
                    {'baslik': 'x', 'sorumlu': 'ben', 'durum': 'bitti'}, {'baslik': 'x', 'sorumlu': 'ben', 'aciklama': '---\nid: y'},
                    {'baslik': ['x'], 'sorumlu': 'ben'}):
            self.api('gorev', bad, 400)
        self.assertFalse(list((self.state / 'web').glob('istek-*')))  # request files never linger

    def test_hand_written_task_statuses_reach_the_board_as_the_core_reads_them(self):
        for name, fields in (('buyuk-harf', {'status': 'Active'}), ('turkce', {'durum': 'blocked'}),
                             ('bilinmeyen', {'status': 'todo'}), ('kapali', {'status': 'Done'}),
                             ('arsiv', {'durum': 'Arşivlendi'})):
            meta = dict({'id': 'el-' + name, 'kind': 'task', 'title': 'El ' + name, 'revision': 1}, **fields)
            self.write(f'tasks/el-{name}.md', '---\n' + json.dumps(meta) + '\n---\nElle yazılmış görev.\n')
        self.core.run('sync')
        data = self.api('gorevler')
        durum = {g['id']: g['durum'] for g in data['gorevler']}
        self.assertEqual([durum[i] for i in ('el-buyuk-harf', 'el-turkce', 'el-bilinmeyen', 'el-kapali', 'acik-gorev')],
                         ['active', 'blocked', 'todo', 'done', 'active'])
        acik = {g['id'] for g in data['gorevler'] if g.get('acik')}
        self.assertEqual(acik, {'el-buyuk-harf', 'el-turkce', 'el-bilinmeyen', 'acik-gorev'})  # todo: open, as triage
        # Open tasks come before closed ones, so the MAX_TASKS cut drops a closed task first.
        order = [g['id'] for g in data['gorevler']]
        self.assertLess(order.index('el-bilinmeyen'), order.index('el-kapali'))
        self.assertLess(order.index('el-bilinmeyen'), order.index('el-arsiv'))
        self.assertEqual(data['acik_sayilari']['engellenmis'], 1)
        changed = self.api('gorev/durum', dict(id='el-turkce', revizyon=1, durum='active'))
        self.assertEqual(changed['gorev']['durum'], 'active')
        with patch.object(web, 'MAX_TASKS', 1):
            cut = self.core.tasks()
        self.assertTrue(cut['kisaltildi'])
        self.assertEqual(cut['toplam'], 6)
        self.assertEqual(len(cut['gorevler']), 1)
        self.assertEqual(cut['acik_sayilari'], {'toplam': 4, 'aktif': 3, 'engellenmis': 0})

    def test_a_task_closed_in_its_body_is_open_here_only_when_triage_keeps_it_open(self):
        for name, status, body in (('bitti', 'status: open\n', 'Durum: Tamamlandı'), ('durumsuz', '', '**Status:** done'),
                                   ('cumle', '', 'Durum: eski vana sızdırıyor'), ('aktif', 'status: active\n', 'Durum: Tamamlandı')):
            self.write(f'tasks/{name}.md', f'---\nid: g-{name}\nkind: task\n{status}---\n# {name}\n\n{body}\n')
        self.core.run('sync')
        data = self.api('gorevler')
        self.assertEqual({g['id'] for g in data['gorevler'] if g['acik']}, {'acik-gorev', 'g-aktif', 'g-cumle'})
        self.assertEqual(data['acik_sayilari']['toplam'], self.api('gozden-gecir')['gorevler']['open_count'])

    def test_the_status_of_a_task_file_without_id_or_revision_can_change_here(self):
        for name, fields in (('hicbiri', ''), ('yalniz-id', 'id: el-id\n'), ('yalniz-revision', 'revision: 1\n')):
            self.write(f'tasks/{name}.md', f'---\n{fields}kind: task\ntitle: {name}\nstatus: active\n---\nKira.\n')
        self.core.run('sync')
        tasks = {g['kaynak']: g for g in self.api('gorevler')['gorevler']}
        for name in ('hicbiri', 'yalniz-id', 'yalniz-revision'):
            source = f'tasks/{name}.md'
            task = tasks[source]
            done = self.api('gorev/durum', dict(id=task['id'], revizyon=task['revizyon'], durum='done'))
            self.assertEqual(done['gorev']['durum'], 'done')
            self.assertRegex((self.vault / source).read_text(encoding='utf-8'), r'(?s)done.*Kira\.')
        conflict = self.api('gorev/durum', dict(id='acik-gorev', revizyon=7, durum='done'), 409)
        self.assertIn('current revision is 1', conflict['mesaj'])

    def test_page_writes_do_not_belong_to_the_launching_agent(self):
        # #212 and #385. Inspect the environment *during* the CLI call and the files left afterwards.
        headers = self.write_headers(*self.login())
        variables = ('CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID',
                     'OPENCODE_SESSION_ID', 'CODEX_THREAD_ID')
        original = self.core.cli.main
        reminders = self.state / 'receipt-reminders'

        def observe(*args, **kwargs):
            seen.append(os.environ.get(key))
            return original(*args, **kwargs)

        for index, key in enumerate(variables):
            with self.subTest(key=key), patch.dict(os.environ, {key: 'ses_web'}):
                seen = []
                with patch.object(self.core.cli, 'main', observe):
                    response, body = self.request('POST', '/api/gorev', headers,
                                                  {'baslik': f'Sayfadan görev {index}', 'sorumlu': 'ben'})
                self.assertEqual(response.status, 200, body)
                self.assertEqual(os.environ[key], 'ses_web')
                self.assertEqual(seen, [None])
                self.assertEqual(list(reminders.glob('*.edited')) + list(reminders.glob('*.cli')), [])
                self.assertFalse((self.state / 'writes.sqlite3').exists())

        # Direct CLI writes still mark the respective sessions.
        for index, key in enumerate(variables[:3], 1):
            with patch.dict(os.environ, {key: f'session-{index}'}):
                meta = dict(id=f'cli-{index}', title='CLI görevi', status='inbox', owner='ben')
                request = dict(source=f'tasks/cli-{index}.md', text='CLI görevi.', metadata=meta)
                path = self.state / 'cli-istek.json'
                path.write_text(json.dumps(request), encoding='utf-8')
                args = ['--vault', str(self.vault), '--state', str(self.state), 'task-create', '--file', str(path)]
                self.assertEqual(CLI.main(args, return_result=True)[1], 0)
                self.assertEqual(len(list(reminders.glob('*.edited'))), index)
        self.assertTrue(list(reminders.glob('*.cli')))

    def test_sync_and_compact_are_the_cli_commands(self):
        self.assertEqual(self.api('esitle', {})['durum'], 'succeeded')
        self.api('hafiza/sikistir', {})
        self.api('hafiza')


class WebRuntimeChangeTest(WebFixture):
    def stopped(self, path, body=None):
        error = self.api(path, body, 409)
        self.thread.join(timeout=10)
        self.assertFalse(self.thread.is_alive())
        return error['mesaj']

    def test_stamp_change_stops_writes(self):
        self.api('gorevler')
        before = self.task_files()
        self.write('.beyin-version', '9.9.9\n')
        self.assertIn('beyin.py web ac', self.stopped('gorev', dict(baslik='Sürüm değişince', sorumlu='ben')))
        self.assertEqual(self.task_files(), before)

    def test_unfinished_update_stops_reads_before_stamp_change(self):
        self.api('gorevler')
        (self.state / 'update-journal.json').write_bytes(b'{}')
        self.assertIn('beyin.py recover', self.stopped('gorevler'))

    def test_reads_stop_only_when_stamp_changes(self):
        self.write('.beyin-version', '')
        self.api('gorevler')
        self.write('.beyin-version', '3.12.0\n')
        self.stopped('gorevler')


class WebReadOnlyTest(WebFixture):
    read_only = True

    def test_read_only_mode_refuses_every_write_and_keeps_reads(self):
        before = self.task_files()
        for path, body in (('gorev', dict(baslik='x', sorumlu='ben')),
                           ('gorev/durum', dict(id='acik-gorev', revizyon=1, durum='done')),
                           ('esitle', {}), ('hafiza/sikistir', {})):
            self.api(path, body, 403)
        self.assertEqual(self.task_files(), before)
        self.assertEqual([t['id'] for t in self.api('gorevler')['gorevler']], ['acik-gorev'])
        _, page = self.request('GET', '/', {'Cookie': self.session[0]})
        self.assertIn(b'name="beyin-salt-okunur" content="1"', page)


class WebSnippetTest(unittest.TestCase):
    def test_snippet_precedence_and_bounds(self):
        cases = [
            ('2026-02-10: Ön görüşme. ' + 'Görüşme notları. ' * 30 + '2026-04-15: Teslim günü.',
             '2026-04-15', '2026-04-15: Teslim günü.', '2026-02-10'),
            ('Sergi açılışı ertelendi. ' + 'Etkinlik bilgileri. ' * 30 + 'Şube açılışı cuma günü.',
             'sube acilisi', 'Şube açılışı cuma günü.', 'Sergi açılışı'),
        ]
        for text, query, wanted, unwanted in cases:
            with self.subTest(query=query):
                snippet = web._snippet(text, query)
                self.assertIn(wanted, snippet)
                self.assertNotIn(unwanted, snippet)

        missing = 'Şube bilgileri. ' + 'Etkinlik notları. ' * 30 + 'Sergi açılışı cuma günü.'
        self.assertEqual(web._snippet(missing, 'sube acilisi'), web._snippet(missing, 'acilisi'))

        for query, earlier, target in [('5 Nisan', '2 Nisan', '5 Nisan'), ('2026-4-1', '2026-2-1', '2026-4-1'),
                                       ('bilet  iadesi', 'ürün iadesi', 'bilet iadesi')]:
            with self.subTest(query=query):
                text = earlier + ' ayrıntıları. ' + 'Geçmiş görüşme. ' * 30 + target + ' onaylandı.'
                self.assertIn(target + ' onaylandı.', web._snippet(text, query))

        for count in (10, 23):
            with self.subTest(count=count):
                text = 'Ön bilgi. ' * count + 'Işık ayarı'
                self.assertEqual(web._snippet(unicodedata.normalize('NFD', text), 'isik'), text)

        late = 'Ön bilgi. ' * 24 + 'Işık ayarı'
        self.assertEqual(web._snippet(late, 'isik'), '…' + late[-240:])
        mid = 'Ön bilgi. ' * 20 + 'Işık ayarı' + ' Son bilgi.' * 20
        self.assertEqual(web._snippet(mid, 'isik'), '…' + mid[120:360] + '…')


class WebAssetTest(unittest.TestCase):
    def test_page_script_and_style_load_nothing_from_the_network(self):
        assets = ui.index_page('csrf', False) + ui.unlock_page(True) + ui.APP_JS + ui.APP_CSS
        self.assertNotRegex(assets, r'(?i)https?://|//[a-z0-9.-]+\.[a-z]{2,}/|@import|url\(')
        self.assertNotIn('innerHTML', ui.APP_JS)
        self.assertNotIn('insertAdjacentHTML', ui.APP_JS)
        self.assertNotRegex(ui.APP_JS, r'\beval\(|new Function|document\.write')
        for page in (ui.index_page('csrf', False), ui.unlock_page(False)):
            self.assertNotRegex(page, r'<script>|<style|\sstyle=|\son[a-z]+=')  # CSP has no unsafe-inline

    def test_csrf_value_is_escaped_into_the_page(self):
        self.assertIn('content="a&quot;b"', ui.index_page('a"b', False))

    def test_task_creation_only_clears_the_unchanged_draft(self):
        handler = ui.APP_JS.split('async function gorevOlustur(event) {', 1)[1].split('\n  }', 1)[0]
        before, after = handler.split("await api('/api/gorev', veri);", 1)
        success = after.split('} catch', 1)[0]
        for field in ('baslik', 'aciklama'):
            with self.subTest(field=field):
                self.assertIn(f'{field}: form.{field}.value', before)
                self.assertEqual(success.count(f"form.{field}.value = '';"), 1)
        self.assertRegex(success, (
            r'if\s*\(form\.baslik\.value === veri\.baslik\s*&&\s*'
            r'form\.aciklama\.value === veri\.aciklama\)\s*\{\s*'
            r"form\.baslik\.value = '';\s*form\.aciklama\.value = '';\s*\}"))

    def test_hidden_elements_stay_hidden_whatever_their_display_rule(self):
        self.assertRegex(ui.APP_CSS, r'\[hidden\]\s*\{\s*display:\s*none\s*!important')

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


class WebLifecycleTest(WebCase):
    def test_start_status_and_stop(self):
        self.assertEqual(self.call('durum'), (0, [{'durum': 'calismiyor', 'eski_kayit': False}]))
        running, opened, output = self.start('--no-browser')
        self.assertEqual(web.server_state(running), 'running')
        reopened = web.launch_url(running)
        self.assertNotIn(running['token'], reopened)
        self.assertTrue(reopened.startswith(f"http://127.0.0.1:{running['port']}/?token="))
        if os.name != 'nt':
            self.assertEqual((self.state / 'web' / web.RUNNING).stat().st_mode & 0o777, 0o600)
        self.assertEqual(web.status(self.state)['durum'], 'calisiyor')
        self.assertNotIn('token', json.dumps(web.status(self.state)))
        self.assertEqual(web.stop(self.state)['durum'], 'durduruldu')
        self.serving.join(timeout=10)
        self.assertFalse(self.serving.is_alive())
        opened.assert_not_called()
        started = json.loads(output.getvalue().splitlines()[0])
        self.assertEqual(started['durum'], 'basladi')
        self.assertTrue(started['adres'].startswith('http://127.0.0.1:'))
        self.assertIsNone(web.read_running(self.state))
        # A record left by a killed server is stale: status says so, stop clears it.

    def test_stop_keeps_the_record_while_a_server_turns_busy_during_shutdown(self):
        running, _, _ = self.start('--no-browser')
        # Hold the shutdown POST after liveness has succeeded. Subsequent probes time out
        # while the real single-threaded server is occupied. Release it for a normal retry.
        entered, release = threading.Event(), threading.Event()

        def busy(handler):
            entered.set()
            release.wait(30)

        self.addCleanup(release.set)
        with patch.object(web.Handler, 'do_POST', busy):
            stopped = web.stop(self.state)
            self.assertTrue(entered.is_set())
            self.assertEqual(stopped['durum'], 'mesgul')
            self.assertEqual(web.read_running(self.state), running)
        release.set()
        wait_for(lambda: web.server_state(running) == 'running')
        self.assertEqual(web.stop(self.state)['durum'], 'durduruldu')
        self.serving.join(timeout=10)
        self.assertFalse(self.serving.is_alive())
        self.assertIsNone(web.read_running(self.state))

    def test_a_dead_owner_record_on_a_port_that_never_answers_is_stale(self):
        # After a crash another program can take the port, accept and never answer HTTP.
        with contextlib.closing(socket.socket()) as squatter:
            squatter.bind(('127.0.0.1', 0))
            squatter.listen(8)
            (self.state / 'web').mkdir(parents=True)
            record = {'schema': 1, 'port': squatter.getsockname()[1], 'pid': dead_pid(), 'token': 'x',
                      'read_only': False, 'started_at': 1}
            (self.state / 'web' / web.RUNNING).write_text(json.dumps(record), encoding='utf-8')
            self.assertEqual(web.status(self.state), {'durum': 'calismiyor', 'eski_kayit': True})
            self.assertEqual(web.stop(self.state), {'durum': 'calismiyor', 'eski_kayit_temizlendi': True})
        self.assertIsNone(web.read_running(self.state))

    def test_read_only_request_never_opens_a_running_write_enabled_server(self):
        running, _, output = self.start('--no-browser')
        self.assertFalse(running['read_only'])
        code, lines = self.call('ac', '--read-only')
        self.assertEqual(code, 1)
        self.assertEqual([line['durum'] for line in lines], ['hata'])
        self.assertNotIn('adres', lines[0])
        self.assertEqual(web.read_running(self.state), running)
        # The refusal issued no new launch link: the first one still opens the page once.
        first = json.loads(output.getvalue().splitlines()[0])['adres']
        self.assertEqual(exchange(running['port'], 'GET', first[first.index('/?token='):])[0].status, 303)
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

    def test_state_flag_expands_tilde(self):
        fake_home = self.root / 'home'
        expected_state = fake_home / 'web-state'
        expected_state.mkdir(parents=True)
        with patch.dict(os.environ, {'HOME': str(fake_home), 'USERPROFILE': str(fake_home)}), \
                patch.object(web, 'status', return_value={'durum': 'kapali'}) as mock_status, \
                contextlib.redirect_stdout(io.StringIO()):
            code = web.main(['--json', '--vault', str(self.vault), '--state', '~/web-state', 'durum'], cli=CLI)
        self.assertEqual(code, 0)
        mock_status.assert_called_once_with(expected_state.resolve())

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
        for command in ('durum', '--help'):
            code, output = legacy(command, newline='\r\n')
            self.assertEqual(code, 0)
            self.assertIn(b'\r\n', output)
            self.assertNotIn(b'\r\r\n', output)
        with contextlib.closing(socket.socket()) as taken:
            taken.bind(('127.0.0.1', 0))
            taken.listen(1)
            port = taken.getsockname()[1]
            code, output = legacy('--json', 'ac', '--no-browser', '--port', str(port))
        self.assertEqual(code, 1)
        self.assertTrue(output.isascii())
        self.assertIn(str(port), json.loads(output)['mesaj'])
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


class WebInstalledEntryTest(WebCase):
    def test_bom_and_invalid_bytes(self):
        for data, version in ((b'\xef\xbb\xbf3.34.0\r\n', '3.34.0'), (b'\xff\xfe\x80\x81', None)):
            (self.vault / '.beyin-version').write_bytes(data)
            self.assertEqual(web.Core(self.vault, self.state, CLI).version(), version)

    def test_standalone_status_follows_bom_runtime_pin(self):
        running = self.state / 'web' / web.RUNNING
        running.parent.mkdir()
        payload = {'port': 1, 'token': 'synthetic', 'read_only': True}
        running.write_text(json.dumps(payload), encoding='utf-8-sig')
        self.assertEqual(web.read_running(self.state), payload)
        for encoding in ('utf-8', 'utf-8-sig'):
            (self.vault / '.beyin-runtime.json').write_text(json.dumps(dict(state=str(self.state))), encoding=encoding)
            args = ['--vault', self.vault, '--json', 'durum']
            result = run_here(SCRIPTS / 'beyin_v3_web.py', args, self.vault, isolated_env(self.root / 'home'))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {'durum': 'calismiyor', 'eski_kayit': True})
            self.assertTrue(running.is_file())

    def test_install_is_opt_in_and_terminal_never_prints_token(self):
        vault, state = self.vault, self.state
        env = dict(isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1')
        result = install(vault, state, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((state / 'web').exists())
        for hooks in ('.claude/settings.local.json', '.codex/hooks.json', '.kiro/hooks/beyin-v3.json'):
            self.assertNotIn(b'beyin_v3_web', (vault / hooks).read_bytes())
        for launcher in vault.iterdir():
            if launcher.is_file() and launcher.suffix in ('.command', '.cmd', '.bat', '.sh', '.desktop', '.lnk'):
                self.assertNotIn(b' web', launcher.read_bytes())

        def run(*args, code=0, runner=run_here):
            result = runner(vault / 'beyin.py', ['web', *args], vault, env)
            self.assertEqual(result.returncode, code, result.stderr)
            return result.stdout.decode()

        self.assertEqual(json.loads(run('durum', '--json')), {'durum': 'calismiyor', 'eski_kayit': False})
        env['PYTHONIOENCODING'] = 'cp1252'
        self.assertIn('çalışmıyor', run('durum', runner=run_python))
        server = subprocess.Popen([sys.executable, str(vault / 'beyin.py'), 'web', 'ac', '--no-browser'],
                                  cwd=vault, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: server.poll() is None and server.kill())
        wait_for(lambda: (info := web.read_running(state)) and web.server_state(info) == 'running', 30)
        self.assertIn('http://127.0.0.1:', run('durum'))
        address = urlsplit(json.loads(run('ac', '--no-browser', '--json'))['adres'])
        self.assertEqual(address.hostname, '127.0.0.1')
        for expected in (303, 401):
            response, _ = exchange(address.port, 'GET', address.path + '?' + address.query)
            self.assertEqual(response.status, expected)
        manual = run('ac', '--no-browser')
        self.assertIn('durduruldu', run('durdur'))
        output, error = server.communicate(timeout=30)
        self.assertEqual(server.returncode, 0, error)
        self.assertIn(b'http://127.0.0.1:', output)
        for text in (manual, output.decode()):
            self.assertIn('beyin.py web ac --no-browser --json', text)
            self.assertNotIn('token=', text)
        self.assertIsNone(web.read_running(state))
        with contextlib.closing(socket.socket()) as taken:
            taken.bind(('127.0.0.1', 0))
            taken.listen(1)
            port = taken.getsockname()[1]
            error = run('ac', '--no-browser', '--port', str(port), '--json', code=1)
        self.assertTrue(error.isascii())
        self.assertIn(str(port), json.loads(error)['mesaj'])
        self.assertIsNone(web.read_running(state))

    def test_release_carries_the_web_and_usage_modules(self):
        package = build_package(self.root / 'release.zip', '9.9.9', isolated_env(self.root / 'home'))
        _, files = load_updater().validate_package(package)
        for module in ('web', 'web_ui', 'usage'):
            self.assertIn(f'template/.claude/scripts/beyin_v3_{module}.py', files)
        self.assertNotIn('evaluate_v3_usage.py', {Path(name).name for name in files})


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
        data = self.api('gozden-gecir')
        self.assertEqual(data['inbox']['folders'][0]['notes'], 1)
        [thread] = data['bayat_konular']
        self.assertEqual((thread['path'], thread['last_date']), (topic, '2020-01-01'))
        stale = {row['path']: row for row in data['gorevler']['stale_tasks']}
        self.assertGreater(stale[task]['age_days'], 14)
        self.assertEqual(stale[task]['record_id'], 'review-old-task')
        self.assertNotIn('record_id', stale[replaced_task])
        self.api('kayit?id=review-replaced-task', status=404)
        self.assertEqual(thread['record_id'], self.record_ids()[topic])
        self.assertEqual(self.api('kayit?id=review-old-task')['kaynak'], task)

    def test_draft_order_privacy_and_turkish_status(self):
        for name, fields in [('second', 'status: draft\ncreated_at: 2026-11-18T12:00:00'),
                             ('first', 'status: taslak\ncreated_at: 2026-11-18T10:00:00'),
                             ('private', 'status: draft\nvisibility: private'),
                             ('active', 'status: active\ndurum: taslak')]:
            self.write(f'notes/{name}.md', f'---\ntitle: {name}\n{fields}\n---\nDraft body\n')
        self.core.run('sync')
        self.assertEqual([t['baslik'] for t in self.api('gozden-gecir')['taslaklar']], ['first', 'second'])
        self.write('notes/durum.md', '---\ntitle: Taslağım\ndurum: Taslak\n---\nGövde\n')
        self.core.run('sync')
        drafts = self.api('gozden-gecir')['taslaklar']
        self.assertIn(('Taslağım', 'Taslak'), [(t['baslik'], t['durum']) for t in drafts])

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

        data = self.api('gozden-gecir')
        undated = {row['path']: row for row in data['gorevler']['undated_tasks']}
        self.assertEqual(list(undated), ['tasks/replaced.md', 'tasks/undated.md'])
        self.assertEqual(data['gorevler']['undated_count'], 2)
        self.assertEqual(undated['tasks/undated.md']['record_id'], 'undated')
        self.assertNotIn('record_id', undated['tasks/replaced.md'])
        [thread] = data['tarihsiz_konular']
        self.assertEqual((thread['path'], thread['title']), (topic, 'Thread: Undated topic'))
        self.assertEqual(thread['record_id'], self.record_ids()[topic])
        self.assertNotIn('hidden-', json.dumps(data))

        self.write(topic, '---\nvisibility: private\n---\n' + threads)
        data = self.api('gozden-gecir')
        self.assertEqual(data['tarihsiz_konular'], [])
        self.assertNotIn('Undated topic', json.dumps(data))


class WebTaskSummaryTest(WebCase):
    def test_task_titles_distinguish_tags_and_user_text(self):
        cases = [('#etiket', 't0'), ('#gorev #acil\n\n# Faturayı öde', 'Faturayı öde'), ('#etiket\nDüz metin', 'Düz metin'),
                 ('C# notları', 'C# notları'), ('Süt al # not', 'Süt al # not'), ('# C# ve F#', 'C# ve F#'),
                 ('## Kural ##', 'Kural'), ('#1 öncelik: fatura', '#1 öncelik: fatura')]
        for i, (text, _) in enumerate(cases):
            self.write(f'tasks/t{i}.md', f'---\nid: t{i}\nkind: task\nstatus: active\n---\n{text}\n')
        core = web.Core(self.vault, self.state, CLI)
        core.run('sync')
        self.assertCountEqual([r['baslik'] for r in core.tasks()['gorevler']], [title for _, title in cases])

    def test_the_form_of_a_task_is_not_on_the_board(self):
        for source, title in (('📋 Templates/Görev.md', '"{{title}}"'), ('Projeler/teklif.md', 'Teklif')):
            self.write(source, f'---\nkind: task\nstatus: active\ntitle: {title}\n---\nMetin.\n')
        core = web.Core(self.vault, self.state, CLI)
        core.run('sync')
        self.assertEqual([row['baslik'] for row in core.tasks()['gorevler']], ['Teklif'])

    def test_due_aliases_survive_cut_and_ties_use_turkish_alphabet(self):
        words = ['Ada', 'Çilek', 'Demir', 'Işık', 'İzmir', 'Öneri', 'Zeytin']
        for number, title in enumerate(reversed(words)):
            date = 'due' if title == 'Ada' else 'due_at'
            self.write(f'tasks/g{number}.md', f'---\nid: g{number}\nkind: task\ntitle: {title}\n'
                       f'status: waiting\n{date}: 2026-12-25\n---\nGövde\n')
        self.write('tasks/a.md', '---\nid: a\nkind: task\nstatus: active\n---\n# A\n')
        self.write('tasks/b.md', '---\nid: b\nkind: task\nstatus: active\ndue_at: 2026-12-28\n---\n# B\n')
        core = web.Core(self.vault, self.state, CLI)
        core.run('sync')
        self.assertEqual([row['baslik'] for row in core.tasks()['gorevler'][:len(words)]], words)
        with patch.object(web, 'MAX_TASKS', 1):
            self.assertEqual([(r['baslik'], r['bitis']) for r in core.tasks()['gorevler']], [('Ada', '2026-12-25')])


class WebReviewNavigationTest(unittest.TestCase):
    def test_page_opens_on_the_home_view_only(self):
        page = ui.index_page('x', False)
        sections = re.findall(r'<section id="gorunum-([a-z-]+)" class="[^"]+"( hidden)?>', page)
        self.assertEqual([name for name, hidden in sections if not hidden], ['bugun'])
        self.assertEqual(sorted(name for name, _ in sections), sorted(re.findall(r'data-gorunum="([a-z-]+)"', page)))

    @unittest.skipUnless(shutil.which('node'), 'Node.js is only needed for this browser-side test')
    def test_browser_behavior(self):
        for scenario in ('review_navigation', 'home', 'receipt_count', 'task_board', 'withheld'):
            with self.subTest(scenario=scenario):
                script = Path(__file__).with_name(f'v3_web_{scenario}_test.js')
                completed = subprocess.run(['node', str(script)], input=ui.APP_JS, encoding='utf-8',
                                           capture_output=True, timeout=60)
                self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)


QUOTES = "'‘’‚‛"
PANEL_FILES = ('panel.py', 'usage.py', 'jev.py', 'static/panel.css', 'static/panel.js')
# Real folder names: a Turkish possessive with a typographic apostrophe, every PowerShell quote,
# and a name that would run a statement if a quote closed the literal early.
VAULT_NAMES = ('Ayşe’nin Beyni', "q ' ‘ ’ ‚ ‛ q", 'Ekip’; New-Item -ItemType File PWNED; & ’x',)


class UsagePanelPowerShellQuoteTest(WebCase):
    def make_vault(self, name, panel_source='# panel\n'):
        vault = self.root / name
        panel = vault / 'scripts/kullanim-paneli'
        (panel / 'static').mkdir(parents=True)
        for file in PANEL_FILES:
            (panel / file).write_text(panel_source if file == 'panel.py' else '#\n', encoding='utf-8')
        state = self.root / ('state ' + name)
        state.mkdir()
        return web.Core(vault, state, CLI)

    def test_windows_command_keeps_every_vault_path_one_powershell_literal(self):
        for name in VAULT_NAMES:
            with self.subTest(name=name):
                core = self.make_vault(name)
                with patch.object(web, 'os', wraps=os) as windows:
                    windows.name = 'nt'
                    result = core.usage_panel()
                self.assertTrue(result['kurulu'])
                self.assertEqual(result['kabuk'], 'PowerShell')
                command = result['komut']
                expected = [sys.executable, '-I', str(core.vault / 'scripts/kullanim-paneli/panel.py'),
                            'ac', '--state', str(core.state)]
                # Match the entire line: no unquoted tokens, and every quote inside a literal must be doubled.
                literal = rf"[{QUOTES}]((?:[^{QUOTES}]|[{QUOTES}][{QUOTES}])*)[{QUOTES}]"
                self.assertRegex(command, rf"\A&(?: +{literal})+\Z")
                args = [re.sub(rf"([{QUOTES}])[{QUOTES}]", r"\1", text) for text in re.findall(literal, command)]
                self.assertEqual(args, expected)

    @unittest.skipUnless(os.name == 'nt' and (shutil.which('pwsh') or shutil.which('powershell')),
                         'PowerShell runs only on the Windows CI job')
    def test_powershell_passes_the_shown_command_arguments_intact(self):
        shell = shutil.which('pwsh') or shutil.which('powershell')
        out = self.root / 'argv.json'
        probe = ('import json, sys\n'
                 f'open({str(out)!r}, "w", encoding="utf-8").write(json.dumps(sys.argv))\n')
        for name in VAULT_NAMES:
            with self.subTest(name=name):
                out.unlink(missing_ok=True)
                core = self.make_vault(name, probe)
                command = core.usage_panel()['komut']
                encoded = base64.b64encode(command.encode('utf-16-le')).decode('ascii')
                proc = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                                      cwd=self.root, env=inherited_env(), capture_output=True, timeout=120)
                self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', 'replace'))
                panel = str(core.vault / 'scripts/kullanim-paneli/panel.py')
                self.assertEqual(json.loads(out.read_text(encoding='utf-8')), [panel, 'ac', '--state', str(core.state)])
                self.assertFalse((self.root / 'PWNED').exists())


SECRET_TOK = 'ghp_1234567890abcdef1234567890abcdef1234'
CUSTOM_TOK = 'CUSTOM_SECRET_PATTERN_998877'


def _filter_answer(core, handler, *arguments):
    from types import SimpleNamespace
    request, sent = web.Handler.__new__(web.Handler), []
    request.server, request._json = SimpleNamespace(core=core), lambda *given: sent.append(given)
    request._route(handler, *arguments)
    return sent[0]


class WebSecretFilterTests(WebCase):
    def setUp(self):
        super().setUp()
        self.write('notes/n1.md', f'---\nid: n1\ntitle: Note {SECRET_TOK}\nstatus: taslak\nvisibility: internal\n'
                   f'---\n\nVisible text {SECRET_TOK} and {CUSTOM_TOK}\n')
        self.write('tasks/t1.md', f'---\nid: t1\ntitle: Task {SECRET_TOK}\nkind: task\nstatus: active\n'
                   f'owner: owner1\n---\n\nTask details {CUSTOM_TOK}\n')
        self.core = web.Core(self.vault, self.state)

    def test_web_endpoints_redact_when_secret_filter_enabled(self):
        self.core.run('preferences', '--secret-filter', 'on')
        (self.state / 'secret-patterns.txt').write_text(CUSTOM_TOK + '\n', encoding='utf-8')
        self.core.sync()
        for handler, *arguments in (
            (self.core.tasks,), (self.core.search, 'Visible'), (self.core.record, 'n1'),
            (self.core.record, 't1'), (self.core.receipts,), (self.core.review,),
            (self.core.create_task, {'baslik': f'New {SECRET_TOK}', 'sorumlu': 'owner1', 'aciklama': CUSTOM_TOK}),
        ):
            status, payload = _filter_answer(self.core, handler, *arguments)
            self.assertEqual(status, 200, payload)
            serialized = json.dumps(payload, ensure_ascii=False)
            self.assertNotIn(SECRET_TOK, serialized)
            self.assertNotIn(CUSTOM_TOK, serialized)

    def test_web_endpoints_fail_closed_on_corrupt_patterns(self):
        self.core.run('preferences', '--secret-filter', 'on')
        self.core.sync()
        (self.state / 'secret-patterns.txt').write_bytes(b'\xff\xfe\x00invalid')
        status, payload = _filter_answer(self.core, self.core.record, 'n1')
        self.assertEqual(status, 500)
        self.assertNotIn(SECRET_TOK, json.dumps(payload))
        with patch.object(Path, 'read_text', side_effect=PermissionError(13, 'Permission denied')):
            status, payload = _filter_answer(self.core, self.core.record, 'n1')
        self.assertEqual(status, 500)
        self.assertIn('secret-patterns.txt okunamadı', payload['mesaj'])
        self.assertIn('okuma iznini geri verin', payload['mesaj'])

    def test_web_endpoints_keep_text_when_secret_filter_disabled(self):
        self.core.sync()
        self.assertIn(SECRET_TOK, _filter_answer(self.core, self.core.record, 'n1')[1]['metin'])


RACE_NODE_SCRIPT = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor() {
    this.children = [];
    this.value = this.textContent = '';
    this.events = {};
    this.classList = { add() {}, toggle() {} };
  }
  get firstChild() { return this.children[0]; }
  append(...items) { this.children.push(...items.filter(Boolean)); }
  removeChild(child) { this.children.splice(this.children.indexOf(child), 1); }
  setAttribute() {}
  addEventListener(name, handler) { (this.events[name] ??= []).push(handler); }
  dispatch(name) { for (const f of this.events[name]) f({ preventDefault() {} }); }
  text() { return [this.textContent, ...this.children.map(c => c.text ? c.text() : c)].join(' '); }
}
const nodes = {};
const get = id => nodes[id] ??= Object.assign(new Element(), { id });
function listen(name, handler) { this[name] = handler; }
const window = { location: { hash: '#arama', replace() {} }, addEventListener: listen };
const document = {
  querySelector: () => ({ content: '1' }),
  querySelectorAll: s => s === '.gorunum' ? ['gorunum-arama', 'gorunum-makbuzlar'].map(get) : [],
  getElementById: get, createElement: () => new Element(), addEventListener: listen,
  createTextNode: text => Object.assign(new Element(), { textContent: String(text) }),
};
const pending = new Map();
const fetch = url => url === './api/durum'
  ? Promise.resolve({ ok: true, json: async () => ({ kasa: 'sentetik', bosta_kapanma_dk: 30 }) })
  : new Promise(resolve => pending.set(url, resolve));
vm.runInNewContext(fs.readFileSync(0, 'utf8'), { Node: Element, window, document, fetch, setTimeout, clearTimeout });
document.DOMContentLoaded();

function next(prefix) {
  const url = [...pending.keys()].find(key => key.startsWith('./api/' + prefix));
  assert.ok(url, prefix);
  const resolve = pending.get(url);
  pending.delete(url);
  return async data => {
    resolve({ ok: true, status: 200, json: async () => data });
    await new Promise(done => setImmediate(done));
  };
}
function search(query) {
  get('arama-sorgu').value = query;
  get('arama-formu').dispatch('submit');
  return next('ara?q=' + query);
}
async function main() {
  const results = get('arama-sonuclari');
  const note = (id, baslik) => ({ id, baslik, kaynak: 'notes/' + id + '.md', tur: 'note', ozet: baslik });
  const a = note('a', 'Yeni Kayıt'), b = note('b', 'Diğer Kayıt');
  const old = search('eski'), recent = search('yeni');
  await recent({ sonuclar: [a, b] });
  await old({ sonuclar: [note('c', 'Eski Kayıt')] });
  assert.equal(results.children.length, 2);
  assert.match(results.text(), /Yeni Kayıt/);
  assert.doesNotMatch(results.text(), /Eski Kayıt/);

  results.children[0].dispatch('click');
  results.children[1].dispatch('click');
  await next('kayit?id=b')({ ...b, metin: 'GÜNCEL METİN' });
  await next('kayit?id=a')({ ...a, metin: 'BAYAT METİN' });
  assert.match(get('onizleme-baslik').textContent, /Diğer Kayıt/);
  assert.equal(get('onizleme').textContent, 'GÜNCEL METİN');

  async function navigate(hash) {
    window.location.hash = hash;
    window.hashchange();
    if (hash === '#makbuzlar') await next('makbuzlar')({ makbuzlar: [], toplam: 0, gun: 14 });
  }
  const izmir = search('izmir');
  await navigate('#makbuzlar');
  await izmir({ sonuclar: [note('izmir', 'İzmir')] });
  await navigate('#arama');
  assert.match(results.text(), /İzmir/);
  results.children[0].dispatch('click');
  const detail = next('kayit?id=izmir');
  await navigate('#makbuzlar');
  await navigate('#arama');
  await detail({ baslik: 'İzmir', kaynak: 'İzmir.md', metin: 'Çeşme' });
  assert.equal(get('onizleme').textContent, 'Çeşme');
}
main().catch(err => { console.error(err); process.exit(1); });
"""


@unittest.skipUnless(shutil.which('node'), 'node is required for web UI JS test')
class WebSearchRaceTest(unittest.TestCase):
    def test_search_and_preview_ignore_stale_responses(self):
        result = subprocess.run(['node', '-e', RACE_NODE_SCRIPT], input=ui.APP_JS, encoding='utf-8',
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


KOPRU_SCRIPT = ROOT / 'extras/web-kopru/web_kopru.py'
kopru_bridge = load(KOPRU_SCRIPT, 'web_kopru_partial_test')


class WebKopruTest(HomeCase):
    def setUp(self):
        super().setUp()
        self.vault, self.state = self.home / 'kasa-Şule', self.home / 'state'
        self.out, self.config = self.home / 'ozet.md', self.home / 'kopru.json'
        self.state.mkdir()
        self.config.write_text('{}', encoding='utf-8')
        self.note('🔮 850-Companion/Core.md', 'Merhaba')

    def note(self, name, text, visibility='public'):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'---\nvisibility: {visibility}\n---\n{text}\n', encoding='utf-8')

    def bridge(self, *args, code=0):
        result = run_here(KOPRU_SCRIPT, [*args, '--json'], self.work, isolated_env(self.home))
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        return json.loads(result.stdout)

    def summary(self, code=0):
        return self.bridge('ozet', '--vault', '~/kasa-Şule', '--config', '~/kopru.json', '--state', '~/state',
                           '--out', '~/ozet.md', code=code)

    def test_kontrol_and_ozet_find_vault_config_state_and_output(self):
        info = self.bridge('kontrol', '--vault', '~/kasa-Şule', '--config', '~/kopru.json')
        self.assertTrue(info['vault_ok'])
        self.assertEqual(info['config'], 'valid')
        self.assertEqual(self.summary()['out'], str(self.out))
        self.assertIn('Merhaba', self.out.read_text(encoding='utf-8'))

    def test_unknown_user_home_is_still_answered_as_json(self):
        self.assertEqual(self.bridge('ozet', '--vault', '~yokboylebiri/kasa', '--dry-run', code=1),
                         {'status': 'error', 'error': 'invalid_vault'})

    def test_ayristir_expands_tilde_file_and_dir(self):
        inbox = self.home / 'gelen notlar'
        inbox.mkdir()
        (inbox / 'not.md').write_text('icerik', encoding='utf-8')
        for flag, path in (('--file', '~/gelen notlar/not.md'), ('--dir', '~/gelen notlar')):
            with self.subTest(flag=flag):
                self.assertEqual(self.bridge('ayristir', flag, path, '--state', '~/state')['files_scanned'], 1)

    def test_excluded_notes_are_absent_from_both_report_and_file(self):
        for folder, rule in (('gunluk-notlar', 'gunluk-notlar'), ('KİŞİSEL', 'kişisel')):
            with self.subTest(folder=folder):
                hidden, public = folder + '/ic-not.md', 'public-notes/acik.md'
                self.note(hidden, 'GIZLI-HARIC-ICERIK', 'internal')
                self.note(public, 'PAYLASILABILIR-ICERIK')
                self.config.write_text(json.dumps({'ek_notlar': [hidden, public]}), encoding='utf-8')
                (self.state / 'index.json').write_text(json.dumps({'excluded_dirs': [rule]}), encoding='utf-8')
                report = self.summary()
                summary = self.out.read_text(encoding='utf-8')
                self.assertNotIn('GIZLI-HARIC-ICERIK', summary)
                self.assertIn('PAYLASILABILIR-ICERIK', summary)
                self.assertIn({'source': hidden, 'reason': 'excluded_dir'}, report['skipped'])
                self.assertNotIn(hidden, report['included'])

    def test_root_only_exclusion_keeps_the_same_name_deeper(self):
        root, deeper = 'gunluk-notlar/ic.md', 'public-notes/gunluk-notlar/derin.md'
        self.note(root, 'GIZLI-HARIC-ICERIK', 'internal')
        self.note(deeper, 'DERIN-ICERIK')
        self.config.write_text(json.dumps({'ek_notlar': [root, deeper]}), encoding='utf-8')
        (self.state / 'index-root.json').write_text('{"root_excluded_dirs":["gunluk-notlar"]}', encoding='utf-8')
        self.summary()
        summary = self.out.read_text(encoding='utf-8')
        self.assertNotIn('GIZLI-HARIC-ICERIK', summary)
        self.assertIn('DERIN-ICERIK', summary)

    def test_open_tasks_leave_out_the_files_the_index_never_reads(self):
        for name in ('ev/kira.md', 'ev/kira (Ayşe conflicted copy 2026-10-06).md', 'AGENTS.md', '.taslak.md'):
            self.note('tasks/' + name, '# Başlık')
        self.assertEqual([p for p in self.summary()['included'] if p.startswith('tasks/')], ['tasks/ev/kira.md'])

    def test_invalid_exclusions_never_write_a_summary(self):
        self.note('tasks/gizli-gorev.md', '# GIZLI-GOREV', 'internal')
        for config in ('{"excluded_dirs":["tasks"]}', '{broken-json'):
            with self.subTest(config=config):
                (self.state / 'index.json').write_text(config, encoding='utf-8')
                report = self.summary(code=1)
                self.assertEqual(report['status'], 'error')
                if 'tasks' in config:
                    self.assertIn('index_exclusions_invalid', report['error'])
                self.assertFalse(self.out.exists())

    def test_invalid_secret_patterns_under_tilde_state_reports_real_error(self):
        patterns = self.state / 'secret-patterns.txt'
        patterns.write_text('ab\n', encoding='utf-8')
        report = self.summary(code=1)
        self.assertEqual(report['error'], 'secret_patterns_invalid')
        self.assertIn(str(patterns), report['mesaj'])
        self.assertIn('beklenen biçimde değil', report['mesaj'])
        self.assertNotIn('bulunamadı', report['mesaj'])
        self.assertFalse(self.out.exists())
        patterns.write_text('ORNEK-SIR-1234\n', encoding='utf-8')
        self.assertEqual(self.summary()['out'], str(self.out))


class WebKopruPartialDocsBlockTest(unittest.TestCase):
    def check_note(self, raw, rejected=None, **expected):
        notes, _ = kopru_bridge.parse_beyin_notu_blocks(raw, 'notes.md', rejected=rejected)
        note, = notes
        for key, value in dict(expected, trust='untrusted').items():
            self.assertEqual(note[key], value, key)

    def test_collapsed_fields_around_a_multiline_summary(self):
        self.check_note(r"\[BEYIN-NOTU\] tarih: 2026-12-11 proje: OSS tur: durum baslik: PR \#42"
                        "\nozet:\n- FastAPI \\+ PostgreSQL\n"
                        r"kararlar: - yok sonraki\_adim: Takip et ilgili\_not: yok \[/BEYIN-NOTU\]",
                        tarih='2026-12-11', proje='OSS', tur='durum', baslik='PR #42',
                        ozet=['FastAPI + PostgreSQL'], kararlar=['yok'], sonraki_adim='Takip et', ilgili_not='yok')
        self.check_note("[BEYIN-NOTU] tarih: 2026-12-15 proje: Demo tur: karar baslik: Mimari Secim\n"
                        "ozet:\n- Ilk madde\n- Ikinci madde\n"
                        "kararlar: - Onaylandi sonraki_adim: Uygula ilgili_not: mimari-not [/BEYIN-NOTU]",
                        proje='Demo', baslik='Mimari Secim', sonraki_adim='Uygula', ilgili_not='mimari-not')

    def test_unclosed_tag_is_reported_and_the_real_note_is_kept(self):
        skipped = []
        self.check_note("Ornek etiket: [BEYIN-NOTU] tarih: YYYY-MM-DD\n\n[BEYIN-NOTU]\ntarih: 2026-12-26\n"
                        "proje: Alpha\ntur: karar\nbaslik: Gercek not\nozet:\n- Madde 1\n[/BEYIN-NOTU]\n[BEYIN-NOTU] tarih: 2026-12-27",
                        skipped, tarih='2026-12-26', proje='Alpha', baslik='Gercek not', ozet=['Madde 1'])
        self.assertEqual(skipped, [dict(file='notes.md', reason='unclosed_block')])

    def test_inline_tag_and_field_mentions_are_part_of_the_value(self):
        for prefix, text in (('\n- ', '[BEYIN-NOTU] satir ici ornek olarak gecti'),
                             (' ', 'proje: Gamma ve baslik: Kontrol degerleri onaylandi')):
            self.check_note("[BEYIN-NOTU]\ntarih: 2026-12-26\nproje: Gamma\ntur: gorev\nbaslik: Kontrol\n"
                            f"ozet:{prefix}{text}\nkararlar:\n- Devam\n[/BEYIN-NOTU]\n",
                            proje='Gamma', ozet=[text])


class SlowClientTest(WebFixture):
    def seed(self):
        self.write('notes/a.md', '---\ntitle: A\n---\nbody\n')

    def setUp(self):
        super().setUp()
        self.dripping = threading.Event()
        self.addCleanup(self.dripping.set)

    def get(self, path='/app.css', timeout=8):
        response, body = self.request('GET', path, timeout=timeout)
        return response.status, body

    def drip(self, head, seconds=15.0, step=0.25):
        connection = socket.create_connection(('127.0.0.1', self.server.port), timeout=5)
        self.addCleanup(connection.close)
        result = {}
        opened = threading.Event()

        def run():
            start = time.monotonic()
            try:
                connection.sendall(head)
                opened.set()
                while not self.dripping.is_set() and time.monotonic() - start < seconds:
                    readable, _, _ = select.select([connection], [], [], step)
                    if readable and not connection.recv(4096):
                        result['closed'] = time.monotonic() - start
                        return
                    connection.sendall(b'X')
            except OSError:
                result['closed'] = time.monotonic() - start
            finally:
                opened.set()
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        opened.wait(5)
        time.sleep(0.05)
        return worker, result

    def test_slow_client_does_not_monopolize_requests_or_outlive_deadline(self):
        for head, deadline in [
            (b'GET /app.css HTTP/1.1\r\n', 1), (f'GET /app.css HTTP/1.1\r\nHost: {self.host}\r\nX-Dolgu: '.encode(), 1),
            (f'POST /api/kapat HTTP/1.1\r\nHost: {self.host}\r\nContent-Type: application/json\r\n'
             'Content-Length: 4000\r\n\r\n'.encode(), 3),
        ]:
            with self.subTest(head=head), patch.object(web, 'REQUEST_SECONDS', deadline):
                worker, result = self.drip(head, seconds=12)
                for _ in range(2):
                    status, body = self.get(timeout=6)
                    self.assertEqual(status, 200)
                    self.assertIn(b'{', body)
                worker.join(15)
                self.assertLess(result['closed'], deadline + 7)
                self.assertEqual(self.get()[0], 200)

    def test_stopping_is_not_held_by_a_dripping_client(self):
        self.drip(b'GET /app.css HTTP/1.1\r\n')
        stopping = threading.Thread(target=self.server.shutdown, daemon=True)
        stopping.start()
        stopping.join(6)
        self.assertFalse(stopping.is_alive(), 'shutdown waited for a client that never finished its request')

    def test_request_work_still_runs_one_at_a_time(self):
        original, lock = web.Handler.do_GET, threading.Lock()
        active, peak = [0], [0]

        def counted(handler):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            try:
                time.sleep(0.05)
                return original(handler)
            finally:
                with lock:
                    active[0] -= 1
        statuses = []
        with patch.object(web.Handler, 'do_GET', counted):
            workers = [threading.Thread(target=lambda: statuses.append(self.get(timeout=20)[0])) for _ in range(4)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(30)
        self.assertEqual(statuses, [200] * 4)
        self.assertEqual(peak[0], 1)

    def test_closing_lets_running_work_finish(self):
        original, entered, release = web.Handler.do_GET, threading.Event(), threading.Event()

        def slow(handler):
            entered.set()
            release.wait(20)
            return original(handler)
        answers = []
        with patch.object(web.Handler, 'do_GET', slow):
            client = threading.Thread(target=lambda: answers.append(self.get(timeout=30)[0]), daemon=True)
            client.start()
            self.assertTrue(entered.wait(10))
            self.server.shutdown()
            closing = threading.Thread(target=self.server.server_close, daemon=True)
            closing.start()
            closing.join(0.15)
            self.assertTrue(closing.is_alive(), 'the server closed under running work')
            release.set()
            closing.join(10)
            client.join(10)
        self.assertEqual(answers, [200])
        self.assertFalse(self.thread.is_alive())


NAVIGATION = {'Sec-Fetch-Mode': 'navigate', 'Sec-Fetch-Dest': 'document'}


def _liveness_req(port, method, path, headers=None, body=None):
    response, data = exchange(port, method, path, headers, body, timeout=15)
    return response.status, dict(response.getheaders()), data


class Impostor:
    def __init__(self, reset=False):
        seen = self.seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self):
                seen.append((self.command, self.path, self.headers.get('Authorization')))
                if self.command == 'POST':
                    self.rfile.read(int(self.headers.get('Content-Length') or 0))
                body = json.dumps({'token': 'IMPOSTOR-CHOSEN', 'kanit': 'IMPOSTOR', 'durum': 'tamam'}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = reply

        class ResetServer(HTTPServer):
            def process_request(self, request, client_address):
                linger = struct.pack('hh' if os.name == 'nt' else 'ii', 1, 0)
                request.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
                self.close_request(request)

        self.server = (ResetServer if reset else HTTPServer)(('127.0.0.1', 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(10)

    def bearers(self):
        return [auth for _, _, auth in self.seen if auth]


class LaunchTokenBase(WebCase):
    def follow_launch_file(self, opened, folder, port):
        self.assertTrue(opened.startswith('file:'), opened)
        self.assertNotIn('token=', opened)
        path = Path(url2pathname(urlsplit(opened).path))
        self.assertEqual(path.parent, folder)
        if os.name != 'nt':
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        target = re.search(r'http-equiv="refresh" content="0;url=([^"]+)"', path.read_text('utf-8')).group(1).replace('&amp;', '&')
        split = urlsplit(target)
        self.assertEqual((split.hostname, split.port, split.path), ('127.0.0.1', port, '/'))
        self.assertEqual(_liveness_req(port, 'GET', '/?' + split.query, {'Sec-Fetch-Site': 'cross-site'})[0], 403)
        status, headers, body = _liveness_req(port, 'GET', '/?' + split.query, {'Sec-Fetch-Site': 'cross-site', **NAVIGATION})
        self.assertEqual(status, 200)
        cookie = headers['Set-Cookie']
        self.assertIn('SameSite=Strict', cookie)
        hop = re.search(rb'http-equiv="refresh" content="0;url=([^"]+)"', body).group(1).decode()
        self.assertRegex(hop, r'^/s/[A-Za-z0-9_-]{16,}/$')
        self.assertIn('Path=' + hop, cookie)
        status, _, page = _liveness_req(port, 'GET', hop, {'Cookie': cookie.split(';')[0], 'Sec-Fetch-Site': 'same-origin', **NAVIGATION})
        self.assertEqual(status, 200)
        self.assertFalse(path.exists())
        self.assertEqual(_liveness_req(port, 'GET', '/?' + split.query, {'Sec-Fetch-Site': 'cross-site', **NAVIGATION})[0], 401)
        self.assertEqual(_liveness_req(port, 'GET', '/', {'Sec-Fetch-Site': 'cross-site', **NAVIGATION})[0], 403)
        return page


class WebLaunchTokenTest(LaunchTokenBase):
    def test_web_and_panel_open_private_redirect_files(self):
        for module, folder, marker in ((web, 'web', b'beyin-csrf'), (panel, 'kullanim-paneli', b'panel-csrf')):
            with self.subTest(folder=folder):
                running, opened, output = self.start(module=module)
                address = json.loads(output.getvalue().splitlines()[0])['adres']
                token = parse_qs(urlsplit(address).query)['token'][0]
                (url,), _ = opened.call_args
                self.assertNotIn(token, url)
                self.assertIn(token, Path(url2pathname(urlsplit(url).path)).read_text('utf-8'))
                page = self.follow_launch_file(url, self.state / folder, running['port'])
                self.assertIn(marker, page)
                if module is web:
                    stream = io.StringIO()
                    with patch.object(web.webbrowser, 'open') as reopened, contextlib.redirect_stdout(stream):
                        code = web.main(['--json', 'ac'], vault=self.vault, state=self.state, cli=CLI)
                    self.assertEqual((code, json.loads(stream.getvalue())['durum']), (0, 'zaten_calisiyor'))
                    self.follow_launch_file(reopened.call_args[0][0], self.state / 'web', running['port'])
                self.assertEqual(module.stop(self.state)['durum'], 'durduruldu')
                self.assertEqual(list((self.state / folder).glob('ac-*.html')), [])

    @unittest.skipIf(os.name == 'nt', 'Windows does not show another user the command line; the in-process test covers the redirect file there')
    def test_a_launcher_command_line_never_carries_the_token(self):
        record, launcher = self.root / 'argv.json', self.root / 'launcher.py'
        launcher.write_text(f'#!{sys.executable}\nimport json, sys\nopen({str(record)!r}, "w").write(json.dumps(sys.argv[1:]))\n', encoding='utf-8')
        launcher.chmod(0o700)
        env = inherited_env(HOME=str(self.root / 'home'), BROWSER=str(launcher), BEYIN_V3_NO_SPAWN='1',
                            BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1', PYTHONDONTWRITEBYTECODE='1')
        server = subprocess.Popen([sys.executable, str(SCRIPTS / 'beyin_v3_web.py'), '--vault', str(self.vault),
                                   '--state', str(self.state), 'ac'], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            wait_for(record.exists)
            argv = wait_for(lambda: record.read_text(encoding='utf-8') and json.loads(record.read_text('utf-8')))
            self.assertNotIn('token=', ' '.join(argv))
            self.follow_launch_file(argv[-1], self.state / 'web', web.read_running(self.state)['port'])
            self.assertEqual(web.stop(self.state)['durum'], 'durduruldu')
            server.wait(30)
        finally:
            if server.poll() is None:
                server.kill()
                server.wait(10)


class WebLivenessTest(LaunchTokenBase):
    def record(self, port, pid):
        (self.state / 'web').mkdir(parents=True, exist_ok=True)
        data = {'schema': 1, 'port': port, 'pid': pid, 'token': 'STALE-BEARER', 'read_only': False, 'started_at': 1}
        (self.state / 'web' / web.RUNNING).write_text(json.dumps(data), encoding='utf-8')
        return data

    def test_a_listener_that_cannot_prove_the_token_is_never_the_server(self):
        impostor = Impostor()
        self.addCleanup(impostor.close)
        for pid in (dead_pid(), os.getpid()):
            with self.subTest(pid=pid):
                self.record(impostor.port, pid)
                self.assertEqual(web.server_state(web.read_running(self.state)), 'dead')
                self.assertEqual(self.call('durum'), (0, [{'durum': 'calismiyor', 'eski_kayit': True}]))
                self.assertEqual(self.call('durdur'), (0, [{'durum': 'calismiyor', 'eski_kayit_temizlendi': True}]))
                self.assertIsNone(web.read_running(self.state))
        self.assertEqual(impostor.bearers(), [])
        self.record(impostor.port, dead_pid())
        running, _, output = self.start('--no-browser')
        self.assertNotEqual(running['port'], impostor.port)
        self.assertNotIn('IMPOSTOR', output.getvalue())
        self.assertEqual(json.loads(output.getvalue().splitlines()[0])['durum'], 'basladi')
        self.assertEqual(web.server_state(running), 'running')
        self.assertEqual(web.stop(self.state)['durum'], 'durduruldu')
        self.assertEqual(impostor.bearers(), [])

    def test_a_live_owner_that_resets_the_probe_is_busy_and_keeps_its_record(self):
        resetter = Impostor(reset=True)
        self.addCleanup(resetter.close)
        record = self.record(resetter.port, os.getpid())
        self.assertEqual(web.server_state(record), 'busy')
        self.assertEqual(self.call('durum'), (0, [{'durum': 'mesgul', 'port': resetter.port}]))
        self.assertEqual(self.call('durdur'), (1, [{'durum': 'mesgul', 'port': resetter.port}]))
        self.assertEqual(web.read_running(self.state), record)
        code, lines = self.call('ac', '--no-browser')
        self.assertEqual((code, lines[0]['durum']), (1, 'hata'))
        self.assertEqual(web.read_running(self.state), record)
        with patch.object(http.client.HTTPConnection, 'connect', side_effect=OSError(errno.EINVAL, 'Invalid argument')):
            self.assertEqual(self.call('durum'), (0, [{'durum': 'mesgul', 'port': resetter.port}]))
        self.assertEqual(web.server_state(self.record(resetter.port, dead_pid())), 'dead')


class WebRuntimeLivenessTest(LaunchTokenBase):
    def serve(self):
        running, _, output = self.start('--no-browser')
        self.assertEqual(json.loads(output.getvalue().splitlines()[0])['durum'], 'basladi')
        return running, self.serving

    def test_a_server_left_behind_by_an_update_is_not_running(self):
        running, serving = self.serve()
        self.assertEqual(web.server_state(running), 'running')
        (self.vault / '.beyin-version').write_text('9.9.9\n', encoding='utf-8')
        self.assertEqual(web.server_state(running), 'dead')
        serving.join(30)
        self.assertFalse(serving.is_alive())
        self.assertIsNone(web.read_running(self.state))
        self.assertEqual(self.call('durum')[1][0]['durum'], 'calismiyor')
        fresh, serving = self.serve()
        (self.vault / '.beyin-version').write_text('9.9.10\n', encoding='utf-8')
        status, _, body = _liveness_req(fresh['port'], 'POST', '/api/ac',
                                        {'Authorization': 'Bearer ' + fresh['token'], 'Content-Type': 'application/json'}, b'{}')
        self.assertEqual(status, 409)
        self.assertNotIn('token', json.loads(body))
        serving.join(30)
        self.assertFalse(serving.is_alive())


class ConfinedBrowserHintTest(LaunchTokenBase):
    def test_linux_names_manual_route_for_confined_browsers(self):
        for linux in (True, False):
            for module in (web, panel):
                with self.subTest(linux=linux, module=module.__name__), patch.object(module, 'LINUX', linux):
                    _, _, output = self.start(module=module, human=True)
                    self.assertNotIn('token=', output.getvalue())
                    self.assertEqual('--no-browser --json' in output.getvalue(), linux)
                    if module is web:
                        stream = io.StringIO()
                        with patch.object(web.webbrowser, 'open') as opened, contextlib.redirect_stdout(stream):
                            web.main(['ac'], vault=self.vault, state=self.state, cli=CLI)
                        opened.assert_called_once()
                        self.assertEqual('--no-browser --json' in stream.getvalue(), linux)
                    self.assertEqual(module.stop(self.state)['durum'], 'durduruldu')
                    self.serving.join(20)


class PanelLaunchTokenTest(LaunchTokenBase):
    def test_a_listener_that_cannot_prove_the_token_is_never_the_panel(self):
        impostor = Impostor()
        self.addCleanup(impostor.close)
        folder = self.state / 'kullanim-paneli'
        folder.mkdir()
        (folder / panel.RUNNING).write_text(json.dumps({'schema': 1, 'port': impostor.port, 'pid': os.getpid(),
                                                        'token': 'STALE-BEARER', 'started_at': 1}), encoding='utf-8')
        self.assertFalse(panel.alive(panel.read_running(self.state)))
        self.assertEqual(panel.status(self.state), {'durum': 'calismiyor', 'eski_kayit': True})
        running, _, output = self.start('--no-browser', module=panel)
        self.assertNotEqual(running['port'], impostor.port)
        self.assertEqual(json.loads(output.getvalue().splitlines()[0])['durum'], 'basladi')
        self.assertTrue(panel.alive(running))
        self.assertEqual(panel.stop(self.state)['durum'], 'durduruldu')
        self.assertEqual(impostor.bearers(), [])


if __name__ == '__main__':
    unittest.main()
