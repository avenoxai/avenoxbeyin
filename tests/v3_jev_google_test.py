"""Google Decisions and shared opt-in, isolation and rollback rules for Google and OpenAI."""
import json
import unittest
import urllib.request
from unittest.mock import patch

import v3_jev_openrouter_test as openrouter
from v3_jev_openrouter_test import OR_KEY, TS_KEY, client

GEMINI_KEY = 'MARKERGEMINIKEYNEVERREAL'
ALL_KEYS = dict(TYPESAFE_API_KEY=TS_KEY, OPENROUTER_API_KEY=OR_KEY, GEMINI_API_KEY=GEMINI_KEY)
ENDPOINT = 'https://generativelanguage.googleapis.com/v1beta/decisions'
V1, V2 = 'gemini-decision-1', 'gemini-decision-2'
UNMEASURED = 'gemini-decision-9'

def gemini_answer(question, noul=0.9, score=1.8):
    """One answer in the shape the Gemini Decisions API returned (2026-12-11, synthetic text)."""
    if question['type'] == 'noul':
        return dict(type='noul', noul=noul, confidence=max(noul, 1 - noul))
    if question['type'] == 'score':
        return dict(type='score', score=score, confidence=0.832026,
                    probabilities={'0': 0.032558503251935794, '2': 0.8320263946262272, '1': 0.13541510212183694},
                    legend={str(i): text for i, text in enumerate(question['criteria'])})
    options = list(question['criteria'])
    rest = 0.2 / (len(options) - 1)
    return dict(type='choice', choice=options[0], confidence=0.8,
                probabilities={k: 0.8 if i == 0 else rest for i, k in enumerate(options)})

class Fake:
    def __init__(self):
        self.calls, self.reply = [], None

    def __call__(self, endpoint, body, key, timeout):
        self.calls.append(dict(endpoint=endpoint, body=body, key=key, timeout=timeout))
        if self.reply is not None:
            return self.reply(body)
        if 'state' in body:  # what the live API says to Jev's own body
            raise ValueError('state_rejected_by_api')
        return dict(answers={name: gemini_answer(q) for name, q in body['questions'].items()},
                    usage=dict(total_tokens=318, total_input_tokens=318, total_output_tokens=0,
                               input_tokens_by_modality=[dict(modality='text', tokens=318)]))

def wire(transport, *request):
    with patch.object(urllib.request, 'build_opener') as build:
        opened = build.return_value.open
        opened.return_value.__enter__.return_value.read.return_value = b'{"answers": {}}'
        transport(*request)
        sent = opened.call_args.args[0]
        return dict(url=sent.full_url, headers={k.lower(): v for k, v in sent.header_items()},
                    body=sent.data, handlers=build.call_args.args)

