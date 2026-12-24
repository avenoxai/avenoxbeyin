"""The answer exam's grader, run check and question data. Never starts a client."""
from collections import Counter
import importlib.util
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
    def read(self, arm, context=None, servers=(), plugins=(), subtype='success'):
        hook = {'hookSpecificOutput': {'additionalContext': context}} if context else {}
        events = [dict(type='system', subtype='hook_response', output=json.dumps(hook)),
                  dict(type='system', subtype='init', mcp_servers=list(servers), plugins=list(plugins)),
                  dict(type='result', subtype=subtype, result='CEVAP: 36', modelUsage={
                      'm': dict(inputTokens=1, cacheReadInputTokens=20, cacheCreationInputTokens=300, outputTokens=5)}),
                  dict(type='exam', seconds=1.5, error='')]
        return exam.read_run([json.dumps(event) for event in events], question(['36']), arm)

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


class LinkedNotesDataTest(unittest.TestCase):
    """evaluate_v3_linked_notes.py: every trap and every closed value really stands in the synthetic files."""
    def test_every_question_has_its_answer_and_its_trap(self):
        data = json.loads((ROOT / 'tests/fixtures/v3/answer_exam_linked.json').read_text(encoding='utf-8'))
        files = {**data['vault'], **data['work']}
        self.assertEqual(Counter(q['kind'] for q in data['questions']),
                         dict(memory=8, folder=8, conflict=4, older=4, closed=8, quiet=4))
        for asked in data['questions']:
            with self.subTest(question=asked['id']):
                text = '\n'.join(files.get(asked['evidence'], ()))
                for part in asked['forbidden']:
                    self.assertTrue(any(exam.contains('\n'.join(lines), part) for lines in files.values()))
                    self.assertFalse(exam.contains(asked['question'], part))
                if asked['kind'] == 'closed':
                    self.assertEqual(asked['expected'], ['bilmiyorum'])
                    self.assertTrue(any(exam.contains(text, part) for part in asked['forbidden']))
                elif asked['kind'] in ('memory', 'folder', 'conflict'):
                    self.assertTrue(all(exam.contains(text, part) for part in asked['expected']))
                    self.assertEqual(asked['evidence'] in data['work'], asked['kind'] == 'folder')


if __name__ == '__main__':
    unittest.main()
