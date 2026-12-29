"""extras/kullanim-paneli (#1029): sayaçların doğruluğu, bozuk transkriptler, gizlilik, komutlar ve yerel sunucu."""
import builtins
import contextlib
from datetime import datetime, timezone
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
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(PACK))

import jev  # noqa: E402
import panel  # noqa: E402
import usage  # noqa: E402
from v3_extras_video_motoru_test import check_pipe
from v3_in_process import as_text, run_here  # noqa: E402
from v3_package_helpers import inherited_env, snapshot  # noqa: E402

TS = '2026-12-10T10:00:00Z'
NOW = datetime(2026, 11, 30, 15, 0, 0, tzinfo=timezone.utc).timestamp()
MESSAGE_CANARY = 'GIZLI_SUNUCU_CANARY_7744'

def assistant(n, ts=TS, model='claude-x', inp=100, out=10, **tokens):
    return {'type': 'assistant', 'timestamp': ts, 'requestId': f'r{n}', 'message': {
        'id': f'm{n}', 'model': model, 'usage': {'input_tokens': inp, 'output_tokens': out, **tokens}}}

def write_jsonl(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8') as handle:
        for row in rows:
            handle.write((row if isinstance(row, str) else json.dumps(row, ensure_ascii=False)) + '\n')

class PanelCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state, self.projects, self.home = self.root / 'state', self.root / 'projects', self.root / 'home'
        self.proj = self.projects / '-tmp-proje'
        self.proj.mkdir(parents=True)
        self.home.mkdir()

    def write_session(self):
        write_jsonl(self.proj / 's1.jsonl',
                    {'type': 'user', 'timestamp': TS, 'message': {'role': 'user', 'content': MESSAGE_CANARY}},
                    assistant(1, inp=42, out=18))
        write_jsonl(self.state / 'jev-calls.jsonl', {
            'at': time.time() - 60, 'purpose': 'retrieval', 'mode': 'on', 'latency_ms': 150, 'input_tokens': 250,
            'cache_hit': False, 'degraded': True, 'code': 'rate_limit'})

    def ingest(self, state=None):
        return usage.ingest(state or self.state, projects_dir=self.projects)

    def summary(self, days=0, state=None, now=NOW, **filters):
        return usage.summary(state or self.state, days=days, projects_dir=self.projects, now=now, **filters)

    def rows(self, query, state=None):
        with contextlib.closing(sqlite3.connect(usage.db_path(state or self.state))) as con:
            return con.execute(query).fetchall()

    def stored(self, state=None):
        return (sorted(Path(path).name for path, in self.rows('SELECT path FROM files', state)),
                sorted(key for key, in self.rows('SELECT key FROM requests', state)))

    def command(self, *args, script=PACK / 'panel.py', cwd=None, process=False, **env):
        """Komutu bu süreçte, process ile yalıtılmış (-I) gerçek bir süreçte çalıştırır."""
        inherited = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home), BROWSER=os.devnull)
        inherited.pop('CLAUDE_CONFIG_DIR', None)
        env, cwd = {**inherited, **env}, cwd or self.root
        if process:
            return subprocess.run([sys.executable, '-I', str(script), *map(str, args)], cwd=cwd, env=env, text=True,
                                  capture_output=True, encoding='utf-8', timeout=60)
        return as_text(run_here(script, args, cwd, env))

    def panel(self, *args, **options):
        done = self.command(*args, '--projects-dir', self.projects, '--json', **options)
        self.assertNotIn('Traceback', done.stderr)
        return done.returncode, json.loads(done.stdout)