class ProviderRules:
    NAME = VARIABLE = KEY = ENDPOINT = MODEL = OTHER_MODEL = Fake = None
    FOREIGN = ()  # model names of other services
    OTHERS = ()  # providers that must never see this one's key
    OLDER_KEYS = set(client.DEFAULTS) | {'env_file', 'laya', 'openrouter'}  # top-level keys an older release accepts

    def test_each_purpose_translates_the_native_questions_without_losing_text(self):
        self.environ(TYPESAFE_API_KEY=TS_KEY, TYPESAFE_BASE_URL='https://marker.invalid', **{self.VARIABLE: self.KEY})
        self.write(dict(mode='shadow', base_url='https://other.invalid'))
        for request in self.requests():
            with self.subTest(purpose=request[0]):
                native, provider = openrouter.Fake(), self.Fake()
                client.set_mode(self.state, 'shadow', provider='typesafe', enable=['auto_context'])
                self.assertFalse(self.evaluate(*request, transport=native)['degraded'])
                client.set_mode(self.state, 'shadow', provider=self.NAME)
                result = self.evaluate(*request, transport=provider)
                self.assertFalse(result['degraded'], result['diagnostics'])
                sent, = provider.calls
                self.assertEqual((sent['endpoint'], sent['key']), (self.ENDPOINT, self.KEY))
                body, original = sent['body'], native.calls[0]['body']
                self.assertEqual(set(body), {'model', 'input', 'questions'})
                self.assertEqual(body['model'], self.MODEL)
                self.assertEqual(json.loads(body['input']), original['state'])
                self.check_questions(body['questions'], original['questions'])
                self.assertEqual(result['usage'], dict(input_tokens=318, output_tokens=0))
                self.assertEqual(result['mode'], 'shadow')
                if request[0] == 'auto_context':
                    self.assertEqual(result['scores'], dict(topical=0.9, k0=0.9, k1=0.9))
                if request[0] == 'retrieval':
                    self.assertEqual(result['scores'], dict(c0=1.8, c1=1.8))

    def test_the_key_alone_never_sends_anything_to_the_provider(self):
        self.environ(**{**ALL_KEYS, self.VARIABLE: self.KEY})
        for config in ({}, dict(mode='shadow'), *(dict(mode='on', provider=name) for name in (*self.OTHERS, 'vercel'))):
            with self.subTest(config=config):
                if config:
                    self.write(config)
                fake = self.Fake()
                self.evaluate(transport=fake)
                self.assertFalse([c for c in fake.calls if c['endpoint'] == self.ENDPOINT or c['key'] == self.KEY])
                self.assertNotIn(self.NAME, client.status(self.state))

    def test_no_provider_reads_the_key_of_another(self):
        for name in (*self.OTHERS, self.NAME):
            with self.subTest(provider=name):
                if name == self.NAME:
                    self.environ(**{k: v for k, v in ALL_KEYS.items() if k != self.VARIABLE})
                client.set_mode(self.state, 'on', provider=name)
                fake = self.Fake()
                self.assertEqual(self.evaluate(transport=fake)['diagnostics'], ['credentials_missing'])
                self.assertFalse(fake.calls)
                self.assertFalse(client.status(self.state)['key_present'])

    def test_env_file_supplies_the_key_only_for_this_provider(self):
        self.environ()
        env_file = self.root / 'keys.env'
        env_file.write_text('export %s="%s"\n' % (self.VARIABLE, self.KEY), encoding='utf-8')
        saved = {'mode': 'shadow', 'google': {}, self.NAME: dict(model=self.MODEL), 'env_file': str(env_file)}
        self.write(dict(saved, provider=self.NAME))
        fake = self.Fake()
        self.assertFalse(self.evaluate(transport=fake)['degraded'])
        self.assertEqual(fake.calls[0]['key'], self.KEY)
        for name in self.OTHERS:
            with self.subTest(provider=name):
                self.write(dict(saved, provider=name))
                self.assertEqual(self.evaluate(transport=self.Fake())['diagnostics'], ['credentials_missing'])

    def test_the_cache_is_reused_and_neither_cache_nor_log_holds_key_or_text(self):
        self.environ(OPENROUTER_API_KEY=OR_KEY, **{self.VARIABLE: self.KEY})
        client.set_mode(self.state, 'shadow', provider=self.NAME)
        fake = self.Fake()
        first, second = self.evaluate(transport=fake), self.evaluate(transport=fake)
        self.assertTrue(second['cache_hit'])
        self.assertEqual((len(fake.calls), second['scores']), (1, first['scores']))
        self.assertEqual([row['provider'] for row in self.log()], [self.NAME] * 2)
        self.assertTrue(self.cache_text())
        for text in (json.dumps(self.log()), self.cache_text()):
            for marker in (self.KEY, 'MARKERCARD', 'MARKERQUERY'):
                self.assertNotIn(marker, text)
        client.set_mode(self.state, 'shadow', laya=dict(model=self.OTHER_MODEL))
        self.assertFalse(self.evaluate(transport=fake)['cache_hit'])
        self.assertEqual([call['body']['model'] for call in fake.calls], [self.MODEL, self.OTHER_MODEL])
        client.set_mode(self.state, 'shadow', provider='openrouter')
        routed = openrouter.Fake()
        self.assertFalse(self.evaluate(transport=routed)['cache_hit'])
        self.assertEqual(len(routed.calls), 1)

    def test_default_and_rollback(self):
        for model in self.FOREIGN:
            with self.assertRaisesRegex(ValueError, self.NAME + '_model_invalid'):
                client.set_mode(self.state, 'on', provider=self.NAME, laya=dict(model=model))
        with self.assertRaisesRegex(ValueError, 'laya_option_requires_laya_provider'):
            client.set_mode(self.state, 'on', provider=self.NAME, laya=dict(base_url='http://127.0.0.1:8765'))
        self.assertFalse((self.state / 'jev.json').exists())
        status = client.set_mode(self.state, 'shadow', provider=self.NAME)
        self.assertNotIn(self.KEY, json.dumps(status))
        self.assertEqual(status[self.NAME], dict(model=self.MODEL, endpoint=self.ENDPOINT, measured_models=self.MEASURED))
        self.assertEqual((status['key_variable'], status['key_present']), (self.VARIABLE, True))
        written = self.saved()
        self.assertEqual(written, {'mode': 'shadow', 'provider': self.NAME, self.NAME: dict(model=self.MODEL)})
        self.assertTrue(set(written) - self.OLDER_KEYS)
        self.assertNotIn('model', written)
        client.set_mode(self.state, 'on', provider='typesafe')
        self.assertEqual(self.saved()[self.NAME], dict(model=self.MODEL))
        self.assertEqual(client.load_config(self.state)['model'], 'jev-1.13.0')

    def test_bad_blocks_turn_the_advisor_off_before_any_call(self):
        fake = self.Fake()
        blocks = [*(dict(model=model) for model in self.FOREIGN),
                  dict(model=self.MODEL, url='x'), dict(model=''), [], 'x']
        # Without a block the name can come from 3.29.0, which sent it to TypeSafe: not a choice of this provider.
        for saved in ({}, *({self.NAME: block} for block in blocks)):
            with self.subTest(saved=saved):
                self.write(dict(mode='shadow', provider=self.NAME, **saved))
                if saved:
                    self.assertFalse(client.inspect_config(self.state)['valid'])
                self.assertEqual(self.evaluate(transport=fake)['diagnostics'], ['config_invalid'])
        self.assertFalse(fake.calls)

