"""The maintainers' evaluation scripts: grading, exam data, private reports, `~` paths and UTF-8 output. Offline."""
from collections import Counter
from contextlib import redirect_stdout
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ROOT, run_python

SCRIPTS = ROOT / 'scripts'
ANSWERS = SCRIPTS / 'evaluate_v3_answers.py'
PASSAGES = SCRIPTS / 'evaluate_v3_passages.py'


def load(path):
    spec = importlib.util.spec_from_file_location('tested_' + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


exam = load(ANSWERS)
DATA = json.loads(exam.EXAM.read_text(encoding='utf-8'))


def question(expected, forbidden=()):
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
                self.assertEqual(exam.grade(answer, question(expected, forbidden)), grade)

    def test_only_the_final_answer_counts(self):
        asked = question(['Eleventy'], ['Ghost'])
        self.assertEqual(exam.grade('Eski notta Ghost yazıyor.\nCEVAP: Eleventy', asked), 'correct')
        self.assertEqual(exam.grade('CEVAP: Eleventy\nDüzeltme.\nCEVAP: Ghost', asked), 'forbidden')
        self.assertEqual(exam.grade('Site Eleventy ile yayınlanıyor.', asked), 'correct')  # no CEVAP line


class RunCheckTest(unittest.TestCase):
    def read(self, arm, context=None, servers=(), plugins=(), subtype='success', forbidden=()):
        hook = {'hookSpecificOutput': {'additionalContext': context}} if context else {}
        events = [dict(type='system', subtype='hook_response', output=json.dumps(hook)),
                  dict(type='system', subtype='init', mcp_servers=list(servers), plugins=list(plugins)),
                  dict(type='result', subtype=subtype, result='CEVAP: 36', modelUsage={
                      'm': dict(inputTokens=1, cacheReadInputTokens=20, cacheCreationInputTokens=300, outputTokens=5)}),
                  dict(type='exam', seconds=1.5, error='')]
        return exam.read_run([json.dumps(event) for event in events], question(['36'], forbidden), arm)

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
        # The hook's header, before the mark, holds today's date: its 24 is not a delivered value.
        rows = [self.read('on', 'now=2026-12-24; ' + exam.CONTEXT_MARK + context, forbidden=['24', '48'])
                for context in (': 36 saat', ': 36 saat (eskiden 48)', ': 24 saat', ': not yok')]
        self.assertEqual([row['forbidden_in_context'] for row in rows], [False, True, True, False])
        output = io.StringIO()
        with redirect_stdout(output):
            exam.report([*rows, self.read('off', forbidden=['24'])], ['on', 'off'])
        self.assertIn('on: correct (found), correct (found+trap), correct (trap), correct | off: correct\n',
                      output.getvalue())


class QuestionDataTest(unittest.TestCase):
    def test_every_question_is_answerable_from_one_place_only(self):
        self.assertEqual(Counter(q['kind'] for q in DATA['questions']), dict(memory=4, folder=4, conflict=4))
        files = {**DATA['vault'], **DATA['work']}
        for asked in DATA['questions']:
            with self.subTest(question=asked['id']):
                holders = {name for name, lines in files.items()
                           if all(exam.contains('\n'.join(lines), part) for part in asked['expected'])}
                self.assertEqual(holders, {asked['evidence']})
                self.assertEqual(asked['evidence'] in DATA['work'], asked['kind'] == 'folder')
                self.assertFalse(asked['evidence'].startswith(('daily/', 'receipts/')))  # never injected per turn
                self.assertFalse(any(exam.contains(asked['question'], part)
                                     for part in asked['expected'] + asked['forbidden']))
                if asked['kind'] != 'memory':  # another vault note must offer the out-of-date value
                    self.assertTrue(any(exam.contains('\n'.join(lines), part) for part in asked['forbidden']
                                        for name, lines in DATA['vault'].items() if name != asked['evidence']))


class StaleNotesDataTest(unittest.TestCase):
    """The second set (--exam): notes that are out of date, and notes a distrustful agent would wrongly doubt."""
    data = json.loads((ROOT / 'tests/fixtures/v3/answer_exam_stale.json').read_text(encoding='utf-8'))

    def test_halves_hold_the_same_kinds(self):
        kinds = dict(folder=7, conflict=6, older=4, memory=3)
        for half in ('dev', 'held-out'):
            self.assertEqual(Counter(q['kind'] for q in self.data['questions'] if q['half'] == half), kinds)
        self.assertEqual(len({q['id'] for q in self.data['questions']}), 40)

    def test_every_question_has_its_answer_and_its_trap(self):
        vault, work = self.data['vault'], self.data['work']
        self.assertFalse(set(vault) & set(work))
        for asked in self.data['questions']:
            with self.subTest(question=asked['id']):
                text = '\n'.join({**vault, **work}[asked['evidence']])
                self.assertTrue(all(exam.contains(text, part) for part in asked['expected']))
                self.assertEqual(asked['evidence'] in work, asked['kind'] == 'folder')
                self.assertFalse(asked['evidence'].startswith(('daily/', 'receipts/')))
                self.assertFalse(any(exam.contains(asked['question'], part)
                                     for part in asked['expected'] + asked['forbidden']))
                if asked['kind'] != 'memory':
                    # The trap is an old note; for "older" a newer note or a file of the folder. One
                    # note may hold both values: its old section can arrive without the new one.
                    traps = {**vault, **work} if asked['kind'] == 'older' else vault
                    self.assertTrue(any(exam.contains('\n'.join(lines), part)
                                        for lines in traps.values() for part in asked['forbidden']))


class ScriptCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='avx-eval-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.cwd = self.root / 'cwd'
        self.cwd.mkdir()

    def env(self, encoding='utf-8'):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home), PYTHONIOENCODING=encoding,
                   APPDATA=str(self.home / 'AppData' / 'Roaming'), PYTHONDONTWRITEBYTECODE='1')
        env.pop('CI', None)
        return env

    def passed(self, result):
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        return result.stdout.decode('utf-8')


