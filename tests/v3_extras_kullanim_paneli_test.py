"""extras/kullanim-paneli: bağımsız kullanım paneli sözleşme, gizlilik, güvenlik ve birim testleri (#1029)."""
import ast
import contextlib
import importlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import unittest
from unittest import mock

from v3_kullanim_paneli_helpers import NOW, PACK, ROOT, PanelCase, ServerCase, jev, panel, reply, transcript, usage
from v3_package_helpers import inherited_env


class PackageContractTest(unittest.TestCase):
    def test_only_stdlib_and_sibling_imports(self):
        allowed = sys.stdlib_module_names | {p.stem for p in PACK.glob('*.py')}
        for path in PACK.glob('*.py'):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    names = [node.module]
                else:
                    continue
                for name in names:
                    self.assertIn(name.split('.')[0], allowed, f'{path.name}:{node.lineno}')

    def test_does_not_import_or_mutate_core_web_server(self):
        scripts = str(ROOT / 'template/.claude/scripts')
        with mock.patch.object(sys, 'path', [scripts, *sys.path]):
            import beyin_v3_web as web
            index, handler = web.ui.index_page, web.Handler
            running, files = web.RUNNING, dict(web.STATIC)
            importlib.reload(panel)
            self.assertIs(web.ui.index_page, index)
            self.assertIs(web.Handler, handler)
            self.assertEqual(web.RUNNING, running)
            self.assertEqual(web.STATIC, files)
        self.assertNotIn('beyin_v3_web', (PACK / 'panel.py').read_text(encoding='utf-8').split('"""', 2)[2])

    def test_static_assets_follow_strict_csp_and_no_innerhtml(self):
        js = (PACK / 'static' / 'panel.js').read_text(encoding='utf-8')
        for forbidden in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval('):
            self.assertNotIn(forbidden, js)
        for html_doc in (panel.index_page('tok'), panel.unlock_page(False)):
            self.assertNotIn('<style', html_doc.lower())
            self.assertIsNone(re.search(r'<script(?![^>]*\bsrc=)', html_doc, re.I))
        self.assertIn('panel.py ac', html_doc)
        self.assertNotIn('yazdırdığı', html_doc)  # the terminal hides the token on purpose


class UsagePrivacyAndMetricsTest(PanelCase):
    def setUp(self):
        super().setUp()
        self.proj_dir = self.projects / '-tmp-ornek-proje'
        self.sub = self.proj_dir / 'sess-001/subagents'
        prompt, title, task = 'CANARY_PROMPT', 'CANARY_TITLE', 'CANARY_TASK'
        self.tool, self.hook = 'CANARY_TOOL', 'CANARY_HOOK'
        self.canaries = (prompt, title, task, self.tool, self.hook)

        def user(content, ts='10:00:05', **flags):
            return {'type': 'user', 'timestamp': f'2026-11-30T{ts}Z', **flags,
                    'message': {'role': 'user', 'content': content}}

        def streamed(output):
            return reply(1, 100, output, short=500, read=1000, model='claude-sonnet-4-5',
                         content=[{'type': 'tool_use', 'id': 'tu-1', 'name': 'Read'}])

        hook = {'type': 'hook_additional_context', 'hookName': 'beyin-start', 'content': self.hook}
        self.main_jsonl = transcript(
            self.proj_dir / 'sess-001.jsonl',
            {'type': 'custom-title', 'customTitle': title, 'timestamp': '2026-11-30T10:00:00Z'},
            {'type': 'summary', 'summary': title},
            {'type': 'attachment', 'attachment': {'type': 'instructions', 'files': [{'content': 'x' * 400}]}},
            {'type': 'attachment', 'uuid': 'att-hook-1', 'timestamp': '2026-11-30T10:00:03Z', 'attachment': hook},
            user(prompt), streamed(20), streamed(80),
            user([{'type': 'tool_result', 'tool_use_id': 'tu-1', 'content': self.tool}]),
            reply('syn', 9999, 9999, model='<synthetic>'),
            user(prompt, isMeta=True),
            user([{'type': 'text', 'text': prompt}], '10:01:00'),
            reply(2, 50, 40, read=2000, ts='2026-11-30T10:01:05Z'),
            'bozuk-json-satiri',
        )
        transcript(self.proj_dir / 'sess-002-fork.jsonl', user(prompt, '11:00:00'), streamed(80))
        agent = transcript(self.sub / 'agent-sub1.jsonl', reply('sub', 30, 25, short=200, read=100))
        agent.with_suffix('.meta.json').write_text(
            json.dumps({'agentType': 'Explore', 'description': task}), encoding='utf-8')

    def test_session_total_is_not_capped_by_the_list(self):
        for i in range(205):
            transcript(self.proj_dir / f'cok-{i}.jsonl', reply(f'cok-{i}', 10, 1))
        self.ingest()
        data = self.summary(days=0)
        self.assertEqual(len(data['oturumlar']), 200)
        self.assertEqual(data['oturum_sayisi'], 206)  # 205 here and the fixture's own session
        self.assertIn('Oturum: 206', panel._human_ozet(data, {}))
        narrow = self.summary(days=0, day='2026-11-28')
        self.assertEqual(narrow['oturum_sayisi'], 0)

    def test_refresh_and_v1_migration_keep_forked_tool_and_hook_ownership(self):
        fork = self.projects / 'other-project' / 'copied-session.jsonl'
        fork.parent.mkdir()
        shutil.copyfile(self.main_jsonl, fork)
        self.ingest()
        with self.database() as db:
            # A v1 warehouse contains live measurements even after a transcript expires.
            db.execute("UPDATE meta SET value='1' WHERE key='schema'")
            for table in ('tools', 'hooks'):
                db.execute(f'DROP VIEW u{table}')
                db.execute(f'CREATE VIEW u{table} AS SELECT * FROM {table} WHERE rowid IN '
                           f'(SELECT MIN(rowid) FROM {table} GROUP BY id)')
        fork.unlink()
        with self.main_jsonl.open('a', encoding='utf-8') as stream:
            stream.write('\n')
        self.ingest()
        with self.database() as db:
            for table in ('tools', 'hooks'):
                self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 2)
                self.assertEqual(db.execute(f'SELECT session FROM u{table}').fetchall(), [('sess-001',)])
        stats = self.summary(days=0, project='other-project')
        self.assertEqual((stats['araclar'], stats['hooklar']), ([], []))

    def test_opening_median_of_an_even_count_is_between_the_two_middle_sessions(self):
        for name, tokens in (('a', 10_000), ('b', 90_000)):
            transcript(self.projects / 'iki-oturum' / f'iki-{name}.jsonl', reply(name, tokens, 1))
        self.ingest()
        opening = self.summary(days=0, project='iki-oturum')['acilis']
        self.assertEqual((opening['oturum'], opening['ortalama_baglam'], opening['medyan_baglam']), (2, 50_000, 50_000))

    def test_ingest_stores_no_raw_message_text_and_counts_accurately(self):
        # Eski şemadan kalma prompts tablosu varsa bile silindiğini doğrula
        self.state.mkdir()
        with self.database() as con:
            con.execute('CREATE TABLE prompts(file TEXT, idx INTEGER, session TEXT, ts TEXT, text TEXT)')
            con.execute("INSERT INTO prompts VALUES('f', 0, 's', 't', ?)", (self.canaries[0],))

        res = self.ingest()
        self.assertEqual(res['durum'], 'tamam')
        self.assertEqual(res['taranan'], 3)
        self.assertEqual(res['guncellenen'], 3)

        # Tekrar ingest değişmemiş dosyaları atlar
        res2 = self.ingest()
        self.assertEqual(res2['guncellenen'], 0)

        with self.database() as con:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn('prompts', tables)
            session_cols = {r[1] for r in con.execute('PRAGMA table_info(sessions)')}
            self.assertNotIn('title', session_cols)
            file_cols = {r[1] for r in con.execute('PRAGMA table_info(files)')}
            self.assertNotIn('agent_desc', file_cols)

        data = self.summary()
        detail = usage.session_detail(self.state, 'sess-001')
        serialized = json.dumps([data, detail], ensure_ascii=False)
        db_bytes = usage.db_path(self.state).read_bytes()
        for canary in self.canaries:
            self.assertNotIn(canary.encode(), db_bytes)
            self.assertNotIn(canary, serialized)

        self.assertEqual(data['toplam'], {
            'istek': 3, 'inp': 180, 'out': 145, 'cc5': 700, 'cc1h': 0,
            'cr': 3100, 'taze': 180 + 145 + 700, 'toplam': 1680 + 2090 + 355,
        })
        self.assertEqual(data['araclar'], [{'tool': 'Read', 'cagri': 1, 'karakter': len(self.tool)}])
        self.assertEqual(data['hooklar'], [{'hook': 'beyin-start', 'adet': 1, 'karakter': len(self.hook)}])
        self.assertEqual(data['gun_sayisi'], 1)
        self.assertEqual(data['acilis']['oturum'], 1)
        self.assertEqual(data['acilis']['ortalama_baglam'], 100 + 500 + 1000)
        self.assertEqual(len(detail['turlar']), 2)
        self.assertEqual(detail['ajanlar'][0]['agent_type'], 'Explore')
        self.assertEqual(usage.session_detail(self.state, 'sess-002-fork')['istekler'], [])

        # Kaynak dosya silindikten sonra ambardaki satırlar korunur
        self.main_jsonl.unlink()
        self.ingest()
        after = self.summary()
        self.assertEqual(after['toplam'], data['toplam'])

    def _agent(self, name, steps):
        """steps: (dakika, yazılan 5 dk cache, yazılan 1 saat cache, okunan cache)."""
        rows = []
        for i, (minute, short, long, read) in enumerate(steps):
            ts = f'2026-11-30T{12 + minute // 60}:{minute % 60:02d}:00Z'
            rows.append(reply(f'{name}-{i}', 1, 5, ts=ts, short=short, long=long, read=read))
        transcript(self.sub / f'agent-{name}.jsonl', *rows)

    def test_waiting_subagents_that_rewrite_their_context_are_measured(self):
        self._agent('bekleyen', [(0, 1000, 0, 0), (2, 100, 0, 1000), (12, 3200, 0, 0), (30, 3300, 0, 0)])
        self._agent('hizli', [(0, 1000, 0, 0), (1, 1100, 0, 0)])        # bekleme yok: başka nedenle yeniden yazım
        self._agent('okuyan', [(0, 1000, 0, 0), (20, 50, 0, 1000)])     # bekledi ama cache duruyordu
        self._agent('saatlik', [(0, 0, 1000, 0), (59, 0, 1100, 0)])     # zaten bir saatlik cache
        self.ingest()
        data = self.summary()
        self.assertEqual(data['ajan_bekleme'], {'yazma': 13050, 'yeniden': 6500, 'kez': 2})
        tip = next(t['metin'] for t in data['ipuclari'] if t['baslik'].startswith('Bekleyen'))
        self.assertIn('2 kez', tip)
        self.assertIn('%50', tip)
        self.assertIn('subagentPromptCacheTtl', tip)

    def test_waiting_subagent_tip_stays_silent_when_the_hour_cache_would_cost_more(self):
        self._agent('uzun', [(0, 1000, 0, 0), (90, 5000, 0, 0), (200, 6000, 0, 0)])  # bir saatlik cache de dolardı
        self._agent('az', [(0, 9000, 0, 0), (10, 5000, 0, 0), (20, 5000, 0, 0)])
        self.ingest()
        data = self.summary()
        self.assertEqual(data['ajan_bekleme'], {'yazma': 31200, 'yeniden': 10000, 'kez': 2})  # %32
        self.assertFalse([t for t in data['ipuclari'] if t['baslik'].startswith('Bekleyen')])

    def test_waiting_subagent_tip_stays_silent_without_a_pattern(self):
        self._agent('tek', [(0, 1000, 0, 0), (10, 1100, 0, 0)])
        self.ingest()
        data = self.summary()
        self.assertEqual(data['ajan_bekleme']['kez'], 1)
        self.assertFalse([t for t in data['ipuclari'] if t['baslik'].startswith('Bekleyen')])
        empty = self.summary(project='yok')
        self.assertEqual(empty['ajan_bekleme'], {'yazma': 0, 'yeniden': 0, 'kez': 0})


