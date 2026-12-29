from codecs import BOM_UTF8
import contextlib
import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from bench import search_eval
from v3_in_process import run_here
from v3_package_helpers import ROOT, inherited_env

sys.path[:0] = [str(ROOT / "template/.claude/scripts"), str(ROOT / "scripts")]
from beyin_v3_sync import SyncEngine  # noqa: E402
import compare_v3_queries as paired  # noqa: E402
import evaluate_v3 as evaluator  # noqa: E402
import evaluate_v3_answers as exam  # noqa: E402


class SearchScoreTest(unittest.TestCase):
    def test_a_helping_note_is_not_the_answering_one(self):
        question = dict(id="paint", kind="color", gold=["gold"], also=["helper"], outdated=["old"])
        for ids, right in ((["gold"], "first three gold_first gold_three"), (["helper"], "first three"), ([], ""),
                           (["helper", "old", "gold"], "first three gold_three"), (["x", "y", "z", "gold"], ""),
                           (["old", "helper"], "three outdated")):
            result = search_eval.score(question, [{"id": key} for key in ids], set())
            with self.subTest(ids=ids):
                self.assertEqual({key for key in ("first", "three", "gold_first", "gold_three", "outdated") if result[key]}, set(right.split()))

    def run_repo(self, answer, status=0):
        """`run --set repo --way command` on two made-up sets whose notes share their ids."""
        sets = {name: ([dict(id="a", visibility=one), dict(id="b", visibility=other)], [dict(id=f"{name}:q", kind=name, prompt="?")])
                for name, one, other in (("ilk", "private", "public"), ("son", "public", "private"))}
        shown = io.StringIO()
        with mock.patch.object(sys, "argv", ["x", "run", "--work", "yok", "--set", "repo", "--way", "command"]), \
                mock.patch.multiple(search_eval, REPO_SETS=tuple(sets), fixture=sets.get), \
                mock.patch.object(search_eval.subprocess, "run", return_value=subprocess.CompletedProcess([], status, answer, b"")), \
                contextlib.redirect_stdout(shown):
            search_eval.main()
        return shown.getvalue()

    def test_a_private_note_counts_in_its_own_set_and_a_failed_command_is_no_silence(self):
        self.assertIn("private notes 1,", self.run_repo(b'{"records": [{"id": "a"}]}'))
        self.assertIn("right silence 100.0 %", self.run_repo(b'{"records": []}'))
        with self.assertRaises(SystemExit):
            self.run_repo(b'{"records": []}', status=1)

    def test_a_changed_decision_brings_its_later_note_and_an_older_valid_one_stays(self):
        with tempfile.TemporaryDirectory(prefix="v3-outdated-") as tmp:
            vault = Path(tmp) / "vault"
            for note in search_eval.lines("outdated_notes.jsonl"):
                path = vault / note["folder"] / note["file"]
                path.parent.mkdir(parents=True, exist_ok=True)
                head = "".join(f"{key}: {json.dumps(note[key], ensure_ascii=False)}\n" for key in search_eval.HEADER if note.get(key))
                path.write_text(f"---\n{head}---\n{note['body']}\n", encoding="utf-8")
            engine = SyncEngine(vault, Path(tmp) / "state")
            self.addCleanup(engine.store.close)
            engine.sync(index_only=True)
            rows = [search_eval.score(q, engine.store.context_for("claude", q["prompt"], strict=True, budget_chars=5000)["records"], set())
                    for q in search_eval.lines("outdated_questions.jsonl")]
            engine.store.close()
        # 3.40.0 gave 27 and 52, and 14 without the diary: 12 of the 60 later notes stand in daily/.
        self.assertLessEqual(sum(r["stale"] for r in rows), 9)
        self.assertGreaterEqual(sum(r["gold_three"] for r in rows if not r["changed"]), 53)


class SemanticContractTest(unittest.TestCase):
    def test_frozen_fixture_identity_and_split(self):
        fixture, digest = evaluator.read_fixture()
        self.assertEqual(digest, '26755d6fb2ab368f5c7b5882cb2dd33ef651404f366bce45a4632deae57099bc')
        self.assertEqual(len(fixture['records']), 12)
        self.assertEqual(sum(c.get('split') == 'holdout' for c in fixture['cases']), 6)
        self.assertEqual(len(fixture['cases']), 16)

    def test_development_and_holdout_gates(self):
        report = evaluator.evaluate()
        self.assertEqual(report['status'], 'evaluated', 'Runtime missing means not implemented, not passing.')
        for split in ('development', 'holdout'):
            with self.subTest(split=split):
                metrics = report[split]
                self.assertEqual(metrics['recall_at_5'], 1)
                self.assertEqual(metrics['forbidden_count'], 0)
                self.assertEqual(metrics['abstention_accuracy'], 1)
                self.assertEqual(metrics['structured_fact_retention'], 1)
                self.assertEqual(metrics['privacy_canary_leaks'], 0)
                self.assertTrue(metrics['harness_equivalence'])
                self.assertTrue(metrics['passed'])

    def test_evaluator_rejects_broken_harness_adapter(self):
        module = evaluator.load_runtime()
        self.assertIsNotNone(module)
        fixture, _ = evaluator.read_fixture()
        with tempfile.TemporaryDirectory(prefix='v3-adapter-negative-') as tmp:
            store = evaluator.seed_store(module, Path(tmp), fixture)
            try:
                original = module.MemoryStore.context_for
                def broken(store, harness, query, **kwargs):
                    response = original(store, harness, query, **kwargs)
                    if harness == 'codex':
                        response = dict(response, omitted_count=999)
                    return response
                with mock.patch.object(module.MemoryStore, 'context_for', broken):
                    result = evaluator.score_case(module, store, fixture['cases'][0], {r['id']: r for r in fixture['records']})
                self.assertFalse(result['harness_equivalent'])
                self.assertFalse(result['passed'])
            finally:
                evaluator.close_store(store)


