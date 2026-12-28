"""OpenRouter routing, opt-in, calibration and shared offline provider fixtures."""
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from v3_line_endings_test import module
from v3_in_process import run_here
from v3_jev_auto_context_test import DeploymentCase, StoreCase, advisor, client, restricted_notes
from v3_package_helpers import ROOT, isolated_env, run_python, windows_runtime_env

CLI = ROOT / 'scripts/beyin_v3.py'
ENTRY = ROOT / 'scripts/beyin_entry.py'
from beyin_v3_memory_assessment import assess_memory

OR_KEY = 'MARKERORKEYNEVERREAL'
TS_KEY = 'MARKERTSKEYNEVERREAL'
QUERY = 'MARKERQUERY how do we deploy the quartz site'
DEPLOY = 'how do we deploy the quartz site'
MEASURED = 'typesafe/jev-1.14-20261014'
MOVED = 'typesafe/jev-1.15-20270115'
LATEST = '~typesafe/jev-latest'
# TypeSafe zero-data-retention pin (docs/v3/decisions/jev-openrouter.md).
PIN = {'only': ['typesafe/zdr'], 'zdr': True, 'allow_fallbacks': False}
SECRET = 'sk-' + 'a' * 40

def load_module(path):
    return module(path, 'provider_test_' + path.stem)

def decisions_answer(question, noul=0.9, score=1.82):
    if question['type'] == 'noul':
        return dict(type='noul', noul=noul)
    if question['type'] == 'score':
        return dict(type='score', score=score, confidence=0.73, probabilities={'0': 0.05, '1': 0.08, '2': 0.87},
                    legend={str(i): text for i, text in enumerate(question['criteria'])})
    options = list(question['criteria'])
    rest = round(0.2 / (len(options) - 1), 2)
    return dict(type='choice', choice=options[0], confidence=0.86,
                probabilities={k: 0.8 if i == 0 else rest for i, k in enumerate(options)})

class Fake:
    def __init__(self, model=MEASURED):
        self.calls, self.model = [], model
        self.reply = None

    def __call__(self, endpoint, body, key, timeout):
        self.calls.append(dict(endpoint=endpoint, body=body, key=key, timeout=timeout))
        if self.reply is not None:
            return self.reply(body)
        return dict(model=self.model, id='gen-dec-MARKERID', provider='TypeSafe',
                    answers={name: decisions_answer(q) for name, q in body['questions'].items()},
                    usage=dict(input_tokens=460, output_tokens=20, cost=1.932e-05, is_byok=False,
                               cost_details=dict(upstream_inference_cost=1.932e-05)))

def answering(answer, **fields):
    fake = Fake()
    named = dict(dict(model=MEASURED, provider='TypeSafe'), **fields)
    fake.reply = lambda body: dict(named, answers={n: answer for n in body['questions']})
    return fake

