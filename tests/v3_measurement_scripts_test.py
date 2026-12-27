#!/usr/bin/env python3
"""The offline measurement and evaluation scripts keep their contracts; deliberately no timing gates."""
from codecs import BOM_UTF8
import copy
import ctypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'tests'))
from v3_package_helpers import inherited_env, isolated_env, run_python
from v3_search_benchmark import SearchBenchmarkTest  # noqa: F401  (its tests run with this module)
import compare_v3_queries as paired
import evaluate_v3_search as search
import verify_v3_jev_package

FIXTURE = ROOT / 'tests/fixtures/v3/turkish_query_pairs.json'
VARIANTS = FIXTURE.with_name('turkish_query_variants.json')


def load(name):
    """A script of its own under a name that no other test module uses."""
    spec = importlib.util.spec_from_file_location('measured_' + name, ROOT / 'scripts' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ScriptCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='v3-measure-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home, self.cwd = self.root / 'home', self.root / 'cwd'
        self.home.mkdir()
        self.cwd.mkdir()

    def invoke(self, script, *arguments, env=None):
        result = run_python(ROOT / 'scripts' / script, arguments, self.cwd, env or inherited_env())
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result.stdout.decode('utf-8')


class PerfHarnessTest(ScriptCase):
    def test_waiting_for_a_windows_worker(self):
        module = load('perf_v3')
        for handle, waited, last_error, raised in ((123, 0, 0, None), (123, 258, 0, TimeoutError),
                                                   (0, None, 87, None), (0, None, 5, OSError)):  # 87: already gone
            with self.subTest(handle=handle, waited=waited, last_error=last_error):
                kernel = Mock()
                kernel.OpenProcess.return_value = handle
                kernel.WaitForSingleObject.return_value = waited
                with patch.object(ctypes, 'get_last_error', return_value=last_error, create=True):
                    if raised:
                        with self.assertRaises(raised) as error:
                            module.wait_windows_worker(42, kernel=kernel)
                    else:
                        module.wait_windows_worker(42, kernel=kernel)
                if raised is OSError:
                    self.assertEqual(error.exception.errno, 5)
                kernel.OpenProcess.assert_called_once_with(0x00100000, False, 42)
                if handle:
                    kernel.WaitForSingleObject.assert_called_once_with(123, 30000)
                    kernel.CloseHandle.assert_called_once_with(123)
                else:
                    kernel.WaitForSingleObject.assert_not_called()
                    kernel.CloseHandle.assert_not_called()

    def test_mixed_prompt_latency_sample_includes_delivery(self):
        output = self.root / 'result.json'
        self.invoke('perf_v3.py', 'run', '--profile', 'mixed', '--scale', '0.005', '--repeat', '1',
                    '--scenario', 'hook_user_prompt_nospawn', '--out', output)
        row = json.loads(output.read_text(encoding='utf-8'))['scenarios']['hook_user_prompt_nospawn']
        self.assertGreater(row['median_ms'], 0)
        self.assertTrue(row['details'][0]['anchor_delivered'], row)

    def test_generate_run_and_report(self):
        made = self.root / 'fixture'
        day1 = ('--profile', 'day1', '--scale', '0.05', '--seed', '169')
        output = self.invoke('perf_v3.py', 'generate', *day1, '--out', made)
        fixture = json.loads((made / 'fixture.json').read_text(encoding='utf-8'))
        self.assertIn(fixture['fixture_sha256'], output)
        self.assertEqual(len(fixture['fixture_sha256']), 64)
        self.assertEqual(fixture['notes'], 2)
        self.assertTrue((made / 'state/memory.sqlite3').is_file())
        self.assertTrue((made / 'vault/beyin.py').is_file())
        receipt = made / 'vault/receipts' / (hashlib.sha256(b'perf-000000').hexdigest() + '.md')
        self.assertIn('Synthetic calibration outcome', receipt.read_text(encoding='utf-8'))

        results = self.root / 'results.json'
        scenarios = ('cold_process', 'sync_cold', 'hook_session_start')
        self.invoke('perf_v3.py', 'run', *day1, '--repeat', '1', '--out', results,
                    *(item for name in scenarios for item in ('--scenario', name)))
        payload = json.loads(results.read_text(encoding='utf-8'))
        self.assertEqual((payload['schema_version'], payload['mode']), (1, 'timing'))
        self.assertFalse(payload['profiler_enabled'])
        self.assertEqual(set(payload['scenarios']), set(scenarios))
        for row in payload['scenarios'].values():
            self.assertEqual((row['n'], len(row['samples_ms']), len(row['details'])), (1, 1, 1))
            for key in ('median_ms', 'p95_ms', 'min_ms', 'max_ms'):
                self.assertIsInstance(row[key], (float, int))
                self.assertEqual(row[key], row['samples_ms'][0])
        env = payload['environment']
        for key in ('platform', 'machine', 'cpu_count', 'python_version', 'python_implementation',
                    'filesystem_type', 'under_icloud', 'under_onedrive', 'git_sha', 'timestamp'):
            self.assertIn(key, env)
        self.assertTrue(env['updates_off'])
        self.assertEqual(env['repeat_count'], 1)
        # This run made its own fixture: the same seed gives identical sources.
        self.assertEqual(env['fixture_sha256'], fixture['fixture_sha256'])
        hook = payload['scenarios']['hook_session_start']['details'][0]
        self.assertTrue(hook['worker_spawn_enabled'])
        self.assertLessEqual(hook['additional_context_utf16_units'], 10000)
        self.assertIsInstance(hook['sync_pending'], bool)
        self.assertIn('| sync_cold | 1 |', self.invoke('perf_v3.py', 'report', results))

    def test_no_samples_give_no_numbers(self):
        summary = load('perf_v3').summary([], [])
        decisions = load('evaluate_v3_decisions')
        self.assertIsNone(decisions.percentile([], 0.95))
        aggregate = load('evaluate_v3').aggregate([])
        self.assertFalse(aggregate['passed'])
        for result, count, empty in (
                (summary, 'n', ('median_ms', 'p95_ms', 'min_ms', 'max_ms')),
                (aggregate, 'cases', ('recall_at_5', 'precision_at_5_diagnostic', 'abstention_accuracy',
                                      'structured_fact_retention')),
                (decisions.summarize([]), 'samples', ('recall', 'precision', 'candidate_exposure_recall',
                                                      'abstention_accuracy', 'p50_e2e_ms', 'p95_e2e_ms'))):
            self.assertEqual(result[count], 0)
            self.assertEqual({key: result[key] for key in empty}, dict.fromkeys(empty))
        path = self.root / 'empty-results.json'
        path.write_text(json.dumps({'scenarios': {'empty': summary}}), encoding='utf-8')
        self.assertIn('| empty | 0 | n/a | n/a | n/a | n/a |', self.invoke('perf_v3.py', 'report', path))


class QueryPairsTest(ScriptCase):
    """Paired query experiments keep the corpus and every target label fixed."""

    def setUp(self):
        super().setUp()
        self.fixture = json.loads(FIXTURE.read_text(encoding='utf-8'))
        self.variants = json.loads(VARIANTS.read_text(encoding='utf-8'))

    def test_complete_rewrites_preserve_labels_and_input(self):
        before = copy.deepcopy(self.fixture)
        cases = paired.paired_cases(self.fixture, self.variants)
        self.assertEqual(self.fixture, before)
        self.assertEqual([dict(case, query='') for case in cases], [dict(case, query='') for case in before['cases']])
        self.assertEqual(cases[0]['query'], 'Redis')

    def test_rejects_missing_extra_duplicate_empty_and_label_changes(self):
        good = self.variants['variants']
        for changes in (good[:-1], good + [{'id': 'extra', 'query': 'x'}], good + [good[0]],
                        [dict(good[0], query='')] + good[1:], [dict(good[0], target_id='other')] + good[1:]):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                paired.paired_cases(self.fixture, {'variants': changes})

    def test_rejects_invalid_labels_and_unsafe_or_duplicate_sources(self):
        taken = self.fixture['records'][1]['source']
        changes = [('records', 'source', source) for source in (
            '../outside.md', '/tmp/outside.md', 'C:/outside.md', 'a\\b.md', 'a/../b.md', 'a//b.md', 'a\x00.md',
            'CON.md', 'a./b.md', 'a?/b.md', taken.upper(), taken)]
        changes += [('records', 'text', None), ('records', 'facts', []), ('records', 'title', {}),
                    ('cases', 'category', []), ('cases', 'target_id', 'unknown'), ('cases', 'target_id', []),
                    ('cases', 'target_id', None)]
        for part, key, value in changes:
            fixture = copy.deepcopy(self.fixture)
            fixture[part][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                paired.paired_cases(fixture, self.variants)

    def test_frozen_fixture_digest_and_actual_paired_execution(self):
        expected = FIXTURE.with_suffix('.sha256').read_text().strip()
        self.assertEqual(expected, '582e5f057d3075951c309400b884639c313dbdb471b8b9173327d3d1aa951307')
        self.assertEqual(hashlib.sha256(FIXTURE.read_bytes()).hexdigest(), expected)
        before = (FIXTURE.read_bytes(), VARIANTS.read_bytes())
        report = paired.evaluate(FIXTURE, VARIANTS)
        self.assertEqual((FIXTURE.read_bytes(), VARIANTS.read_bytes()), before)
        self.assertEqual(report['cases'], 10)
        self.assertEqual(set(report['modes']), {'non_strict', 'context'})
        for mode in report['modes'].values():
            self.assertEqual(len(mode['pairs']), 10)
            for metric in paired.METRICS:
                self.assertEqual(mode['delta'][metric], round(
                    mode['rewritten'][metric] - mode['baseline'][metric], 3))
            change = {pair['case_id']: pair['change'] for pair in mode['pairs']}
            for control in ('var', 'about', 'interest', 'filler'):
                self.assertEqual(change[control], 'unchanged')
        # Diagnostic, not a ranking gate: don't require a particular gain.
        self.assertIn('not precision', report['limits'][0])
        for limit in (1, 10):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, 'must be 5'):
                paired.evaluate(FIXTURE, VARIANTS, limit=limit)

    def test_cli_accepts_bom_variants_keeps_raw_digest_and_writes_nothing(self):
        data = BOM_UTF8 + VARIANTS.read_bytes()
        variants = self.root / 'variants.json'
        variants.write_bytes(data)
        report = json.loads(self.invoke('compare_v3_queries.py', '--fixture', FIXTURE, '--variants', variants,
                                        '--modes', 'non_strict', env=isolated_env(self.home)))
        self.assertEqual(report['cases'], 10)
        self.assertEqual(report['variants_digest'], hashlib.sha256(data).hexdigest())
        self.assertEqual(list(self.cwd.iterdir()), [])

    def test_read_fixture_accepts_bom_and_sha256sum_sidecar(self):
        fixture = self.root / 'fixture.json'
        data = BOM_UTF8 + FIXTURE.read_bytes()
        fixture.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        sidecar = fixture.with_suffix('.sha256')
        sidecar.write_bytes(BOM_UTF8 + f'{digest}  fixture.json\n'.encode())
        loaded, actual = search.read_fixture(fixture)
        self.assertEqual(actual, digest)
        self.assertEqual(len(loaded['cases']), len(self.fixture['cases']))
        sidecar.write_bytes(BOM_UTF8 + f'{"0" * 64}  fixture.json\n'.encode())
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            search.read_fixture(fixture)


class SemanticContractTest(ScriptCase):
    """Independent frozen semantic gates; synthetic local records only."""

    def setUp(self):
        super().setUp()
        self.evaluator = load('evaluate_v3')
        self.fixture, self.digest = self.evaluator.read_fixture()

    def test_frozen_fixture_identity_and_split(self):
        self.assertEqual(self.digest, '26755d6fb2ab368f5c7b5882cb2dd33ef651404f366bce45a4632deae57099bc')
        self.assertEqual((len(self.fixture['records']), len(self.fixture['cases'])), (12, 16))
        self.assertEqual(sum(c.get('split') == 'holdout' for c in self.fixture['cases']), 6)

    def test_development_and_holdout_gates(self):
        report = self.evaluator.evaluate()
        self.assertEqual(report['status'], 'evaluated', 'Runtime missing means not implemented, not passing.')
        gates = dict(recall_at_5=1, forbidden_count=0, abstention_accuracy=1, structured_fact_retention=1,
                     privacy_canary_leaks=0, harness_equivalence=True, passed=True)
        for split in ('development', 'holdout'):
            with self.subTest(split=split):
                self.assertEqual({key: report[split][key] for key in gates}, gates)

    def test_evaluator_rejects_broken_harness_adapter(self):
        # Prove equality gate is testing a real harness function, not tautological calls.
        module = self.evaluator.load_runtime()
        self.assertIsNotNone(module)
        store = self.evaluator.seed_store(module, self.root, self.fixture)
        self.addCleanup(self.evaluator.close_store, store)
        original = module.shared_context

        def broken(store, harness, query, **kwargs):
            response = original(store, harness, query, **kwargs)
            return dict(response, omitted_count=999) if harness == 'codex' else response

        records = {record['id']: record for record in self.fixture['records']}
        with patch.object(module, 'shared_context', broken):
            result = self.evaluator.score_case(module, store, self.fixture['cases'][0], records)
        self.assertFalse(result['harness_equivalent'])
        self.assertFalse(result['passed'])


class TildeTest(ScriptCase):
    """A path that starts with ~ is a path in the home folder, not a folder called ~."""

    def test_measure_codex_context_expands_traces_hooks_and_vault(self):
        vault = self.home / 'kasa-Şule'
        vault.mkdir()
        (vault / 'AGENTS.md').write_bytes(b'synthetic agents\n')
        for name, given, made, context in (('base', 100, 10, {'additionalContext': 'merhaba'}), ('en', 80, 12, None)):
            usage = {'input_tokens': given, 'cached_input_tokens': 0, 'output_tokens': made}
            events = [{'type': 'thread.started'}, {'type': 'turn.started'}, {'type': 'turn.completed', 'usage': usage}]
            (self.home / f'{name}.jsonl').write_text(
                ''.join(json.dumps(event) + '\n' for event in events), encoding='utf-8')
            (self.home / f'{name}-hook.json').write_text(
                json.dumps({'hookSpecificOutput': context} if context else {}), encoding='utf-8')
        report = json.loads(self.invoke(
            'measure_codex_context.py', '~/base.jsonl', '~/en.jsonl', '--baseline-hook', '~/base-hook.json',
            '--enabled-hook', '~/en-hook.json', '--vault', '~/kasa-Şule', env=isolated_env(self.home)))
        self.assertEqual(report['baseline']['session_start_context_bytes'], len(b'merhaba'))
        self.assertEqual(report['enabled']['session_start_context_bytes'], 0)
        self.assertEqual(report['enabled_minus_baseline']['input_tokens'], -20)
        self.assertEqual(report['static_file_bytes']['AGENTS.md'], len(b'synthetic agents\n'))

    def test_verify_jev_package_expands_candidate_and_baseline(self):
        packages = [self.home / 'cand.zip', self.home / 'base.zip']
        for package in packages:
            package.write_bytes(b'package')
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.cwd)
        stop = RuntimeError('stop-after-verified')
        with patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)), \
                patch.object(verify_v3_jev_package, 'verified', side_effect=[{'version': '3.35.0'}, stop]) as verified:
            with self.assertRaisesRegex(RuntimeError, 'stop-after-verified'):
                verify_v3_jev_package.check('~/cand.zip', '~/base.zip')
        self.assertEqual([call.args[0] for call in verified.call_args_list], [path.resolve() for path in packages])
        self.assertFalse((self.cwd / '~').exists())


if __name__ == '__main__':
    unittest.main()
