"""The answer exam's grader, run check and question data. Never starts a client."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('evaluate_v3_answers', ROOT / 'scripts/evaluate_v3_answers.py')
exam = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exam)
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
    def test_evidence_is_available_and_the_question_does_not_give_it_away(self):
        stale = json.loads((ROOT / 'tests/fixtures/v3/answer_exam_stale.json').read_bytes())
        for data in (DATA, stale):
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
                    if data is DATA:
                        self.assertEqual(holders, {source})
                    for part in q['expected'] + q['forbidden']:
                        self.assertFalse(exam.contains(q['question'], part))
                    if q['kind'] != 'memory':
                        traps = files.keys() if q['kind'] == 'older' else vault.keys()
                        if data is DATA:
                            traps = traps - {source}
                        self.assertTrue(any(exam.contains(files[k], x) for k in traps for x in q['forbidden']))


if __name__ == '__main__':
    unittest.main()