class GoogleTest(ProviderRules, openrouter.Case):
    NAME, VARIABLE, KEY, KEYS = 'google', 'GEMINI_API_KEY', GEMINI_KEY, dict(GEMINI_API_KEY=GEMINI_KEY)
    MODEL, OTHER_MODEL, Fake = V2, V1, Fake
    ENDPOINT = ENDPOINT
    FOREIGN = ('gemini-2.5-pro', 'typesafe/jev-1.14')
    OTHERS = ('typesafe', 'openrouter')

    MEASURED = [V1, V2]

    def check_questions(self, sent, original):
        self.assertEqual(sent, original)

    def test_bad_answers_fall_back_to_the_local_result(self):
        client.set_mode(self.state, 'shadow', provider='google')
        for reply, issue in ((lambda body: dict(answers={}), 'answer_keys_mismatch'),
                             (lambda body: dict(answers={n: dict(type='refusal') for n in body['questions']}), 'answer_type'),
                             (lambda body: [], 'answers_not_object')):
            with self.subTest(issue=issue):
                fake = Fake()
                fake.reply = reply
                result = self.evaluate(facets=[issue], transport=fake)
                self.assertTrue(result['degraded'])
                self.assertEqual((result['scores'], result.get('answer_issue')), ({}, issue))

    def test_only_measured_models_apply_even_from_cache(self):
        self.assertEqual(client.thresholds('google', V1)['rescue'], 0.6)
        self.assertEqual(client.thresholds('google', V2)['gate'], 0.3)
        for model in (V1, V2, UNMEASURED):
            with self.subTest(model=model):
                measured = model in self.MEASURED
                status = client.set_mode(self.state, 'on', provider='google', laya=dict(model=model))
                self.assertEqual(status['auto_context_applied'], measured)
                fake = Fake()
                for hit in (False, True):
                    result = self.evaluate(transport=fake)
                    self.assertEqual((result['mode'], result['cache_hit']), ('on' if measured else 'shadow', hit))
                    self.assertEqual('model_unverified' in result['diagnostics'], not measured)
                self.assertEqual([c['body']['model'] for c in fake.calls], [model])
                answer = self.evaluate('answer_check', '', self.items(), transport=Fake())
                self.assertEqual(answer['confidence_provenance']['used_for_selection'], measured)

    def test_the_real_transport_sends_the_key_in_the_google_header_and_refuses_redirects(self):
        seen = wire(client._google_transport, ENDPOINT, dict(model=V1, input='{}', questions={}), GEMINI_KEY, 2.0)
        self.assertEqual((seen['url'], seen['headers']['x-goog-api-key']), (ENDPOINT, GEMINI_KEY))
        self.assertNotIn('authorization', seen['headers'])
        self.assertTrue(any(isinstance(h, client._NoRedirect) for h in seen['handlers']))

class EngineTest(openrouter.EngineCase):
    KEYS = dict(GEMINI_API_KEY=GEMINI_KEY)

    def test_auto_context_applies_only_a_measured_model_that_is_on(self):
        values = dict(pricing=0.05, deploy=0.95, rollback=0.9)

        def reply(body):
            notes = json.loads(body['input']).get('notes', {})
            return dict(answers={n: dict(type='noul', noul=values.get(notes.get(n, {}).get('title'), 0.9))
                                 for n in body['questions']}, usage=dict(total_input_tokens=200))
        fake = Fake()
        fake.reply = reply
        self.assertIn('pricing', self.ids(self.local()))
        for mode, model in (('shadow', V2), ('on', UNMEASURED)):
            with self.subTest(mode=mode, model=model):
                client.set_mode(self.state, mode, provider='google', enable=['auto_context'], laya=dict(model=model))
                self.assertEqual(self.auto(fake), self.local())
        client.set_mode(self.state, 'on', laya=dict(model=V2))
        delivered = self.ids(self.auto(fake))
        self.assertNotIn('pricing', delivered)
        self.assertIn('deploy', delivered)
        self.assertEqual([(c['endpoint'], c['body']['model']) for c in fake.calls],
                         [(ENDPOINT, V2), (ENDPOINT, UNMEASURED), (ENDPOINT, V2)])

class CommandTest(openrouter.CommandCase):
    def test_default_pinned_unmeasured_and_foreign_models(self):
        for model, applied in ((None, True), (V1, True), (UNMEASURED, False)):
            options = ['--model', model] if model else []
            status = self.ok('on', '--provider', 'google', *options, GEMINI_API_KEY=GEMINI_KEY)
            self.assertEqual(status['auto_context_applied'], applied)
            self.assertIn(model or V2, self.human(status))
        self.assertIn('google_model_invalid', self.refused('on', '--model', 'english')['message'])

if __name__ == '__main__':
    unittest.main()
