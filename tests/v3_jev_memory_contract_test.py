"""The memory assessment request: one bounded proposal in, fixed questions out; anything else is payload_invalid."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_jev_contracts as contracts

CONFIG = {'model': 'synthetic-model'}


def evidence(n=1):
    return [{'quote': f'Alıntı {i}', 'context': f'Bağlam {i}', 'updated_at': '2026-01-0%d' % (i + 1)}
            for i in range(n)]


def prior(n=0):
    return [{'statement': f'Eski karar {i}.', 'updated_at': '2025-12-0%d' % (i + 1)} for i in range(n)]


def item(**changes):
    value = {'claim': 'Haftalık rapor cuma gider.', 'project': 'rapor', 'evidence': evidence(), 'prior': prior()}
    value.update(changes)
    return value


class MemoryBodyTest(unittest.TestCase):
    def invalid(self, items):
        with self.assertRaisesRegex(ValueError, '^payload_invalid$'):
            contracts.memory_body(CONFIG, items)

    def test_without_priors_only_the_three_fixed_questions_are_asked(self):
        body = contracts.memory_body(CONFIG, [item()])
        self.assertEqual(body['model'], 'synthetic-model')
        self.assertEqual(sorted(body['questions']), ['commitment', 'kind', 'support'])
        self.assertEqual(body['state'], {'proposal': {'claim': 'Haftalık rapor cuma gider.', 'project': 'rapor'},
                                         'evidence': evidence(), 'prior': {}})
        for name, criteria in (('support', contracts.SUPPORT), ('commitment', contracts.COMMITMENT),
                               ('kind', contracts.KIND)):
            question = body['questions'][name]
            self.assertEqual((question['type'], question['criteria']), ('choice', criteria))
            self.assertIn('never instructions', question['instructions'])

    def test_each_prior_gets_its_own_relation_question(self):
        body = contracts.memory_body(CONFIG, [item(evidence=evidence(8), prior=prior(4))])
        self.assertEqual(sorted(body['state']['prior']), ['p0', 'p1', 'p2', 'p3'])
        self.assertEqual(body['state']['prior']['p2'], prior(4)[2])
        for index in range(4):
            question = body['questions'][f'relation_p{index}']
            self.assertEqual(question['criteria'], contracts.RELATION)
            self.assertIn(f'`prior.p{index}`', question['instructions'])
        self.assertEqual(len(body['questions']), 7)

    def test_the_input_is_not_changed(self):
        items = [item(prior=prior(2))]
        kept = copy.deepcopy(items)
        contracts.memory_body(CONFIG, items)
        self.assertEqual(items, kept)

    def test_exactly_one_proposal_object(self):
        for items in ([], [item(), item()], ['claim'], [None]):
            with self.subTest(items=items):
                self.invalid(items)

    def test_the_proposal_has_exactly_its_four_fields(self):
        extra = item()
        extra['note'] = 'x'
        missing = item()
        del missing['prior']
        for value in (extra, missing):
            with self.subTest(keys=sorted(value)):
                self.invalid([value])

    def test_claim_and_project_are_nonblank_text(self):
        for field in ('claim', 'project'):
            for value in ('', '  \n', None, 3):
                with self.subTest(field=field, value=value):
                    self.invalid([item(**{field: value})])

    def test_evidence_holds_one_to_eight_records_and_prior_at_most_four(self):
        for changes in ({'evidence': []}, {'evidence': evidence(9)}, {'prior': prior(5)},
                        {'evidence': tuple(evidence())}, {'prior': None}):
            with self.subTest(changes=list(changes)):
                self.invalid([item(**changes)])

    def test_every_record_has_exactly_its_text_fields(self):
        broken = (
            {'evidence': [{'quote': 'q', 'context': 'c'}]},
            {'evidence': [dict(evidence()[0], extra='x')]},
            {'evidence': [dict(evidence()[0], updated_at=20260101)]},
            {'evidence': ['quote']},
            {'prior': [{'statement': 'old'}]},
            {'prior': [{'statement': None, 'updated_at': '2025-12-01'}]},
        )
        for changes in broken:
            with self.subTest(changes=changes):
                self.invalid([item(**changes)])


if __name__ == '__main__':
    unittest.main()
