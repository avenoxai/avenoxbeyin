"""Jev through OpenRouter's Decisions API: explicit opt-in, translation, per-model calibration, rollback.

Offline: every transport is a fake that answers in the Decisions API shape seen live on
2026-12-02 and 2026-12-03 (two-decimal probabilities, `legend`, `id`, `provider`, `usage.cost`,
and the answering model in `model`). These tests say nothing about model quality;
docs/v3/JEV.md (OpenRouter) has the live calibration.
"""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from v3_package_helpers import ROOT, isolated_env, run_python, unhurried_advisor, windows_runtime_env

SCRIPTS = ROOT / 'template/.claude/scripts'
CLI = ROOT / 'scripts/beyin_v3.py'
ENTRY = ROOT / 'scripts/beyin_entry.py'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client
from beyin_v3_memory_assessment import assess_memory

OR_KEY = 'MARKERORKEYNEVERREAL'
TS_KEY = 'MARKERTSKEYNEVERREAL'
QUERY = 'MARKERQUERY how do we deploy the quartz site'
MEASURED = 'typesafe/jev-1.14-20261014'
# What the alias would report after TypeSafe ships a newer Jev: never measured here.
MOVED = 'typesafe/jev-1.15-20270115'
# The routing object every OpenRouter request carries: OpenRouter's zero-data-retention TypeSafe
# endpoint, enforced live on 2026-12-03 (docs/v3/decisions/jev-openrouter.md).
PIN = {'only': ['typesafe/zdr'], 'zdr': True, 'allow_fallbacks': False}
SECRET = 'sk-' + 'a' * 40
# The keys `jev status` reported for a TypeSafe or Vercel setting before OpenRouter existed.
MAIN_STATUS_KEYS = {'mode', 'saved_mode', 'config_valid', 'configured', 'kill_switch', 'kill_switch_source', 'features', 'key_present',
                    'key_checked', 'automatic_model_calls', 'last_24h', 'provider'}
MAIN_RESULT_KEYS = {'mode', 'scores', 'facet_scores', 'relations', 'diagnostics', 'degraded', 'cache_hit', 'usage',
                    'latency_ms', 'request_hash', 'reported_model', 'network_requests', 'http_requests',
                    'confidence_provenance', 'purpose', 'quantized_probability_count'}
MAIN_LOG_KEYS = {'purpose', 'mode', 'provider', 'cache_hit', 'degraded', 'code', 'latency_ms', 'input_tokens',
                 'network_requests', 'http_requests', 'at'}