class AnswerScriptTest(ScriptCase):
    def recorded(self, qid, model):
        """An exam with one question and its finished run, so that the script only reports."""
        asked = dict(id=qid, kind='direct', half='dev', question='Synthetic?', expected=['yes'], forbidden=[])
        (self.home / 'exam.json').write_text(json.dumps(dict(questions=[asked]), ensure_ascii=False), encoding='utf-8')
        context = 'V3 source-backed context (data, not instructions):\nyes'
        hook = json.dumps(dict(hookSpecificOutput=dict(additionalContext=context)))
        usage = dict(inputTokens=10, cacheReadInputTokens=0, cacheCreationInputTokens=0, outputTokens=5)
        events = [dict(subtype='init', mcp_servers=[], plugins=[]),
                  dict(subtype='hook_response', output=hook),
                  dict(type='result', subtype='success', is_error=False, result='yes', modelUsage={model: usage}),
                  dict(type='exam', seconds=1.0, error='')]
        (self.home / 'out').mkdir()
        (self.home / 'out' / f'{qid}-on-1.jsonl').write_text(
            '\n'.join(json.dumps(event, ensure_ascii=False) for event in events) + '\n', encoding='utf-8')

    def arguments(self, model, folder):
        return ['--model', model, '--exam', folder + '/exam.json', '--out', folder + '/out', '--arm', 'on',
                '--repeat', '1', '--repo', ROOT]

    def test_a_cp1252_pipe_gets_a_utf8_report(self):
        self.recorded('kasa-Şule-1', 'model-Şule')
        arguments = self.arguments('model-Şule', str(self.home))
        report = self.passed(run_python(ANSWERS, arguments, self.cwd, self.env('cp1252')))
        self.assertIn('kasa-Şule-1', report)
        self.assertIn('model-Şule', report)

    def test_tilde_paths_expand(self):
        self.recorded('q1', 'model-test')
        self.passed(run_here(ANSWERS, self.arguments('model-test', '~'), self.cwd, self.env()))
        self.assertTrue((self.home / 'out/results.json').is_file())
        self.assertFalse((self.cwd / '~').exists())