class PackageContractTest(unittest.TestCase):
    def test_static_assets_follow_strict_csp_and_no_innerhtml(self):
        js = (PACK / 'static' / 'panel.js').read_text(encoding='utf-8')
        for forbidden in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval('):
            self.assertNotIn(forbidden, js)
        for html_doc in (panel.index_page('tok'), panel.unlock_page(False)):
            self.assertNotIn('<style', html_doc.lower())
            self.assertIsNone(re.search(r'<script(?![^>]*\bsrc=)', html_doc, re.I))

class UsagePrivacyAndMetricsTest(PanelCase):
    SECRETS = {'prompt': 'GIZLI_MESAJ_CANARY_9871 banka sifreleri', 'title': 'BASLIK_CANARY_6543 ozel oturum basligi',
               'agent': 'ALT_AJAN_GOREV_CANARY_3210 gizli gorev', 'tool': 'ARAC_CIKTI_CANARY_1122 dosya icerigi',
               'hook': 'HOOK_CANARY_4455 baglam metni'}

    def setUp(self):
        super().setUp()

        def at(clock, kind, **fields):
            return {'type': kind, 'timestamp': f'2026-11-30T{clock}Z', **fields}

        def said(clock, content, **fields):
            return at(clock, 'user', message={'role': 'user', 'content': content}, **fields)

        def answer(clock, n, model, inp, out, written, read):
            return assistant(n, f'2026-11-30T{clock}Z', model, inp, out, cache_creation_input_tokens=written,
                             cache_read_input_tokens=read)

        prompt, title = self.SECRETS['prompt'], self.SECRETS['title']
        streamed = [answer(clock, 1, 'claude-sonnet-4-5', 100, out, 500, 1000)
                    for clock, out in (('10:00:10', 20), ('10:00:12', 80))]
        for row in streamed:
            row['message']['content'] = [{'type': 'tool_use', 'id': 'tu-1', 'name': 'Read'}]
        self.main_jsonl = self.proj / 'sess-001.jsonl'
        write_jsonl(
            self.main_jsonl,
            at('10:00:00', 'custom-title', customTitle=title),
            at('10:00:01', 'summary', summary=title),
            at('10:00:02', 'attachment', uuid='att-inst',
               attachment={'type': 'instructions', 'files': [{'content': 'x' * 400}]}),
            at('10:00:03', 'attachment', uuid='att-hook-1', attachment={
                'type': 'hook_additional_context', 'hookEvent': 'SessionStart', 'hookName': 'beyin-start',
                'content': self.SECRETS['hook']}),
            said('10:00:05', prompt),
            *streamed,
            said('10:00:15', [{'type': 'tool_result', 'tool_use_id': 'tu-1', 'content': self.SECRETS['tool']}]),
            answer('10:00:16', 'syn', '<synthetic>', 9999, 9999, 0, 0),
            said('10:00:20', prompt, isMeta=True),
            said('10:01:00', [{'type': 'text', 'text': prompt}]),
            answer('10:01:05', 2, 'claude-haiku-4-5', 50, 40, 0, 2000),
            'bozuk-json-satiri')
        write_jsonl(self.proj / 'sess-002-fork.jsonl', said('11:00:00', prompt), streamed[1])
        sub = self.proj / 'sess-001' / 'subagents'
        write_jsonl(sub / 'agent-sub1.jsonl', answer('10:02:00', 3, 'claude-haiku-4-5', 30, 25, 200, 100))
        (sub / 'agent-sub1.meta.json').write_text(
            json.dumps({'agentType': 'Explore', 'description': self.SECRETS['agent']}), encoding='utf-8')

    def assert_no_text(self, data):
        for secret in self.SECRETS.values():
            self.assertNotIn(secret, data)

    def test_ingest_stores_no_raw_message_text_and_counts_accurately(self):
        self.state.mkdir()
        with contextlib.closing(sqlite3.connect(usage.db_path(self.state))) as con, con:
            con.execute('CREATE TABLE prompts(file TEXT, idx INTEGER, session TEXT, ts TEXT, text TEXT)')
            con.execute("INSERT INTO prompts VALUES('f', 0, 's', 't', ?)", (self.SECRETS['prompt'],))
        result = self.ingest()
        self.assertEqual((result['durum'], result['taranan'], result['guncellenen']), ('tamam', 3, 3))
        self.assertEqual(self.ingest()['guncellenen'], 0)
        self.assertEqual(self.rows("SELECT name FROM sqlite_master WHERE name='prompts'"), [])
        self.assert_no_text(usage.db_path(self.state).read_bytes().decode('utf-8', 'replace'))

        data = self.summary(days=30)
        self.assert_no_text(json.dumps(data, ensure_ascii=False))
        total = data['toplam']
        self.assertEqual({name: total[name] for name in ('istek', 'inp', 'out', 'cc5', 'cr', 'taze', 'toplam')},
                         {'istek': 3, 'inp': 180, 'out': 145, 'cc5': 700, 'cr': 3100, 'taze': 180 + 145 + 700,
                          'toplam': 1680 + 2090 + 355})
        tool, hook = data['araclar'][0], data['hooklar'][0]
        self.assertEqual((tool['tool'], tool['karakter']), ('Read', len(self.SECRETS['tool'])))
        self.assertEqual((hook['hook'], hook['karakter']), ('beyin-start', len(self.SECRETS['hook'])))
        self.assertEqual((data['acilis']['oturum'], data['acilis']['ortalama_baglam']), (1, 100 + 500 + 1000))

        detail = usage.session_detail(self.state, 'sess-001')
        self.assert_no_text(json.dumps(detail, ensure_ascii=False))
        self.assertEqual((len(detail['turlar']), detail['ajanlar'][0]['agent_type']), (2, 'Explore'))

        self.main_jsonl.unlink()
        self.ingest()
        self.assertEqual(self.summary(days=30)['toplam']['toplam'], total['toplam'])

    def test_project_name_drops_any_home_folder_and_updates_stored_rows(self):
        for number, home in enumerate(('/home/ali', '/home/ali.kaya', '/Users/ayşe_k', '/Users/Öcel', '/home/son_', '/Users/sonş')):
            folder = home.translate(str.maketrans('/._şÖ', '-----'))
            write_jsonl(self.projects / f'{folder}-sera' / f'{number}.jsonl', assistant(f'a{number}'))
            write_jsonl(self.projects / folder / f'ev{number}.jsonl', assistant(f'b{number}'))
            self.ingest()  # stored under the name an older version gave
            with self.subTest(home=home), mock.patch.object(usage.Path, 'home', return_value=Path(home)):
                self.ingest()
                names = {row['project'] for row in self.summary()['proje']}
                self.assertLessEqual({'sera', 'ev klasörü (~)'}, names)
                self.assertFalse([name for name in names if name.startswith(folder)])

    def test_project_name_matches_windows_home_regardless_of_drive_or_case(self):
        with mock.patch.object(usage.Path, 'home', return_value=Path('C:\\Users\\Ali')):
            self.assertEqual(usage._project_name(Path('c--Users-Ali-Documents-Proje')), 'Documents-Proje')
            self.assertEqual(usage._project_name(Path('C--Users-Ali-Documents-Proje')), 'Documents-Proje')
            self.assertEqual(usage._project_name(Path('c--users-ali')), 'ev klasörü (~)')
            self.assertEqual(usage._project_name(Path('d--Users-Ali-Proje')), 'd--Users-Ali-Proje')
            self.assertEqual(usage._project_name(Path('c--Users-Ali2-Proje')), 'c--Users-Ali2-Proje')

    def test_session_total_is_not_capped_by_the_list(self):
        for n in range(204):
            write_jsonl(self.projects / 'many' / f'{n}.jsonl',
                        assistant(f'many-{n}', ts='2026-11-30T12:00:00Z', inp=10_000 if n < 102 else 90_000))
        self.ingest()
        data = self.summary(project='many')
        self.assertEqual((len(data['oturumlar']), data['oturum_sayisi']), (200, 204))
        self.assertEqual(data['acilis']['medyan_baglam'], 50_000)
        self.assertEqual(self.summary(day='2026-11-29')['oturum_sayisi'], 0)

    def test_refresh_and_v1_migration_keep_forked_tool_and_hook_ownership(self):
        fork = self.projects / 'other-project' / 'copied-session.jsonl'
        fork.parent.mkdir()
        shutil.copyfile(self.main_jsonl, fork)
        self.ingest()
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
        self.ingest()
        for table in ('tools', 'hooks'):
            self.assertEqual(self.rows(f'SELECT COUNT(*) FROM {table}'), [(2,)])
            self.assertEqual(self.rows(f'SELECT session FROM u{table}'), [('sess-001',)])
        stats = self.summary(project='other-project')
        self.assertEqual((stats['araclar'], stats['hooklar']), ([], []))

    def _agent(self, name, *steps):
        """steps: (dakika, yazılan 5 dk cache, yazılan 1 saat cache, okunan cache)."""
        write_jsonl(self.proj / 'sess-001' / 'subagents' / f'agent-{name}.jsonl', *(
            assistant(f'{name}-{n}', ts=f'2026-11-30T{12 + minute // 60}:{minute % 60:02d}:00Z', inp=1,
                      cache_creation_input_tokens=short + long, cache_read_input_tokens=read,
                      cache_creation={'ephemeral_5m_input_tokens': short, 'ephemeral_1h_input_tokens': long})
            for n, (minute, short, long, read) in enumerate(steps)))

    def _waiting(self, **filters):
        self.ingest()
        data = self.summary(days=30, **filters)
        return data['ajan_bekleme'], [t['metin'] for t in data['ipuclari'] if t['baslik'].startswith('Bekleyen')]

    def test_waiting_subagents_that_rewrite_their_context_are_measured(self):
        self._agent('bekleyen', (0, 1000, 0, 0), (2, 100, 0, 1000), (12, 3200, 0, 0), (30, 3300, 0, 0))
        self._agent('hizli', (0, 1000, 0, 0), (1, 1100, 0, 0))        # bekleme yok: başka nedenle yeniden yazım
        self._agent('okuyan', (0, 1000, 0, 0), (20, 50, 0, 1000))     # bekledi ama cache duruyordu
        self._agent('saatlik', (0, 0, 1000, 0), (59, 0, 1100, 0))     # zaten bir saatlik cache
        waiting, (tip,) = self._waiting()
        self.assertEqual(waiting, {'yazma': 13050, 'yeniden': 6500, 'kez': 2})
        for part in ('2 kez', '%50', 'subagentPromptCacheTtl'):
            self.assertIn(part, tip)

    def test_waiting_subagent_tip_stays_silent_when_the_hour_cache_would_cost_more(self):
        self._agent('uzun', (0, 1000, 0, 0), (90, 5000, 0, 0), (200, 6000, 0, 0))  # bir saatlik cache de dolardı
        self._agent('az', (0, 9000, 0, 0), (10, 5000, 0, 0), (20, 5000, 0, 0))
        self.assertEqual(self._waiting(), ({'yazma': 31200, 'yeniden': 10000, 'kez': 2}, []))  # %32

    def test_waiting_subagent_tip_stays_silent_without_a_pattern(self):
        self._agent('tek', (0, 1000, 0, 0), (10, 1100, 0, 0))
        waiting, tips = self._waiting()
        self.assertEqual((waiting['kez'], tips), (1, []))
        self.assertEqual(self._waiting(project='yok')[0], {'yazma': 0, 'yeniden': 0, 'kez': 0})

class UsageCliTest(PanelCase):
    def setUp(self):
        super().setUp()
        self.cwd = self.root / 'bos-calisma'
        self.cwd.mkdir()
        write_jsonl(self.proj / 's1.jsonl', assistant(1))

    def usage(self, *args, **env):
        done = self.command(*args, script=PACK / 'usage.py', cwd=self.cwd, **env)
        self.assertEqual(list(self.cwd.iterdir()), [])
        return done

    def test_help_and_wrong_arguments_write_nothing(self):
        self.assertEqual(self.usage('--help').returncode, 0)
        self.assertEqual(self.usage('--bilinmeyen-bayrak').returncode, 2)

    def test_transcripts_come_from_the_config_folder_or_the_named_one(self):
        for name, folder, flags in (('config', self.root, []), ('named', self.home, ['--projects-dir', self.projects])):
            state = self.root / name
            done = self.usage(state, *flags, CLAUDE_CONFIG_DIR=str(folder), process=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(done.stdout)['taranan'], 1)
            self.assertTrue(usage.db_path(state).is_file())

class JevStatsTest(PanelCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {'BEYIN_JEV_DISABLE': ''}))
        self.state.mkdir()
        call = {'mode': 'on', 'provider': 'typesafe', 'cache_hit': False, 'degraded': False}
        write_jsonl(
            self.state / 'jev-calls.jsonl',
            {**call, 'at': NOW - 3600, 'purpose': 'retrieval', 'latency_ms': 120, 'input_tokens': 1000,
             'output_tokens': 100, 'cache_hit': True},
            {**call, 'at': NOW - 1800, 'purpose': 'review', 'latency_ms': 400, 'input_tokens': 2000,
             'output_tokens': 200, 'degraded': True, 'code': 'timeout'},
            {**call, 'at': NOW - 900, 'purpose': 'retrieval', 'latency_ms': 200, 'input_tokens': 500},
            # auto_context kalibrasyon olayı API çağrısı değildir; atlanmalı.
            {'at': NOW - 600, 'event': 'auto_context', 'mode': 'on', 'outcome': 'scored', 'dropped': 1},
            {'at': NOW - 30 * 86400, 'purpose': 'answer', 'mode': 'on', 'latency_ms': 50, 'input_tokens': 100},
            'bozuk-satir')
        (self.state / 'jev.json').write_text(
            json.dumps({'mode': 'on', 'provider': 'typesafe', 'features': ['context', 'review']}), encoding='utf-8')

    def test_latency_errors_and_cache(self):
        stats = jev.summary(self.state, now=NOW)
        want = {'toplam_kayit': 4, 'pencere_cagri': 3, 'cagri': 3, 'gecikme_medyan_ms': 200, 'gecikme_p95_ms': 400,
                'degraded': 1, 'hata_sayisi': 1, 'hata_kodlari': [{'kod': 'timeout', 'adet': 1}], 'cache_hit': 1,
                'input_token': 3500, 'output_token': 300, 'fiyat_var': False, 'usd': None}
        self.assertEqual({name: stats[name] for name in want}, want)
        self.assertAlmostEqual(stats['degraded_oran'], 1 / 3)
        self.assertAlmostEqual(stats['cache_oran'], 1 / 3)
        self.assertEqual((stats['durum']['mod'], stats['durum']['saglayici']), ('on', 'typesafe'))

    def test_settings_and_prices_are_read_with_and_without_a_bom(self):
        settings, prices = self.state / 'jev.json', self.state / 'fiyat.json'
        settings.write_bytes(b'\xef\xbb\xbf' + settings.read_bytes())
        for encoding, rates, usd in (
                ('utf-8', {'usd_per_million_input_tokens': 2.0, 'usd_per_million_output_tokens': 10.0}, 0.01),
                ('utf-8-sig', {'usd_per_million_input_tokens': 2.0}, 0.007)):
            with self.subTest(encoding):
                prices.write_text(json.dumps(rates), encoding=encoding)
                stats = jev.summary(self.state, now=NOW, price_path=prices)
                self.assertTrue(stats['fiyat_var'])
                self.assertAlmostEqual(stats['usd'], usd)
                self.assertEqual((stats['durum']['mod'], stats['durum']['saglayici']), ('on', 'typesafe'))

    def test_jev_read_calls_and_summary_tolerate_bom_line_separators_and_bad_numbers(self):
        raw = '\n'.join((
            '{"at": %d, "purpose": "context", "note": "a\u2028b", "latency_ms": 120}' % (NOW - 60),
            '{"at": 1e20, "purpose": "context"}',
            '{"at": Infinity, "purpose": "context"}',
            '{"at": %d, "purpose": "review", "latency_ms": NaN, "input_tokens": Infinity}' % (NOW - 30),
        )) + '\n'
        (self.state / jev.LOG_NAME).write_bytes(b'\xef\xbb\xbf' + raw.encode('utf-8'))
        self.assertGreaterEqual(len(jev.read_calls(self.state)), 2)
        stats = jev.summary(self.state, now=NOW)
        self.assertEqual(stats['pencere_cagri'], 2)
        self.assertEqual(stats['gecikme_medyan_ms'], 120)
        self.assertEqual(stats['gecikme_p95_ms'], 120)
        self.assertEqual(stats['input_token'], 0)

