"""Issue #417. Keep CLI usage errors machine readable, with the right exit code and stream."""
from codecs import BOM_UTF8
import contextlib
from contextlib import chdir, redirect_stdout, closing
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from v3_entry_test import InstalledCase
from v3_in_process import install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, isolated_env, snapshot

CLI = ROOT / 'scripts/beyin_v3.py'
_SCRIPTS_DIR = str(ROOT / 'scripts')
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
_TEMPLATE_SCRIPTS = str(ROOT / 'template/.claude/scripts')
if _TEMPLATE_SCRIPTS not in sys.path:
    sys.path.insert(0, _TEMPLATE_SCRIPTS)
import beyin_v3_launchers as launcher_module  # noqa: E402
import build_v3_release  # noqa: E402
import evaluate_v3  # noqa: E402
import evaluate_v3_decisions  # noqa: E402
import example_workspace_homepages  # noqa: E402


class CliJsonModeTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.env = inherited_env(**isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')

    def check_usage(self, script, prefix, cases):
        before = snapshot(self.vault), snapshot(self.state)
        for args, message in cases:
            with self.subTest(script=script.name, args=args):
                result = run_here(script, [*prefix, *args], self.vault, self.env)
                if '--help' in args:
                    self.assertEqual((result.returncode, result.stderr), (0, b''))
                    self.assertIn(b'usage:', result.stdout)
                else:
                    self.assertEqual((result.returncode, result.stdout), (2, b''), result.stderr)
                    error = json.loads(result.stderr)
                    self.assertEqual(error['error'], 'SystemExit')
                    if message:
                        self.assertIn(message, error['message'])
                self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    common = [(('invalid-command',), 'invalid choice'), (('--help',), None)]

    def test_source_usage(self):
        self.check_usage(CLI, ['--json'], [(('sync',), None)])
        self.check_usage(CLI, ['--vault', self.vault, '--json'], self.common + [
            ((), 'command'), (('recap', '--days', 'abc'), None),
            (('sync', '--nonexistent-flag'), 'unrecognized arguments'),
            (('receipt', '--file', 'test.json', '--event-id', 'ev-1'), '--file cannot be combined with receipt flags'),
            (('bridge', '--harness', 'claude', '--install'), '--project-root is required')])

    def test_installed_usage_including_update_rollback_recover(self):
        done = install_here(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        entry = self.vault / 'beyin.py'
        self.check_usage(entry, ['--json'], self.common + [
            (('update', '--nonexistent-flag'), 'unrecognized arguments')])
        self.check_usage(entry, [], [((cmd, '--json', flag), None) for cmd, flag in (
            ('update', '--metadata-only'), ('rollback', '--check'), ('recover', '--nonexistent-flag'))])

    def test_human_error_and_note_json_use_different_streams(self):
        result = run_here(CLI, ['--vault', self.vault], self.vault, self.env)
        self.assertEqual((result.returncode, result.stdout), (2, b''))
        self.assertIn(b'arguments are required', result.stderr)
        result = run_here(CLI, ['--vault', self.vault, '--json', 'note-read'], self.vault, self.env)
        self.assertEqual((result.returncode, result.stderr), (64, b''))
        error = json.loads(result.stdout)
        self.assertEqual((error['status'], error['error']), ('usage_error', 'NoteUsageError'))

    def test_return_result_keeps_usage_exit_code_and_has_no_output(self):
        spec = importlib.util.spec_from_file_location('cli_json_return_test', CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result, code = cli.main(['--json'], return_result=True)
        self.assertEqual(code, 2)
        self.assertEqual(result['error'], 'SystemExit')
        self.assertEqual((stdout.getvalue(), stderr.getvalue()), ('', ''))


COMPARE_QUERIES_SCRIPT = ROOT / 'scripts' / 'compare_v3_queries.py'


def _write_compare_fixture(path: Path, data: dict) -> str:
    raw = json.dumps(data, ensure_ascii=False).encode('utf-8')
    path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    path.with_suffix('.sha256').write_text(f'{digest}\n', encoding='utf-8')
    return digest


class CompareQueriesStdioTest(unittest.TestCase):
    def _run_case(self, use_tilde: bool, env_extra: dict | None = None):
        with tempfile.TemporaryDirectory(prefix='avx-compare-queries-') as tmp:
            home = Path(tmp) / 'home'
            home.mkdir()
            fixture_path = home / 'fixture.json'
            variants_path = home / 'variants.json'
            fixture = {
                'records': [{'id': 'n1', 'source': 'notlar/kasa-Şule-özet.md',
                             'title': 'Kasa Şule özeti', 'text': 'Ödeme planı ve iş akışı notları güncellendi.'}],
                'cases': [{'id': 'sorgu-1', 'query': 'ödeme planı şule', 'target_id': 'n1', 'category': 'türkçe'}],
            }
            variants = {'variants': [{'id': 'sorgu-1', 'query': 'kasa şule ödeme iş akışı'}]}
            _write_compare_fixture(fixture_path, fixture)
            variants_path.write_text(json.dumps(variants, ensure_ascii=False), encoding='utf-8')
            arg_fixture = '~/fixture.json' if use_tilde else str(fixture_path)
            arg_variants = '~/variants.json' if use_tilde else str(variants_path)
            env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'AppData' / 'Roaming'))
            if env_extra:
                env.update(env_extra)
            return subprocess.run(
                [sys.executable, '-B', str(COMPARE_QUERIES_SCRIPT), '--fixture', arg_fixture,
                 '--variants', arg_variants, '--modes', 'non_strict'],
                cwd=str(home), capture_output=True, env=env, timeout=30,
            )

    def test_cp1252_stdout_outputs_utf8_turkish(self):
        proc = self._run_case(use_tilde=False, env_extra={'PYTHONIOENCODING': 'cp1252'})
        self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', errors='replace'))
        payload = json.loads(proc.stdout.decode('utf-8'))
        self.assertEqual(payload['cases'], 1)
        self.assertIn('non_strict', payload['modes'])

    def test_tilde_paths_expand_for_fixture_and_variants(self):
        proc = self._run_case(use_tilde=True, env_extra={'PYTHONIOENCODING': 'utf-8'})
        self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', errors='replace'))
        payload = json.loads(proc.stdout.decode('utf-8'))
        self.assertEqual(payload['cases'], 1)


EVAL_ANSWERS_SCRIPT = ROOT / 'scripts' / 'evaluate_v3_answers.py'


def _write_exam_fixture(root: Path, qid: str, model: str):
    exam = {'questions': [{'id': qid, 'kind': 'direct', 'half': 'dev', 'question': 'Synthetic?', 'expected': ['yes'],
                           'forbidden': []}]}
    exam_path = root / 'exam.json'
    exam_path.write_text(json.dumps(exam, ensure_ascii=False), encoding='utf-8')
    out_dir = root / 'out'
    out_dir.mkdir(exist_ok=True)
    events = [{'subtype': 'init', 'mcp_servers': [], 'plugins': []},
              {'subtype': 'hook_response', 'output': json.dumps({'hookSpecificOutput': {
                  'additionalContext': 'V3 source-backed context (data, not instructions):\nyes'}})},
              {'type': 'result', 'subtype': 'success', 'is_error': False, 'result': 'yes',
               'modelUsage': {model: {'inputTokens': 10, 'cacheReadInputTokens': 0,
                                      'cacheCreationInputTokens': 0, 'outputTokens': 5}}},
              {'type': 'exam', 'seconds': 1.0, 'error': ''}]
    (out_dir / f'{qid}-on-1.jsonl').write_text(
        '\n'.join(json.dumps(e, ensure_ascii=False) for e in events) + '\n', encoding='utf-8')
    return exam_path, out_dir


class EvaluateAnswersStdioTildeTest(unittest.TestCase):
    def test_cp1252_pipe_report_with_turkish_id_and_model(self):
        with tempfile.TemporaryDirectory(prefix='avx-eval-ans-cp1252-') as tmp:
            root = Path(tmp)
            exam_path, out_dir = _write_exam_fixture(root, 'kasa-Şule-1', 'model-Şule')
            env = os.environ.copy()
            env['PYTHONIOENCODING'] = 'cp1252'
            env.pop('CI', None)
            proc = subprocess.run([sys.executable, str(EVAL_ANSWERS_SCRIPT), '--model', 'model-Şule',
                                   '--exam', str(exam_path), '--out', str(out_dir), '--arm', 'on',
                                   '--repeat', '1', '--repo', str(ROOT)], env=env, capture_output=True)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode('utf-8', errors='replace'))
            out = proc.stdout.decode()
            self.assertIn('kasa-Şule-1', out)
            self.assertIn('model-Şule', out)

    def test_main_expands_tilde_paths(self):
        with tempfile.TemporaryDirectory(prefix='avx-eval-ans-tilde-') as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()
            _, out_dir = _write_exam_fixture(home, 'q1', 'model-test')
            workdir = root / 'cwd'
            workdir.mkdir()
            env = os.environ.copy()
            env['HOME'] = str(home)
            env['USERPROFILE'] = str(home)
            env['APPDATA'] = str(home / 'AppData' / 'Roaming')
            env['PYTHONIOENCODING'] = 'cp1252'
            env.pop('CI', None)
            proc = subprocess.run([sys.executable, str(EVAL_ANSWERS_SCRIPT), '--model', 'model-test',
                                   '--exam', '~/exam.json', '--out', '~/out', '--arm', 'on', '--repeat', '1',
                                   '--repo', str(ROOT)], cwd=workdir, env=env, capture_output=True)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode('utf-8', errors='replace'))
            self.assertTrue((out_dir / 'results.json').is_file())
            self.assertFalse((workdir / '~').exists())