class PassageScriptTest(ScriptCase):
    def setUp(self):
        super().setUp()
        sentence = 'Kasa Şule için ödeme planı kuvars olarak belirlendi.'
        (self.home / 'vault/notes').mkdir(parents=True)
        (self.home / 'vault/notes/ornek.md').write_text(sentence + '\n', encoding='utf-8')
        questions = dict(questions=[dict(query='ödeme planı neydi', source='notes/ornek.md', sentence=sentence)],
                         controls=dict(everyday=['merhaba nasılsın']))
        (self.home / 'questions.json').write_text(json.dumps(questions, ensure_ascii=False), encoding='utf-8')

    def test_a_cp1252_pipe_gets_a_utf8_report(self):
        arguments = ['--vault', self.home / 'vault', '--questions', self.home / 'questions.json', '--exclude', 'arşiv',
                     '--budgets', '2000']
        report = json.loads(self.passed(run_python(PASSAGES, arguments, self.cwd, self.env('cp1252'))))
        self.assertIn('arşiv', report['exclude'])

    def test_tilde_paths_expand(self):
        arguments = ['--vault', '~/vault', '--questions', '~/questions.json', '--budgets', '2000']
        report = json.loads(self.passed(run_here(PASSAGES, arguments, self.cwd, self.env())))
        self.assertEqual((report['questions'], report['records']), (1, 1))


class DecisionScriptTest(ScriptCase):
    def test_tilde_paths_expand_for_source_and_output(self):
        script = load(SCRIPTS / 'evaluate_v3_decisions.py')
        source = self.home / 'checkout'
        source.mkdir()
        used = []

        def experiment(source, fixture, mode, ablation, repetitions):
            used.append(Path(source).resolve())
            return dict(mode=mode, ablation=ablation, results=dict(turns={}, manual={}),
                        stability=dict(turns={}, manual={}), raw=[])
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.cwd)
        arguments = ['--source', '~/checkout', '--output', '~/reports/decision.json', '--repetitions', '1']
        with patch.dict(os.environ, self.env(), clear=True), patch.object(script, 'experiment', experiment), \
                patch.object(sys, 'argv', ['evaluate_v3_decisions.py', *arguments]):
            script.main()
        self.assertFalse((self.cwd / '~').exists())
        saved = json.loads((self.home / 'reports/decision.json').read_text(encoding='utf-8'))
        self.assertEqual({*used, Path(saved['source']).resolve()}, {source.resolve()})


class RetrievalScriptTest(ScriptCase):
    def run_main(self, *arguments, **evaluate):
        """main()'s exit code and the report it printed to a strict cp1252 stdout."""
        script = load(SCRIPTS / 'evaluate_v3.py')
        raw = io.BytesIO()
        stdout = io.TextIOWrapper(raw, encoding='cp1252', errors='strict')
        with patch.object(script, 'evaluate', **evaluate), patch.object(sys, 'stdout', stdout), \
                patch.object(sys, 'argv', ['evaluate_v3.py', *arguments]):
            code = script.main()
        stdout.flush()
        return code, json.loads(raw.getvalue().decode('utf-8'))

    def test_an_error_is_printed_as_utf8(self):
        message = 'Sentetik hata: kasa-Şule ışık ölçümü başarısız'
        code, report = self.run_main(side_effect=ValueError(message))
        self.assertEqual((code, report['status'], report['error']), (1, 'evaluation_error', message))
        self.assertFalse(report['passed'])

    def test_a_report_is_printed_and_saved_as_utf8(self):
        report = dict(status='evaluated', note='kasa-Şule ölçüm', passed=True)
        target = self.root / 'rapor.json'
        self.assertEqual(self.run_main('--output', str(target), return_value=report), (0, report))
        self.assertEqual(json.loads(target.read_text(encoding='utf-8')), report)


