"""Jev through OpenRouter's Decisions API: translation, provider choice, compatibility and rollback.

Offline: every transport is a fake that answers in the Decisions API shape seen live on
2026-12-02 (two-decimal probabilities, `legend`, `id`, `provider`, `usage.cost`). These tests say
nothing about model quality; docs/v3/JEV.md (OpenRouter) has the live calibration.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from v3_package_helpers import ROOT, isolated_env, run_python, windows_runtime_env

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
UPSTREAM = 'typesafe/jev-1.14-20261014'
SECRET = 'sk-' + 'a' * 40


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

    def __init__(self, model=UPSTREAM):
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
                self.assertEqual(sent['body']['model'], '~typesafe/jev-latest')
                self.assertEqual(native.calls[0]['body']['model'], 'jev-1.13.0')
                self.assertEqual(dict(sent['body'], model=None), dict(native.calls[0]['body'], model=None))
                # Translated back into exactly the structures the TypeSafe path produced.
                for field in ('scores', 'facet_scores', 'relations'):
                    self.assertEqual(after[field], before[field], field)
                self.assertEqual(after['reported_model'], UPSTREAM)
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

    def test_two_decimal_probabilities_pass_only_when_a_rounding_could_produce_them(self):
        def rounded(body):
            return dict(model=UPSTREAM, answers={n: dict(type='score', score=0.63, probabilities={'0': 0.4, '1': 0.56, '2': 0.03})
                                                 for n in body['questions']})
        client.set_mode(self.state, 'on', provider='openrouter')
        fake = Fake(); fake.reply = rounded
        result = self.evaluate(candidates=self.cards(1), transport=fake)
        self.assertFalse(result['degraded'], result['diagnostics'])
        self.assertEqual((result['scores'], result['quantized_probability_count']), (dict(c0=0.63), 1))
        def infeasible(body):
            return dict(model=UPSTREAM, answers={n: dict(type='score', score=1.0, probabilities={'0': 0.3, '1': 0.3, '2': 0.3})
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
            return dict(model=UPSTREAM, answers={n: dict(type='choice', choice='supports', confidence=0.9,
                                                         probabilities=dict(supports=0.8, contradicts=0.13, says_nothing=0.06))
                                                 for n in body['questions']})
        fake = Fake(); fake.reply = rounded
        first = self.evaluate('answer_check', '', self.items(), transport=fake)
        self.assertFalse(first['degraded'], first['diagnostics'])
        second = self.evaluate('answer_check', '', self.items(), transport=fake)
        self.assertTrue(second['cache_hit'], second['diagnostics'])
        self.assertEqual((second['relations'], len(fake.calls)), (first['relations'], 1))


class ValidationTest(Case):
    def test_invalid_answers_degrade_without_cache_or_response_text(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        ok = lambda body: Fake()(None, body, None, None)
        cases = [
            (lambda b: dict(ok(b), answers={n: dict(type='refusal') for n in b['questions']}), 'answer_refusal'),
            (lambda b: {k: v for k, v in ok(b).items() if k != 'model'}, 'model_mismatch'),
            (lambda b: dict(ok(b), model='openai/gpt-5'), 'model_mismatch'),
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

    def test_choice_and_noul_failures_degrade(self):
        client.set_mode(self.state, 'on', provider='openrouter', enable=['auto_context'])
        def wrong_choice(body):
            reply = Fake()(None, body, None, None)
            for answer in reply['answers'].values():
                answer['choice'] = 'contradicts'
            return reply
        fake = Fake(); fake.reply = wrong_choice
        self.assertEqual(self.evaluate('answer_check', '', self.items(), transport=fake)['answer_issue'], 'choice_not_most_probable')
        fake.reply = lambda body: dict(model=UPSTREAM, answers={n: dict(type='noul', noul=1.2) for n in body['questions']})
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


class ResolutionTest(Case):
    KEYS = dict(none={}, typesafe=dict(TYPESAFE_API_KEY=TS_KEY), openrouter=dict(OPENROUTER_API_KEY=OR_KEY),
                both=dict(TYPESAFE_API_KEY=TS_KEY, OPENROUTER_API_KEY=OR_KEY), empty=dict(TYPESAFE_API_KEY='', OPENROUTER_API_KEY=''))

    def test_matrix_of_keys_saved_provider_and_explicit_flag(self):
        found = dict(none=None, typesafe='typesafe', openrouter='openrouter', both='typesafe', empty=None)
        for keys, values in self.KEYS.items():
            for saved in (None, 'no_provider', 'typesafe', 'openrouter', 'vercel'):
                for explicit in (None, 'typesafe', 'openrouter'):
                    with self.subTest(keys=keys, saved=saved, explicit=explicit):
                        self.environ(**values)
                        path = self.state / 'jev.json'
                        if path.exists(): path.unlink()
                        if saved == 'no_provider': self.write(dict(mode='off'))
                        elif saved: self.write(dict(mode='off', provider=saved))
                        result = client.set_mode(self.state, 'on', provider=explicit)
                        expected = explicit or (saved if saved not in (None, 'no_provider') else found[keys])
                        self.assertEqual(self.saved().get('provider'), expected)
                        effective = expected or 'typesafe'
                        reason = ('explicit' if explicit else 'saved' if saved not in (None, 'no_provider')
                                  else expected + '_key_found' if expected else 'no_key_found')
                        self.assertEqual(result['provider_choice'], dict(provider=effective, reason=reason,
                                                                         key_variable=client.key_variable(effective)))
                        self.assertEqual((result['provider'], result['key_variable']), (effective, client.key_variable(effective)))
                        self.assertNotIn(OR_KEY, json.dumps(result)); self.assertNotIn(TS_KEY, json.dumps(result))

    def test_off_and_feature_only_changes_never_choose_a_provider(self):
        self.environ(OPENROUTER_API_KEY=OR_KEY)
        client.set_mode(self.state, 'off')
        client.set_mode(self.state, enable=['auto_context'])
        self.assertNotIn('provider', self.saved())
        self.assertEqual(client.set_mode(self.state, 'shadow')['provider'], 'openrouter')

    def test_env_file_keys_count_with_the_same_parsing(self):
        self.environ()
        keyfile = self.root / 'jev.env'
        keyfile.write_text('export OPENROUTER_API_KEY="%s"\n' % OR_KEY, encoding='utf-8')
        self.write(dict(mode='off', env_file=str(keyfile)))
        self.assertEqual(client.set_mode(self.state, 'on')['provider_choice']['reason'], 'openrouter_key_found')
        self.assertTrue(client.status(self.state)['key_present'])
        fake = Fake()
        self.assertFalse(self.evaluate(transport=fake)['degraded'])
        self.assertEqual(fake.calls[0]['key'], OR_KEY)
        self.write(dict(mode='off', env_file=str(self.root / 'missing.env')))
        self.assertEqual(client.set_mode(self.state, 'on')['provider_choice']['reason'], 'no_key_found')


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
                self.assertEqual((status['provider'], status['key_variable'], status['key_present']),
                                 (config.get('provider', 'typesafe'), 'TYPESAFE_API_KEY', False))
                self.assertNotIn('openrouter', status)
                fake = Fake()
                result = self.evaluate(transport=fake)
                self.assertEqual((result['diagnostics'], result['missing_key_variable']), (['credentials_missing'], 'TYPESAFE_API_KEY'))
                self.assertFalse(fake.calls)
                self.environ(TYPESAFE_API_KEY=TS_KEY, OPENROUTER_API_KEY=OR_KEY)
                fake = Fake(model='jev-1.13.0')
                self.assertFalse(self.evaluate(facets=['x'], transport=fake)['degraded'])
                self.assertEqual((fake.calls[0]['endpoint'], fake.calls[0]['key'], fake.calls[0]['body']['model']),
                                 ('https://api.typesafe.ai/v1/systemone', TS_KEY, 'jev-1.13.0'))
                self.assertEqual(client.thresholds(status['provider'], 'jev-1.13.0'), client.THRESHOLDS[('typesafe', '*')])
                # The saved file is untouched by reads and calls.
                self.assertEqual(self.saved(), config)
                for name in ('jev-calls.jsonl',):
                    (self.state / name).unlink(missing_ok=True)

    def test_a_saved_typesafe_provider_is_kept_by_on_even_with_only_an_openrouter_key(self):
        self.write(dict(mode='off', provider='typesafe'))
        self.assertEqual(client.set_mode(self.state, 'on')['provider_choice']['reason'], 'saved')
        self.assertEqual(self.saved(), dict(mode='on', provider='typesafe'))


class MissingKeyTest(Case):
    def test_a_saved_openrouter_without_its_key_degrades_and_names_the_way_out(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        self.environ(TYPESAFE_API_KEY=TS_KEY)
        fake = Fake()
        result = self.evaluate(transport=fake)
        self.assertTrue(result['degraded'])
        self.assertEqual((result['diagnostics'], result['missing_key_variable'], result['switch_command']),
                         (['credentials_missing'], 'OPENROUTER_API_KEY', 'beyin.py jev on --provider typesafe'))
        self.assertFalse(fake.calls)
        status = client.status(self.state)
        self.assertEqual((status['provider'], status['key_present'], status['key_variable']), ('openrouter', False, 'OPENROUTER_API_KEY'))
        self.assertEqual(self.log()[-1]['code'], 'credentials_missing')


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
        self.assertEqual([(r['provider'], r['cache_hit'], r['cost'], r['reported_model']) for r in rows],
                         [('openrouter', False, 1.932e-05, UPSTREAM), ('openrouter', True, None, UPSTREAM)])
        raw = (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8')
        for marker in (OR_KEY, 'MARKERQUERY', 'MARKERCARD', 'gen-dec-MARKERID', 'TypeSafe'):
            self.assertNotIn(marker, raw)
        client.log_event(self.state, dict(purpose='retrieval', reported_model='bad model; text', provider='Not Valid'))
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
        # Without a provider key the file would read as TypeSafe; resolution always writes both.
        client.set_mode(self.state, 'on')
        self.assertEqual(set(self.saved()) - self.PREVIOUS, {'openrouter'})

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
        self.write(dict(mode='on', provider='openrouter'))  # hand-written, no block: default alias
        self.assertEqual(client.load_config(self.state)['model'], '~typesafe/jev-latest')
        self.assertFalse(fake.calls)
        for model in ('~typesafe/jev-latest', 'typesafe/jev-1.13', 'typesafe/jev-1.14', 'typesafe/jev-1.14-20261014', 'typesafe/jev-2.0.1'):
            self.write(dict(mode='on', provider='openrouter', openrouter=dict(model=model)))
            self.assertTrue(client.inspect_config(self.state)['valid'], model)

    def test_set_mode_refuses_bad_options_without_writing(self):
        for arguments, code in ((dict(laya=dict(model='gpt-4o')), 'openrouter_model_invalid'),
                                (dict(laya=dict(base_url='http://127.0.0.1:8765')), 'laya_option_requires_laya_provider')):
            with self.subTest(code=code):
                with self.assertRaisesRegex(ValueError, code):
                    client.set_mode(self.state, 'on', provider='openrouter', **arguments)
                self.assertFalse((self.state / 'jev.json').exists())


class ThresholdTest(Case):
    def test_openrouter_row_is_measured_and_reported(self):
        row = client.thresholds('openrouter', '~typesafe/jev-latest')
        self.assertIs(row, client.THRESHOLDS[('openrouter', '*')])
        self.assertEqual({k: v for k, v in row.items() if k != 'verified'},
                         {k: v for k, v in client.THRESHOLDS[('typesafe', '*')].items() if k != 'verified'})
        status = client.set_mode(self.state, 'on', provider='openrouter')
        self.assertEqual((status['calibration'], status['auto_context_applied']), ('measured', row['verified']))
        self.assertEqual(status['openrouter'], dict(model='~typesafe/jev-latest', endpoint=client.OPENROUTER_ENDPOINT))
        unmeasured = dict(row, verified=False)
        with patch.dict(client.THRESHOLDS, {('openrouter', '*'): unmeasured}):
            status = client.status(self.state)
        self.assertEqual((status['calibration'], status['auto_context_applied']), ('jev_thresholds_unverified_for_openrouter', False))


class EngineTest(Case):
    """The advisor paths (auto_context, context --jev, jev-answer, jev-memory) on a real store."""

    def setUp(self):
        super().setUp()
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

    def scored(self, values):
        def reply(body):
            notes = body['state'].get('notes', {})
            answers = {}
            for name, question in body['questions'].items():
                title = notes.get(name, {}).get('title', name)
                answers[name] = dict(decisions_answer(question), noul=values.get(title, 0.9)) if question['type'] == 'noul' \
                    else decisions_answer(question)
            return dict(model=UPSTREAM, answers=answers, usage=dict(input_tokens=300, cost=2e-05))
        fake = Fake(); fake.reply = reply
        return fake

    def test_auto_context_on_applies_measured_openrouter_scores(self):
        client.set_mode(self.state, 'on', provider='openrouter', enable=['auto_context'])
        local = self.store.context_for('claude', 'how do we deploy the quartz site', strict=True)
        self.assertEqual(sorted(r['id'] for r in local['records']), ['deploy', 'pricing'])
        fake = self.scored(dict(pricing=0.05, deploy=0.95, rollback=0.9))
        applied = advisor.auto_context(self.store, 'claude', 'how do we deploy the quartz site', local, budget_chars=6000, transport=fake)
        self.assertEqual(sorted(r['id'] for r in applied['records']), ['deploy', 'rollback'])
        self.assertEqual(fake.calls[0]['endpoint'], client.OPENROUTER_ENDPOINT)
        row = [r for r in self.log() if r.get('event') == 'auto_context'][-1]
        self.assertEqual((row['outcome'], row['dropped'], row['rescued']), ('scored', 1, 1))
        # Unmeasured, the same scores would only be logged.
        again = self.store.context_for('claude', 'how do we deploy the quartz site again', strict=True)
        with patch.dict(client.THRESHOLDS, {('openrouter', '*'): dict(client.THRESHOLDS[('openrouter', '*')], verified=False)}):
            kept = advisor.auto_context(self.store, 'claude', 'how do we deploy the quartz site again', again,
                                        budget_chars=6000, transport=fake)
        self.assertEqual(kept, again)
        self.assertEqual(len(fake.calls), 2)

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

    def test_manual_context_answer_and_memory_paths(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        fake = self.scored({})
        advised = advisor.advise_context(self.store, 'quartz deploy steps', project='quartz', transport=fake)
        self.assertEqual((advised['jev']['mode'], advised['jev']['degraded']), ('on', False))
        self.assertTrue(advised['records'])
        note = self.deploy
        claim = dict(text='Quartz deploys by pushing to main.', citations=[dict(
            record_id=note['id'], source_sha256=note['source_sha256'], quote=note['text'][:20])])
        verdict = advisor.verify_answer(self.store, [claim], project='quartz', transport=fake)
        self.assertEqual((verdict['claims'][0]['verdict'], verdict['claims'][0]['confidence']), ('supported', 0.86))
        self.assertNotIn('calibration', verdict)
        proposal = dict(status='proposed', project='quartz', claim='Quartz deploys by pushing to main.', prior_record_ids=[],
                        evidence=[dict(record_id=note['id'], source_sha256=note['source_sha256'], quote=note['text'][:20])])
        memory = assess_memory(self.store, proposal, project='quartz', transport=fake)
        self.assertFalse(memory['memory_written'])
        self.assertEqual(memory['jev']['relations']['support']['choice'], 'supports')
        self.assertTrue(all(c['endpoint'] == client.OPENROUTER_ENDPOINT and c['key'] == OR_KEY for c in fake.calls))


class CommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')

    def cli(self, *arguments, **keys):
        return run_python(CLI, ['--vault', self.vault, '--state', self.state, 'jev', *arguments], ROOT, dict(self.env, **keys))

    def ok(self, *arguments, **keys):
        result = self.cli(*arguments, **keys)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(OR_KEY.encode(), result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_on_picks_the_key_the_user_has_and_says_which(self):
        result = self.ok('on', OPENROUTER_API_KEY=OR_KEY)
        self.assertEqual(result['provider_choice'], dict(provider='openrouter', reason='openrouter_key_found', key_variable='OPENROUTER_API_KEY'))
        self.assertEqual((result['provider'], result['key_variable'], result['key_present']), ('openrouter', 'OPENROUTER_API_KEY', True))
        self.assertIn(client.OPENROUTER_ENDPOINT, result['provider_notice'])
        self.assertIn('~typesafe/jev-latest', result['provider_notice'])
        self.assertNotIn('warning', result)
        written = json.loads((self.state / 'jev.json').read_text(encoding='utf-8'))
        self.assertEqual(written, dict(mode='on', provider='openrouter', openrouter=dict(model='~typesafe/jev-latest')))
        status = self.ok('status', OPENROUTER_API_KEY=OR_KEY)
        self.assertEqual((status['provider'], status['key_variable'], status['calibration']), ('openrouter', 'OPENROUTER_API_KEY', 'measured'))
        self.assertNotIn('provider_choice', status)
        import importlib.util
        spec = importlib.util.spec_from_file_location('v3_jev_openrouter_entry', ENTRY)
        entry = importlib.util.module_from_spec(spec); spec.loader.exec_module(entry)
        human = entry.human_result(status, 'jev')
        self.assertIn('Saglayici: openrouter (OpenRouter Decisions API, alpha; model ~typesafe/jev-latest)', human)
        self.assertIn('Anahtar (OPENROUTER_API_KEY): var', human)
        self.assertTrue(human.isascii())
        doctor = entry.human_result({'status': 'never_seen', 'jev': status}, 'doctor')
        self.assertIn('Akıllı bağlam desteği (Jev): açık, sağlayıcı: openrouter (otomatik bağlam: kapalı)', doctor)
        # The key later disappears: the saved provider stays, the warning names the variable and the switch.
        missing = self.ok('status')
        self.assertEqual(missing['provider'], 'openrouter')
        self.assertIn('OPENROUTER_API_KEY is not set', missing['warning'])
        self.assertIn('jev on --provider typesafe', missing['warning'])
        self.assertIn('jev on --provider typesafe', entry.human_result(missing, 'jev'))

    def test_an_automatic_openrouter_choice_is_explained_with_the_way_out(self):
        result = self.ok('shadow', OPENROUTER_API_KEY=OR_KEY)
        self.assertEqual(result['provider_choice']['reason'], 'openrouter_key_found')
        notice = result['provider_choice_notice']
        for expected in ('chosen automatically', 'OPENROUTER_API_KEY', 'no provider was saved before',
                         'beyin.py jev shadow --provider typesafe'):
            self.assertIn(expected, notice)
        import importlib.util
        spec = importlib.util.spec_from_file_location('v3_jev_openrouter_entry_choice', ENTRY)
        entry = importlib.util.module_from_spec(spec); spec.loader.exec_module(entry)
        human = entry.human_result(result, 'jev')
        self.assertIn('Saglayici kendiliginden secildi: openrouter', human)
        self.assertIn('beyin.py jev shadow --provider typesafe', human)
        self.assertTrue(human.isascii())
        # A saved or explicit provider is not an automatic choice and says nothing of the kind.
        for arguments in (('on',), ('on', '--provider', 'openrouter')):
            again = self.ok(*arguments, OPENROUTER_API_KEY=OR_KEY)
            self.assertNotIn('provider_choice_notice', again)
            self.assertNotIn('kendiliginden', entry.human_result(again, 'jev'))
        typesafe = self.ok('on', '--provider', 'typesafe', TYPESAFE_API_KEY=TS_KEY)
        self.assertNotIn('provider_choice_notice', typesafe)

    def test_no_key_keeps_todays_typesafe_default_without_saving_it(self):
        result = self.ok('shadow')
        self.assertEqual((result['provider'], result['provider_choice']['reason']), ('typesafe', 'no_key_found'))
        self.assertIn('TYPESAFE_API_KEY', result['warning'])
        self.assertIn('OPENROUTER_API_KEY', result['provider_hint'])
        self.assertEqual(json.loads((self.state / 'jev.json').read_text(encoding='utf-8')), dict(mode='shadow'))
        both = self.ok('on', TYPESAFE_API_KEY=TS_KEY, OPENROUTER_API_KEY=OR_KEY)
        self.assertEqual((both['provider'], both['provider_choice']['reason']), ('typesafe', 'typesafe_key_found'))
        kept = self.ok('on', OPENROUTER_API_KEY=OR_KEY)  # typesafe is saved now
        self.assertEqual((kept['provider'], kept['provider_choice']['reason']), ('typesafe', 'saved'))

    def test_model_pin_and_option_errors(self):
        pinned = self.ok('on', '--provider', 'openrouter', '--model', 'typesafe/jev-1.13', OPENROUTER_API_KEY=OR_KEY)
        self.assertEqual(pinned['openrouter']['model'], 'typesafe/jev-1.13')
        before = (self.state / 'jev.json').read_bytes()
        for arguments, message in ((('on', '--model', 'openai/gpt-5'), 'openrouter_model_invalid'),
                                   (('on', '--base-url', 'http://127.0.0.1:8765'), 'laya_option_requires_laya_provider'),
                                   (('on', '--provider', 'typesafe', '--model', 'typesafe/jev-1.13'), 'laya_option_requires_laya_provider')):
            with self.subTest(arguments=arguments):
                result = self.cli(*arguments, OPENROUTER_API_KEY=OR_KEY)
                self.assertEqual(result.returncode, 1)
                error = json.loads(result.stderr)
                self.assertIn(message, error['message'])
                if message == 'openrouter_model_invalid':
                    self.assertIn('typesafe/jev-1.14', error['hint'])
                self.assertEqual((self.state / 'jev.json').read_bytes(), before)
        self.assertEqual(self.ok('status', '--check', OPENROUTER_API_KEY=OR_KEY)['server'], dict(checked=False, reason='not_applicable'))


if __name__ == '__main__':
    unittest.main()
