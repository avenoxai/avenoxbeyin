import json
import unittest
from unittest.mock import patch

import v3_jev_google_test as google
import v3_jev_openrouter_test as openrouter
from v3_jev_openrouter_test import advisor, client

OPENAI_KEY = 'MARKEROPENAIKEYNEVERREAL'
ENDPOINT = 'https://api.openai.com/v1/decisions'
LUNA = 'gpt-6-luna'
SNAPSHOT = 'gpt-6-luna-2026-09-29'
MEASURED_ROW = dict(gate=0.25, keep=0.4, rescue=0.6, confidence=0.8, verified=True)
SCORE_ROWS = (0.032558503251935794, 0.13541510212183694, 0.8320263946262272)

def openai_answer(question, probability=0.9, score=1.8):
    name = question['name']
    if question['type'] == 'predicate':
        return dict(type='predicate', name=name, probability=probability)
    if question['type'] == 'score':
        return dict(type='score', name=name, score=score, confidence=0.832026,
                    probabilities=[dict(value=i, label=level['label'], probability=p)
                                   for i, (level, p) in enumerate(zip(question['levels'], SCORE_ROWS))])
    values = [c['value'] for c in question['choices']]
    rest = 0.2 / (len(values) - 1)
    return dict(type='choice', name=name, choice=values[0], confidence=0.8,
                probabilities=[dict(value=v, probability=0.8 if i == 0 else rest) for i, v in enumerate(values)])

def openai_reply(body, model=None, answers=None):
    if answers is None:
        answers = [openai_answer(q) for q in body['questions']]
    return dict(model=model or body['model'], answers=answers,
                usage=dict(input_tokens=318, input_tokens_details=dict(cached_tokens=0, cache_write_tokens=0),
                           output_tokens=0, output_tokens_details=dict(reasoning_tokens=0), total_tokens=318))

class Fake:
    def __init__(self, reply=openai_reply):
        self.calls, self.reply = [], reply

    def __call__(self, endpoint, body, key, timeout):
        self.calls.append(dict(endpoint=endpoint, body=body, key=key, timeout=timeout))
        if 'state' in body or not isinstance(body.get('questions'), list):
            raise ValueError('not_the_decisions_shape')
        return self.reply(body)

def measure(test, model=LUNA):
    test.enterContext(patch.dict(client.THRESHOLDS, {('openai', model): dict(MEASURED_ROW)}))