class UsageCliTest(PanelCase):
    def run_usage(self, *args, config=None, flags=('-I',), code=0):
        cwd = self.root / 'empty'
        cwd.mkdir(exist_ok=True)
        env = inherited_env(CLAUDE_CONFIG_DIR=str(config or self.root), PYTHONIOENCODING='cp1252')
        result = self.cli(*args, cwd=cwd, env=env, flags=flags, code=code, script=PACK / 'usage.py')
        self.assertEqual(list(cwd.iterdir()), [])
        return result.stdout

    def test_help_and_invalid_arguments_leave_cwd_empty(self):
        for flag in ('--help', '-h'):
            self.assertIn(b'usage.py', self.run_usage(flag))
        self.assertIn(b'usage.py', self.run_usage('--help', flags=('-B',)))
        self.run_usage(code=2)
        self.run_usage('--bilinmeyen-bayrak', code=2)

    def test_positional_state_and_projects_override(self):
        alt = self.root / 'other'
        transcript(self.projects / 'proj/s1.jsonl', reply(1))
        transcript(alt / 'proj/s2.jsonl', reply(2))
        for name, config in [('default', self.root), ('explicit', self.root), ('only', self.home)]:
            with self.subTest(name):
                self.state = self.root / name
                options = [] if name == 'default' else ['--projects-dir', alt]
                data = json.loads(self.run_usage(self.state, *options, config=config))
                self.assertEqual((data['durum'], data['taranan']), ('tamam', 1))
                self.assertTrue(usage.db_path(self.state).is_file())
                with self.database() as db:
                    self.assertEqual(db.execute('SELECT session FROM sessions').fetchone()[0],
                                     's1' if name == 'default' else 's2')


