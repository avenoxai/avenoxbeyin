"""extras/kullanim-paneli: bağımsız kullanım paneli sözleşme, gizlilik, güvenlik ve birim testleri (#1029)."""
import ast
import builtins
import contextlib
from datetime import datetime, timezone
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(PACK))

import jev  # noqa: E402
import panel  # noqa: E402
import usage  # noqa: E402


def _write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8') as handle:
        for row in rows:
            handle.write((row if isinstance(row, str) else json.dumps(row, ensure_ascii=False)) + '\n')


class PackageContractTest(unittest.TestCase):
    def test_only_stdlib_and_sibling_imports(self):
        siblings = {p.stem for p in PACK.glob('*.py')}
        offenders = []
        for path in sorted(PACK.glob('*.py')):
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split('.')[0]
                        if top not in sys.stdlib_module_names and top not in siblings:
                            offenders.append(f'{path.name}:{node.lineno}:{top}')
                elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                    top = node.module.split('.')[0]
                    if top not in sys.stdlib_module_names and top not in siblings:
                        offenders.append(f'{path.name}:{node.lineno}:{top}')
        self.assertEqual(offenders, [])

    def test_does_not_import_or_mutate_core_web_server(self):
        spec = importlib.util.spec_from_file_location('beyin_v3_web_under_test',
                                                      ROOT / 'template/.claude/scripts/beyin_v3_web.py')
        scripts_dir = str(ROOT / 'template/.claude/scripts')
        sys.path.insert(0, scripts_dir)
        try:
            web = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(web)
        finally:
            if scripts_dir in sys.path:
                sys.path.remove(scripts_dir)

        before_index = web.ui.index_page
        before_handler = web.Handler
        before_running = web.RUNNING
        before_static = dict(web.STATIC)

        importlib.reload(panel)
        self.assertIs(web.ui.index_page, before_index)
        self.assertIs(web.Handler, before_handler)
        self.assertEqual(web.RUNNING, before_running)
        self.assertEqual(web.STATIC, before_static)
        self.assertNotIn('beyin_v3_web', (PACK / 'panel.py').read_text(encoding='utf-8').split('"""', 2)[2])

    def test_static_assets_follow_strict_csp_and_no_innerhtml(self):
        js = (PACK / 'static' / 'panel.js').read_text(encoding='utf-8')
        for forbidden in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval('):
            self.assertNotIn(forbidden, js)
        for html_doc in (panel.index_page('tok'), panel.unlock_page(False)):
            self.assertNotIn('<style', html_doc.lower())
            self.assertIsNone(re.search(r'<script(?![^>]*\bsrc=)', html_doc, re.I))


class UsagePrivacyAndMetricsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='kullanim-paneli-usage-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / 'state'
        self.projects = self.root / 'projects'
        self.proj_dir = self.projects / '-tmp-ornek-proje'
        self.now = datetime(2026, 11, 30, 15, 0, 0, tzinfo=timezone.utc).timestamp()

        self.secret_prompt = 'GIZLI_MESAJ_CANARY_9871 banka sifreleri'
        self.secret_title = 'BASLIK_CANARY_6543 ozel oturum basligi'
        self.secret_agent_desc = 'ALT_AJAN_GOREV_CANARY_3210 gizli gorev'
        self.secret_tool = 'ARAC_CIKTI_CANARY_1122 dosya icerigi'
        self.secret_hook = 'HOOK_CANARY_4455 baglam metni'

        main_rows = [
            {'type': 'custom-title', 'customTitle': self.secret_title, 'timestamp': '2026-11-30T10:00:00Z'},
            {'type': 'summary', 'summary': self.secret_title, 'timestamp': '2026-11-30T10:00:01Z'},
            {'type': 'attachment', 'timestamp': '2026-11-30T10:00:02Z', 'uuid': 'att-inst',
             'attachment': {'type': 'instructions', 'files': [{'content': 'x' * 400}]}},
            {'type': 'attachment', 'timestamp': '2026-11-30T10:00:03Z', 'uuid': 'att-hook-1',
             'attachment': {'type': 'hook_additional_context', 'hookEvent': 'SessionStart',
                            'hookName': 'beyin-start', 'content': self.secret_hook}},
            {'type': 'user', 'timestamp': '2026-11-30T10:00:05Z',
             'message': {'role': 'user', 'content': self.secret_prompt}},
            {'type': 'assistant', 'timestamp': '2026-11-30T10:00:10Z', 'requestId': 'req-1',
             'message': {'id': 'msg-1', 'model': 'claude-sonnet-4-5',
                         'content': [{'type': 'tool_use', 'id': 'tu-1', 'name': 'Read'}],
                         'usage': {'input_tokens': 100, 'output_tokens': 20,
                                   'cache_creation_input_tokens': 500,
                                   'cache_creation': {'ephemeral_5m_input_tokens': 500, 'ephemeral_1h_input_tokens': 0},
                                   'cache_read_input_tokens': 1000}}},
            # Aynı cevap için akış (streaming) satırı: daha büyük output_tokens tutulmalı, çift sayılmamalı
            {'type': 'assistant', 'timestamp': '2026-11-30T10:00:12Z', 'requestId': 'req-1',
             'message': {'id': 'msg-1', 'model': 'claude-sonnet-4-5',
                         'content': [{'type': 'tool_use', 'id': 'tu-1', 'name': 'Read'}],
                         'usage': {'input_tokens': 100, 'output_tokens': 80,
                                   'cache_creation_input_tokens': 500,
                                   'cache_creation': {'ephemeral_5m_input_tokens': 500, 'ephemeral_1h_input_tokens': 0},
                                   'cache_read_input_tokens': 1000}}},
            {'type': 'user', 'timestamp': '2026-11-30T10:00:15Z',
             'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'tu-1', 'content': self.secret_tool}]}},
            # Sentetik model ve meta kullanıcı satırı sayılmamalı
            {'type': 'assistant', 'timestamp': '2026-11-30T10:00:16Z', 'requestId': 'req-syn',
             'message': {'id': 'msg-syn', 'model': '<synthetic>',
                         'usage': {'input_tokens': 9999, 'output_tokens': 9999}}},
            {'type': 'user', 'timestamp': '2026-11-30T10:00:20Z', 'isMeta': True,
             'message': {'role': 'user', 'content': self.secret_prompt}},
            {'type': 'user', 'timestamp': '2026-11-30T10:01:00Z',
             'message': {'role': 'user', 'content': [{'type': 'text', 'text': self.secret_prompt}]}},
            {'type': 'assistant', 'timestamp': '2026-11-30T10:01:05Z', 'requestId': 'req-2',
             'message': {'id': 'msg-2', 'model': 'claude-haiku-4-5',
                         'usage': {'input_tokens': 50, 'output_tokens': 40,
                                   'cache_creation_input_tokens': 0,
                                   'cache_read_input_tokens': 2000}}},
            'bozuk-json-satiri',
        ]
        self.main_jsonl = self.proj_dir / 'sess-001.jsonl'
        _write_jsonl(self.main_jsonl, main_rows)

        # Çatallanan oturum aynı req-1'i kopyalarsa ureq yalnız ilkini saymalı
        _write_jsonl(self.proj_dir / 'sess-002-fork.jsonl', [
            {'type': 'user', 'timestamp': '2026-11-30T11:00:00Z',
             'message': {'role': 'user', 'content': self.secret_prompt}},
            {'type': 'assistant', 'timestamp': '2026-11-30T10:00:12Z', 'requestId': 'req-1',
             'message': {'id': 'msg-1', 'model': 'claude-sonnet-4-5',
                         'usage': {'input_tokens': 100, 'output_tokens': 80,
                                   'cache_creation_input_tokens': 500, 'cache_read_input_tokens': 1000}}},
        ])

        sub_dir = self.proj_dir / 'sess-001' / 'subagents'
        _write_jsonl(sub_dir / 'agent-sub1.jsonl', [
            {'type': 'assistant', 'timestamp': '2026-11-30T10:02:00Z', 'requestId': 'req-sub-1',
             'message': {'id': 'msg-sub-1', 'model': 'claude-haiku-4-5',
                         'usage': {'input_tokens': 30, 'output_tokens': 25,
                                   'cache_creation_input_tokens': 200, 'cache_read_input_tokens': 100}}},
        ])
        (sub_dir / 'agent-sub1.meta.json').write_text(
            json.dumps({'agentType': 'Explore', 'description': self.secret_agent_desc}), encoding='utf-8')

    def test_session_total_is_not_capped_by_the_list(self):
        for index in range(205):
            _write_jsonl(self.proj_dir / f'cok-{index:03}.jsonl', [
                {'type': 'assistant', 'timestamp': '2026-11-30T12:00:00Z', 'requestId': f'req-cok-{index}',
                 'message': {'id': f'msg-cok-{index}', 'model': 'claude-sonnet-4-5',
                             'usage': {'input_tokens': 10, 'output_tokens': 1}}}])
        usage.ingest(self.state, projects_dir=self.projects)
        data = usage.summary(self.state, days=0, projects_dir=self.projects, now=self.now)
        self.assertEqual(len(data['oturumlar']), 200)
        self.assertEqual(data['oturum_sayisi'], 206)  # 205 here and the fixture's own session
        self.assertIn('Oturum: 206', panel._human_ozet(data, {}))
        narrow = usage.summary(self.state, days=0, day='2026-11-29', projects_dir=self.projects, now=self.now)
        self.assertEqual(narrow['oturum_sayisi'], 0)

    def test_refresh_and_v1_migration_keep_forked_tool_and_hook_ownership(self):
        fork = self.projects / 'other-project' / 'copied-session.jsonl'
        fork.parent.mkdir()
        shutil.copyfile(self.main_jsonl, fork)
        usage.ingest(self.state, projects_dir=self.projects)
        with contextlib.closing(sqlite3.connect(usage.db_path(self.state))) as db, db:
            # A v1 warehouse contains live measurements even after a transcript expires.
            db.execute("UPDATE meta SET value='1' WHERE key='schema'")
            for table in ('tools', 'hooks'):
                db.execute(f'DROP VIEW u{table}')
                db.execute(f'CREATE VIEW u{table} AS SELECT * FROM {table} WHERE rowid IN '
                           f'(SELECT MIN(rowid) FROM {table} GROUP BY id)')
        fork.unlink()
        with self.main_jsonl.open('a', encoding='utf-8') as stream:
            stream.write('\n')
        usage.ingest(self.state, projects_dir=self.projects)
        with contextlib.closing(sqlite3.connect(usage.db_path(self.state))) as db:
            for table in ('tools', 'hooks'):
                self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 2)
                self.assertEqual(db.execute(f'SELECT session FROM u{table}').fetchall(), [('sess-001',)])
        stats = usage.summary(self.state, days=0, project='other-project', projects_dir=self.projects, now=self.now)
        self.assertEqual((stats['araclar'], stats['hooklar']), ([], []))

    def test_opening_median_of_an_even_count_is_between_the_two_middle_sessions(self):
        for name, tokens in (('a', 10_000), ('b', 90_000)):
            _write_jsonl(self.projects / 'iki-oturum' / f'iki-{name}.jsonl', [
                {'type': 'user', 'timestamp': '2026-11-30T12:00:00Z', 'message': {'role': 'user', 'content': 'x'}},
                {'type': 'assistant', 'timestamp': '2026-11-30T12:00:05Z', 'requestId': 'req-iki-' + name,
                 'message': {'id': 'msg-iki-' + name, 'model': 'claude-sonnet-4-5',
                             'usage': {'input_tokens': tokens, 'output_tokens': 1}}}])
        usage.ingest(self.state, projects_dir=self.projects)
        opening = usage.summary(self.state, days=0, project='iki-oturum', projects_dir=self.projects, now=self.now)['acilis']
        self.assertEqual((opening['oturum'], opening['ortalama_baglam'], opening['medyan_baglam']), (2, 50_000, 50_000))

    def test_ingest_stores_no_raw_message_text_and_counts_accurately(self):
        # Eski şemadan kalma prompts tablosu varsa bile silindiğini doğrula
        self.state.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(usage.db_path(self.state))) as con, con:
            con.execute('CREATE TABLE prompts(file TEXT, idx INTEGER, session TEXT, ts TEXT, text TEXT)')
            con.execute("INSERT INTO prompts VALUES('f', 0, 's', 't', ?)", (self.secret_prompt,))

        res = usage.ingest(self.state, projects_dir=self.projects)
        self.assertEqual(res['durum'], 'tamam')
        self.assertEqual(res['taranan'], 3)
        self.assertEqual(res['guncellenen'], 3)

        # Tekrar ingest değişmemiş dosyaları atlar
        res2 = usage.ingest(self.state, projects_dir=self.projects)
        self.assertEqual(res2['guncellenen'], 0)

        with contextlib.closing(sqlite3.connect(usage.db_path(self.state))) as con:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn('prompts', tables)
            session_cols = {r[1] for r in con.execute('PRAGMA table_info(sessions)')}
            self.assertNotIn('title', session_cols)
            file_cols = {r[1] for r in con.execute('PRAGMA table_info(files)')}
            self.assertNotIn('agent_desc', file_cols)

        db_bytes = usage.db_path(self.state).read_bytes()
        for canary in (self.secret_prompt, self.secret_title, self.secret_agent_desc,
                       self.secret_tool, self.secret_hook):
            self.assertNotIn(canary.encode('utf-8'), db_bytes)

        data = usage.summary(self.state, days=30, projects_dir=self.projects, now=self.now)
        serialized = json.dumps(data, ensure_ascii=False)
        for canary in (self.secret_prompt, self.secret_title, self.secret_agent_desc,
                       self.secret_tool, self.secret_hook):
            self.assertNotIn(canary, serialized)

        # Toplamlar: req-1 (100+80+500+1000=1680), req-2 (50+40+0+2000=2090), req-sub-1 (30+25+200+100=355)
        t = data['toplam']
        self.assertEqual(t['istek'], 3)
        self.assertEqual(t['inp'], 180)
        self.assertEqual(t['out'], 145)
        self.assertEqual(t['cc5'], 700)
        self.assertEqual(t['cr'], 3100)
        self.assertEqual(t['taze'], 180 + 145 + 700)
        self.assertEqual(t['toplam'], 1680 + 2090 + 355)

        # Araç ve hook karakter sayıları (ham metin değil, yalnızca uzunluk)
        self.assertEqual(data['araclar'][0]['tool'], 'Read')
        self.assertEqual(data['araclar'][0]['karakter'], len(self.secret_tool))
        self.assertEqual(data['hooklar'][0]['hook'], 'beyin-start')
        self.assertEqual(data['hooklar'][0]['karakter'], len(self.secret_hook))

        # Açılış yükü ölçümü
        self.assertEqual(data['acilis']['oturum'], 1)
        self.assertEqual(data['acilis']['ortalama_baglam'], 100 + 500 + 1000)

        # Oturum detayı da metin içermez
        detail = usage.session_detail(self.state, 'sess-001')
        detail_json = json.dumps(detail, ensure_ascii=False)
        for canary in (self.secret_prompt, self.secret_title, self.secret_agent_desc,
                       self.secret_tool, self.secret_hook):
            self.assertNotIn(canary, detail_json)
        self.assertEqual(len(detail['turlar']), 2)
        self.assertEqual(detail['ajanlar'][0]['agent_type'], 'Explore')

        # Kaynak dosya silindikten sonra ambardaki satırlar korunur
        self.main_jsonl.unlink()
        usage.ingest(self.state, projects_dir=self.projects)
        after = usage.summary(self.state, days=30, projects_dir=self.projects, now=self.now)
        self.assertEqual(after['toplam']['toplam'], t['toplam'])

    def _agent(self, name, steps):
        """steps: (dakika, yazılan 5 dk cache, yazılan 1 saat cache, okunan cache)."""
        _write_jsonl(self.proj_dir / 'sess-001' / 'subagents' / f'agent-{name}.jsonl', [
            {'type': 'assistant', 'timestamp': f'2026-11-30T{12 + minute // 60}:{minute % 60:02d}:00Z', 'requestId': f'{name}-{n}',
             'message': {'id': f'{name}-m{n}', 'model': 'claude-haiku-4-5',
                         'usage': {'input_tokens': 1, 'output_tokens': 5, 'cache_creation_input_tokens': short + long,
                                   'cache_creation': {'ephemeral_5m_input_tokens': short, 'ephemeral_1h_input_tokens': long},
                                   'cache_read_input_tokens': read}}}
            for n, (minute, short, long, read) in enumerate(steps)])

    def test_waiting_subagents_that_rewrite_their_context_are_measured(self):
        self._agent('bekleyen', [(0, 1000, 0, 0), (2, 100, 0, 1000), (12, 3200, 0, 0), (30, 3300, 0, 0)])
        self._agent('hizli', [(0, 1000, 0, 0), (1, 1100, 0, 0)])        # bekleme yok: başka nedenle yeniden yazım
        self._agent('okuyan', [(0, 1000, 0, 0), (20, 50, 0, 1000)])     # bekledi ama cache duruyordu
        self._agent('saatlik', [(0, 0, 1000, 0), (59, 0, 1100, 0)])     # zaten bir saatlik cache
        usage.ingest(self.state, projects_dir=self.projects)
        data = usage.summary(self.state, days=30, projects_dir=self.projects, now=self.now)
        self.assertEqual(data['ajan_bekleme'], {'yazma': 13050, 'yeniden': 6500, 'kez': 2})
        tip = next(t['metin'] for t in data['ipuclari'] if t['baslik'].startswith('Bekleyen'))
        self.assertIn('2 kez', tip)
        self.assertIn('%50', tip)
        self.assertIn('subagentPromptCacheTtl', tip)

    def test_waiting_subagent_tip_stays_silent_when_the_hour_cache_would_cost_more(self):
        self._agent('uzun', [(0, 1000, 0, 0), (90, 5000, 0, 0), (200, 6000, 0, 0)])  # bir saatlik cache de dolardı
        self._agent('az', [(0, 9000, 0, 0), (10, 5000, 0, 0), (20, 5000, 0, 0)])
        usage.ingest(self.state, projects_dir=self.projects)
        data = usage.summary(self.state, days=30, projects_dir=self.projects, now=self.now)
        self.assertEqual(data['ajan_bekleme'], {'yazma': 31200, 'yeniden': 10000, 'kez': 2})  # %32
        self.assertFalse([t for t in data['ipuclari'] if t['baslik'].startswith('Bekleyen')])

    def test_waiting_subagent_tip_stays_silent_without_a_pattern(self):
        self._agent('tek', [(0, 1000, 0, 0), (10, 1100, 0, 0)])
        usage.ingest(self.state, projects_dir=self.projects)
        data = usage.summary(self.state, days=30, projects_dir=self.projects, now=self.now)
        self.assertEqual(data['ajan_bekleme']['kez'], 1)
        self.assertFalse([t for t in data['ipuclari'] if t['baslik'].startswith('Bekleyen')])
        empty = usage.summary(self.state, days=30, project='yok', projects_dir=self.projects, now=self.now)
        self.assertEqual(empty['ajan_bekleme'], {'yazma': 0, 'yeniden': 0, 'kez': 0})


class UsageCliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='kullanim-paneli-usage-cli-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cwd = self.root / 'bos-calisma'
        self.cwd.mkdir()

    def _env(self, **extra):
        return inherited_env(**{'PYTHONDONTWRITEBYTECODE': '1', 'CLAUDE_CONFIG_DIR': str(self.root), **extra})

    def test_help_flag_prints_usage_and_writes_nothing_to_cwd(self):
        for flag in ('--help', '-h'):
            with self.subTest(flag=flag):
                res = subprocess.run(
                    [sys.executable, '-I', str(PACK / 'usage.py'), flag],
                    cwd=str(self.cwd), capture_output=True, text=True,
                    encoding='utf-8', errors='replace', env=self._env(), timeout=30,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn('usage.py', res.stdout)
                self.assertEqual(list(self.cwd.iterdir()), [])

    def test_unknown_flag_and_missing_state_exit_nonzero_without_creating_files(self):
        for args in ([], ['--bilinmeyen-bayrak']):
            with self.subTest(args=args):
                res = subprocess.run(
                    [sys.executable, '-I', str(PACK / 'usage.py'), *args],
                    cwd=str(self.cwd), capture_output=True, text=True,
                    encoding='utf-8', errors='replace', env=self._env(), timeout=30,
                )
                self.assertNotEqual(res.returncode, 0)
                self.assertEqual(list(self.cwd.iterdir()), [])

    def test_positional_state_ingests_into_target_only_and_handles_cp1252_help(self):
        projects = self.root / 'projects'
        _write_jsonl(projects / '-tmp-cli' / 's1.jsonl', [
            {'type': 'assistant', 'timestamp': '2026-11-30T10:00:05Z', 'requestId': 'r1',
             'message': {'id': 'm1', 'model': 'claude-sonnet-4-5',
                         'usage': {'input_tokens': 12, 'output_tokens': 8}}},
        ])
        state = self.root / 'state'
        res = subprocess.run(
            [sys.executable, '-I', str(PACK / 'usage.py'), str(state)],
            cwd=str(self.cwd), capture_output=True, text=True,
            encoding='utf-8', errors='replace',
            env=self._env(CLAUDE_CONFIG_DIR=str(self.root)), timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        payload = json.loads(res.stdout)
        self.assertEqual(payload['durum'], 'tamam')
        self.assertEqual(payload['taranan'], 1)
        self.assertTrue(usage.db_path(state).is_file())
        self.assertEqual(list(self.cwd.iterdir()), [])

        alt_projects = self.root / 'ozel-projeler'
        _write_jsonl(alt_projects / '-tmp-alt' / 's2.jsonl', [
            {'type': 'assistant', 'timestamp': '2026-11-30T10:05:05Z', 'requestId': 'r2',
             'message': {'id': 'm2', 'model': 'claude-sonnet-4-5',
                         'usage': {'input_tokens': 20, 'output_tokens': 5}}},
        ])
        state2 = self.root / 'state-explicit'
        res2 = subprocess.run(
            [sys.executable, '-I', str(PACK / 'usage.py'), str(state2), '--projects-dir', str(alt_projects)],
            cwd=str(self.cwd), capture_output=True, text=True,
            encoding='utf-8', errors='replace', env=self._env(), timeout=30,
        )
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertEqual(json.loads(res2.stdout)['taranan'], 1)
        self.assertTrue(usage.db_path(state2).is_file())
        self.assertEqual(list(self.cwd.iterdir()), [])

        # --projects-dir alone must find the transcripts: the default folder here is empty.
        empty_config = self.root / 'bos-config'
        empty_config.mkdir()
        state3 = self.root / 'state-only-flag'
        res3 = subprocess.run(
            [sys.executable, '-I', str(PACK / 'usage.py'), str(state3), '--projects-dir', str(alt_projects)],
            cwd=str(self.cwd), capture_output=True, text=True,
            encoding='utf-8', errors='replace', env=self._env(CLAUDE_CONFIG_DIR=str(empty_config)), timeout=30,
        )
        self.assertEqual(res3.returncode, 0, res3.stderr)
        self.assertEqual(json.loads(res3.stdout)['taranan'], 1)

        cp = subprocess.run(
            [sys.executable, '-B', str(PACK / 'usage.py'), '--help'],
            cwd=str(self.cwd), capture_output=True,
            env=self._env(PYTHONIOENCODING='cp1252'), timeout=30,
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(list(self.cwd.iterdir()), [])


class JevStatsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='kullanim-paneli-jev-')
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / 'state'
        self.state.mkdir()
        self.now = datetime(2026, 11, 30, 15, 0, 0, tzinfo=timezone.utc).timestamp()

        rows = [
            {'at': self.now - 3600, 'purpose': 'retrieval', 'mode': 'on', 'provider': 'typesafe',
             'latency_ms': 120, 'input_tokens': 1000, 'output_tokens': 100, 'cache_hit': True, 'degraded': False},
            {'at': self.now - 1800, 'purpose': 'review', 'mode': 'on', 'provider': 'typesafe',
             'latency_ms': 400, 'input_tokens': 2000, 'output_tokens': 200, 'cache_hit': False, 'degraded': True,
             'code': 'timeout'},
            {'at': self.now - 900, 'purpose': 'retrieval', 'mode': 'on', 'provider': 'typesafe',
             'latency_ms': 200, 'input_tokens': 500, 'cache_hit': False, 'degraded': False},
            # auto_context kalibrasyon olayı API çağrısı değildir; atlanmalı
            {'at': self.now - 600, 'event': 'auto_context', 'mode': 'on', 'outcome': 'scored', 'dropped': 1},
            # 14 günlük pencere dışı
            {'at': self.now - 30 * 86400, 'purpose': 'answer', 'mode': 'on', 'latency_ms': 50, 'input_tokens': 100},
            'bozuk-satir',
        ]
        _write_jsonl(self.state / 'jev-calls.jsonl', rows)
        (self.state / 'jev.json').write_text(
            json.dumps({'mode': 'on', 'provider': 'typesafe', 'features': ['context', 'review']}),
            encoding='utf-8')

    def test_status_reads_a_config_saved_with_a_utf8_bom(self):
        path = self.state / 'jev.json'
        path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())
        status = jev.summary(self.state, now=self.now)['durum']
        self.assertEqual((status['mod'], status['saglayici']), ('on', 'typesafe'))

    def test_latency_errors_cache_and_optional_pricing(self):
        s = jev.summary(self.state, now=self.now)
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
        priced = jev.summary(self.state, now=self.now, price_path=price_file)
        self.assertTrue(priced['fiyat_var'])
        self.assertAlmostEqual(priced['usd'], 3500 * 2.0 / 1e6 + 300 * 10.0 / 1e6)

    def test_price_file_saved_with_a_bom_is_read(self):
        price_file = self.state / 'fiyat.json'
        price_file.write_text('{"usd_per_million_input_tokens": 2.0}', encoding='utf-8-sig')
        priced = jev.summary(self.state, now=self.now, price_path=price_file)
        self.assertTrue(priced['fiyat_var'])
        self.assertAlmostEqual(priced['usd'], 3500 * 2.0 / 1e6)


class PanelServerAndCliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='kullanim-paneli-srv-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir()
        self.projects = self.root / 'projects'
        _write_jsonl(self.projects / '-tmp-demo' / 's1.jsonl', [
            {'type': 'user', 'timestamp': '2026-11-30T10:00:00Z',
             'message': {'role': 'user', 'content': 'GIZLI_SUNUCU_CANARY_7744'}},
            {'type': 'assistant', 'timestamp': '2026-11-30T10:00:05Z', 'requestId': 'r1',
             'message': {'id': 'm1', 'model': 'claude-sonnet-4-5',
                         'usage': {'input_tokens': 42, 'output_tokens': 18,
                                   'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 10}}},
        ])
        _write_jsonl(self.state / 'jev-calls.jsonl', [
            {'at': time.time() - 60, 'purpose': 'retrieval', 'mode': 'on',
             'latency_ms': 150, 'input_tokens': 250, 'cache_hit': False, 'degraded': True, 'code': 'rate_limit'},
        ])

    def _req(self, port, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
        try:
            sent = {'Host': f'127.0.0.1:{port}'}
            sent.update(headers or {})
            data = json.dumps(body).encode('utf-8') if body is not None else None
            if method == 'POST' and 'Content-Length' not in sent:
                sent['Content-Length'] = str(len(data or b''))
            conn.request(method, path, body=data, headers=sent)
            resp = conn.getresponse()
            return resp, resp.read()
        finally:
            conn.close()

    def ozet(self):
        result = subprocess.run([sys.executable, '-I', str(PACK / 'panel.py'), 'ozet', '--json', '--state', str(self.state),
                                 '--projects-dir', str(self.projects)], capture_output=True, timeout=30)
        self.assertNotIn(b'Traceback', result.stderr)
        return result.returncode, json.loads(result.stdout)

    def test_broken_store_and_log_are_named_with_a_next_step(self):
        state = self.state.resolve()  # the panel names the real folder, a temporary one may lie behind a link
        store, log = usage.db_path(state), state / 'jev-calls.jsonl'
        store.write_bytes(b'GIZLI-METIN' * 200)
        code, out = self.ozet()
        self.assertEqual((code, out['durum']), (1, 'hata'))
        self.assertTrue(out['mesaj'].startswith(f'{store} bozuk'), out)
        self.assertIn('taşıyıp', out['mesaj'])
        self.assertNotIn('GIZLI-METIN', out['mesaj'])
        store.unlink()
        store.mkdir()
        code, out = self.ozet()
        self.assertEqual((code, out['mesaj']), (1, f'{store} bir dosya değil, klasör. Klasörü başka yere taşıyın.'))
        store.rmdir()
        log.write_bytes('{"at": 1, "purpose": "GIZLI-METIN ş"}'.encode('cp1254'))
        code, out = self.ozet()
        self.assertEqual(code, 1)
        self.assertTrue(out['mesaj'].startswith(f'{log} UTF-8 değil.'), out)

    def test_a_dangling_store_link_is_not_called_a_permission_problem(self):
        store = usage.db_path(self.state.resolve())
        try:
            store.symlink_to(self.state / 'yok' / 'usage.sqlite3')
        except OSError:
            self.skipTest('no links here')
        code, out = self.ozet()
        self.assertEqual((code, out['mesaj']), (1, f'{store} olmayan bir dosyaya bağlantı. Bağlantıyı düzeltin ya da kaldırın.'))

    def test_deeply_nested_state_counts_as_malformed(self):
        deep = '{"a":' * 60000 + '1' + '}' * 60000
        for path in (self.state / 'jev-calls.jsonl', panel._running_path(self.state)):
            path.parent.mkdir(exist_ok=True)
            path.write_text(deep, encoding='utf-8')
        self.assertEqual(self.ozet()[0], 0)
        self.assertIsNone(panel.read_running(self.state))

    def test_cli_common_options_survive_both_positions(self):
        cmd = [sys.executable, '-I', str(PACK / 'panel.py')]
        common = ['--state', str(self.state), '--projects-dir', str(self.projects), '--vault', str(self.vault), '--json']
        for options in ([*common, 'ozet', '--days', '0'], ['ozet', *common, '--days', '0']):
            result = subprocess.run([*cmd, *options], capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['usage']['toplam']['inp'], 42)
            self.assertTrue(usage.db_path(self.state).is_file())
        rejected = subprocess.run([*cmd, '--vault', str(self.vault / 'missing'), 'durum'], capture_output=True, timeout=30)
        self.assertNotEqual(rejected.returncode, 0)

    def test_redirected_text_and_errors_are_utf8_under_a_legacy_code_page(self):
        env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUTF8': '0', 'PYTHONIOENCODING': 'cp1252'}
        cmd = [sys.executable, str(PACK / 'panel.py')]
        done = subprocess.run([*cmd, 'ozet', '--days', '0', '--state', str(self.state), '--projects-dir', str(self.projects)],
                              capture_output=True, env=env, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('Token özeti (tüm kayıtlar)', done.stdout.decode('utf-8'))
        wrong = subprocess.run([*cmd, 'ac', '--port', '1'], capture_output=True, env=env, timeout=30)
        self.assertEqual(wrong.returncode, 2)
        self.assertIn('arasında olmalı', wrong.stderr.decode('utf-8'))

    def test_explicit_state_never_loads_an_ambient_vault_cli(self):
        (self.vault / 'beyin.py').touch()
        script = self.vault / '.claude/scripts/beyin_v3_cli.py'
        script.parent.mkdir(parents=True)
        script.write_text("raise RuntimeError('unexpected vault import')", encoding='utf-8')
        result = subprocess.run([sys.executable, '-I', str(PACK / 'panel.py'), 'durum', '--state',
                                 str(self.state), '--json'], cwd=self.vault, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['durum'], 'calismiyor')

    def test_ozet_text_names_the_window_in_days(self):
        data = {'toplam': {}, 'oturumlar': []}
        self.assertIn('Token özeti (son 7 gün):', panel._human_ozet({**data, 'gun': 7}, {}))
        self.assertIn('Token özeti (tüm kayıtlar):', panel._human_ozet({**data, 'gun': None}, {}))

    def test_ozet_days_rejects_out_of_range_values(self):
        cmd = [sys.executable, '-I', str(PACK / 'panel.py'), 'ozet', '--state', str(self.state),
               '--projects-dir', str(self.projects), '--json']
        for bad in ('-5', '-1', '3651', '999999999'):
            with self.subTest(days=bad):
                res = subprocess.run([*cmd, '--days', bad], capture_output=True, timeout=30)
                self.assertEqual(res.returncode, 2, res.stderr.decode('utf-8', errors='replace'))
                self.assertIn('--days 0 ile 3650 arasında olmalı', res.stderr.decode('utf-8', errors='replace'))
        for ok in ('0', '3650'):
            with self.subTest(days=ok):
                res = subprocess.run([*cmd, '--days', ok], capture_output=True, timeout=30)
                self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))

    def test_state_inside_vault_is_refused(self):
        with self.assertRaises(panel.PanelError) as ctx:
            panel.resolve_state(vault=self.vault, state=self.vault / 'ic-state')
        self.assertEqual(ctx.exception.status, 400)

    def test_server_auth_security_headers_and_endpoints(self):
        core = panel.PanelCore(self.state, projects_dir=self.projects)
        srv = panel.PanelServer(0, core)
        thread = threading.Thread(target=srv.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), thread.join(timeout=5)))
        port = srv.port

        # Yetkisiz erişim reddedilir
        for path in ('/', '/api/durum', '/api/usage', '/api/jev', '/api/oturum?id=s1'):
            resp, _ = self._req(port, 'GET', path)
            self.assertEqual(resp.status, 401, path)

        # Host ve Origin korumaları
        resp, _ = self._req(port, 'GET', '/', headers={'Host': 'evil.example:80'})
        self.assertEqual(resp.status, 403)
        resp, _ = self._req(port, 'GET', '/api/durum', headers={'Origin': 'http://evil.example'})
        self.assertEqual(resp.status, 403)
        resp, _ = self._req(port, 'GET', '/api/durum', headers={'Sec-Fetch-Site': 'cross-site'})
        self.assertEqual(resp.status, 403)

        # Tek kullanımlık giriş bağlantısı
        tok = srv.new_launch_token()
        resp, _ = self._req(port, 'GET', '/?token=' + tok)
        self.assertEqual(resp.status, 303)
        app = srv.app_path
        self.assertEqual(resp.getheader('Location'), app)
        cookie_header = resp.getheader('Set-Cookie')
        self.assertIn('HttpOnly', cookie_header)
        self.assertIn('SameSite=Strict', cookie_header)
        # Çerez porta göre ayrılmadığı için yalnız rastgele uygulama yoluna bağlıdır, köke değil.
        self.assertIn('Path=' + app, cookie_header)
        cookie = cookie_header.split(';')[0]

        # Aynı launch token ikinci kez çalışmaz
        resp, _ = self._req(port, 'GET', '/?token=' + tok)
        self.assertEqual(resp.status, 401)

        # Sayfa ve güvenlik başlıkları
        resp, page = self._req(port, 'GET', app, headers={'Cookie': cookie})
        self.assertEqual(resp.status, 200)
        self.assertIn("script-src 'self'", resp.getheader('Content-Security-Policy'))
        self.assertEqual(resp.getheader('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(resp.getheader('X-Frame-Options'), 'DENY')
        csrf = re.search(rb'name="panel-csrf" content="([^"]+)"', page).group(1).decode()

        for static_path in ('/panel.css', '/panel.js'):
            resp, body = self._req(port, 'GET', static_path)
            self.assertEqual(resp.status, 200)
            self.assertTrue(body)

        # API uçları çalışır ve ham metin döndürmez
        resp, raw_usage = self._req(port, 'GET', app + 'api/usage?gun=0', headers={'Cookie': cookie})
        self.assertEqual(resp.status, 200)
        self.assertNotIn(b'GIZLI_SUNUCU_CANARY_7744', raw_usage)
        u = json.loads(raw_usage)
        self.assertEqual(u['toplam']['inp'], 42)
        self.assertEqual(u['toplam']['out'], 18)

        resp, raw_jev = self._req(port, 'GET', app + 'api/jev', headers={'Cookie': cookie})
        self.assertEqual(resp.status, 200)
        j = json.loads(raw_jev)
        self.assertEqual(j['cagri'], 1)
        self.assertEqual(j['hata_kodlari'], [{'kod': 'rate_limit', 'adet': 1}])

        resp, raw_sess = self._req(port, 'GET', app + 'api/oturum?id=s1', headers={'Cookie': cookie})
        self.assertEqual(resp.status, 200)
        self.assertNotIn(b'GIZLI_SUNUCU_CANARY_7744', raw_sess)

        # POST CSRF kontrolü
        resp, _ = self._req(port, 'POST', app + 'api/etkinlik',
                            headers={'Cookie': cookie, 'Origin': f'http://127.0.0.1:{port}',
                                     'Content-Type': 'application/json', 'X-Panel-CSRF': 'yanlis'},
                            body={})
        self.assertEqual(resp.status, 403)
        resp, _ = self._req(port, 'POST', app + 'api/etkinlik',
                            headers={'Cookie': cookie, 'Origin': f'http://127.0.0.1:{port}',
                                     'Content-Type': 'application/json', 'X-Panel-CSRF': csrf},
                            body={})
        self.assertEqual(resp.status, 200)

    def test_loopback_start_never_requires_reverse_dns(self):
        core = panel.PanelCore(self.state, projects_dir=self.projects)
        with mock.patch('socket.getfqdn', side_effect=AssertionError('unnecessary reverse DNS')):
            with panel.PanelServer(0, core) as server:
                self.assertEqual(server.server_name, '127.0.0.1')
                self.assertEqual(server.server_port, server.socket.getsockname()[1])

    def test_cli_lifecycle_and_cp1252_pipe_safety(self):
        env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONIOENCODING': 'cp1252'}
        installed = self.vault / 'scripts/kullanim-paneli'
        shutil.copytree(PACK, installed, ignore=shutil.ignore_patterns('__pycache__'))
        cmd = [sys.executable, str(installed / 'panel.py')]
        common = ['--state', str(self.state), '--projects-dir', str(self.projects)]

        # ozet --json (vault hiç dokunulmadan)
        r = subprocess.run(cmd + ['ozet', '--days', '0', '--json'] + common, capture_output=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr.decode('utf-8', 'replace'))
        payload = json.loads(r.stdout.decode('utf-8'))
        self.assertEqual(payload['usage']['toplam']['inp'], 42)
        self.assertEqual(payload['jev']['cagri'], 1)
        self.assertEqual(list(self.vault.iterdir()), [self.vault / 'scripts'])
        self.assertFalse((installed / '__pycache__').exists())

        # durum çalışmıyor iken
        r = subprocess.run(cmd + ['durum', '--json'] + common, capture_output=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout), {'durum': 'calismiyor', 'eski_kayit': False})

        # Sunucu başlat, durum ve durdur ile kapat
        proc = subprocess.Popen(cmd + ['ac', '--no-browser'] + common,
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

        r = subprocess.run(cmd + ['durum', '--json'] + common, capture_output=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)['durum'], 'calisiyor')

        r = subprocess.run(cmd + ['durdur', '--json'] + common, capture_output=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)['durum'], 'durduruldu')
        out, err = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0, err.decode('cp1252', 'replace'))
        self.assertTrue(out)

    def test_jev_settings_saved_with_a_utf8_bom_are_shown_as_saved(self):
        raw = json.dumps({'mode': 'on', 'provider': 'typesafe', 'features': ['context']}).encode()
        (self.state / 'jev.json').write_bytes(b'\xef\xbb\xbf' + raw)
        with mock.patch.dict(os.environ, {'BEYIN_JEV_DISABLE': ''}):
            shown = jev.status(self.state)
        self.assertEqual((shown['mod'], shown['saglayici']), ('on', 'typesafe'))

    def test_ozet_never_opens_env_file_or_reads_credentials(self):
        env_file = self.root / 'jev-secret.env'
        env_file.write_text('TYPESAFE_API_KEY=gizli_anahtar_canary_5511\n', encoding='utf-8')
        os.chmod(env_file, 0)
        self.addCleanup(lambda: env_file.exists() and os.chmod(env_file, 0o600))
        (self.state / 'jev.json').write_text(
            json.dumps({'mode': 'on', 'provider': 'typesafe', 'features': ['context', 'review'],
                        'env_file': str(env_file)}),
            encoding='utf-8',
        )

        cli = panel.load_cli(None)
        opened = []
        real_open = builtins.open

        def spy_open(file, *args, **kwargs):
            try:
                if Path(file).resolve() == env_file.resolve():
                    opened.append(str(file))
            except (TypeError, OSError):
                pass
            return real_open(file, *args, **kwargs)

        with mock.patch('builtins.open', side_effect=spy_open), \
                mock.patch.dict(os.environ, {'TYPESAFE_API_KEY': 'ortam_anahtar_canary'}):
            st = jev.status(self.state, cli=cli)
            self.assertEqual(st['mod'], 'on')
            self.assertEqual(st['saglayici'], 'typesafe')
            self.assertIsNone(st['anahtar_var'])

            s = jev.summary(self.state, cli=cli)
            self.assertEqual(s['durum']['mod'], 'on')
            self.assertIsNone(s['durum']['anahtar_var'])

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = panel.main(['ozet', '--days', '0', '--json', '--state', str(self.state),
                                 '--projects-dir', str(self.projects)])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload['jev']['durum']['mod'], 'on')
            self.assertEqual(payload['jev']['durum']['saglayici'], 'typesafe')
            self.assertIsNone(payload['jev']['durum']['anahtar_var'])

        self.assertEqual(opened, [])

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

        def tree(root_dir):
            return sorted(
                (p.relative_to(root_dir).as_posix(), p.is_dir(), p.stat().st_size if p.is_file() else 0)
                for p in root_dir.rglob('*')
            )

        before = tree(self.vault)
        env = {k: v for k, v in os.environ.items() if k != 'PYTHONDONTWRITEBYTECODE'}
        r = subprocess.run(
            [sys.executable, str(PACK / 'panel.py'), 'ozet', '--vault', str(self.vault),
             '--projects-dir', str(self.projects), '--days', '0', '--json'],
            capture_output=True, env=env, timeout=30,
        )
        self.assertEqual(r.returncode, 0, r.stderr.decode('utf-8', 'replace'))
        payload = json.loads(r.stdout.decode('utf-8'))
        self.assertEqual(payload['usage']['toplam']['inp'], 42)
        self.assertEqual(payload['jev']['cagri'], 1)
        self.assertEqual(payload['jev']['durum']['mod'], 'on')
        self.assertIsNone(payload['jev']['durum']['anahtar_var'])

        after = tree(self.vault)
        self.assertEqual(after, before)
        self.assertFalse((scripts_dir / '__pycache__').exists())


if __name__ == '__main__':
    unittest.main()