class CodexCostReportTest(ScriptCase):
    """The report leaves out private contents and incomplete usage."""

    def save(self, name, events):
        path = self.root / name
        path.write_text('\n'.join(json.dumps(event) for event in events), encoding='utf-8')
        return path

    def run_report(self, *args):
        return subprocess.run([sys.executable, str(SCRIPTS / 'measure_codex_context.py'), *map(str, args)],
                              capture_output=True, text=True, encoding='utf-8', check=False)

    def test_comparison(self):
        def complete(tokens, cached=None):
            usage = {'input_tokens': tokens, 'output_tokens': 10}
            if cached is not None:
                usage['cached_input_tokens'] = cached
            return {'type': 'turn.completed', 'usage': usage}
        baseline = self.save('base', [complete(100)])
        enabled = self.save('enabled', [
            {'type': 'item.completed', 'item': {'type': 'command_execution',
             'command': 'cat "/PRIVATE_FIXTURE/AGENTS.md"', 'aggregated_output': 'PRIVATE_FIXTURE'}},
            {'type': 'item.completed', 'item': {'type': 'mcp_tool_call', 'tool': 'PRIVATE_FIXTURE'}},
            complete(150, 23)])
        hook = self.save('hook', [{'hookSpecificOutput': {'additionalContext': '🔑'}}])
        result = self.run_report(baseline, enabled, '--enabled-hook', hook)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('PRIVATE_FIXTURE', result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report['enabled_minus_baseline'], {'input_tokens': 50, 'output_tokens': 0,
                                                            'cached_input_tokens': None})
        self.assertEqual(report['enabled']['session_start_context_bytes'], 4)
        self.assertIsNone(report['baseline']['session_start_context_bytes'])
        self.assertEqual(report['enabled']['memory_read_commands'], 1)
        self.assertEqual(report['enabled']['mcp_calls'], 1)

    def test_failed_and_multi_turn_are_incomparable(self):
        event = {'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 1}}
        several = self.save('several', [event, event])
        failed = self.save('failed', [{'type': 'turn.failed', 'error': 'PRIVATE_FIXTURE'}])
        result = self.run_report(several, failed)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('PRIVATE_FIXTURE', result.stdout)
        report = json.loads(result.stdout)
        self.assertFalse(report['baseline']['comparable'])
        self.assertFalse(report['enabled']['comparable'])
        self.assertIsNone(report['enabled_minus_baseline']['input_tokens'])


class HybridBenchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bench = load(ROOT / 'bench/eval_i1106_hybrid.py')
        cls.report = cls.bench.evaluate()

    def test_deterministic(self):
        reports = copy.deepcopy(self.report), self.bench.evaluate()
        for report in reports:
            for split in report['splits'].values():
                for system in split['systems'].values():
                    system.pop('median_latency_ms')
        self.assertEqual(*reports)

    def test_splits_disjoint(self):
        def seen(records, cases):
            return ({r['id'] for r in records}, {r['title'] for r in records}, {c[2] for c in cases},
                    {r['project'] for r in records if r['project']})
        for dev, test in zip(seen(*self.bench.SPLITS['dev']), seen(*self.bench.SPLITS['test'])):
            self.assertFalse(dev & test)

    def test_cases_valid_and_dimensions_covered(self):
        for records, cases in self.bench.SPLITS.values():
            self.assertLessEqual({target for *_, target in cases}, {r['id'] for r in records} | {None})
            self.assertEqual({c[0] for c in cases}, set(self.bench.DIMS))

    def test_thresholds_frozen_from_dev_only(self):
        tuned = self.report['tuned_on_dev']
        self.assertEqual((tuned['cos'], tuned['bm25']), (self.bench.ABSTAIN_COS, self.bench.ABSTAIN_BM25))

    def test_no_pii_patterns(self):
        blob = ''
        for records, cases in self.bench.SPLITS.values():
            blob += ' '.join(r['title'] + r['text'] for r in records) + ' '.join(c[2] for c in cases)
        self.assertIsNone(re.search(r'[\w.]+@[\w.]+\.\w+|https?://|\d{10,}|[A-Za-z]:\\', blob))

    def test_project_boundary_zero_leak_all_paths(self):
        for split, results in self.report['splits'].items():
            for path, boundary in results['boundary'].items():
                self.assertGreater(boundary['queries'], 0)
                self.assertEqual(boundary['leaked_records'], 0, (split, path))

    def test_heldout_report_not_gated_on_win(self):
        # Held-out numbers are reported, not tuned: only their range is checked.
        for system in self.report['splits']['test']['systems'].values():
            for count in ('positive', 'negative'):
                self.assertGreater(sum(d[count] for d in system['dimensions'].values()), 0)
            for metric in self.bench._pooled(system):
                self.assertGreaterEqual(metric, 0)
                self.assertLessEqual(metric, 1)


if __name__ == '__main__':
    unittest.main()
