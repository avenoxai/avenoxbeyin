"""Offline checks for structured Jev output and token-level probability alignment."""
import json
import math
import sys
import unittest

from v3_package_helpers import ROOT

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_jev_client import chat_answers, chat_wire


BODY = dict(model='sample', state={'query': 'private note'}, questions={
    'direct': dict(type='noul', instructions='Does it answer?'),
    'rank': dict(type='score', instructions='Rank it.', criteria=['low', 'medium', 'high']),
    'kind': dict(type='choice', instructions='Which?', criteria={'a': 'first', 'b': 'second'})})
ROWS = [[.25, .75], [.1, .2, .7], [.8, .2]]


def messages(rows):
    return dict(stop_reason='end_turn', content=[dict(type='text', text=json.dumps(dict(answers=rows)))])


def completion():
    tokens = [dict(token='{"answers":[')]
    for index, row in enumerate(ROWS):
        if index:
            tokens.append(dict(token=','))
        tokens.append(dict(token=str(row.index(max(row))), top_logprobs=[
            dict(token=str(i), logprob=math.log(p)) for i, p in enumerate(row)]))
    tokens.append(dict(token=']}'))
    return dict(choices=[dict(message=dict(content='{"answers":[1,2,0]}'), finish_reason='stop',
                              logprobs=dict(content=tokens))])


class ChatTest(unittest.TestCase):
    def test_wire(self):
        for provider in ('openai', 'openai-compatible', 'anthropic'):
            wire = chat_wire(provider, BODY)
            self.assertEqual(json.loads(wire['messages'][-1]['content'])['state'], BODY['state'])
            if provider == 'anthropic':
                schema = wire['output_config']['format']['schema']
                self.assertNotIn('logprobs', wire)
            else:
                self.assertTrue(wire['logprobs'])
                self.assertTrue(wire['response_format']['json_schema']['strict'])
                schema = wire['response_format']['json_schema']['schema']
            self.assertNotIn('private note', json.dumps(schema))

    def test_all_question_types(self):
        for provider, raw in [('openai', completion()), ('openai-compatible', completion()),
                              ('anthropic', messages(ROWS))]:
            answers = chat_answers(provider, raw, BODY)['answers']
            self.assertAlmostEqual(answers['direct']['noul'], .75)
            self.assertAlmostEqual(answers['rank']['score'], 1.6)
            self.assertEqual(answers['kind']['choice'], 'a')
            self.assertAlmostEqual(answers['kind']['confidence'], .8)

    def test_chat_rejects_missing_misaligned_or_invalid_probabilities(self):
        for change in ('missing', 'shift', 'refusal', 'truncated', 'invalid', 'duplicate', 'excess'):
            raw = completion()
            choice = raw['choices'][0]
            tokens = choice['logprobs']['content']
            top = tokens[1]['top_logprobs']
            if change == 'missing':
                top.pop()
            elif change == 'shift':
                tokens[1]['token'] = '0'
            elif change == 'refusal':
                choice['message']['refusal'] = 'declined'
            elif change == 'truncated':
                choice['finish_reason'] = 'length'
            elif change == 'excess':
                top[0]['logprob'] = 0.0
            elif change == 'duplicate':
                top.append(top[0])
            else:
                top[0]['logprob'] = float('nan')
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'answers_invalid'):
                chat_answers('openai-compatible', raw, BODY)

    def test_messages_rejects_partial_or_invalid_distributions(self):
        for rows in [[], ROWS[:-1], [[True, 0], *ROWS[1:]], [[1.1, -.1], *ROWS[1:]],
                     [[.6, .6], *ROWS[1:]], [[1], *ROWS[1:]]]:
            with self.assertRaisesRegex(ValueError, 'answers_invalid'):
                chat_answers('anthropic', messages(rows), BODY)
        with self.assertRaisesRegex(ValueError, 'answers_invalid'):
            chat_answers('anthropic', dict(messages(ROWS), stop_reason='max_tokens'), BODY)


if __name__ == '__main__':
    unittest.main()
