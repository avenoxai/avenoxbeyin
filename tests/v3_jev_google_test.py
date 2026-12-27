"""Gemini's Decisions API as an optional Jev provider: explicit opt-in, translation, per-model calibration, rollback.

Offline: every transport is a fake that answers in the shape the Gemini Decisions API returned live on
2026-12-11 with synthetic text (full-precision probabilities, `legend`, `confidence`, `usage.total_input_tokens`,
no `model` field). The API takes no `state` object ("Unknown parameter 'state'"); the same state goes as JSON
text in `input`. These tests say nothing about model quality; docs/v3/JEV.md (Gemini) has the measurement.
"""
import json
import unittest
import urllib.request
from unittest.mock import patch

import v3_jev_openrouter_test as openrouter
from v3_jev_openrouter_test import OR_KEY, QUERY, TS_KEY, client

GEMINI_KEY = 'MARKERGEMINIKEYNEVERREAL'
ALL_KEYS = dict(TYPESAFE_API_KEY=TS_KEY, OPENROUTER_API_KEY=OR_KEY, GEMINI_API_KEY=GEMINI_KEY)
ENDPOINT = 'https://generativelanguage.googleapis.com/v1beta/decisions'
V1, V2 = 'gemini-decision-1', 'gemini-decision-2'
# A name the API pattern accepts but nobody measured: its scores must never apply.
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
    """Records every call; answers like the Gemini Decisions API unless a test overrides `reply`."""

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
    """What the client's real transport hands to urllib, and with which handlers."""
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *error):
            return False

        def read(self, limit):
            return b'{"answers": {}}'

    class Opener:
        def open(self, request, timeout):
            seen.update(url=request.full_url, body=request.data,
                        headers={k.lower(): v for k, v in request.header_items()})
            return Response()

    def build_opener(*handlers):
        seen['handlers'] = handlers
        return Opener()
    with patch.object(urllib.request, 'build_opener', build_opener):
        transport(*request)
    return seen