class JevStatsTest(PanelCase):
    def setUp(self):
        super().setUp()
        rows = [
            {'at': NOW - 3600, 'purpose': 'retrieval', 'mode': 'on', 'provider': 'typesafe',
             'latency_ms': 120, 'input_tokens': 1000, 'output_tokens': 100, 'cache_hit': True, 'degraded': False},
            {'at': NOW - 1800, 'purpose': 'review', 'mode': 'on', 'provider': 'typesafe',
             'latency_ms': 400, 'input_tokens': 2000, 'output_tokens': 200, 'cache_hit': False, 'degraded': True,
             'code': 'timeout'},
            {'at': NOW - 900, 'purpose': 'retrieval', 'mode': 'on', 'provider': 'typesafe',
             'latency_ms': 200, 'input_tokens': 500, 'cache_hit': False, 'degraded': False},
            # auto_context kalibrasyon olayı API çağrısı değildir; atlanmalı
            {'at': NOW - 600, 'event': 'auto_context', 'mode': 'on', 'outcome': 'scored', 'dropped': 1},
            # 14 günlük pencere dışı
            {'at': NOW - 30 * 86400, 'purpose': 'answer', 'mode': 'on', 'latency_ms': 50, 'input_tokens': 100},
            'bozuk-satir',
        ]
        transcript(self.state / 'jev-calls.jsonl', *rows)
        (self.state / 'jev.json').write_text(
            json.dumps({'mode': 'on', 'provider': 'typesafe', 'features': ['context', 'review']}),
            encoding='utf-8')

    def test_status_reads_a_config_saved_with_a_utf8_bom(self):
        path = self.state / 'jev.json'
        path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())
        status = jev.summary(self.state, now=NOW)['durum']
        self.assertEqual((status['mod'], status['saglayici']), ('on', 'typesafe'))

    def test_latency_errors_cache_and_optional_pricing(self):
        s = jev.summary(self.state, now=NOW)
        self.assertEqual(s['toplam_kayit'], 4)
        self.assertEqual(s['pencere_cagri'], 3)
        self.assertEqual(s['cagri'], 3)
        self.assertEqual(s['gecikme_medyan_ms'], 200)
        self.assertEqual(s['gecikme_p95_ms'], 400)
        self.assertEqual(s['degraded'], 1)
        self.assertAlmostEqual(s['degraded_oran'], 1 / 3)
        self.assertEqual(s['hata_sayisi'], 1)
        self.assertEqual(s['hata_kodlari'], [{'kod': 'timeout', 'adet': 1}])
        self.assertEqual(s['cache_hit'], 1)
        self.assertAlmostEqual(s['cache_oran'], 1 / 3)
        self.assertEqual(s['input_token'], 3500)
        self.assertEqual(s['output_token'], 300)
        self.assertFalse(s['fiyat_var'])
        self.assertIsNone(s['usd'])
        self.assertEqual(s['durum']['mod'], 'on')
        self.assertEqual(s['durum']['saglayici'], 'typesafe')

        price_file = self.state / 'fiyat.json'
        price_file.write_text(json.dumps({
            'usd_per_million_input_tokens': 2.0,
            'usd_per_million_output_tokens': 10.0,
        }), encoding='utf-8')
        priced = jev.summary(self.state, now=NOW, price_path=price_file)
        self.assertTrue(priced['fiyat_var'])
        self.assertAlmostEqual(priced['usd'], 3500 * 2.0 / 1e6 + 300 * 10.0 / 1e6)

    def test_price_file_saved_with_a_bom_is_read(self):
        price_file = self.state / 'fiyat.json'
        price_file.write_text('{"usd_per_million_input_tokens": 2.0}', encoding='utf-8-sig')
        priced = jev.summary(self.state, now=NOW, price_path=price_file)
        self.assertTrue(priced['fiyat_var'])
        self.assertAlmostEqual(priced['usd'], 3500 * 2.0 / 1e6)