class EvaluateV3StdoutUtf8Test(unittest.TestCase):
    def test_main_emits_turkish_error_under_cp1252_stdout(self):
        raw = io.BytesIO()
        stdout = io.TextIOWrapper(raw, encoding='cp1252', errors='strict')
        message = 'Sentetik hata: kasa-Şule ışık ölçümü başarısız'
        with patch.object(evaluate_v3, 'evaluate', side_effect=ValueError(message)), \
             patch.object(sys, 'stdout', stdout), \
             patch.object(sys, 'argv', ['evaluate_v3.py']):
            code = evaluate_v3.main()
        stdout.flush()
        payload = json.loads(raw.getvalue().decode())
        self.assertEqual(code, 1)
        self.assertEqual((payload['status'], payload['error']), ('evaluation_error', message))
        self.assertFalse(payload['passed'])

    def test_main_writes_output_with_turkish_text_under_cp1252_stdout(self):
        raw = io.BytesIO()
        stdout = io.TextIOWrapper(raw, encoding='cp1252', errors='strict')
        report = {'status': 'evaluated', 'note': 'kasa-Şule ölçüm', 'passed': True}
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / 'rapor.json'
            with patch.object(evaluate_v3, 'evaluate', return_value=report), \
                 patch.object(sys, 'stdout', stdout), \
                 patch.object(sys, 'argv', ['evaluate_v3.py', '--output', str(out_path)]):
                code = evaluate_v3.main()
            stdout.flush()
            self.assertEqual((code, json.loads(out_path.read_text(encoding='utf-8'))), (0, report))
            self.assertEqual(json.loads(raw.getvalue().decode()), report)

    def test_evaluate_v3_aggregate_empty(self):
        result = evaluate_v3.aggregate([])
        self.assertEqual(result['cases'], 0)
        self.assertEqual((result['recall_at_5'], result['precision_at_5_diagnostic'], result['abstention_accuracy']),
                         (None, None, None))
        self.assertIsNone(result['structured_fact_retention'])
        self.assertFalse(result['passed'])
        decisions = evaluate_v3_decisions.summarize([])
        self.assertEqual(decisions['samples'], 0)
        self.assertIsNone(decisions['candidate_exposure_recall'])
        self.assertIsNone(decisions['p50_e2e_ms'])
        self.assertIsNone(decisions['p95_e2e_ms'])