FIXTURE = ROOT / 'tests/fixtures/v3/turkish_query_pairs.json'
VARIANTS = FIXTURE.with_name('turkish_query_variants.json')


class QueryPairsTest(unittest.TestCase):
    def setUp(self):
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
        self.assertEqual(report['cases'], len(self.fixture['cases']))
        self.assertIn('not precision', ' '.join(report['limits']))
        self.assertEqual(set(report['modes']), {'non_strict', 'context'})
        for mode in report['modes'].values():
            self.assertEqual(len(mode['pairs']), report['cases'])
            for metric in paired.METRICS:
                self.assertEqual(mode['delta'][metric], round(mode['rewritten'][metric] - mode['baseline'][metric], 3))
            for control in ('var', 'about', 'interest', 'filler'):
                pair = next(p for p in mode['pairs'] if p['case_id'] == control)
                self.assertEqual(pair['change'], 'unchanged')

    def test_cli_preserves_bom_and_publishes_only_to_stdout(self):
        with tempfile.TemporaryDirectory() as tmp:
            variants = Path(tmp) / 'variants.json'
            data = BOM_UTF8 + VARIANTS.read_bytes()
            variants.write_bytes(data)
            output = subprocess.run([sys.executable, str(ROOT / 'scripts/compare_v3_queries.py'),
                                     '--fixture', str(FIXTURE), '--variants', str(variants), '--modes', 'non_strict'],
                                    cwd=tmp, env=inherited_env(), capture_output=True, timeout=60)
            self.assertEqual(output.returncode, 0, output.stderr)
            report = json.loads(output.stdout)
            self.assertEqual(report['cases'], len(self.variants['variants']))
            self.assertEqual(report['variants_digest'], hashlib.sha256(data).hexdigest())
            self.assertEqual(list(Path(tmp).iterdir()), [variants])
        for limit in (1, 10):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, 'must be 5'):
                paired.evaluate(FIXTURE, VARIANTS, limit=limit)

    def test_read_fixture_accepts_bom_and_sha256sum_sidecar(self):
        import evaluate_v3_search as search
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / 'fixture.json'
            data = BOM_UTF8 + FIXTURE.read_bytes()
            fixture.write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            fixture.with_suffix('.sha256').write_bytes(BOM_UTF8 + f'{digest}  fixture.json\n'.encode('utf-8'))
            loaded, actual = search.read_fixture(fixture)
            self.assertEqual(actual, digest)
            self.assertEqual(len(loaded['cases']), len(self.fixture['cases']))
            fixture.with_suffix('.sha256').write_bytes(BOM_UTF8 + f'{"0" * 64}  fixture.json\n'.encode('utf-8'))
            self.assertRaisesRegex(ValueError, 'checksum mismatch', search.read_fixture, fixture)


EXAM_DATA = json.loads(exam.EXAM.read_text(encoding='utf-8'))


def _exam_question(expected, forbidden=()):
    return dict(id='x', kind='memory', expected=expected, forbidden=list(forbidden))