class OpenAITest(google.ProviderRules, openrouter.Case):
    NAME, VARIABLE, KEY, KEYS = 'openai', 'OPENAI_API_KEY', OPENAI_KEY, dict(OPENAI_API_KEY=OPENAI_KEY)
    MODEL, OTHER_MODEL, Fake = LUNA, SNAPSHOT, Fake
    ENDPOINT = ENDPOINT
    FOREIGN = ('gpt-4o', 'gemini-decision-2', 'gpt-6-luna-latest', 'typesafe/jev-1.14')
    OTHERS = ('typesafe', 'google', 'openrouter')
    OLDER_KEYS = google.ProviderRules.OLDER_KEYS | {'google'}

    MEASURED = []

    def check_questions(self, sent, original):
        kinds = dict(noul='predicate', score='score', choice='choice')
        self.assertEqual([q['name'] for q in sent], list(original))
        for q in sent:
            source = original[q['name']]
            kind = source['type']
            self.assertEqual((q['type'], q['instructions']), (kinds[kind], source['instructions']))
            if kind == 'score':
                self.assertEqual(q['levels'], [dict(label=str(i), description=text)
                                               for i, text in enumerate(source['criteria'])])
            elif kind == 'choice':
                self.assertEqual(q['choices'], [dict(value=v, description=text) for v, text in source['criteria'].items()])
            else:
                self.assertEqual(set(q), {'type', 'name', 'instructions'})

    def test_answers_map_back_to_scores_nouls_and_choices_in_any_order(self):
        client.set_mode(self.state, 'shadow', provider='openai', enable=['auto_context'])
        reversed_order = Fake(
            lambda body: openai_reply(body, answers=[openai_answer(q) for q in reversed(body['questions'])]))
        answer = self.evaluate('answer_check', '', self.items(), transport=reversed_order)
        self.assertFalse(answer['degraded'], answer['diagnostics'])
        self.assertEqual(answer['relations']['k1']['choice'], 'supports')
        self.assertAlmostEqual(answer['relations']['k1']['probabilities']['supports'], 0.8)
        self.assertFalse(answer['confidence_provenance']['used_for_selection'])

    def test_bad_answers_fall_back_to_the_local_result(self):
        client.set_mode(self.state, 'shadow', provider='openai')

        def first(**changes):
            def reply(body):
                raw = openai_reply(body)
                answer = raw['answers'][0]
                target = answer if set(changes) <= set(answer) else answer['probabilities'][0]
                target.update(changes)
                return raw
            return reply
        cases = ((lambda body: dict(model=LUNA, answers={}), 'answers_not_list'),
                 (lambda body: [], 'answers_not_list'),
                 (lambda body: openai_reply(body, answers=[]), 'answer_keys_mismatch'),
                 (lambda body: openai_reply(body, answers=[dict(type='refusal', name=q['name']) for q in body['questions']]),
                  'answer_refusal'),
                 (first(label='2'), 'probability_keys'), (first(name='f0_c1'), 'answer_keys_mismatch'),
                 (first(probability=0.5), 'probability_sum'), (first(type='noul'), 'answer_type'),
                 (lambda body: openai_reply(body, model='gpt-6-sol'), 'model_mismatch'))
        for index, (reply, issue) in enumerate(cases):
            with self.subTest(index=index, issue=issue):
                fake = Fake(reply)
                result = self.evaluate(facets=[issue], transport=fake)
                self.assertEqual(len(fake.calls), 1)  # a discarded answer is never cached
                self.assertTrue(result['degraded'])
                self.assertEqual((result['scores'], result.get('answer_issue')), ({}, issue))

    def test_only_the_chosen_model_or_its_dated_snapshot_may_answer(self):
        for configured, reported, accepted in (
                (LUNA, LUNA, True), (LUNA, SNAPSHOT, True), (LUNA, LUNA + '-preview', False), (LUNA, SNAPSHOT + '-x', False),
                (LUNA, LUNA + '-2026', False), (SNAPSHOT, SNAPSHOT, True), (SNAPSHOT, SNAPSHOT + '-2026-10-01', False),
                (SNAPSHOT, LUNA, False), (LUNA, 'gpt-6.1-luna', False)):
            with self.subTest(configured=configured, reported=reported):
                client.set_mode(self.state, 'shadow', provider='openai', laya=dict(model=configured))
                result = self.evaluate(transport=Fake(lambda body: openai_reply(body, model=reported)))
                self.assertEqual((result['degraded'], result.get('answer_issue')),
                                 (not accepted, None if accepted else 'model_mismatch'))

    def test_on_runs_as_shadow_on_every_purpose_and_from_the_cache(self):
        status = client.set_mode(self.state, 'on', provider='openai', enable=['auto_context'])
        self.assertEqual((status['mode'], status['calibration'], status['auto_context_applied']),
                         ('on', 'jev_thresholds_unverified_for_openai', False))
        for request in self.requests():
            with self.subTest(purpose=request[0]):
                self.check_unmeasured(request, Fake(), LUNA)

    def test_a_measured_row_applies_only_to_the_model_the_answer_reports(self):
        measure(self)
        status = client.set_mode(self.state, 'on', provider='openai')
        self.assertEqual((status['calibration'], status['auto_context_applied']), ('checked_per_answer', True))
        applied = self.evaluate(transport=Fake())
        self.assertEqual((applied['mode'], applied['calibration']), ('on', 'measured'))
        answer = self.evaluate('answer_check', '', self.items(), transport=Fake())
        self.assertTrue(answer['confidence_provenance']['used_for_selection'])
        for reported in (SNAPSHOT, None):  # an answer without a model is kept but never applied
            with self.subTest(reported=reported):
                fake = Fake(lambda body: {
                    k: v for k, v in dict(openai_reply(body), model=reported).items() if v is not None})
                other = self.evaluate(facets=[str(reported)], transport=fake)
                self.assertFalse(other['degraded'], other['diagnostics'])
                self.assertEqual((other['mode'], other['calibration'], other['reported_model']),
                                 ('shadow', 'unverified_for_model', reported))

    def test_the_real_transport_sends_a_bearer_key_and_refuses_redirects(self):
        seen = google.wire(client._transport, ENDPOINT, dict(model=LUNA, input='{}', questions=[]), OPENAI_KEY, 2.0)
        self.assertEqual((seen['url'], seen['headers']['authorization']), (ENDPOINT, 'Bearer ' + OPENAI_KEY))
        self.assertNotIn('x-goog-api-key', seen['headers'])
        self.assertNotIn(OPENAI_KEY.encode(), seen['body'])
        self.assertTrue(any(isinstance(h, client._NoRedirect) for h in seen['handlers']))