class _FakeExample:
    def __init__(self, base):
        self.vault = base / 'vault'
        (self.vault / 'notes/Kariyer').mkdir(parents=True)
        (self.vault / 'notes/Dersler').mkdir(parents=True)
        (self.vault / 'sources/Ornek-Dersler').mkdir(parents=True)
        (self.vault / 'notes/Kariyer/sample.md').write_text('# Sample\n', encoding='utf-8')
        self.outputs = {'career-created.md': '# Exported\n'}
        self.checks = ['synthetic check']

    def verify_links(self):
        return None


class ExampleHomepagesOutputTildeTest(unittest.TestCase):
    def test_main_expands_tilde_output_directory(self):
        with tempfile.TemporaryDirectory(prefix='avx-example-homepages-tilde-') as tmp:
            root = Path(tmp)
            home = root / 'home'
            argv = ['example_workspace_homepages.py', '--output', '~/exported-examples']
            with (chdir(tmp), patch.dict(os.environ, isolated_env(home), clear=True),
                  patch.object(sys, 'argv', argv), redirect_stdout(io.StringIO()) as stdout,
                  patch.multiple(example_workspace_homepages, Example=_FakeExample, career=lambda ex: None, lessons=lambda ex: None)):
                example_workspace_homepages.main()
                self.assertFalse(Path('~').exists())
            target = home / 'exported-examples'
            self.assertTrue((target / 'result.json').is_file())
            self.assertTrue((target / 'career-created.md').is_file())
            self.assertEqual(json.loads(stdout.getvalue())['exported_links'], 'passed')