class PanelServerAndCliTest(ServerCase):
    def setUp(self):
        super().setUp()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.common = ['--state', self.state, '--projects-dir', self.projects]
        transcript(self.state / 'jev-calls.jsonl',
                   {'at': time.time() - 60, 'purpose': 'retrieval', 'mode': 'on',
                    'latency_ms': 150, 'input_tokens': 250, 'degraded': True, 'code': 'rate_limit'})

    def ozet(self, code=1):
        result = self.cli('ozet', '--json', *self.common, code=code)
        self.assertNotIn(b'Traceback', result.stderr)
        return json.loads(result.stdout)

    def test_broken_store_and_log_are_named_with_a_next_step(self):
        state = self.state.resolve()  # the panel names the real folder, a temporary one may lie behind a link
        store, log = usage.db_path(state), state / 'jev-calls.jsonl'
        store.write_bytes(b'GIZLI-METIN' * 200)
        out = self.ozet()
        self.assertEqual(out['durum'], 'hata')
        self.assertTrue(out['mesaj'].startswith(f'{store} bozuk'), out)
        self.assertIn('taşıyıp', out['mesaj'])
        self.assertNotIn('GIZLI-METIN', out['mesaj'])
        store.unlink()
        store.mkdir()
        out = self.ozet()
        self.assertEqual(out['mesaj'], f'{store} bir dosya değil, klasör. Klasörü başka yere taşıyın.')
        store.rmdir()
        log.write_bytes('{"at": 1, "purpose": "GIZLI-METIN ş"}'.encode('cp1254'))
        out = self.ozet()
        self.assertTrue(out['mesaj'].startswith(f'{log} UTF-8 değil.'), out)

    def test_a_dangling_store_link_is_not_called_a_permission_problem(self):
        store = usage.db_path(self.state.resolve())
        try:
            store.symlink_to(self.state / 'yok' / 'usage.sqlite3')
        except OSError:
            self.skipTest('no links here')
        out = self.ozet()
        self.assertEqual(out['mesaj'], f'{store} olmayan bir dosyaya bağlantı. Bağlantıyı düzeltin ya da kaldırın.')

    def test_deeply_nested_state_counts_as_malformed(self):
        deep = '{"a":' * 60000 + '1' + '}' * 60000
        for path in (self.state / 'jev-calls.jsonl', panel._running_path(self.state)):
            path.parent.mkdir(exist_ok=True)
            path.write_text(deep, encoding='utf-8')
        self.ozet(code=0)
        self.assertIsNone(panel.read_running(self.state))

    def test_cli_common_options_survive_both_positions(self):
        common = [*self.common, '--vault', self.vault, '--json']
        for options in ([*common, 'ozet', '--days', '0'], ['ozet', *common, '--days', '0']):
            result = self.cli(*options)
            self.assertEqual(json.loads(result.stdout)['usage']['toplam']['inp'], 42)
            self.assertTrue(usage.db_path(self.state).is_file())
        self.cli('--vault', self.vault / 'missing', 'durum', code=2)

    def test_redirected_text_and_errors_are_utf8_under_a_legacy_code_page(self):
        env = inherited_env(PYTHONUTF8='0', PYTHONIOENCODING='cp1252')
        done = self.cli('ozet', '--days', '0', *self.common, env=env, flags=('-B',))
        self.assertIn('Token özeti (tüm kayıtlar)', done.stdout.decode('utf-8'))
        wrong = self.cli('ac', '--port', '1', code=2, env=env, flags=('-B',))
        self.assertIn('arasında olmalı', wrong.stderr.decode('utf-8'))

    def test_ozet_text_names_the_window_in_days(self):
        data = {'toplam': {}, 'oturumlar': []}
        self.assertIn('Token özeti (son 7 gün):', panel._human_ozet({**data, 'gun': 7}, {}))
        self.assertIn('Token özeti (tüm kayıtlar):', panel._human_ozet({**data, 'gun': None}, {}))

    def test_state_inside_vault_is_refused(self):
        with self.assertRaises(panel.PanelError) as ctx:
            panel.resolve_state(vault=self.vault, state=self.vault / 'ic-state')
        self.assertEqual(ctx.exception.status, 400)

    def test_server_auth_security_headers_and_endpoints(self):
        server = self.start()
        for path in ('/', '/api/durum', '/api/usage', '/api/jev', '/api/oturum?id=s1'):
            self.request(server, path, 401)
        self.request(server, '/', 403, {'Host': 'evil.example:80'})
        self.request(server, '/api/durum', 403, {'Origin': 'http://evil.example'})
        self.request(server, '/api/durum', 403, {'Sec-Fetch-Site': 'cross-site'})

        launch = '/?token=' + server.new_launch_token()
        resp, _ = self.request(server, launch, 303)
        app = server.app_path
        self.assertEqual(resp.getheader('Location'), app)
        cookie = resp.getheader('Set-Cookie')
        for flag in ('HttpOnly', 'SameSite=Strict', 'Path=' + app):
            self.assertIn(flag, cookie)
        self.request(server, launch, 401)

        headers = {'Cookie': cookie.split(';')[0]}
        resp, page = self.request(server, app, headers=headers)
        self.assertIn("script-src 'self'", resp.getheader('Content-Security-Policy'))
        self.assertEqual(resp.getheader('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(resp.getheader('X-Frame-Options'), 'DENY')
        csrf = re.search(rb'name="panel-csrf" content="([^"]+)"', page).group(1).decode()
        for path in ('/panel.css', '/panel.js'):
            self.assertTrue(self.request(server, path)[1])

        def api(path):
            _, data = self.request(server, app + 'api/' + path, headers=headers)
            self.assertNotIn(b'GIZLI_SUNUCU_CANARY_7744', data)
            return json.loads(data)

        totals = api('usage?gun=0')['toplam']
        self.assertEqual((totals['inp'], totals['out']), (42, 18))
        j = api('jev')
        self.assertEqual(j['cagri'], 1)
        self.assertEqual(j['hata_kodlari'], [{'kod': 'rate_limit', 'adet': 1}])
        self.assertEqual(api('oturum?id=s1')['oturum']['session'], 's1')

        headers.update({'Origin': f'http://127.0.0.1:{server.port}', 'Content-Type': 'application/json'})
        for value, expected in (('yanlis', 403), (csrf, 200)):
            self.request(server, app + 'api/etkinlik', expected, {**headers, 'X-Panel-CSRF': value}, b'{}')

    def test_loopback_start_never_requires_reverse_dns(self):
        with mock.patch('socket.getfqdn', side_effect=AssertionError('unnecessary reverse DNS')):
            with panel.PanelServer(0, self.core) as server:
                self.assertEqual(server.server_name, '127.0.0.1')
                self.assertEqual(server.server_port, server.socket.getsockname()[1])

    def test_cli_lifecycle_and_cp1252_pipe_safety(self):
        env = inherited_env(PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='cp1252')
        installed = self.vault / 'scripts/kullanim-paneli'
        shutil.copytree(PACK, installed, ignore=shutil.ignore_patterns('__pycache__'))
        script = installed / 'panel.py'

        def command(*args):
            result = self.cli(*args, '--json', *self.common, script=script, env=env, flags=())
            return json.loads(result.stdout.decode('utf-8'))

        payload = command('ozet', '--days', '0')
        self.assertEqual(payload['usage']['toplam']['inp'], 42)
        self.assertEqual(payload['jev']['cagri'], 1)
        self.assertEqual(list(self.vault.iterdir()), [self.vault / 'scripts'])
        self.assertFalse((installed / '__pycache__').exists())

        self.assertEqual(command('durum'), {'durum': 'calismiyor', 'eski_kayit': False})
        proc = subprocess.Popen([sys.executable, script, 'ac', '--no-browser', *self.common],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        deadline = time.monotonic() + 20
        while True:
            if proc.poll() is not None:
                self.fail(proc.communicate()[1].decode('cp1252', 'replace'))
            running = panel.read_running(self.state)
            if running and panel.alive(running):
                break
            self.assertLess(time.monotonic(), deadline,
                            'listener did not answer' if running else 'running.json was never published')
            time.sleep(0.1)
        self.assertEqual(running['pid'], proc.pid)
        status, body = panel._request(running, 'GET', '/api/durum')
        self.assertEqual(status, 200)
        self.assertEqual(Path(json.loads(body)['state']), self.state.resolve())

        self.assertEqual(command('durum')['durum'], 'calisiyor')
        self.assertEqual(command('durdur')['durum'], 'durduruldu')
        out, err = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0, err.decode('cp1252', 'replace'))
        self.assertTrue(out)

    def test_ozet_never_opens_env_file_or_reads_credentials(self):
        env_file = self.root / 'jev-secret.env'
        env_file.touch(mode=0o600)
        env_file.chmod(0)
        self.addCleanup(env_file.chmod, 0o600)
        config = {'mode': 'on', 'provider': 'typesafe', 'features': ['context'], 'env_file': str(env_file)}
        (self.state / 'jev.json').write_text(json.dumps(config), encoding='utf-8-sig')
        cli = panel.load_cli(None)
        buf = io.StringIO()
        with mock.patch('builtins.open', wraps=open) as files, mock.patch('io.open', wraps=io.open) as paths, \
                mock.patch.dict(os.environ, TYPESAFE_API_KEY='test'), contextlib.redirect_stdout(buf):
            status = jev.status(self.state, cli=cli)
            summary = jev.summary(self.state, cli=cli)
            self.assertEqual(panel.main(['ozet', '--days', '0', '--json', *map(str, self.common)]), 0)
        for shown in (status, summary['durum'], json.loads(buf.getvalue())['jev']['durum']):
            self.assertEqual((shown['mod'], shown['saglayici']), ('on', 'typesafe'))
            self.assertIsNone(shown['anahtar_var'])
        for call in files.call_args_list + paths.call_args_list:
            target = call.args[0] if call.args else call.kwargs['file']
            if not isinstance(target, int):
                self.assertNotEqual(Path(target).resolve(), env_file.resolve())

    def test_ozet_with_vault_flag_writes_nothing_to_vault_without_dontwritebytecode(self):
        scripts_dir = self.vault / '.claude' / 'scripts'
        scripts_dir.mkdir(parents=True)
        shutil.copy2(ROOT / 'scripts' / 'beyin_v3.py', scripts_dir / 'beyin_v3_cli.py')
        shutil.copy2(ROOT / 'template' / '.claude' / 'scripts' / 'beyin_v3_jev_client.py',
                     scripts_dir / 'beyin_v3_jev_client.py')
        (scripts_dir / 'beyin_v3_sync.py').write_text('# marker\n', encoding='utf-8')
        (self.vault / '.beyin-runtime.json').write_text(
            json.dumps({'state': str(self.state)}), encoding='utf-8'
        )
        env_file = self.root / 'vault-jev.env'
        env_file.write_text('TYPESAFE_API_KEY=gizli_vault_canary\n', encoding='utf-8')
        (self.state / 'jev.json').write_text(
            json.dumps({'mode': 'on', 'provider': 'typesafe', 'features': ['context'],
                        'env_file': str(env_file)}),
            encoding='utf-8',
        )

        def tree():
            return {p: p.read_bytes() if p.is_file() else None for p in self.vault.rglob('*')}

        before = tree()
        env = inherited_env()
        env.pop('PYTHONDONTWRITEBYTECODE', None)
        r = self.cli('ozet', '--vault', self.vault, '--projects-dir', self.projects,
                     '--days', '0', '--json', env=env, flags=())
        payload = json.loads(r.stdout.decode('utf-8'))
        self.assertEqual(payload['usage']['toplam']['inp'], 42)
        self.assertEqual(payload['jev']['cagri'], 1)
        self.assertEqual(payload['jev']['durum']['mod'], 'on')
        self.assertIsNone(payload['jev']['durum']['anahtar_var'])

        self.assertEqual(tree(), before)
        self.assertFalse((scripts_dir / '__pycache__').exists())


if __name__ == '__main__':
    unittest.main()