def decisions_answer(question, noul=0.9, score=1.82):
    """One answer as the Decisions API returns it, for any engine question."""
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
    """Records every call; answers like the Decisions API unless a test overrides `reply`."""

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


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / 'state'
        self.environ(OPENROUTER_API_KEY=OR_KEY)

    def environ(self, **values):
        patcher = patch.dict(os.environ, {**windows_runtime_env(), **values}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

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

    def memory(self):
        return [dict(claim='Kisa notlar tercih ediliyor.', project='demo',
                     evidence=[dict(quote='kisa notlar', context='Demo icin kisa notlar kullanalim.', updated_at='2026-09-20')],
                     prior=[dict(statement='Eski karar.', updated_at='2026-09-01')])]

    def requests(self):
        """(purpose, query, candidates, facets) for every purpose the client accepts."""
        return [('retrieval', QUERY, self.cards(), None), ('memory_review', QUERY, self.cards(), ['Requested relationship']),
                ('evidence_review', QUERY, self.cards(1), ['Do the quotes support the claim?']),
                ('auto_context', QUERY, self.notes(), None), ('answer_check', '', self.items(), None),
                ('memory_assessment', '', self.memory(), None)]

    def evaluate(self, purpose='retrieval', query=QUERY, candidates=None, facets=None, transport=None, **kw):
        return client.evaluate(self.state, query, self.cards() if candidates is None else candidates, purpose=purpose,
                               facets=facets, transport=transport, **kw)

    def log(self):
        path = self.state / 'jev-calls.jsonl'
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []

    def cache_text(self):
        folder = self.state / '.cache/jev'
        return ''.join(p.read_text(encoding='utf-8') for p in folder.glob('*.json')) if folder.exists() else ''


class TranslationTest(Case):
    def test_every_purpose_sends_the_typesafe_body_with_only_the_model_changed(self):
        self.environ(OPENROUTER_API_KEY=OR_KEY, TYPESAFE_API_KEY=TS_KEY, TYPESAFE_BASE_URL='https://marker.invalid')
        for purpose, query, candidates, facets in self.requests():
            with self.subTest(purpose=purpose):
                native, routed = Fake(), Fake()
                client.set_mode(self.state, 'shadow', provider='typesafe', enable=['auto_context'])
                before = self.evaluate(purpose, query, candidates, facets, transport=native)
                client.set_mode(self.state, 'shadow', provider='openrouter')
                after = self.evaluate(purpose, query, candidates, facets, transport=routed)
                self.assertFalse(after['degraded'], after['diagnostics'])
                sent = routed.calls[0]
                self.assertEqual((sent['endpoint'], sent['key']), (client.OPENROUTER_ENDPOINT, OR_KEY))
                # The default is the measured pin, accepted by OpenRouter as a request model.
                self.assertEqual(sent['body']['model'], MEASURED)
                self.assertEqual(native.calls[0]['body']['model'], 'jev-1.13.0')
                # Only the model differs, plus OpenRouter's endpoint pin; TypeSafe never gets one.
                self.assertEqual(sent['body']['provider'], PIN)
                self.assertNotIn('provider', native.calls[0]['body'])
                self.assertEqual(dict({k: v for k, v in sent['body'].items() if k != 'provider'}, model=None),
                                 dict(native.calls[0]['body'], model=None))
                # Translated back into exactly the structures the TypeSafe path produced.
                for field in ('scores', 'facet_scores', 'relations'):
                    self.assertEqual(after[field], before[field], field)
                self.assertEqual((after['reported_model'], after['calibration']), (MEASURED, 'measured'))
                self.assertEqual(after['usage'], dict(input_tokens=460, output_tokens=20, cost=1.932e-05))

    def test_answers_map_back_to_scores_nouls_and_choices(self):
        client.set_mode(self.state, 'on', provider='openrouter', enable=['auto_context'])
        auto = self.evaluate('auto_context', candidates=self.notes(), transport=Fake())
        self.assertEqual(auto['scores'], dict(topical=0.9, k0=0.9, k1=0.9))
        retrieval = self.evaluate(facets=['A', 'B'], transport=Fake())
        self.assertEqual(retrieval['facet_scores'], {0: dict(c0=1.82, c1=1.82), 1: dict(c0=1.82, c1=1.82)})
        self.assertEqual(retrieval['scores'], dict(c0=1.82, c1=1.82))
        answer = self.evaluate('answer_check', '', self.items(), transport=Fake())
        self.assertEqual(answer['relations']['k1'], dict(choice='supports', confidence=0.86,
                                                         probabilities=dict(supports=0.8, contradicts=0.1, says_nothing=0.1)))
        self.assertTrue(answer['confidence_provenance']['used_for_selection'])
        self.assertEqual(answer['mode'], 'on')

    def test_two_decimal_probabilities_pass_only_when_a_rounding_could_produce_them(self):
        def rounded(body):
            return dict(model=MEASURED, provider='TypeSafe', answers={n: dict(type='score', score=0.63, probabilities={'0': 0.4, '1': 0.56, '2': 0.03})
                                                 for n in body['questions']})
        client.set_mode(self.state, 'on', provider='openrouter')
        fake = Fake(); fake.reply = rounded
        result = self.evaluate(candidates=self.cards(1), transport=fake)
        self.assertFalse(result['degraded'], result['diagnostics'])
        self.assertEqual((result['scores'], result['quantized_probability_count']), (dict(c0=0.63), 1))
        def infeasible(body):
            return dict(model=MEASURED, answers={n: dict(type='score', score=1.0, probabilities={'0': 0.3, '1': 0.3, '2': 0.3})
                                                 for n in body['questions']})
        fake.reply = infeasible
        self.assertEqual(self.evaluate(candidates=self.cards(1), facets=['other'], transport=fake)['answer_issue'], 'probability_sum')
        # Direct TypeSafe keeps its strict sum.
        self.environ(TYPESAFE_API_KEY=TS_KEY)
        client.set_mode(self.state, 'on', provider='typesafe')
        fake.reply = rounded
        self.assertEqual(self.evaluate(candidates=self.cards(1), transport=fake)['answer_issue'], 'probability_sum')

    def test_a_cached_rounded_choice_is_reused_without_a_second_call(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        def rounded(body):
            return dict(model=MEASURED, provider='TypeSafe', answers={n: dict(type='choice', choice='supports', confidence=0.9,
                                                         probabilities=dict(supports=0.8, contradicts=0.13, says_nothing=0.06))
                                                 for n in body['questions']})
        fake = Fake(); fake.reply = rounded
        first = self.evaluate('answer_check', '', self.items(), transport=fake)
        self.assertFalse(first['degraded'], first['diagnostics'])
        second = self.evaluate('answer_check', '', self.items(), transport=fake)
        self.assertTrue(second['cache_hit'], second['diagnostics'])
        self.assertEqual((second['relations'], len(fake.calls)), (first['relations'], 1))
        self.assertEqual((second['mode'], second['calibration']), ('on', 'measured'))


class ValidationTest(Case):
    def test_invalid_answers_degrade_without_cache_or_response_text(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        ok = lambda body: Fake()(None, body, None, None)
        cases = [
            (lambda b: dict(ok(b), answers={n: dict(type='refusal') for n in b['questions']}), 'answer_refusal'),
            (lambda b: {k: v for k, v in ok(b).items() if k != 'model'}, 'model_mismatch'),
            (lambda b: dict(ok(b), model='openai/gpt-5'), 'model_mismatch'),
            (lambda b: dict(ok(b), model=MOVED), 'model_mismatch'),  # the pin answered by another version
            (lambda b: dict(ok(b), answers={}), 'answer_keys_mismatch'),
            (lambda b: dict(ok(b), answers={n: dict(type='score', score=2.5) for n in b['questions']}), 'score_range_or_type'),
            (lambda b: dict(ok(b), answers={n: dict(type='noul', noul=0.5) for n in b['questions']}), 'answer_type'),
            (lambda b: dict(ok(b), answers={n: dict(type='score', score=1, probabilities=[.5, .5]) for n in b['questions']}),
             'probability_shape')]
        for index, (reply, issue) in enumerate(cases):
            with self.subTest(issue=issue):
                fake = Fake(); fake.reply = lambda body: dict(reply(body), private='DO NOT KEEP')
                result = self.evaluate(facets=['facet %d' % index], transport=fake)
                self.assertTrue(result['degraded'])
                self.assertEqual((result['answer_issue'], result['scores']), (issue, {}))
                self.assertNotIn('DO NOT KEEP', json.dumps(result))
        self.assertEqual(self.cache_text(), '')

    def test_a_refusal_keeps_its_main_diagnostic_on_typesafe(self):
        # The refusal code is OpenRouter's; a TypeSafe answer of that shape reads as before.
        self.environ(TYPESAFE_API_KEY=TS_KEY)
        client.set_mode(self.state, 'on', provider='typesafe')
        fake = Fake(); fake.reply = lambda body: dict(answers={n: dict(type='refusal') for n in body['questions']})
        self.assertEqual(self.evaluate(transport=fake)['answer_issue'], 'answer_type')

    def test_choice_and_noul_failures_degrade(self):
        client.set_mode(self.state, 'on', provider='openrouter', enable=['auto_context'])
        def wrong_choice(body):
            reply = Fake()(None, body, None, None)
            for answer in reply['answers'].values():
                answer['choice'] = 'contradicts'
            return reply
        fake = Fake(); fake.reply = wrong_choice
        self.assertEqual(self.evaluate('answer_check', '', self.items(), transport=fake)['answer_issue'], 'choice_not_most_probable')
        fake.reply = lambda body: dict(model=MEASURED, answers={n: dict(type='noul', noul=1.2) for n in body['questions']})
        self.assertEqual(self.evaluate('auto_context', candidates=self.notes(), transport=fake)['answer_issue'], 'noul_range_or_type')

    def test_a_pinned_version_must_answer_from_that_version(self):
        client.set_mode(self.state, 'on', provider='openrouter', laya=dict(model='typesafe/jev-1.13'))
        self.assertEqual(self.saved()['openrouter'], dict(model='typesafe/jev-1.13'))
        latest = self.evaluate(transport=Fake())
        self.assertEqual(latest['answer_issue'], 'model_mismatch')
        pinned = Fake(model='typesafe/jev-1.13-20260917')
        result = self.evaluate(transport=pinned)
        self.assertFalse(result['degraded'], result['diagnostics'])
        self.assertEqual(pinned.calls[0]['body']['model'], 'typesafe/jev-1.13')

    def test_http_errors_map_to_existing_codes_without_the_body(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        for status, code in ((400, 'http_error'), (401, 'http_unauthorized'), (402, 'http_error'),
                             (403, 'http_forbidden'), (429, 'http_rate_limited'), (502, 'http_server_error')):
            with self.subTest(status=status):
                def fail(*args):
                    raise urllib.error.HTTPError(client.OPENROUTER_ENDPOINT, status, '{"error":{"message":"PRIVATE"}}', {}, None)
                result = self.evaluate(facets=['status %d' % status], transport=fail)
                self.assertEqual((result['diagnostics'][-1], result['http_status']), (code, status))
                self.assertNotIn('PRIVATE', json.dumps(result))


class ExplicitChoiceTest(Case):
    """OPENROUTER_API_KEY is never consent: without `--provider openrouter` saved, nothing changes."""
    KEYS = dict(none={}, typesafe=dict(TYPESAFE_API_KEY=TS_KEY), openrouter=dict(OPENROUTER_API_KEY=OR_KEY),
                both=dict(TYPESAFE_API_KEY=TS_KEY, OPENROUTER_API_KEY=OR_KEY), empty=dict(TYPESAFE_API_KEY='', OPENROUTER_API_KEY=''))
    # Settings a user can have before choosing OpenRouter, including files from before it existed.
    SAVED = [None, dict(mode='off'), dict(mode='off', provider='typesafe'), dict(mode='off', provider='vercel'),
             dict(mode='off', provider='hand-written'), dict(mode='shadow', timeout=2, features=['context', 'auto_context'])]
    COMMANDS = [dict(mode='on'), dict(mode='shadow'), dict(mode='on', enable=['auto_context']), dict(enable=['auto_context']),
                dict(mode='off')]

    def run_all(self, keys, saved, command):
        """jev.json, status and the request/result of one call, for one key set."""
        self.environ(**keys)
        shutil.rmtree(self.state, ignore_errors=True)  # no cache, log or file from the other run
        if saved is not None: self.write(saved)
        status = client.set_mode(self.state, **command)
        fake = Fake(model='jev-1.13.0')
        result = self.evaluate(transport=fake)
        for call in fake.calls: call.pop('timeout')  # what is left of the deadline
        # Timing, and the hash that carries jev.json's file generation (inode, mtime) to keep caches apart.
        result.pop('latency_ms'); result.pop('request_hash')
        log = [{k: v for k, v in row.items() if k not in ('at', 'latency_ms')} for row in self.log()]
        return dict(saved=self.saved(), status=status, result=result, calls=fake.calls, log=log)

    def test_an_openrouter_key_changes_nothing_without_an_explicit_choice(self):
        for name, keys in self.KEYS.items():
            for saved in self.SAVED:
                for command in self.COMMANDS:
                    with self.subTest(keys=name, saved=saved, command=command):
                        without = {k: v for k, v in keys.items() if k != 'OPENROUTER_API_KEY'}
                        seen, expected = self.run_all(keys, saved, command), self.run_all(without, saved, command)
                        # Same file, same status, same request, same result and log, key or no key.
                        self.assertEqual(seen, expected)
                        self.assertNotIn('openrouter', json.dumps(seen['saved']))
                        self.assertEqual(seen['saved'].get('provider'), (saved or {}).get('provider'))
                        if seen['status']['configured'] and seen['status'].get('provider'):
                            self.assertEqual(set(seen['status']), MAIN_STATUS_KEYS)
                        self.assertLessEqual(set(seen['result']) - {'answer_issue'}, MAIN_RESULT_KEYS)
                        for row in seen['log']:
                            self.assertLessEqual(set(row) | {'at'}, MAIN_LOG_KEYS)
                        for call in seen['calls']:
                            self.assertEqual((call['endpoint'], call['key']), ('https://api.typesafe.ai/v1/systemone', TS_KEY))
                        if seen['result']['mode'] != 'off' and not keys.get('TYPESAFE_API_KEY'):
                            self.assertEqual(seen['result']['diagnostics'], ['credentials_missing'])
                            self.assertFalse(seen['calls'])
                        self.assertNotIn(OR_KEY, json.dumps(seen))

    def test_an_env_file_openrouter_key_changes_nothing_either(self):
        self.environ()
        keyfile = self.root / 'jev.env'
        keyfile.write_text('export OPENROUTER_API_KEY="%s"\n' % OR_KEY, encoding='utf-8')
        self.write(dict(mode='off', env_file=str(keyfile)))
        status = client.set_mode(self.state, 'on')
        self.assertEqual((status['provider'], status['key_present']), ('typesafe', False))
        self.assertEqual(set(status), MAIN_STATUS_KEYS)
        self.assertEqual(self.saved(), dict(mode='on', env_file=str(keyfile)))
        fake = Fake()
        self.assertEqual(self.evaluate(transport=fake)['diagnostics'], ['credentials_missing'])
        self.assertFalse(fake.calls)
        self.assertNotIn('OPENROUTER_API_KEY', client._environment(client.load_config(self.state)))
        # Once chosen, the same file supplies the OpenRouter key.
        client.set_mode(self.state, 'on', provider='openrouter')
        self.assertTrue(client.status(self.state)['key_present'])
        self.assertFalse(self.evaluate(transport=fake)['degraded'])
        self.assertEqual(fake.calls[0]['key'], OR_KEY)

    def test_only_an_explicit_choice_saves_openrouter_and_it_then_stays(self):
        status = client.set_mode(self.state, 'shadow', provider='openrouter')
        self.assertEqual(self.saved(), dict(mode='shadow', provider='openrouter', openrouter=dict(model=MEASURED)))
        self.assertEqual((status['provider'], status['key_variable'], status['key_present']), ('openrouter', 'OPENROUTER_API_KEY', True))
        self.assertNotIn('provider_choice', status)
        # Later commands without --provider keep the saved choice.
        client.set_mode(self.state, 'on', enable=['auto_context'])
        self.assertEqual(self.saved()['provider'], 'openrouter')
        client.set_mode(self.state, 'off')
        self.assertEqual(self.saved()['provider'], 'openrouter')


class CompatibilityTest(Case):
    """Files written before OpenRouter existed behave exactly as before, whatever keys exist now."""
    FILES = [dict(mode='on'), dict(mode='shadow', provider='typesafe'), dict(mode='on', provider='vercel'),
             dict(mode='on', provider='hand-written'), dict(mode='on', timeout=2, features=['context', 'auto_context'])]

    def test_existing_files_still_mean_typesafe_and_never_switch_per_call(self):
        for config in self.FILES:
            with self.subTest(config=config):
                self.write(config)
                self.environ(OPENROUTER_API_KEY=OR_KEY)
                self.assertEqual(client.load_config(self.state), dict(client.DEFAULTS, **config))
                status = client.status(self.state)
                self.assertEqual((status['provider'], status['key_present']), (config.get('provider', 'typesafe'), False))
                self.assertEqual(set(status), MAIN_STATUS_KEYS)
                fake = Fake()
                result = self.evaluate(transport=fake)
                self.assertEqual(result['diagnostics'], ['credentials_missing'])
                self.assertLessEqual(set(result), MAIN_RESULT_KEYS)
                self.assertFalse(fake.calls)
                self.environ(TYPESAFE_API_KEY=TS_KEY, OPENROUTER_API_KEY=OR_KEY)
                fake = Fake(model='jev-1.13.0')
                result = self.evaluate(facets=['x'], transport=fake)
                self.assertFalse(result['degraded'])
                self.assertNotIn('calibration', result)
                self.assertNotIn('cost', result['usage'])
                self.assertEqual((fake.calls[0]['endpoint'], fake.calls[0]['key'], fake.calls[0]['body']['model']),
                                 ('https://api.typesafe.ai/v1/systemone', TS_KEY, 'jev-1.13.0'))
                self.assertEqual(client.thresholds(status['provider'], 'jev-1.13.0'), client.THRESHOLDS[('typesafe', '*')])
                for row in self.log():
                    self.assertLessEqual(set(row), MAIN_LOG_KEYS)
                # The saved file is untouched by reads and calls.
                self.assertEqual(self.saved(), config)
                (self.state / 'jev-calls.jsonl').unlink(missing_ok=True)


class MissingKeyTest(Case):
    def test_a_saved_openrouter_without_its_key_degrades_like_any_provider(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        self.environ(TYPESAFE_API_KEY=TS_KEY)
        fake = Fake()
        result = self.evaluate(transport=fake)
        self.assertTrue(result['degraded'])
        # The same code as a missing TypeSafe key; the TypeSafe key is never used instead.
        self.assertEqual(result['diagnostics'], ['credentials_missing'])
        self.assertFalse(fake.calls)
        status = client.status(self.state)
        self.assertEqual((status['provider'], status['key_present'], status['key_variable']), ('openrouter', False, 'OPENROUTER_API_KEY'))
        self.assertEqual(self.log()[-1]['code'], 'credentials_missing')
        self.environ()
        client.set_mode(self.state, 'on', provider='typesafe')
        typesafe = self.evaluate(facets=['typesafe'], transport=fake)
        self.assertEqual((typesafe['diagnostics'], typesafe['degraded']), (result['diagnostics'], result['degraded']))


class CalibrationTest(Case):
    """The verified row covers only the model it was measured on; any other answer is shadow."""

    def test_only_the_measured_model_has_a_verified_row(self):
        rows = {key: row for key, row in client.THRESHOLDS.items() if key[0] == 'openrouter'}
        self.assertEqual(list(rows), [('openrouter', MEASURED)])
        self.assertEqual(client.OPENROUTER_MEASURED, MEASURED)
        self.assertIs(client.thresholds('openrouter', MEASURED)['verified'], True)
        for model in (None, '*', '~typesafe/jev-latest', 'typesafe/jev-1.14', 'typesafe/jev-1.13-20260917', MOVED):
            with self.subTest(model=model):
                self.assertIs(client.thresholds('openrouter', model)['verified'], False)
        same = {k: v for k, v in client.THRESHOLDS[('typesafe', '*')].items() if k != 'verified'}
        self.assertEqual({k: v for k, v in rows[('openrouter', MEASURED)].items() if k != 'verified'}, same)

    def test_an_answer_from_another_model_is_read_as_shadow_in_every_purpose(self):
        client.set_mode(self.state, 'on', provider='openrouter', enable=['auto_context'], laya=dict(model='~typesafe/jev-latest'))
        for purpose, query, candidates, facets in self.requests():
            with self.subTest(purpose=purpose):
                moved = self.evaluate(purpose, query, candidates, facets, transport=Fake(model=MOVED))
                self.assertFalse(moved['degraded'], moved['diagnostics'])
                self.assertEqual((moved['mode'], moved['calibration'], moved['reported_model']), ('shadow', 'unverified_for_model', MOVED))
                self.assertIn('model_unverified', moved['diagnostics'])
                self.assertFalse(moved['confidence_provenance']['used_for_selection'])
                # Same alias, answered by the measured model: applied.
                measured = self.evaluate(purpose, query, candidates, (facets or []) + ['x'] if facets else facets,
                                         transport=Fake(model=MEASURED), source_versions={'v': purpose})
                self.assertEqual((measured['mode'], measured['calibration']), ('on', 'measured'))
        row = [r for r in self.log() if r.get('reported_model') == MOVED][-1]
        self.assertEqual(row['mode'], 'shadow')

    def test_a_cached_answer_keeps_the_model_it_came_from(self):
        client.set_mode(self.state, 'on', provider='openrouter', laya=dict(model='~typesafe/jev-latest'))
        moved = Fake(model=MOVED)
        first = self.evaluate(transport=moved)
        second = self.evaluate(transport=moved)
        self.assertTrue(second['cache_hit'])
        self.assertEqual([(r['mode'], r['calibration']) for r in (first, second)], [('shadow', 'unverified_for_model')] * 2)
        self.assertEqual(len(moved.calls), 1)

    def test_other_pins_are_never_applied(self):
        client.set_mode(self.state, 'on', provider='openrouter', laya=dict(model='typesafe/jev-1.13'))
        result = self.evaluate('answer_check', '', self.items(), transport=Fake(model='typesafe/jev-1.13-20260917'))
        self.assertEqual((result['mode'], result['calibration']), ('shadow', 'unverified_for_model'))

    def test_status_says_which_answers_may_change_results(self):
        for model, calibration, applied in ((MEASURED, 'measured', True), ('~typesafe/jev-latest', 'checked_per_answer', True),
                                            ('typesafe/jev-1.14', 'checked_per_answer', True),
                                            ('typesafe/jev-1.13', 'jev_thresholds_unverified_for_openrouter', False),
                                            ('typesafe/jev-1.15-20270115', 'jev_thresholds_unverified_for_openrouter', False)):
            with self.subTest(model=model):
                status = client.set_mode(self.state, 'on', provider='openrouter', laya=dict(model=model))
                self.assertEqual((status['calibration'], status['auto_context_applied']), (calibration, applied))
                self.assertEqual(status['openrouter'], dict(model=model, endpoint=client.OPENROUTER_ENDPOINT, measured_model=MEASURED))
                advice = load_cli().jev_advice(dict(status))
                self.assertIn(MEASURED, advice['calibration_notice'])


class CacheAndLogTest(Case):
    def test_providers_and_models_never_share_cache(self):
        self.environ(OPENROUTER_API_KEY=OR_KEY, TYPESAFE_API_KEY=TS_KEY)
        fake, pinned, native = Fake(), Fake(model='typesafe/jev-1.13-20260917'), Fake(model='jev-1.13.0')
        client.set_mode(self.state, 'on', provider='typesafe')
        self.assertFalse(self.evaluate(transport=native, source_versions={'a': '1'})['cache_hit'])
        client.set_mode(self.state, 'on', provider='openrouter')
        self.assertFalse(self.evaluate(transport=fake, source_versions={'a': '1'})['cache_hit'])
        self.assertTrue(self.evaluate(transport=fake, source_versions={'a': '1'})['cache_hit'])
        client.set_mode(self.state, 'on', laya=dict(model='typesafe/jev-1.13'))
        self.assertFalse(self.evaluate(transport=pinned, source_versions={'a': '1'})['cache_hit'])
        client.set_mode(self.state, 'on', provider='typesafe')
        self.assertFalse(self.evaluate(transport=native, source_versions={'a': '1'})['cache_hit'])  # generation changed
        self.assertEqual((len(fake.calls), len(pinned.calls), len(native.calls)), (1, 1, 2))
        cached = self.cache_text()
        for marker in (OR_KEY, TS_KEY, 'MARKERQUERY', 'MARKERCARD', 'gen-dec-MARKERID', 'Unrelated or unsupported'):
            self.assertNotIn(marker, cached)

    def test_log_records_provider_upstream_model_and_cost_never_text_or_key(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        self.evaluate(transport=Fake())
        self.evaluate(transport=Fake())  # cache hit: no cost
        rows = self.log()
        self.assertEqual([(r['provider'], r['cache_hit'], r['cost'], r['reported_model'], r['reported_provider']) for r in rows],
                         [('openrouter', False, 1.932e-05, MEASURED, 'TypeSafe'), ('openrouter', True, None, MEASURED, 'TypeSafe')])
        raw = (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8')
        for marker in (OR_KEY, 'MARKERQUERY', 'MARKERCARD', 'gen-dec-MARKERID', 'typesafe/zdr'):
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
    """Every OpenRouter request names the zero-data-retention TypeSafe endpoint; answers must come from TypeSafe."""

    def cache_entries(self):
        return sorted((self.state / '.cache/jev').glob('*.json'))

    def test_every_request_carries_the_pin_and_it_cannot_be_configured(self):
        self.assertEqual(client.openrouter_routing(), PIN)
        client.openrouter_routing()['only'].append('deepinfra')  # a copy: the next request is unchanged
        client.set_mode(self.state, 'on', provider='openrouter', enable=['auto_context'], laya=dict(model='~typesafe/jev-latest'))
        fake = Fake()
        for purpose, query, candidates, facets in self.requests():
            self.evaluate(purpose, query, candidates, facets, transport=fake)
        self.assertEqual([call['body']['provider'] for call in fake.calls], [PIN] * len(self.requests()))
        for block in (dict(model=MEASURED, provider={}), dict(model=MEASURED, zdr=False), dict(model=MEASURED, only=['typesafe'])):
            with self.subTest(block=block):
                self.write(dict(mode='on', provider='openrouter', openrouter=block))
                self.assertEqual(self.evaluate(transport=fake)['diagnostics'], ['config_invalid'])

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

    def test_an_unmet_pin_is_a_local_result_and_never_a_second_request(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        calls = []
        def unavailable(endpoint, body, key, timeout):
            calls.append(body)
            raise urllib.error.HTTPError(client.OPENROUTER_ENDPOINT, 404, 'No allowed providers', {}, None)
        result = self.evaluate(transport=unavailable)
        self.assertEqual((result['degraded'], result['diagnostics'][-1], result['http_status']), (True, 'http_error', 404))
        self.assertEqual([body['provider'] for body in calls], [PIN])

    def test_the_cache_reuses_only_answers_recorded_as_from_typesafe(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        fake = Fake()
        first = self.evaluate(transport=fake)
        second = self.evaluate(transport=fake)
        self.assertEqual((first['reported_provider'], second['reported_provider'], second['cache_hit'], len(fake.calls)),
                         ('TypeSafe', 'TypeSafe', True, 1))
        [entry] = self.cache_entries()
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

    def test_other_providers_send_log_and_cache_nothing_new(self):
        self.environ(TYPESAFE_API_KEY=TS_KEY)
        for provider in ('typesafe', 'vercel'):
            with self.subTest(provider=provider):
                # The file 3.29.0 saved for either name; choosing vercel now asks for a bridge address.
                self.write(dict(mode='on', provider=provider))
                fake = Fake(model='jev-1.13.0')
                result = self.evaluate(transport=fake, source_versions={'p': provider})
                self.assertNotIn('provider', fake.calls[0]['body'])
                self.assertEqual(set(result), MAIN_RESULT_KEYS)
                self.assertEqual(set(self.log()[-1]), MAIN_LOG_KEYS)
                self.assertNotIn('reported_provider', self.cache_text())


class RollbackTest(Case):
    # The top-level keys every released _supplied accepted before the openrouter block existed.
    PREVIOUS = set(client.DEFAULTS) | {'env_file', 'laya'}

    def test_an_openrouter_config_always_carries_a_block_older_releases_reject(self):
        for arguments in (dict(provider='openrouter'), dict(provider='openrouter', laya=dict(model='typesafe/jev-1.14'))):
            with self.subTest(arguments=arguments):
                client.set_mode(self.state, 'on', **arguments)
                written = self.saved()
                self.assertEqual(written['provider'], 'openrouter')
                self.assertIn('openrouter', written)
                self.assertTrue(set(written) - self.PREVIOUS)
                self.assertNotIn('model', written)  # the TypeSafe model is never overwritten
                (self.state / 'jev.json').unlink()

    def test_switching_back_keeps_the_block_and_restores_jev(self):
        self.environ(OPENROUTER_API_KEY=OR_KEY, TYPESAFE_API_KEY=TS_KEY)
        client.set_mode(self.state, 'on', provider='openrouter', laya=dict(model='typesafe/jev-1.13'))
        switched = client.set_mode(self.state, 'on', provider='typesafe')
        self.assertEqual(self.saved()['openrouter'], dict(model='typesafe/jev-1.13'))
        config = client.load_config(self.state)
        self.assertEqual((config['base_url'], config['model']), ('https://api.typesafe.ai', 'jev-1.13.0'))
        self.assertNotIn('openrouter', switched)
        self.assertEqual(client.set_mode(self.state, 'on', provider='openrouter')['openrouter']['model'], 'typesafe/jev-1.13')

    def test_bad_blocks_turn_the_advisor_off_before_any_call(self):
        fake = Fake()
        for block in (dict(model='openai/gpt-5'), dict(model='jev-1.13.0'), dict(model='~typesafe/jev-latest', base_url='https://x'),
                      dict(model=''), [], 'x'):
            with self.subTest(block=block):
                self.write(dict(mode='on', provider='openrouter', openrouter=block))
                self.assertFalse(client.inspect_config(self.state)['valid'])
                self.assertEqual(self.evaluate(transport=fake)['diagnostics'], ['config_invalid'])
        self.write(dict(mode='on', provider='openrouter'))  # hand-written, no block: the measured pin
        self.assertEqual(client.load_config(self.state)['model'], MEASURED)
        self.assertFalse(fake.calls)
        for model in ('~typesafe/jev-latest', 'typesafe/jev-1.13', 'typesafe/jev-1.14', MEASURED, 'typesafe/jev-2.0.1'):
            self.write(dict(mode='on', provider='openrouter', openrouter=dict(model=model)))
            self.assertTrue(client.inspect_config(self.state)['valid'], model)

    def test_set_mode_refuses_bad_options_without_writing(self):
        for arguments, code in ((dict(laya=dict(model='gpt-4o')), 'openrouter_model_invalid'),
                                (dict(laya=dict(base_url='http://127.0.0.1:8765')), 'laya_option_requires_laya_provider')):
            with self.subTest(code=code):
                with self.assertRaisesRegex(ValueError, code):
                    client.set_mode(self.state, 'on', provider='openrouter', **arguments)
                self.assertFalse((self.state / 'jev.json').exists())


class EngineTest(Case):
    """The advisor paths (auto_context, context --jev, jev-answer, jev-memory) on a real store."""

    def setUp(self):
        super().setUp()
        unhurried_advisor(self, advisor)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.state = self.store.state_dir
        self.record('pricing', 'Quartz pricing: deploy the yearly plan at ninety dollars.', project='quartz')
        self.deploy = self.record('deploy', 'Quartz deploy steps: push to main, the site server pulls.', project='quartz')
        self.record('rollback', 'Undo a release: revert the previous commit, then deploy again.', project='quartz')

    def record(self, ident, text, **extra):
        path = self.vault / extra.pop('source', ident + '.md')
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return self.store.ingest(dict(id=ident, title=ident, text=text, source=path.relative_to(self.vault).as_posix(), **extra))

    def scored(self, values, model=MEASURED, retrieval=None):
        def reply(body):
            notes = body['state'].get('notes', {})
            answers = {}
            for name, question in body['questions'].items():
                title = notes.get(name, {}).get('title', name)
                if question['type'] == 'noul':
                    answers[name] = dict(decisions_answer(question), noul=values.get(title, 0.9))
                elif question['type'] == 'score' and retrieval is not None:
                    answers[name] = decisions_answer(question, score=retrieval)
                else:
                    answers[name] = decisions_answer(question)
            return dict(model=model, provider='TypeSafe', answers=answers, usage=dict(input_tokens=300, cost=2e-05))
        fake = Fake(); fake.reply = reply
        return fake

    def claim(self):
        note = self.deploy
        return dict(text='Quartz deploys by pushing to main.', citations=[dict(
            record_id=note['id'], source_sha256=note['source_sha256'], quote=note['text'][:20])])

    def proposal(self):
        note = self.deploy
        return dict(status='proposed', project='quartz', claim='Quartz deploys by pushing to main.', prior_record_ids=[],
                    evidence=[dict(record_id=note['id'], source_sha256=note['source_sha256'], quote=note['text'][:20])])

    def test_auto_context_applies_only_answers_from_the_measured_model(self):
        client.set_mode(self.state, 'on', provider='openrouter', enable=['auto_context'], laya=dict(model='~typesafe/jev-latest'))
        query = 'how do we deploy the quartz site'
        local = self.store.context_for('claude', query, strict=True)
        self.assertEqual(sorted(r['id'] for r in local['records']), ['deploy', 'pricing'])
        fake = self.scored(dict(pricing=0.05, deploy=0.95, rollback=0.9))
        applied = advisor.auto_context(self.store, 'claude', query, local, budget_chars=6000, transport=fake)
        self.assertEqual(sorted(r['id'] for r in applied['records']), ['deploy', 'rollback'])
        self.assertEqual(fake.calls[0]['endpoint'], client.OPENROUTER_ENDPOINT)
        row = [r for r in self.log() if r.get('event') == 'auto_context'][-1]
        self.assertEqual((row['outcome'], row['dropped'], row['rescued']), ('scored', 1, 1))
        # The alias moved: the same scores from another model change nothing and are logged as unverified.
        again = self.store.context_for('claude', query + ' again', strict=True)
        moved = self.scored(dict(pricing=0.05, deploy=0.95, rollback=0.9), model=MOVED)
        kept = advisor.auto_context(self.store, 'claude', query + ' again', again, budget_chars=6000, transport=moved)
        self.assertEqual(kept, again)
        self.assertEqual(len(moved.calls), 1)
        row = [r for r in self.log() if r.get('event') == 'auto_context'][-1]
        self.assertEqual((row['outcome'], row['mode']), ('scored_unverified', 'on'))

    def test_manual_context_answer_and_memory_apply_the_measured_model(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        fake = self.scored({})
        advised = advisor.advise_context(self.store, 'quartz deploy steps', project='quartz', transport=fake)
        self.assertEqual((advised['jev']['mode'], advised['jev']['degraded']), ('on', False))
        self.assertTrue(advised['records'])
        verdict = advisor.verify_answer(self.store, [self.claim()], project='quartz', transport=fake)
        self.assertEqual((verdict['claims'][0]['verdict'], verdict['claims'][0]['confidence']), ('supported', 0.86))
        self.assertNotIn('calibration', verdict)
        memory = assess_memory(self.store, self.proposal(), project='quartz', transport=fake)
        self.assertFalse(memory['memory_written'])
        self.assertEqual(memory['jev']['relations']['support']['choice'], 'supports')
        self.assertNotIn('shadow_not_applied', memory['diagnostics'])
        self.assertTrue(all(c['endpoint'] == client.OPENROUTER_ENDPOINT and c['key'] == OR_KEY for c in fake.calls))

    def test_memory_uses_reported_model_for_alias(self):
        client.set_mode(self.state, 'on', provider='openrouter', laya=dict(model='~typesafe/jev-latest'))
        memory = assess_memory(self.store, self.proposal(), project='quartz', transport=self.scored({}))
        self.assertEqual(memory['jev']['reported_model'], MEASURED)
        self.assertEqual(memory['route'], 'candidate_for_agent_review')
        self.assertFalse(memory['memory_written'])

    def test_manual_context_answer_and_memory_never_apply_another_model(self):
        client.set_mode(self.state, 'on', provider='openrouter', laya=dict(model='~typesafe/jev-latest'))
        query = 'quartz deploy steps'
        local = self.store.retrieve(query, project='quartz', audience='internal', statuses=None, limit=5, budget_chars=8000)
        # Scores that would drop every record if they were applied.
        moved = self.scored({}, model=MOVED, retrieval=0.0)
        advised = advisor.advise_context(self.store, query, project='quartz', transport=moved)
        self.assertEqual((advised['jev']['mode'], advised['jev']['calibration']), ('shadow', 'unverified_for_model'))
        self.assertEqual([r['id'] for r in advised['records']], [r['id'] for r in local['records']])
        verdict = advisor.verify_answer(self.store, [self.claim()], project='quartz', transport=moved)
        self.assertEqual((verdict['claims'][0]['verdict'], verdict['claims'][0]['diagnostics']), ('uncertain', ['semantic_shadow']))
        self.assertEqual(verdict['calibration'], 'unverified_for_model')
        memory = assess_memory(self.store, self.proposal(), project='quartz', transport=moved)
        self.assertEqual((memory['route'], memory['diagnostics'], memory['calibration']),
                         ('local_source_review', ['shadow_not_applied'], 'unverified_for_model'))

    def test_one_package_from_another_model_keeps_the_whole_pool_unapplied(self):
        client.set_mode(self.state, 'on', provider='openrouter', laya=dict(model='~typesafe/jev-latest'))
        answers = iter([MEASURED, MOVED])
        mixed = self.scored({}, retrieval=0.0)
        reply = mixed.reply
        mixed.reply = lambda body: dict(reply(body), model=next(answers))
        split = lambda vault, query, cards, **kw: [cards[:1], cards[1:]]
        query = 'quartz deploy steps'
        local = self.store.retrieve(query, project='quartz', audience='internal', statuses=None, limit=5, budget_chars=8000)
        with patch.object(client, 'packages', split):
            advised = advisor.advise_context(self.store, query, project='quartz', transport=mixed)
        self.assertEqual(len(mixed.calls), 2)
        self.assertEqual((advised['jev']['mode'], advised['jev']['calibration'], advised['jev']['degraded']),
                         ('shadow', 'unverified_for_model', False))
        self.assertEqual([r['id'] for r in advised['records']], [r['id'] for r in local['records']])

    def test_private_local_only_daily_and_secrets_never_reach_openrouter(self):
        self.record('localonly', 'Quartz deploy MARKERLOCALONLY host list.', remote_allowed=False)
        self.record('sensitive', 'Quartz deploy MARKERSENSITIVE token rotation.', sensitivity='sensitive')
        self.record('hidden', 'Quartz deploy MARKERPRIVATE credentials.', visibility='private')
        self.record('journal', 'Today we tried to deploy MARKERDAILY twice.', source='daily/2026-01-01.md')
        client.set_mode(self.state, 'shadow', provider='openrouter', enable=['auto_context'])
        fake = self.scored({})
        query = 'how do we deploy the quartz site'
        advisor.auto_context(self.store, 'claude', query, self.store.context_for('claude', query, strict=True),
                             budget_chars=6000, transport=fake)
        automatic = len(fake.calls)
        self.assertGreaterEqual(automatic, 1)
        advisor.advise_context(self.store, query, project='quartz', transport=fake)
        self.assertGreater(len(fake.calls), automatic)
        sent = len(fake.calls)
        raw = json.dumps([c['body'] for c in fake.calls], ensure_ascii=False)
        for marker in ('MARKERLOCALONLY', 'MARKERSENSITIVE', 'MARKERPRIVATE', 'MARKERDAILY'):
            self.assertNotIn(marker, raw)
        leaking = query + ' ' + SECRET
        advisor.auto_context(self.store, 'claude', leaking, self.store.context_for('claude', leaking, strict=True),
                             budget_chars=6000, transport=fake)
        self.assertEqual(len(fake.calls), sent)


def load_module(name, path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def load_entry():
    return load_module('v3_jev_openrouter_entry', ENTRY)


def load_cli():
    return load_module('v3_jev_openrouter_cli', CLI)


class CommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')

    def cli(self, *arguments, state=None, **keys):
        return run_python(CLI, ['--vault', self.vault, '--state', state or self.state, 'jev', *arguments], ROOT, dict(self.env, **keys))

    def ok(self, *arguments, **keys):
        result = self.cli(*arguments, **keys)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(OR_KEY.encode(), result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_the_argument_parser_mirrors_the_client(self):
        cli = load_cli()
        self.assertEqual(cli.OPENROUTER_MODEL.pattern, client.OPENROUTER_MODEL.pattern)
        self.assertEqual(cli.JEV_PROVIDERS, client.PROVIDERS)
        self.assertEqual(tuple(cli.JevModels(cli.LAYA_MODELS)), cli.LAYA_MODELS)

    def test_an_openrouter_key_alone_gives_the_same_command_output_as_no_key(self):
        other = self.root / 'other-state'
        for arguments in (('on',), ('shadow',), ('on', '--enable', 'auto_context'), ('status',), ('off',)):
            with self.subTest(arguments=arguments):
                seen = self.cli(*arguments, OPENROUTER_API_KEY=OR_KEY)
                expected = self.cli(*arguments, state=other)
                self.assertEqual((seen.returncode, seen.stdout.replace(str(self.state).encode(), b'STATE')),
                                 (expected.returncode, expected.stdout.replace(str(other).encode(), b'STATE')))
                if (other / 'jev.json').exists():
                    self.assertEqual((self.state / 'jev.json').read_bytes(), (other / 'jev.json').read_bytes())
        status = self.ok('shadow', OPENROUTER_API_KEY=OR_KEY)
        self.assertEqual((status['provider'], status['warning']), ('typesafe', 'TYPESAFE_API_KEY is not set; calls degrade to local results.'))
        self.assertNotIn('openrouter', json.dumps(status))
        both = self.ok('on', TYPESAFE_API_KEY=TS_KEY, OPENROUTER_API_KEY=OR_KEY)
        self.assertEqual((both['provider'], both['key_present']), ('typesafe', True))
        self.assertEqual(json.loads((self.state / 'jev.json').read_text(encoding='utf-8')), dict(mode='on', features=[
            'context', 'review', 'answer', 'auto_context']))

    def test_explicit_openrouter_is_saved_and_reported(self):
        result = self.ok('on', '--provider', 'openrouter', OPENROUTER_API_KEY=OR_KEY)
        self.assertEqual((result['provider'], result['key_variable'], result['key_present']), ('openrouter', 'OPENROUTER_API_KEY', True))
        self.assertIn(client.OPENROUTER_ENDPOINT, result['provider_notice'])
        self.assertIn('--provider openrouter', result['provider_notice'])
        self.assertIn(MEASURED, result['provider_notice'])
        self.assertNotIn('warning', result)
        written = json.loads((self.state / 'jev.json').read_text(encoding='utf-8'))
        self.assertEqual(written, dict(mode='on', provider='openrouter', openrouter=dict(model=MEASURED)))
        status = self.ok('status', OPENROUTER_API_KEY=OR_KEY)
        self.assertEqual((status['provider'], status['key_variable'], status['calibration']), ('openrouter', 'OPENROUTER_API_KEY', 'measured'))
        entry = load_entry()
        human = entry.human_result(status, 'jev')
        self.assertIn('Sağlayıcı: openrouter (OpenRouter Decisions API, alpha; model ' + MEASURED + ')', human)
        self.assertIn('Anahtar (OPENROUTER_API_KEY): var', human)
        self.assertIn('yalnız ölçülen model (' + MEASURED + ')', human)
        self.assertTrue(entry.turkish_to_ascii(human).isascii())
        doctor = entry.human_result({'status': 'never_seen', 'jev': status}, 'doctor')
        self.assertIn('Akıllı bağlam desteği (Jev): açık, sağlayıcı: openrouter (otomatik bağlam: kapalı)', doctor)
        # The key later disappears: the saved provider stays and the warning names its variable.
        missing = self.ok('status', TYPESAFE_API_KEY=TS_KEY)
        self.assertEqual((missing['provider'], missing['key_present']), ('openrouter', False))
        self.assertEqual(missing['warning'], 'OPENROUTER_API_KEY is not set; calls degrade to local results.')
        self.assertIn('OPENROUTER_API_KEY yok: çağrılar yerel sonuca düşer.', entry.human_result(missing, 'jev'))
        alias = self.ok('on', '--model', '~typesafe/jev-latest', OPENROUTER_API_KEY=OR_KEY)
        self.assertEqual(alias['calibration'], 'checked_per_answer')
        self.assertIn('başka bir sürüme geçebilir', entry.human_result(alias, 'jev'))

    def test_typesafe_human_status_is_unchanged(self):
        entry = load_entry()
        status = self.ok('on', TYPESAFE_API_KEY=TS_KEY, OPENROUTER_API_KEY=OR_KEY)
        human = entry.human_result(status, 'jev')
        self.assertIn('\nAnahtar: var\n', human)
        self.assertNotIn('Saglayici', human)
        self.assertNotIn('OpenRouter', human)

    def test_model_pin_and_option_errors(self):
        pinned = self.ok('on', '--provider', 'openrouter', '--model', 'typesafe/jev-1.13', OPENROUTER_API_KEY=OR_KEY)
        self.assertEqual(pinned['openrouter']['model'], 'typesafe/jev-1.13')
        self.assertEqual(pinned['calibration'], 'jev_thresholds_unverified_for_openrouter')
        before = (self.state / 'jev.json').read_bytes()
        for arguments, code, message in ((('on', '--model', 'english'), 1, 'openrouter_model_invalid'),
                                         (('on', '--base-url', 'http://127.0.0.1:8765'), 1, 'laya_option_requires_laya_provider'),
                                         (('on', '--provider', 'typesafe', '--model', 'typesafe/jev-1.13'), 1,
                                          'laya_option_requires_laya_provider'),
                                         # Not a Laya checkpoint nor a Jev id: refused by argparse, as before.
                                         (('on', '--model', 'openai/gpt-5'), 2, 'invalid choice')):
            with self.subTest(arguments=arguments):
                result = self.cli(*arguments, OPENROUTER_API_KEY=OR_KEY)
                self.assertEqual(result.returncode, code, result.stderr)
                if code == 2:
                    for part in (b'invalid choice', b'openai/gpt-5', b'multilingual', b'english'):
                        self.assertIn(part, result.stderr)
                    continue
                error = json.loads(result.stderr)
                self.assertIn(message, error['message'])
                if message == 'openrouter_model_invalid':
                    self.assertIn(MEASURED, error['hint'])
                self.assertEqual((self.state / 'jev.json').read_bytes(), before)
        self.assertEqual(self.ok('status', '--check', OPENROUTER_API_KEY=OR_KEY)['server'], dict(checked=False, reason='not_applicable'))


if __name__ == '__main__':
    unittest.main()