class EvalDecisionsTildeTest(unittest.TestCase):
    def test_main_expands_tilde_for_source_and_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / 'home'
            src = home / 'checkout'
            src.mkdir(parents=True)
            argv = ['decisions', '--source', '~/checkout', '--output', '~/reports/decision.json', '--repetitions', '1']

            def result(source, fixture, mode, ablation, repetitions):
                return dict(mode=mode, ablation=ablation, results=dict(turns={}, manual={}),
                            stability=dict(turns={}, manual={}), raw=[])
            with (chdir(tmp), patch.dict(os.environ, isolated_env(home), clear=True),
                  patch.object(evaluate_v3_decisions, 'experiment', side_effect=result) as calls,
                  patch.object(sys, 'argv', argv)):
                evaluate_v3_decisions.main()
                self.assertFalse(Path('~').exists())
            self.assertEqual(Path(calls.call_args_list[0].args[0]).resolve(), src.resolve())
            saved = json.loads((home / 'reports/decision.json').read_bytes())
            self.assertEqual(Path(saved['source']).resolve(), src.resolve())


def _load_panel_module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'extras/kullanim-paneli' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class KullanımPaneliTildeTest(unittest.TestCase):
    def setUp(self):
        self.cwd = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.cwd / 'home'
        self.env = isolated_env(self.home)
        self.enterContext(patch.dict(os.environ, self.env))
        self.enterContext(chdir(self.cwd))

    def test_usage_database_is_at_home(self):
        usage = _load_panel_module('usage')
        self.assertEqual(usage.db_path('~/durum'), self.home / 'durum' / usage.DB_NAME)
        self.assertEqual(usage.prepare_state('~/durum'), self.home / 'durum')
        self.assertTrue((self.home / 'durum').is_dir())
        Path('empty').mkdir()
        self.assertEqual(usage.main(['~/cli', '--projects-dir', 'empty']), 0)
        self.assertTrue((self.home / 'cli' / usage.DB_NAME).is_file())
        self.assertFalse(Path('~').exists())

    def test_panel_finds_installed_cli_and_state(self):
        panel = _load_panel_module('panel')
        vault = self.home / 'kasa'
        script = vault / '.claude/scripts/beyin_v3_cli.py'
        script.parent.mkdir(parents=True)
        script.write_text("MARKER = 'synthetic'\n", encoding='utf-8')
        for path in ('~/kasa', Path('~/kasa')):
            self.assertEqual(panel.load_cli(path).MARKER, 'synthetic')
            self.assertEqual(panel.resolve_state(path, '~/durum'), (vault, self.home / 'durum'))

    def test_context_measurement_uses_traces_hooks_and_vault_at_home(self):
        vault = self.home / 'kasa-Şule'
        vault.mkdir()
        (vault / 'AGENTS.md').write_bytes(b'synthetic agents\n')
        for name, tokens, output, hook in (('base', 100, 10, {'hookSpecificOutput': {'additionalContext': 'merhaba'}}),
                                           ('en', 80, 12, {})):
            usage = dict(input_tokens=tokens, cached_input_tokens=0, output_tokens=output)
            events = [dict(type='thread.started'), dict(type='turn.started'), dict(type='turn.completed', usage=usage)]
            (self.home / (name + '.jsonl')).write_text(''.join(json.dumps(e) + '\n' for e in events), encoding='utf-8')
            (self.home / (name + '.json')).write_text(json.dumps(hook), encoding='utf-8')
        args = ['~/base.jsonl', '~/en.jsonl', '--baseline-hook', '~/base.json', '--enabled-hook', '~/en.json',
                '--vault', '~/kasa-Şule']
        proc = run_here(ROOT / 'scripts/measure_codex_context.py', args, self.cwd, self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report['baseline']['session_start_context_bytes'], len(b'merhaba'))
        self.assertEqual(report['enabled']['session_start_context_bytes'], 0)
        self.assertEqual(report['enabled_minus_baseline']['input_tokens'], -20)
        self.assertEqual(report['static_file_bytes']['AGENTS.md'], len(b'synthetic agents\n'))