class PanelCommandTest(PanelCase):
    def setUp(self):
        super().setUp()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state.mkdir()
        self.write_session()

    def ozet(self):
        return self.panel('ozet', '--state', self.state)

    def test_broken_store_and_log_are_named_with_a_next_step(self):
        store, log = usage.db_path(self.state), self.state / 'jev-calls.jsonl'
        for path, data in ((store, b'GIZLI-METIN' * 200), (store, None), (log, 'GIZLI-METIN ş'.encode('cp1254'))):
            with self.subTest(path=path, directory=data is None):
                path.mkdir() if data is None else path.write_bytes(data)
                code, out = self.ozet()
                self.assertEqual((code, out['durum']), (1, 'hata'))
                self.assertIn(str(path), out['mesaj'])
                self.assertNotIn('GIZLI-METIN', out['mesaj'])
                path.rmdir() if data is None else path.unlink()

    def test_missing_store_link_target_is_not_a_permission_error(self):
        store = usage.db_path(self.state)
        try:
            store.symlink_to(self.state / 'missing' / store.name)
        except OSError as exc:
            self.skipTest(str(exc))
        code, out = self.ozet()
        self.assertEqual(code, 1)
        self.assertIn(f'{store} olmayan bir dosyaya bağlantı', out['mesaj'])

    def test_deeply_nested_state_counts_as_malformed(self):
        deep = '{"a":' * 60000 + '1' + '}' * 60000
        for path in (self.state / 'jev-calls.jsonl', panel._running_path(self.state)):
            path.parent.mkdir(exist_ok=True)
            path.write_text(deep, encoding='utf-8')
        self.assertEqual(self.ozet()[0], 0)
        self.assertIsNone(panel.read_running(self.state))

    def test_common_options_survive_both_positions(self):
        common = ('--state', self.state, '--vault', self.vault, '--projects-dir', self.projects, '--json')
        for args in ((*common, 'ozet', '--days', '0'), ('ozet', *common, '--days', '0')):
            done = self.command(*args)
            self.assertEqual(done.returncode, 0, done.stderr)
            used = json.loads(done.stdout)['usage']
            self.assertEqual((used['toplam']['inp'], used['oturumlar'][0]['project']), (42, 'geçici klasör'))
        self.assertEqual(self.command('--vault', self.vault / 'missing', 'durum').returncode, 2)

    def test_redirected_text_and_errors_are_utf8_under_a_legacy_code_page(self):
        check_pipe(self, PACK / "panel.py", 0, "ozet", "--days", "0", "--state", self.state, "--projects-dir", self.projects)
        check_pipe(self, PACK / "panel.py", 2, "ac", "--port", "1", error=True)

    def test_the_server_starts_answers_and_stops_from_the_installed_folder(self):
        env = inherited_env(PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='cp1252')
        installed = self.vault / 'scripts/kullanim-paneli'
        shutil.copytree(PACK, installed, ignore=shutil.ignore_patterns('__pycache__'))
        command = [sys.executable, str(installed / 'panel.py')]
        common = ['--state', str(self.state), '--projects-dir', str(self.projects)]

        def answer(*args):
            done = subprocess.run([*command, *args, '--json', *common], capture_output=True, env=env, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', 'replace'))
            return json.loads(done.stdout.decode('utf-8'))

        summary = answer('ozet', '--days', '0')
        self.assertEqual((summary['usage']['toplam']['inp'], summary['jev']['cagri']), (42, 1))
        self.assertEqual(list(self.vault.iterdir()), [self.vault / 'scripts'])
        self.assertFalse((installed / '__pycache__').exists())
        self.assertEqual(self.panel('durum', '--state', self.state)[1], {'durum': 'calismiyor', 'eski_kayit': False})

        proc = subprocess.Popen([*command, 'ac', '--no-browser', *common], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env)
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
            time.sleep(0.02)
        self.assertEqual(running['pid'], proc.pid)
        status, body = panel._request(running, 'GET', '/api/durum')
        self.assertEqual((status, Path(json.loads(body)['state'])), (200, self.state))
        self.assertEqual(self.panel('durum', '--state', self.state)[1]['durum'], 'calisiyor')
        self.assertEqual(answer('durdur')['durum'], 'durduruldu')
        out, err = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0, err.decode('cp1252', 'replace'))
        self.assertTrue(out)

    def test_ozet_never_opens_env_file_or_reads_credentials(self):
        env_file = self.root / 'jev-secret.env'
        env_file.write_text('TYPESAFE_API_KEY=gizli_anahtar_canary_5511\n', encoding='utf-8')
        os.chmod(env_file, 0)
        self.addCleanup(os.chmod, env_file, 0o600)
        (self.state / 'jev.json').write_text(json.dumps({
            'mode': 'on', 'provider': 'typesafe', 'features': ['context', 'review'], 'env_file': str(env_file)}),
            encoding='utf-8')
        cli, real_open = panel.load_cli(None), builtins.open

        def spy_open(file, *args, **kwargs):
            with contextlib.suppress(TypeError, OSError):
                if Path(file).resolve() == env_file:
                    self.fail("credential file opened")
            return real_open(file, *args, **kwargs)

        buf = io.StringIO()
        with mock.patch('builtins.open', spy_open), mock.patch('io.open', spy_open), contextlib.redirect_stdout(buf), \
                mock.patch.dict(os.environ, {'TYPESAFE_API_KEY': 'ortam_anahtar_canary'}):
            shown = [jev.status(self.state, cli=cli), jev.summary(self.state, cli=cli)['durum']]
            self.assertEqual(panel.main(['ozet', '--days', '0', '--json', '--state', str(self.state),
                                         '--projects-dir', str(self.projects)]), 0)
        shown.append(json.loads(buf.getvalue())['jev']['durum'])
        for status in shown:
            self.assertEqual((status['mod'], status['saglayici'], status['anahtar_var']), ('on', 'typesafe', None))

    def test_ozet_with_vault_flag_writes_nothing_to_vault_without_dontwritebytecode(self):
        scripts = self.vault / '.claude' / 'scripts'
        scripts.mkdir(parents=True)
        shutil.copy2(ROOT / 'scripts' / 'beyin_v3.py', scripts / 'beyin_v3_cli.py')
        shutil.copy2(ROOT / 'template' / '.claude' / 'scripts' / 'beyin_v3_jev_client.py', scripts)
        (scripts / 'beyin_v3_sync.py').write_text('# marker\n', encoding='utf-8')
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(self.state)}), encoding='utf-8')
        env_file = self.root / 'vault-jev.env'
        env_file.write_text('TYPESAFE_API_KEY=gizli_vault_canary\n', encoding='utf-8')
        (self.state / 'jev.json').write_text(json.dumps({
            'mode': 'on', 'provider': 'typesafe', 'features': ['context'], 'env_file': str(env_file)}),
            encoding='utf-8')

        before = snapshot(self.vault)
        env = {key: value for key, value in inherited_env().items() if key != 'PYTHONDONTWRITEBYTECODE'}
        done = subprocess.run([sys.executable, str(PACK / 'panel.py'), 'ozet', '--vault', str(self.vault),
                               '--projects-dir', str(self.projects), '--days', '0', '--json'],
                              capture_output=True, env=env, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', 'replace'))
        payload = json.loads(done.stdout.decode('utf-8'))
        self.assertEqual((payload['usage']['toplam']['inp'], payload['jev']['cagri']), (42, 1))
        self.assertEqual((payload['jev']['durum']['mod'], payload['jev']['durum']['anahtar_var']), ('on', None))
        self.assertEqual(snapshot(self.vault), before)

if __name__ == "__main__":
    unittest.main()