class Case(unittest.TestCase):
    KEYS = dict(OPENROUTER_API_KEY=OR_KEY)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.root / 'state'
        self.environ(**self.KEYS)

    def environ(self, **values):
        self.enterContext(patch.dict(os.environ, {**windows_runtime_env(), **values}, clear=True))

    def write(self, config):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'jev.json').write_text(json.dumps(config), encoding='utf-8')

    def saved(self):
        return json.loads((self.state / 'jev.json').read_text(encoding='utf-8'))

    def cards(self, count=2):
        return [dict(id='c%d' % i, title='Kart %d' % i, statement='MARKERCARD%d not metni.' % i,
                     scope='project:demo', domains=['note']) for i in range(count)]

    def notes(self, count=2):
        return [dict(id='k%d' % i, title='Not %d' % i, excerpt='MARKERNOTE%d kisa metin.' % i,
                     project='demo', status='active', updated_at='2026-09-20') for i in range(count)]

    def items(self, count=2):
        return [dict(id='k%d' % i, claim='Iddia %d.' % i, quotes=['alinti %d' % i], context=['Kaynak MARKERITEM%d.' % i])
                for i in range(count)]

    def memory(self, priors=1):
        return [dict(claim='Kisa notlar tercih ediliyor.', project='demo',
                     evidence=[dict(quote='kisa notlar', context='Demo icin kisa notlar kullanalim.', updated_at='2026-09-20')],
                     prior=[dict(statement=f'Eski karar {i}.', updated_at='2026-09-01') for i in range(priors)])]

    def requests(self):
        return [('retrieval', QUERY, self.cards(), None),
                ('evidence_review', QUERY, self.cards(1), ['Do the quotes support the claim?']),
                ('auto_context', QUERY, self.notes(), None), ('answer_check', '', self.items(), None),
                ('memory_assessment', '', self.memory(), None)]

    def evaluate(self, purpose='retrieval', query=QUERY, candidates=None, facets=None, transport=None, **kw):
        return client.evaluate(self.state, query, self.cards() if candidates is None else candidates, purpose=purpose,
                               facets=facets, transport=transport, **kw)

    log = StoreCase.log

    def check_unmeasured(self, request, fake, model):
        for hit in (False, True):
            result = self.evaluate(*request, transport=fake)
            self.assertFalse(result['degraded'], result['diagnostics'])
            self.assertEqual((result['cache_hit'], result['reported_model']), (hit, model))
            self.assertEqual((result['mode'], result['calibration']), ('shadow', 'unverified_for_model'))
            self.assertIn('model_unverified', result['diagnostics'])
            self.assertFalse(result['confidence_provenance']['used_for_selection'])
            self.assertEqual(self.log()[-1]['reported_model'], model)
        self.assertEqual(len(fake.calls), 1)

    def cache_text(self):
        folder = self.state / '.cache/jev'
        return ''.join(p.read_text(encoding='utf-8') for p in folder.glob('*.json')) if folder.exists() else ''

class EngineCase(DeploymentCase):
    project = 'quartz'
    KEYS = dict(OPENROUTER_API_KEY=OR_KEY)

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {**windows_runtime_env(), **self.KEYS}, clear=True))

    def auto(self, transport, query=DEPLOY):
        return self.filtered(query, transport=transport)

class CommandCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')

    def cli(self, *arguments, state=None, run=run_here, **keys):
        result = run(CLI, ['--vault', self.vault, '--state', state or self.state, 'jev', *arguments], ROOT,
                     dict(self.env, **keys))
        saved = (self.state / 'jev.json').read_bytes() if (self.state / 'jev.json').exists() else b''
        for name, value in keys.items():
            if name.endswith('_KEY'):
                self.assertNotIn(value.encode(), result.stdout + result.stderr + saved)
        return result

    def ok(self, *arguments, **keys):
        result = self.cli(*arguments, **keys)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def refused(self, *arguments, **keys):
        before = (self.state / 'jev.json').read_bytes()
        result = self.cli(*arguments, **keys)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(((self.state / 'jev.json').read_bytes(), result.stdout), (before, b''))
        return json.loads(result.stderr)

    def human(self, status, command='jev'):
        return load_module(ENTRY).human_result(status, command)