class BuildReleaseBomTest(unittest.TestCase):
    def test_build_reads_utf8_bom_after_update_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            steps = tmp_path / 'after-update.json'
            steps.write_bytes(BOM_UTF8 + json.dumps({'steps': [{'id': 'sample'}]}).encode('utf-8'))
            output = tmp_path / 'release.zip'
            actual = build_v3_release.ROOT / 'after-update.json'
            read_text = Path.read_text
            is_file = Path.is_file

            def read(path, *args, **kwargs):
                return read_text(steps if path == actual else path, *args, **kwargs)

            with (patch.object(Path, 'is_file', lambda p: p == actual or is_file(p)),
                  patch.object(Path, 'read_text', read)):
                result = build_v3_release.build(output, version='3.99.0')
            self.assertEqual(result['status'], 'built')
            with zipfile.ZipFile(output) as archive:
                manifest = json.loads(archive.read('manifest.json').decode('utf-8'))
            self.assertEqual(manifest['after_update_steps'], [{'id': 'sample'}])


class DshClientTest(InstalledCase):
    vault_name = 'Beyin Test'

    def test_receipt_replay_sync_and_attribution(self):
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes' / 'kaynak.md').write_text('# Kaynak\n\nKarar metni.\n', encoding='utf-8')
        args = ('receipt', '--harness', 'dsh', '--event-id', 'dsh-replay',
                '--summary', 'DSH replay', '--ref', 'notes/kaynak.md')
        first = run_here(self.vault / 'beyin.py', args, self.vault, self.env)
        self.assertEqual(first.returncode, 0, first.stderr)
        source, = (self.vault / 'receipts').glob('*.md')
        before = source.read_bytes()
        meta = json.loads(before.split(b'---', 2)[1])
        self.assertEqual((meta['harness'], meta['client']), ('manual', 'dsh'))
        self.beyin(*args)
        self.assertEqual((list(source.parent.glob('*.md')), self.beyin_json('sync')['status']), ([source], 'succeeded'))
        self.assertEqual(source.read_bytes(), before)
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            row = db.execute('SELECT payload FROM receipts WHERE id=?', ('dsh-replay',)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(json.loads(row[0])['harness'], 'dsh')

    def test_context_keeps_private_sources_out(self):
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes' / 'kaynak.md').write_text('# Kaynak\n\nKarar metni.\n', encoding='utf-8')
        (self.vault / 'notes/private.md').write_text(
            '---\nvisibility: private\n---\n# Gizli\nDSH_PRIVATE_CANARY kaynak', encoding='utf-8')
        result = run_here(self.vault / 'beyin.py', ['context', '--harness', 'dsh', 'kaynak'], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b'notes/kaynak.md', result.stdout)
        self.assertNotIn(b'DSH_PRIVATE_CANARY', result.stdout)
        self.assertNotIn(b'notes/private.md', result.stdout)


class LauncherTest(unittest.TestCase):
    def test_launcher_uses_vault_path_and_preserves_exit_status(self):
        self.assertEqual(launcher_module._powershell_literal("O'Brien ‘d’ ‚e‛"), "'O''Brien ‘‘d’’ ‚‚e‛‛'")
        with tempfile.TemporaryDirectory(prefix='beyin-launcher-') as temp:
            vault = Path(temp) / "Beyin Ölçüm & D’Angelo ‘Notlar’ ‚Ek‛ 'Plan'"
            vault.mkdir()
            entry = vault / 'beyin.py'
            entry.write_text("from pathlib import Path\nimport json,sys\nPath(__file__).with_name('invoked.json').write_text(json.dumps(sys.argv[1:]))\nsys.exit(23)\n", encoding='utf-8')
            plans = launcher_module.plan_launchers(vault, Path(temp) / 'runtime')
            for name, body in plans.items():
                target = vault / name
                target.write_bytes(body)
            suffix = '.cmd' if os.name == 'nt' else ('.command' if sys.platform == 'darwin' else '.sh')
            launcher = next(vault / name for name in plans if name.endswith(suffix))
            cmd = subprocess.list2cmdline([str(launcher)]) if os.name == 'nt' else ['/bin/sh', str(launcher)]
            result = subprocess.run(cmd, shell=os.name == 'nt', cwd=temp, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 23, 'Launcher must not mask updater failures')
            self.assertEqual(json.loads((vault / 'invoked.json').read_text()), ['update'])
            if sys.platform.startswith('linux'):
                desktop = next(body.decode('utf-8') for name, body in plans.items() if name.endswith('.desktop'))
                self.assertIn('Terminal=true', desktop)
                self.assertIn(str(vault.resolve()), desktop)


if __name__ == '__main__':
    unittest.main()