class EngineTest(openrouter.EngineCase):
    KEYS = dict(OPENAI_API_KEY=OPENAI_KEY)

    def fake(self):
        values = dict(pricing=0.05, deploy=0.95, rollback=0.9)

        def reply(body):
            notes = json.loads(body['input']).get('notes', {})
            return openai_reply(body, answers=[
                dict(type='predicate', name=q['name'], probability=values.get(notes.get(q['name'], {}).get('title'), 0.9))
                for q in body['questions']])
        return Fake(reply)

    def test_auto_context_on_applies_only_a_measured_reported_model(self):
        client.set_mode(self.state, 'on', provider='openai', enable=['auto_context'])
        self.assertIn('pricing', self.ids(self.local()))
        fake = self.fake()
        self.assertEqual(self.auto(fake), self.local())
        self.assertEqual([call['endpoint'] for call in fake.calls], [ENDPOINT])
        measure(self)
        delivered = self.ids(self.auto(self.fake()))
        self.assertNotIn('pricing', delivered)
        self.assertIn('deploy', delivered)

    def test_on_keeps_a_local_only_result_when_nothing_can_be_sent(self):
        self.record('secretplan', 'Harbor migration checklist with server steps.', project='harbor',
                    remote_allowed=False)
        query = 'harbor banana papaya migration'
        local = self.ids(self.store.retrieve(query, project='harbor', limit=5, budget_chars=8000))
        self.assertEqual(local, ['secretplan'])
        # A measured provider keeps its rule: a local-only note needs a strict local match in `on`.
        for mode, provider, model, expected in (
                ('shadow', 'openai', None, (local, 'shadow')), ('on', 'openai', None, (local, 'shadow')),
                ('on', 'typesafe', None, ([], 'on')), ('on', 'openrouter', '~typesafe/jev-latest', ([], 'on')),
                ('on', 'google', 'gemini-decision-2', ([], 'on'))):
            with self.subTest(mode=mode, provider=provider):
                client.set_mode(self.state, mode, provider=provider, laya=dict(model=model) if model else None)
                fake = self.fake()
                result = advisor.advise_context(self.store, query, project='harbor', transport=fake)
                self.assertFalse(fake.calls)
                self.assertEqual((self.ids(result), result['jev']['mode']), expected)

class CommandTest(openrouter.CommandCase):
    def test_on_is_saved_but_named_as_unmeasured_and_a_foreign_model_is_refused(self):
        key = dict(OPENAI_API_KEY=OPENAI_KEY)
        on = self.ok('on', '--provider', 'openai', **key)
        self.assertEqual((on['mode'], on['openai']['model'], on['auto_context_applied']), ('on', LUNA, False))
        self.assertIn(LUNA, self.human(on))
        self.assertEqual(self.ok('on', '--provider', 'openai', '--model', SNAPSHOT, **key)['openai']['model'], SNAPSHOT)
        self.assertEqual(self.cli('on', '--provider', 'openai', '--model', 'gpt-4o', **key).returncode, 2)
        self.assertEqual(self.refused('on', '--provider', 'openai', '--model', 'multilingual', **key)['message'],
                         'openai_model_invalid')

if __name__ == '__main__':
    unittest.main()