class ProviderRules:
    """What holds for every provider with a block of its own in jev.json. A provider's test class names it."""
    NAME = VARIABLE = KEY = ENDPOINT = MODEL = OTHER_MODEL = Fake = None
    FOREIGN = ()  # model names of other services
    OTHERS = ()  # providers that must never see this one's key
    OLDER_KEYS = set(client.DEFAULTS) | {'env_file', 'laya', 'openrouter'}  # top-level keys an older release accepts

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

    def test_model_option_is_validated_and_only_model_applies(self):
        for model in self.FOREIGN:
            with self.subTest(model=model), self.assertRaisesRegex(ValueError, self.NAME + '_model_invalid'):
                client.set_mode(self.state, 'on', provider=self.NAME, laya=dict(model=model))
        with self.assertRaisesRegex(ValueError, 'laya_option_requires_laya_provider'):
            client.set_mode(self.state, 'on', provider=self.NAME, laya=dict(base_url='http://127.0.0.1:8765'))
        self.assertFalse((self.state / 'jev.json').exists())
        client.set_mode(self.state, 'on', provider=self.NAME, laya=dict(model=self.OTHER_MODEL))
        self.assertEqual(self.saved(), {'mode': 'on', 'provider': self.NAME, self.NAME: dict(model=self.OTHER_MODEL)})
        client.set_mode(self.state, 'on', laya=dict(model=self.MODEL))
        self.assertEqual(self.saved()[self.NAME], dict(model=self.MODEL))

    def test_no_provider_reads_the_key_of_another(self):
        for name in self.OTHERS:
            with self.subTest(provider=name):
                client.set_mode(self.state, 'on', provider=name)
                fake = self.Fake()
                self.assertEqual(self.evaluate(transport=fake)['diagnostics'], ['credentials_missing'])
                self.assertFalse(fake.calls)
                self.assertFalse(client.status(self.state)['key_present'])
        self.environ(**{name: key for name, key in ALL_KEYS.items() if name != self.VARIABLE})
        client.set_mode(self.state, 'shadow', provider=self.NAME)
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
        # Neither another model nor another provider gets the cached answer.
        client.set_mode(self.state, 'shadow', laya=dict(model=self.OTHER_MODEL))
        self.assertFalse(self.evaluate(transport=fake)['cache_hit'])
        self.assertEqual([call['body']['model'] for call in fake.calls], [self.MODEL, self.OTHER_MODEL])
        client.set_mode(self.state, 'shadow', provider='openrouter')
        routed = openrouter.Fake()
        self.assertFalse(self.evaluate(transport=routed)['cache_hit'])
        self.assertEqual(len(routed.calls), 1)

    def test_a_base_url_never_redirects_the_provider(self):
        self.environ(TYPESAFE_BASE_URL='https://marker.invalid', **{self.VARIABLE: self.KEY})
        self.write({'mode': 'shadow', 'provider': self.NAME, self.NAME: dict(model=self.MODEL),
                    'base_url': 'https://other.invalid'})
        fake = self.Fake()
        self.evaluate(transport=fake)
        self.assertEqual(fake.calls[0]['endpoint'], self.ENDPOINT)

    def test_older_releases_reject_the_block_and_switching_back_keeps_it(self):
        client.set_mode(self.state, 'shadow', provider=self.NAME)
        written = self.saved()
        self.assertIn(self.NAME, written)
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

    def test_choosing_google_saves_a_block_with_the_measured_default(self):
        status = client.set_mode(self.state, 'shadow', provider='google')
        self.assertEqual(self.saved(), dict(mode='shadow', provider='google', google=dict(model=V2)))
        self.assertEqual((status['mode'], status['provider']), ('shadow', 'google'))
        self.assertNotIn('shadow_only', status)
        self.assertEqual(status['google'], dict(model=V2, endpoint=ENDPOINT, measured_models=[V1, V2]))
        self.assertEqual((status['key_variable'], status['key_present']), ('GEMINI_API_KEY', True))
        self.assertEqual((status['calibration'], status['auto_context_applied']), ('measured', True))
        self.assertNotIn(GEMINI_KEY, json.dumps(status))

    def test_every_purpose_sends_the_jev_state_as_json_input(self):
        self.environ(GEMINI_API_KEY=GEMINI_KEY, TYPESAFE_API_KEY=TS_KEY, TYPESAFE_BASE_URL='https://marker.invalid')
        for purpose, query, candidates, facets in self.requests():
            with self.subTest(purpose=purpose):
                native, google = Fake(), Fake()
                native.reply = lambda body: dict(model='jev-1.13.0', answers={
                    n: dict(gemini_answer(q), probabilities={'0': 0.05, '1': 0.08, '2': 0.87}) if q['type'] == 'score'
                    else gemini_answer(q) for n, q in body['questions'].items()})
                client.set_mode(self.state, 'shadow', provider='typesafe', enable=['auto_context'])
                before = self.evaluate(purpose, query, candidates, facets, transport=native)
                client.set_mode(self.state, 'shadow', provider='google')
                after = self.evaluate(purpose, query, candidates, facets, transport=google)
                self.assertFalse(after['degraded'], after['diagnostics'])
                sent = google.calls[0]
                self.assertEqual((sent['endpoint'], sent['key']), (ENDPOINT, GEMINI_KEY))
                jev_body = native.calls[0]['body']
                self.assertEqual(set(sent['body']), {'model', 'input', 'questions'})
                self.assertEqual(sent['body']['model'], V2)
                self.assertEqual(json.loads(sent['body']['input']), jev_body['state'])
                self.assertEqual(sent['body']['questions'], jev_body['questions'])
                self.assertEqual(after['mode'], 'shadow')
                self.assertIsNone(after['reported_model'])
                self.assertEqual(after['usage'], dict(input_tokens=318, output_tokens=0))
                self.assertEqual(after['calibration'], 'measured')

    def test_answers_map_back_to_scores_nouls_and_choices(self):
        client.set_mode(self.state, 'shadow', provider='google', enable=['auto_context'])
        auto = self.evaluate('auto_context', candidates=self.notes(), transport=Fake())
        self.assertEqual(auto['scores'], dict(topical=0.9, k0=0.9, k1=0.9))
        retrieval = self.evaluate(facets=['A', 'B'], transport=Fake())
        self.assertEqual(retrieval['scores'], dict(c0=1.8, c1=1.8))
        answer = self.evaluate('answer_check', '', self.items(), transport=Fake())
        self.assertEqual(answer['relations']['k1']['choice'], 'supports')
        self.assertFalse(answer['confidence_provenance']['used_for_selection'])

    def test_bad_answers_fall_back_to_the_local_result(self):
        client.set_mode(self.state, 'shadow', provider='google')
        for reply, issue in ((lambda body: dict(answers={}), 'answer_keys_mismatch'),
                             (lambda body: dict(answers={n: dict(type='refusal') for n in body['questions']}), 'answer_type'),
                             (lambda body: [], 'answers_not_object')):
            with self.subTest(issue=issue):
                fake = Fake(); fake.reply = reply
                result = self.evaluate(facets=[issue], transport=fake)
                self.assertTrue(result['degraded'])
                self.assertEqual((result['scores'], result.get('answer_issue')), ({}, issue))

    def test_the_two_measured_rows_are_pinned(self):
        # Gemini names no model in its answer: the configured model picks the row.
        self.assertEqual(client.thresholds('google', V1), dict(gate=0.2, keep=0.4, rescue=0.6, confidence=0.8, verified=True))
        self.assertEqual(client.thresholds('google', V2), dict(gate=0.3, keep=0.4, rescue=0.7, confidence=0.8, verified=True))
        for model in (UNMEASURED, 'gemini-decision-2-preview', None):
            with self.subTest(model=model):
                self.assertFalse(client.thresholds('google', model)['verified'])
        self.assertEqual(sorted(m for (p, m), row in client.THRESHOLDS.items() if p == 'google' and row['verified']), [V1, V2])

    def test_on_applies_for_each_measured_model(self):
        for model in (V1, V2):
            with self.subTest(model=model):
                status = client.set_mode(self.state, 'on', provider='google', laya=dict(model=model))
                self.assertEqual((status['mode'], status['calibration'], status['auto_context_applied']), ('on', 'measured', True))
                self.write(dict(self.saved(), mode='on'))  # a hand-written `on` is kept, too
                self.assertEqual(client.load_config(self.state)['mode'], 'on')
                retrieval = self.evaluate(facets=[model], transport=Fake())
                self.assertEqual((retrieval['mode'], retrieval['calibration']), ('on', 'measured'))
                self.assertNotIn('model_unverified', retrieval['diagnostics'])
                answer = self.evaluate('answer_check', '', self.items(), facets=None, transport=Fake())
                self.assertTrue(answer['confidence_provenance']['used_for_selection'])

    def test_an_unmeasured_model_reads_on_as_shadow_also_from_the_cache(self):
        status = client.set_mode(self.state, 'on', provider='google', laya=dict(model=UNMEASURED))
        self.assertEqual((status['mode'], status['calibration'], status['auto_context_applied']),
                         ('on', 'jev_thresholds_unverified_for_google', False))
        fake = Fake()
        for expected_hit in (False, True):
            with self.subTest(cache_hit=expected_hit):
                result = self.evaluate(transport=fake)
                self.assertEqual(result['cache_hit'], expected_hit)
                self.assertEqual((result['mode'], result['calibration']), ('shadow', 'unverified_for_model'))
                self.assertIn('model_unverified', result['diagnostics'])
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0]['body']['model'], UNMEASURED)
        answer = self.evaluate('answer_check', '', self.items(), transport=Fake())
        self.assertFalse(answer['confidence_provenance']['used_for_selection'])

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
    def test_measured_unmeasured_and_foreign_models(self):
        key = dict(GEMINI_API_KEY=GEMINI_KEY)
        shadow = self.ok('shadow', '--provider', 'google', **key)
        self.assertEqual((shadow['mode'], shadow['provider'], shadow['calibration']), ('shadow', 'google', 'measured'))
        self.assertIn('generativelanguage.googleapis.com', shadow['provider_notice'])
        on = self.ok('on', '--provider', 'google', **key)
        self.assertEqual((on['mode'], on['google']['model'], on['calibration']), ('on', V2, 'measured'))
        self.assertIn('measured on ' + V2, on['calibration_notice'])
        pinned = self.ok('on', '--provider', 'google', '--model', V1, **key)
        self.assertEqual((pinned['google']['model'], pinned['calibration']), (V1, 'measured'))
        human = self.human(pinned)
        self.assertIn('Sağlayıcı: google (Gemini Decisions API, v1beta; model ' + V1 + ')', human)
        self.assertIn('eşikler ' + V1 + ' üzerinde ölçüldü', human)
        # An unmeasured model is saved but named.
        unmeasured = self.ok('on', '--provider', 'google', '--model', UNMEASURED, **key)
        self.assertEqual((unmeasured['calibration'], unmeasured['auto_context_applied']),
                         ('jev_thresholds_unverified_for_google', False))
        self.assertIn(V1 + ', ' + V2, unmeasured['calibration_notice'])
        self.assertIn('Google modeli ' + UNMEASURED + ' ölçülmedi', self.human(unmeasured))
        self.assertEqual(self.cli('on', '--provider', 'google', '--model', 'gemini-2.5-pro', **key).returncode, 2)
        self.assertEqual(self.refused('on', '--provider', 'google', '--model', 'multilingual', **key)['message'],
                         'google_model_invalid')


if __name__ == '__main__':
    unittest.main()