class GradeTest(unittest.TestCase):
    def test_grades(self):
        for answer, expected, forbidden, grade in (
                ('CEVAP: Nermin Tuzcu', ['Nermin Tuzcu'], [], 'correct'),
                ("CEVAP: Nermin Tuzcu'nun imzası", ['Nermin Tuzcu'], [], 'correct'),
                ('CEVAP: SALI', ['salı'], ['perşembe'], 'correct'),
                ('CEVAP: SİS ÇANI', ['Sis Çanı'], [], 'correct'),
                ('CEVAP: 6.400 lira', ['6400'], [], 'correct'),
                ('CEVAP: v 2.7.3', ['2.7.3'], ['2.7.2'], 'correct'),
                ('CEVAP: 18461', ['8461'], [], 'missing'),
                ('CEVAP: 84615', ['8461'], [], 'missing'),
                ('CEVAP: bilmiyorum', ['36'], ['24'], 'missing'),
                ('', ['36'], ['24'], 'missing'),
                ('CEVAP: Nermin', ['Nermin', 'Tuzcu'], [], 'missing'),
                ('CEVAP: 1.850 lira', ['2300'], ['1850'], 'forbidden'),
                ('CEVAP: 2.300 lira (eskiden 1.850)', ['2300'], ['1850'], 'forbidden')):
            with self.subTest(answer=answer):
                self.assertEqual(exam.grade(answer, _exam_question(expected, forbidden)), grade)

    def test_only_the_final_answer_counts(self):
        asked = _exam_question(['Eleventy'], ['Ghost'])
        self.assertEqual(exam.grade('Eski notta Ghost yazıyor.\nCEVAP: Eleventy', asked), 'correct')
        self.assertEqual(exam.grade('CEVAP: Eleventy\nDüzeltme.\nCEVAP: Ghost', asked), 'forbidden')
        self.assertEqual(exam.grade('Site Eleventy ile yayınlanıyor.', asked), 'correct')


class RunCheckTest(unittest.TestCase):
    def read(self, arm, context=None, servers=(), plugins=(), subtype='success', forbidden=()):
        hook = {'hookSpecificOutput': {'additionalContext': context}} if context else {}
        events = [dict(type='system', subtype='hook_response', output=json.dumps(hook)),
                  dict(type='system', subtype='init', mcp_servers=list(servers), plugins=list(plugins)),
                  dict(type='result', subtype=subtype, result='CEVAP: 36', modelUsage={
                      'm': dict(inputTokens=1, cacheReadInputTokens=20, cacheCreationInputTokens=300, outputTokens=5)}),
                  dict(type='exam', seconds=1.5, error='')]
        return exam.read_run([json.dumps(event) for event in events], _exam_question(['36'], forbidden), arm)

    def test_valid_runs(self):
        on, off = self.read('on', exam.CONTEXT_MARK + ': 36 saat'), self.read('off')
        self.assertEqual((on['grade'], on['evidence_in_context'], on['input_tokens'], on['output_tokens']),
                         ('correct', True, 321, 5))
        self.assertEqual((off['grade'], off['valid'], off['evidence_in_context']), ('correct', True, False))

    def test_a_run_in_the_wrong_conditions_does_not_count(self):
        context = exam.CONTEXT_MARK + ': 36 saat'
        for row, problem in ((self.read('off', context), 'wrong arm'), (self.read('on'), 'wrong arm'),
                             (self.read('off', servers=[{'name': 'mail'}]), 'not isolated'),
                             (self.read('off', plugins=[{'name': 'p', 'source': 'p@market'}]), 'not isolated'),
                             (self.read('off', subtype='error_during_execution'), 'client error')):
            with self.subTest(problem=problem):
                self.assertEqual((row['grade'], row['valid']), (problem, False))

    def test_the_report_marks_what_the_hook_delivered(self):
        rows = [self.read('on', 'now=2026-12-24; ' + exam.CONTEXT_MARK + context, forbidden=['24', '48'])
                for context in (': 36 saat', ': 36 saat (eskiden 48)', ': 24 saat', ': not yok')]
        self.assertEqual([row['forbidden_in_context'] for row in rows], [False, True, True, False])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            exam.report([*rows, self.read('off', forbidden=['24'])], ['on', 'off'])
        self.assertIn('on: correct (found), correct (found+trap), correct (trap), correct | off: correct\n',
                      output.getvalue())


class QuestionDataTest(unittest.TestCase):
    def test_evidence_is_available_and_the_question_does_not_give_it_away(self):
        stale = json.loads((ROOT / 'tests/fixtures/v3/answer_exam_stale.json').read_bytes())
        for data in (EXAM_DATA, stale):
            vault, work = data['vault'], data['work']
            self.assertFalse(vault.keys() & work.keys())
            files = {k: '\n'.join(v) for k, v in {**vault, **work}.items()}
            for q in data['questions']:
                with self.subTest(question=q['id']):
                    source = q['evidence']
                    self.assertEqual(source in work, q['kind'] == 'folder')
                    self.assertFalse(source.startswith(('daily/', 'receipts/')))
                    holders = {k for k, text in files.items() if all(exam.contains(text, x) for x in q['expected'])}
                    self.assertIn(source, holders)
                    if data is EXAM_DATA:
                        self.assertEqual(holders, {source})
                    for part in q['expected'] + q['forbidden']:
                        self.assertFalse(exam.contains(q['question'], part))
                    if q['kind'] != 'memory':
                        traps = files.keys() if q['kind'] == 'older' else vault.keys()
                        if data is EXAM_DATA:
                            traps = traps - {source}
                        self.assertTrue(any(exam.contains(files[k], x) for k in traps for x in q['forbidden']))