class TranslationTest(Case):
    def test_routing_preserves_every_question_and_answer(self):
        client.openrouter_routing()['only'].append('deepinfra')  # changing a copy cannot change the pin
        self.environ(OPENROUTER_API_KEY=OR_KEY, TYPESAFE_API_KEY=TS_KEY, TYPESAFE_BASE_URL='https://marker.invalid')
        for request in self.requests():
            with self.subTest(purpose=request[0]):
                native, routed = Fake(), Fake()
                client.set_mode(self.state, 'shadow', provider='typesafe', enable=['auto_context'])
                before = self.evaluate(*request, transport=native)
                client.set_mode(self.state, 'shadow', provider='openrouter')
                after = self.evaluate(*request, transport=routed)
                sent, = routed.calls
                self.assertEqual((sent['endpoint'], sent['key']), (client.OPENROUTER_ENDPOINT, OR_KEY))
                self.assertNotIn('provider', native.calls[0]['body'])
                self.assertEqual(sent['body'], dict(native.calls[0]['body'], model=MEASURED, provider=PIN))
                self.assertFalse(after['degraded'], after['diagnostics'])
                for field in ('scores', 'facet_scores', 'relations'):
                    self.assertEqual(after[field], before[field], field)
                self.assertEqual((after['reported_model'], after['calibration']), (MEASURED, 'measured'))
                self.assertEqual(after['usage'], dict(input_tokens=460, output_tokens=20, cost=1.932e-05))

    def test_two_decimal_probabilities_pass_only_when_a_rounding_could_produce_them(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        rounded = answering(dict(type='score', score=0.63, probabilities={'0': 0.4, '1': 0.56, '2': 0.03}))
        result = self.evaluate(candidates=self.cards(1), transport=rounded)
        self.assertFalse(result['degraded'], result['diagnostics'])
        self.assertEqual((result['scores'], result['quantized_probability_count']), (dict(c0=0.63), 1))
        choice = answering(dict(type='choice', choice='supports', confidence=0.9,
                                probabilities=dict(supports=0.8, contradicts=0.13, says_nothing=0.06)))
        for hit in (False, True):
            result = self.evaluate('answer_check', '', self.items(), transport=choice)
            self.assertFalse(result['degraded'], result['diagnostics'])
            self.assertEqual(result['cache_hit'], hit)
        self.assertEqual(len(choice.calls), 1)
        infeasible = answering(dict(type='score', score=1.0, probabilities={'0': 0.3, '1': 0.3, '2': 0.3}))
        result = self.evaluate(candidates=self.cards(1), facets=['other'], transport=infeasible)
        self.assertEqual(result['answer_issue'], 'probability_sum')
        self.environ(TYPESAFE_API_KEY=TS_KEY)
        client.set_mode(self.state, 'on', provider='typesafe')
        self.assertEqual(self.evaluate(candidates=self.cards(1), transport=rounded)['answer_issue'], 'probability_sum')

class ValidationTest(Case):
    def test_invalid_answers_degrade_without_cache_or_response_text(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        good = dict(type='score', score=1.82)
        unnamed = answering(good)
        unnamed.reply = lambda body, reply=unnamed.reply: {k: v for k, v in reply(body).items() if k != 'model'}
        empty = answering(good)
        empty.reply = lambda body: dict(model=MEASURED, provider='TypeSafe', answers={})
        cases = [(answering(dict(type='refusal')), 'answer_refusal'), (unnamed, 'model_mismatch'),
                 (answering(good, model='openai/gpt-5'), 'model_mismatch'),
                 (answering(good, model=MOVED), 'model_mismatch'),  # the pin answered by another version
                 (empty, 'answer_keys_mismatch'),
                 (answering(dict(type='score', score=2.5)), 'score_range_or_type'),
                 (answering(dict(type='noul', noul=0.5)), 'answer_type'),
                 (answering(dict(type='score', score=1, probabilities=[.5, .5])), 'probability_shape')]
        for index, (fake, issue) in enumerate(cases):
            with self.subTest(index=index, issue=issue):
                reply = fake.reply
                fake.reply = lambda body: dict(reply(body), private='DO NOT KEEP')
                result = self.evaluate(facets=['facet %d' % index], transport=fake)
                self.assertTrue(result['degraded'])
                self.assertEqual((result['answer_issue'], result['scores']), (issue, {}))
                self.assertNotIn('DO NOT KEEP', json.dumps(result))
        self.assertEqual(self.cache_text(), '')

        self.environ(TYPESAFE_API_KEY=TS_KEY)
        client.set_mode(self.state, 'on', provider='typesafe')
        self.assertEqual(self.evaluate(transport=answering(dict(type='refusal')))['answer_issue'], 'answer_type')

    def test_choice_and_noul_failures_degrade(self):
        client.set_mode(self.state, 'on', provider='openrouter', enable=['auto_context'])
        wrong = answering(dict(type='choice', choice='contradicts', confidence=0.86,
                               probabilities=dict(supports=0.8, contradicts=0.1, says_nothing=0.1)))
        self.assertEqual(self.evaluate('answer_check', '', self.items(), transport=wrong)['answer_issue'],
                         'choice_not_most_probable')
        outside = answering(dict(type='noul', noul=1.2))
        self.assertEqual(self.evaluate('auto_context', candidates=self.notes(), transport=outside)['answer_issue'],
                         'noul_range_or_type')

    def test_a_pinned_version_must_answer_from_that_version_and_is_not_applied_unmeasured(self):
        status = client.set_mode(self.state, 'on', provider='openrouter', laya=dict(model='typesafe/jev-1.13'))
        self.assertFalse(status['auto_context_applied'])
        self.assertEqual(status['openrouter']['measured_model'], MEASURED)
        self.assertEqual(self.saved()['openrouter'], dict(model='typesafe/jev-1.13'))
        self.assertEqual(self.evaluate(transport=Fake())['answer_issue'], 'model_mismatch')
        pinned = Fake(model='typesafe/jev-1.13-20260917')
        result = self.evaluate(transport=pinned)
        self.assertFalse(result['degraded'], result['diagnostics'])
        self.assertEqual((result['mode'], result['calibration']), ('shadow', 'unverified_for_model'))
        self.assertEqual(pinned.calls[0]['body']['model'], 'typesafe/jev-1.13')

    def test_http_errors_map_to_existing_codes_without_the_body_or_a_second_request(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        for status, code in ((400, 'http_error'), (401, 'http_unauthorized'), (402, 'http_error'),
                             (403, 'http_forbidden'), (404, 'http_error'),  # no provider meets the pin
                             (429, 'http_rate_limited'), (502, 'http_server_error')):
            with self.subTest(status=status):
                fake = Fake()

                def fail(body):
                    raise urllib.error.HTTPError(client.OPENROUTER_ENDPOINT, status, '{"error":{"message":"PRIVATE"}}', {}, None)
                fake.reply = fail
                result = self.evaluate(facets=['status %d' % status], transport=fake)
                self.assertTrue(result['degraded'])
                self.assertEqual((result['diagnostics'][-1], result['http_status']), (code, status))
                self.assertEqual([call['body']['provider'] for call in fake.calls], [PIN])
                self.assertNotIn('PRIVATE', json.dumps(result))

class ExplicitChoiceTest(Case):
    def test_an_extra_key_never_changes_the_destination(self):
        for saved in ({}, dict(mode='off'), dict(mode='off', provider='typesafe'),
                      dict(mode='on', provider='vercel'), dict(mode='on', provider='hand-written'),
                      dict(mode='shadow', timeout=2, features=['context', 'auto_context'])):
            for key in ('', TS_KEY):
                with self.subTest(config=saved, typesafe=bool(key)):
                    shutil.rmtree(self.state, ignore_errors=True)
                    if saved:
                        self.write(saved)
                    self.environ(OPENROUTER_API_KEY=OR_KEY, TYPESAFE_API_KEY=key)
                    fake = Fake(model='jev-1.13.0')
                    for mode in ('on', 'shadow', 'off'):
                        status = client.set_mode(self.state, mode)
                        self.assertEqual(self.saved().get('provider'), saved.get('provider'))
                        before = self.saved()
                        answer = self.evaluate(transport=fake)
                        if not key and mode != 'off':
                            self.assertEqual(answer['diagnostics'], ['credentials_missing'])
                        self.assertEqual(self.saved(), before)
                        self.assertNotIn(OR_KEY, json.dumps([answer, status, before, self.log(), fake.calls]))
                        self.assertNotIn('reported_provider', self.cache_text())
                    self.assertEqual(len(fake.calls), 2 if key else 0)
                    for call in fake.calls:
                        self.assertEqual((call['endpoint'], call['key']), ('https://api.typesafe.ai/v1/systemone', TS_KEY))
                        self.assertNotIn('provider', call['body'])
                    if saved.get('provider') == 'hand-written':
                        self.assertNotIn('hand-written', json.dumps(self.log()))

    def test_an_env_file_openrouter_key_changes_nothing_either(self):
        self.environ()
        keyfile = self.root / 'jev.env'
        keyfile.write_text('export OPENROUTER_API_KEY="%s"\n' % OR_KEY, encoding='utf-8')
        self.write(dict(mode='off', env_file=str(keyfile)))
        status = client.set_mode(self.state, 'on')
        self.assertEqual((status['provider'], status['key_present']), ('typesafe', False))
        self.assertEqual(self.saved(), dict(mode='on', env_file=str(keyfile)))
        fake = Fake()
        self.assertEqual(self.evaluate(transport=fake)['diagnostics'], ['credentials_missing'])
        self.assertFalse(fake.calls)
        client.set_mode(self.state, 'on', provider='openrouter')
        self.assertTrue(client.status(self.state)['key_present'])
        self.assertFalse(self.evaluate(transport=fake)['degraded'])
        self.assertEqual(fake.calls[0]['key'], OR_KEY)

class CalibrationTest(Case):
    def test_an_answer_from_another_model_is_read_as_shadow_in_every_purpose(self):
        self.assertEqual(client.thresholds('openrouter', MEASURED)['confidence'], 0.8)
        client.set_mode(self.state, 'on', provider='openrouter', enable=['auto_context'], laya=dict(model='~typesafe/jev-latest'))
        for purpose, query, candidates, facets in self.requests():
            with self.subTest(purpose=purpose):
                fake = Fake(MOVED)
                self.check_unmeasured((purpose, query, candidates, facets), fake, MOVED)
                self.assertEqual(fake.calls[0]['body']['provider'], PIN)
                measured = self.evaluate(purpose, query, candidates, facets, transport=Fake(), source_versions={'v': purpose})
                self.assertEqual((measured['mode'], measured['calibration']), ('on', 'measured'))
        row = [r for r in self.log() if r.get('reported_model') == MOVED][-1]
        self.assertEqual(row['mode'], 'shadow')

class CacheAndLogTest(Case):
    def test_providers_and_models_never_share_cache(self):
        self.environ(OPENROUTER_API_KEY=OR_KEY, TYPESAFE_API_KEY=TS_KEY)
        for provider, version, reported, hits in [
            ('typesafe', None, 'jev-1.13.0', [False]), ('openrouter', None, MEASURED, [False, True]),
            ('openrouter', 'typesafe/jev-1.13', 'typesafe/jev-1.13-20260917', [False]),
            ('typesafe', None, 'jev-1.13.0', [False]),
        ]:
            client.set_mode(self.state, 'on', provider=provider, laya=dict(model=version) if version else None)
            fake = Fake(reported)
            self.assertEqual([self.evaluate(transport=fake)['cache_hit'] for _ in hits], hits)
            self.assertEqual(len(fake.calls), 1)
        rows = self.log()
        self.assertEqual([(r['provider'], r['cost'], r['reported_model'], r['reported_provider']) for r in rows[1:3]],
                         [('openrouter', 1.932e-05, MEASURED, 'TypeSafe'), ('openrouter', None, MEASURED, 'TypeSafe')])
        raw = self.cache_text() + (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8')
        for marker in (OR_KEY, TS_KEY, 'MARKERQUERY', 'MARKERCARD', 'gen-dec-MARKERID', 'typesafe/zdr', 'Unrelated or unsupported'):
            self.assertNotIn(marker, raw)
        client.log_event(self.state, dict(purpose='retrieval', reported_model='bad model; text', provider='Not Valid',
                                          reported_provider='TypeSafe; ' + 'x' * 80))
        self.assertEqual(set(self.log()[-1]), {'purpose', 'at'})

    def test_kill_switch_stops_openrouter_calls(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        fake = Fake()
        with patch.dict(os.environ, {'BEYIN_JEV_DISABLE': '1'}):
            self.assertEqual(self.evaluate(transport=fake)['mode'], 'off')
            self.assertIs(client.status(self.state)['kill_switch'], True)
        (self.state / 'jev.disabled').write_text('', encoding='utf-8')
        self.assertEqual(self.evaluate(transport=fake)['mode'], 'off')
        self.assertEqual((client.status(self.state)['mode'], client.status(self.state)['saved_mode']), ('off', 'on'))
        self.assertFalse(fake.calls)

class ProviderPinTest(Case):
    def test_an_answer_from_another_or_no_provider_is_discarded(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        for index, (provider, logged) in enumerate((('DeepInfra', 'DeepInfra'), ('typesafe', 'typesafe'), (None, None),
                                                    (7, None), ('TypeSafe; ' + 'x' * 80, None))):
            with self.subTest(provider=provider):
                fake = Fake()
                fake.reply = lambda body: {k: v for k, v in dict(Fake()(None, body, None, None), provider=provider).items()
                                           if v is not None}
                result = self.evaluate(facets=['facet %d' % index], transport=fake)
                self.assertTrue(result['degraded'])
                self.assertEqual((result['answer_issue'], result['scores'], result['reported_provider']),
                                 ('provider_mismatch', {}, logged))
                row = self.log()[-1]
                self.assertEqual((row['degraded'], row['code'], row['reported_provider']), (True, 'answers_invalid', logged))
        self.assertEqual(self.cache_text(), '')

    def test_the_cache_reuses_only_answers_recorded_as_from_typesafe(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        fake = Fake()
        first, second = (self.evaluate(transport=fake) for _ in range(2))
        self.assertEqual((first['reported_provider'], second['reported_provider'], second['cache_hit'], len(fake.calls)),
                         ('TypeSafe', 'TypeSafe', True, 1))
        [entry] = (self.state / '.cache/jev').glob('*.json')
        stored = json.loads(entry.read_text(encoding='utf-8'))
        self.assertEqual(stored['reported_provider'], 'TypeSafe')
        # An entry without the provider (written before the pin) or from another one is asked again.
        for changed in ({k: v for k, v in stored.items() if k != 'reported_provider'}, dict(stored, reported_provider='DeepInfra')):
            with self.subTest(reported_provider=changed.get('reported_provider')):
                entry.write_text(json.dumps(changed), encoding='utf-8')
                again = self.evaluate(transport=fake)
                self.assertFalse(again['cache_hit'])
                self.assertFalse(again['degraded'], again['diagnostics'])
                self.assertIn('cache_provider_unverified', again['diagnostics'])
                self.assertEqual(again['reported_provider'], 'TypeSafe')
        self.assertEqual(len(fake.calls), 3)
        # The pin is part of the cache key: a request without it never meets these answers.
        with patch.object(client, 'openrouter_routing', lambda: {}):
            self.assertNotEqual(self.evaluate(transport=Fake())['request_hash'], first['request_hash'])

class RollbackTest(Case):
    # The top-level keys every released _supplied accepted before the openrouter block existed.
    PREVIOUS = set(client.DEFAULTS) | {'env_file', 'laya'}

    def test_switching_back_keeps_the_block_and_restores_jev(self):
        self.environ(OPENROUTER_API_KEY=OR_KEY, TYPESAFE_API_KEY=TS_KEY)
        client.set_mode(self.state, 'on', provider='openrouter', laya=dict(model='typesafe/jev-1.13'))
        self.assertTrue(set(self.saved()) - self.PREVIOUS)
        self.assertNotIn('model', self.saved())
        switched = client.set_mode(self.state, 'on', provider='typesafe')
        self.assertEqual(self.saved()['openrouter'], dict(model='typesafe/jev-1.13'))
        config = client.load_config(self.state)
        self.assertEqual((config['base_url'], config['model']), ('https://api.typesafe.ai', 'jev-1.13.0'))
        self.assertNotIn('openrouter', switched)
        self.assertEqual(client.set_mode(self.state, 'on', provider='openrouter')['openrouter']['model'], 'typesafe/jev-1.13')

    def test_bad_blocks_turn_the_advisor_off_before_any_call(self):
        fake = Fake()
        for block in (dict(model='openai/gpt-5'), dict(model='jev-1.13.0'), dict(model='~typesafe/jev-latest', base_url='https://x'),
                      dict(model=''), [], 'x', dict(model=MEASURED, provider={}), dict(model=MEASURED, zdr=False),
                      dict(model=MEASURED, only=['typesafe'])):
            with self.subTest(block=block):
                self.write(dict(mode='on', provider='openrouter', openrouter=block))
                self.assertFalse(client.inspect_config(self.state)['valid'])
                self.assertEqual(self.evaluate(transport=fake)['diagnostics'], ['config_invalid'])
        self.write(dict(mode='on', provider='openrouter'))  # hand-written, no block: the measured pin
        self.assertEqual(client.load_config(self.state)['model'], MEASURED)
        self.assertFalse(fake.calls)

class EngineTest(EngineCase):
    def scored(self, values, model=MEASURED, retrieval=None):
        def reply(body):
            notes = body['state'].get('notes', {})
            answers = {name: decisions_answer(question, noul=values.get(notes.get(name, {}).get('title'), 0.9),
                                               score=1.82 if retrieval is None else retrieval)
                       for name, question in body['questions'].items()}
            return dict(model=model, provider='TypeSafe', answers=answers)
        fake = Fake()
        fake.reply = reply
        return fake

    def checks(self, transport):
        note = self.deploy
        ref = dict(record_id=note['id'], source_sha256=note['source_sha256'], quote=note['text'][:20])
        claim = 'Quartz deploys by pushing to main.'
        proposal = dict(status='proposed', project='quartz', claim=claim, prior_record_ids=[], evidence=[ref])
        opts = dict(project='quartz', transport=transport)
        return (advisor.verify_answer(self.store, [dict(text=claim, citations=[ref])], **opts),
                assess_memory(self.store, proposal, **opts))

    def advise(self, transport, query='quartz deploy steps'):
        return advisor.advise_context(self.store, query, project='quartz', transport=transport)

    def test_auto_context_applies_only_answers_from_the_measured_model(self):
        client.set_mode(self.state, 'on', provider='openrouter', enable=['auto_context'], laya=dict(model=LATEST))
        self.assertEqual(sorted(self.ids(self.local())), ['deploy', 'pricing'])
        values = dict(pricing=0.05, deploy=0.95, rollback=0.9)
        fake = self.scored(values)
        self.assertEqual(sorted(self.ids(self.auto(fake))), ['deploy', 'rollback'])
        self.assertEqual(fake.calls[0]['endpoint'], client.OPENROUTER_ENDPOINT)
        row = [r for r in self.log() if r.get('event') == 'auto_context'][-1]
        self.assertEqual((row['outcome'], row['dropped'], row['rescued']), ('scored', 1, 1))
        moved = self.scored(values, model=MOVED)
        self.assertEqual(self.auto(moved, DEPLOY + ' again'), self.local(DEPLOY + ' again'))
        self.assertEqual(len(moved.calls), 1)
        row = [r for r in self.log() if r.get('event') == 'auto_context'][-1]
        self.assertEqual((row['outcome'], row['mode']), ('scored_unverified', 'on'))

    def test_manual_context_answer_and_memory_apply_the_measured_model(self):
        for model in (MEASURED, LATEST):  # the alias counts by the model that answered
            with self.subTest(model=model):
                client.set_mode(self.state, 'on', provider='openrouter', laya=dict(model=model))
                fake = self.scored({})
                advised = self.advise(fake)
                self.assertEqual((advised['jev']['mode'], advised['jev']['degraded']), ('on', False))
                self.assertTrue(advised['records'])
                verdict, memory = self.checks(fake)
                self.assertEqual((verdict['claims'][0]['verdict'], verdict['claims'][0]['confidence']), ('supported', 0.86))
                self.assertNotIn('calibration', verdict)
                self.assertFalse(memory['memory_written'])
                self.assertEqual((memory['route'], memory['jev']['reported_model']),
                                 ('candidate_for_agent_review', MEASURED))
                self.assertEqual(memory['jev']['relations']['support']['choice'], 'supports')
                self.assertNotIn('shadow_not_applied', memory['diagnostics'])
                self.assertEqual({(c['endpoint'], c['key']) for c in fake.calls},
                                 {(client.OPENROUTER_ENDPOINT, OR_KEY)})

    def test_manual_context_answer_and_memory_never_apply_another_model(self):
        client.set_mode(self.state, 'on', provider='openrouter', laya=dict(model=LATEST))
        local = self.store.retrieve('quartz deploy steps', project='quartz', audience='internal', statuses=None,
                                    limit=5, budget_chars=8000)
        moved = self.scored({}, model=MOVED, retrieval=0.0)
        advised = self.advise(moved)
        self.assertEqual((advised['jev']['mode'], advised['jev']['calibration']), ('shadow', 'unverified_for_model'))
        self.assertEqual(self.ids(advised), self.ids(local))
        verdict, memory = self.checks(moved)
        self.assertEqual((verdict['claims'][0]['verdict'], verdict['claims'][0]['diagnostics']), ('uncertain', ['semantic_shadow']))
        self.assertEqual(verdict['calibration'], 'unverified_for_model')
        self.assertEqual((memory['route'], memory['diagnostics'], memory['calibration']),
                         ('local_source_review', ['shadow_not_applied'], 'unverified_for_model'))
        # One package from another model keeps the whole pool unapplied.
        client.set_mode(self.state, 'on', provider='openrouter', laya=dict(model=LATEST))
        models = iter([MEASURED, MOVED])
        mixed = self.scored({}, retrieval=0.0)
        mixed.reply = lambda body, reply=mixed.reply: dict(reply(body), model=next(models))
        with patch.object(client, 'packages', lambda vault, query, cards, **kw: [cards[:1], cards[1:]]):
            advised = self.advise(mixed)
        self.assertEqual(len(mixed.calls), 2)
        self.assertEqual((advised['jev']['mode'], advised['jev']['calibration'], advised['jev']['degraded']),
                         ('shadow', 'unverified_for_model', False))
        self.assertEqual(self.ids(advised), self.ids(local))

    def test_private_local_only_daily_and_secrets_never_reach_openrouter(self):
        markers = restricted_notes(self)
        client.set_mode(self.state, 'shadow', provider='openrouter', enable=['auto_context'])
        fake = self.scored({})
        self.auto(fake)
        automatic = len(fake.calls)
        self.assertGreaterEqual(automatic, 1)
        self.advise(fake, DEPLOY)
        self.assertGreater(len(fake.calls), automatic)
        sent = len(fake.calls)
        raw = json.dumps([c['body'] for c in fake.calls], ensure_ascii=False)
        for marker in markers:
            self.assertNotIn(marker, raw)
        self.auto(fake, DEPLOY + ' ' + SECRET)
        self.assertEqual(len(fake.calls), sent)

class CommandTest(CommandCase, Case):
    def test_saved_provider_stays_when_its_key_disappears(self):
        first = self.ok('on', '--provider', 'openrouter', run=run_python, OPENROUTER_API_KEY=OR_KEY)
        for part in (client.OPENROUTER_ENDPOINT, '--provider openrouter', MEASURED):
            self.assertIn(part, first['provider_notice'])
        status = self.ok('status', OPENROUTER_API_KEY=OR_KEY)
        self.assertIn('OPENROUTER_API_KEY', self.human(status))
        self.assertIn('openrouter', self.human({'status': 'never_seen', 'jev': status}, 'doctor'))
        self.assertEqual(self.saved(), dict(mode='on', provider='openrouter', openrouter=dict(model=MEASURED)))
        self.ok('off', TYPESAFE_API_KEY=TS_KEY)
        missing = self.ok('on', TYPESAFE_API_KEY=TS_KEY)
        self.environ(TYPESAFE_API_KEY=TS_KEY)
        fake = Fake()
        self.assertEqual(self.evaluate(transport=fake)['diagnostics'], ['credentials_missing'])
        self.assertFalse(fake.calls)
        self.assertEqual(self.log()[-1]['code'], 'credentials_missing')
        self.assertEqual((missing['provider'], missing['key_present']), ('openrouter', False))
        self.assertIn('OPENROUTER_API_KEY', missing['warning'])
        self.assertIn('OPENROUTER_API_KEY yok', self.human(missing))
        alias = self.ok('on', '--model', LATEST, OPENROUTER_API_KEY=OR_KEY)
        self.assertEqual(alias['calibration'], 'checked_per_answer')
        self.assertIn('başka bir sürüme geçebilir', self.human(alias))

    def test_model_pin_and_option_errors(self):
        pinned = self.ok('on', '--provider', 'openrouter', '--model', 'typesafe/jev-1.13', OPENROUTER_API_KEY=OR_KEY)
        self.assertEqual(pinned['openrouter']['model'], 'typesafe/jev-1.13')
        self.assertEqual(pinned['calibration'], 'jev_thresholds_unverified_for_openrouter')
        foreign = self.refused('on', '--model', 'english', OPENROUTER_API_KEY=OR_KEY)
        self.assertIn('openrouter_model_invalid', foreign['message'])
        self.assertIn(MEASURED, foreign['hint'])
        for arguments in (('--base-url', 'http://127.0.0.1:8765'),
                          ('--provider', 'typesafe', '--model', 'typesafe/jev-1.13')):
            with self.subTest(arguments=arguments):
                self.assertIn('laya_option_requires_laya_provider',
                              self.refused('on', *arguments, OPENROUTER_API_KEY=OR_KEY)['message'])

if __name__ == '__main__':
    unittest.main()
