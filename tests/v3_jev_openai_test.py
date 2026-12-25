"""OpenAI's Decisions API as an optional Jev provider: explicit opt-in, translation, shadow until measured, rollback.

Offline: every transport is a fake that answers in the shape the API reference documents for
POST /v1/decisions (developers.openai.com/api/reference/resources/decisions/methods/create, read
2026-12-16): a top-level `model`, `answers` as a list matched by `name` (`predicate` with
`probability`; `score` with `score`, `confidence` and `probabilities` rows of value/label/probability;
`choice` with `choice`, `confidence` and value/probability rows; `refusal`), and `usage` with
input_tokens/output_tokens. No live answer was seen: these tests pin the translation and the safety
rules, never model quality. No OpenAI model has a measured THRESHOLDS row, so every `on` runs as shadow.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.request
from unittest.mock import patch

from v3_package_helpers import ROOT, isolated_env, run_python, unhurried_advisor, windows_runtime_env

SCRIPTS = ROOT / 'template/.claude/scripts'
CLI = ROOT / 'scripts/beyin_v3.py'
ENTRY = ROOT / 'scripts/beyin_entry.py'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client

OPENAI_KEY = 'MARKEROPENAIKEYNEVERREAL'
GEMINI_KEY = 'MARKERGEMINIKEYNEVERREAL'
TS_KEY = 'MARKERTSKEYNEVERREAL'
OR_KEY = 'MARKERORKEYNEVERREAL'
QUERY = 'MARKERQUERY how do we deploy the quartz site'
ENDPOINT = 'https://api.openai.com/v1/decisions'
LUNA = 'gpt-6-luna'
SNAPSHOT = 'gpt-6-luna-2026-09-29'
# A row a future measurement could add; patched in only to show the mechanism, never shipped.
MEASURED_ROW = dict(gate=0.25, keep=0.4, rescue=0.6, confidence=0.8, verified=True)
SCORE_ROWS = (0.032558503251935794, 0.13541510212183694, 0.8320263946262272)


def openai_answer(question, probability=0.9, score=1.8):
    """One answer in the documented Decisions shape for one named question."""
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


def openai_reply(body, model=LUNA, answers=None):
    return dict(model=model, answers=[openai_answer(q) for q in body['questions']] if answers is None else answers,
                usage=dict(input_tokens=318, input_tokens_details=dict(cached_tokens=0, cache_write_tokens=0),
                           output_tokens=0, output_tokens_details=dict(reasoning_tokens=0), total_tokens=318))


class Fake:
    """Records every call; answers like the OpenAI Decisions API unless a test overrides `reply`."""

    def __init__(self):
        self.calls, self.reply = [], None

    def __call__(self, endpoint, body, key, timeout):
        self.calls.append(dict(endpoint=endpoint, body=body, key=key, timeout=timeout))
        if self.reply is not None:
            return self.reply(body)
        if 'state' in body or not isinstance(body.get('questions'), list):
            raise ValueError('not_the_decisions_shape')
        return openai_reply(body)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / 'state'
        self.environ(OPENAI_API_KEY=OPENAI_KEY)

    def environ(self, **values):
        patcher = patch.dict(os.environ, {**windows_runtime_env(), **values}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def measured(self, model=LUNA):
        patcher = patch.dict(client.THRESHOLDS, {('openai', model): dict(MEASURED_ROW)})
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
        return [('retrieval', QUERY, self.cards(), None), ('memory_review', QUERY, self.cards(), ['Requested relationship']),
                ('evidence_review', QUERY, self.cards(1), ['Do the quotes support the claim?']),
                ('auto_context', QUERY, self.notes(), None), ('answer_check', '', self.items(), None),
                ('memory_assessment', '', self.memory(), None)]

    def evaluate(self, purpose='retrieval', query=QUERY, candidates=None, facets=None, transport=None, **kw):
        return client.evaluate(self.state, query, self.cards() if candidates is None else candidates, purpose=purpose,
                               facets=facets, transport=transport, **kw)

    def log_text(self):
        path = self.state / 'jev-calls.jsonl'
        return path.read_text(encoding='utf-8') if path.exists() else ''

    def cache_text(self):
        folder = self.state / '.cache/jev'
        return ''.join(p.read_text(encoding='utf-8') for p in folder.glob('*.json')) if folder.exists() else ''


class ExplicitChoiceTest(Case):
    def test_an_openai_key_alone_never_sends_anything_to_openai(self):
        self.environ(OPENAI_API_KEY=OPENAI_KEY, TYPESAFE_API_KEY=TS_KEY, OPENROUTER_API_KEY=OR_KEY, GEMINI_API_KEY=GEMINI_KEY)
        for config in ({}, dict(mode='shadow'), dict(mode='on', provider='typesafe'), dict(mode='on', provider='openrouter'),
                       dict(mode='on', provider='google'), dict(mode='on', provider='vercel')):
            with self.subTest(config=config):
                if config:
                    self.write(config)
                fake = Fake()
                self.evaluate(transport=fake)
                self.assertFalse([c for c in fake.calls if c['endpoint'] == ENDPOINT or c['key'] == OPENAI_KEY])
                self.assertNotIn('openai', client.status(self.state))

    def test_choosing_openai_saves_a_block_and_says_nothing_is_measured(self):
        status = client.set_mode(self.state, 'shadow', provider='openai')
        self.assertEqual(self.saved(), dict(mode='shadow', provider='openai', openai=dict(model=LUNA)))
        self.assertEqual((status['mode'], status['provider']), ('shadow', 'openai'))
        self.assertEqual(status['openai'], dict(model=LUNA, endpoint=ENDPOINT, measured_models=[]))
        self.assertEqual((status['key_variable'], status['key_present']), ('OPENAI_API_KEY', True))
        self.assertEqual((status['calibration'], status['auto_context_applied']),
                         ('jev_thresholds_unverified_for_openai', False))
        self.assertNotIn(OPENAI_KEY, json.dumps(status))

    def test_model_option_is_validated_and_only_model_applies(self):
        for model in ('gpt-4o', 'gemini-decision-2', 'gpt-6-luna-latest', 'typesafe/jev-1.14'):
            with self.subTest(model=model), self.assertRaisesRegex(ValueError, 'openai_model_invalid'):
                client.set_mode(self.state, 'on', provider='openai', laya=dict(model=model))
        with self.assertRaisesRegex(ValueError, 'laya_option_requires_laya_provider'):
            client.set_mode(self.state, 'on', provider='openai', laya=dict(base_url='http://127.0.0.1:8765'))
        self.assertFalse((self.state / 'jev.json').exists())
        client.set_mode(self.state, 'on', provider='openai', laya=dict(model=SNAPSHOT))
        self.assertEqual(self.saved(), dict(mode='on', provider='openai', openai=dict(model=SNAPSHOT)))
        client.set_mode(self.state, 'on', laya=dict(model=LUNA))
        self.assertEqual(self.saved()['openai'], dict(model=LUNA))

    def test_other_providers_never_read_the_openai_key(self):
        for provider in ('typesafe', 'google', 'openrouter'):
            with self.subTest(provider=provider):
                client.set_mode(self.state, 'on', provider=provider)
                fake = Fake()
                self.assertEqual(self.evaluate(transport=fake)['diagnostics'], ['credentials_missing'])
                self.assertFalse(fake.calls)
                self.assertFalse(client.status(self.state)['key_present'])


class TranslationTest(Case):
    def test_every_purpose_sends_the_jev_questions_as_named_decisions_questions(self):
        self.environ(OPENAI_API_KEY=OPENAI_KEY, TYPESAFE_API_KEY=TS_KEY, TYPESAFE_BASE_URL='https://marker.invalid')
        kinds = dict(noul='predicate', score='score', choice='choice')
        for purpose, query, candidates, facets in self.requests():
            with self.subTest(purpose=purpose):
                native, openai = Fake(), Fake()
                native.reply = lambda body: dict(model='jev-1.13.0', answers={
                    n: dict(type='noul', noul=0.9) if q['type'] == 'noul' else
                    dict(type='score', score=1.8, probabilities={'0': 0.05, '1': 0.08, '2': 0.87}) if q['type'] == 'score' else
                    dict(type='choice', choice=list(q['criteria'])[0], confidence=0.8,
                         probabilities={k: 0.8 if i == 0 else 0.2 / (len(q['criteria']) - 1) for i, k in enumerate(q['criteria'])})
                    for n, q in body['questions'].items()})
                client.set_mode(self.state, 'shadow', provider='typesafe', enable=['auto_context'])
                self.assertFalse(self.evaluate(purpose, query, candidates, facets, transport=native)['degraded'])
                client.set_mode(self.state, 'shadow', provider='openai')
                after = self.evaluate(purpose, query, candidates, facets, transport=openai)
                self.assertFalse(after['degraded'], after['diagnostics'])
                sent = openai.calls[0]
                self.assertEqual((sent['endpoint'], sent['key']), (ENDPOINT, OPENAI_KEY))
                jev_body = native.calls[0]['body']
                self.assertEqual(set(sent['body']), {'model', 'input', 'questions'})
                self.assertEqual(sent['body']['model'], LUNA)
                self.assertEqual(json.loads(sent['body']['input']), jev_body['state'])
                self.assertEqual([q['name'] for q in sent['body']['questions']], list(jev_body['questions']))
                for question in sent['body']['questions']:
                    original = jev_body['questions'][question['name']]
                    self.assertEqual(question['type'], kinds[original['type']])
                    self.assertEqual(question['instructions'], original['instructions'])
                    if original['type'] == 'score':
                        self.assertEqual(question['levels'], [dict(label=str(i), description=text)
                                                              for i, text in enumerate(original['criteria'])])
                    elif original['type'] == 'choice':
                        self.assertEqual(question['choices'], [dict(value=v, description=text)
                                                               for v, text in original['criteria'].items()])
                    else:
                        self.assertEqual(set(question), {'type', 'name', 'instructions'})
                self.assertEqual((after['mode'], after['reported_model']), ('shadow', LUNA))
                self.assertEqual(after['usage'], dict(input_tokens=318, output_tokens=0))
                self.assertEqual(after['calibration'], 'unverified_for_model')

    def test_answers_map_back_to_scores_nouls_and_choices_in_any_order(self):
        client.set_mode(self.state, 'shadow', provider='openai', enable=['auto_context'])
        auto = self.evaluate('auto_context', candidates=self.notes(), transport=Fake())
        self.assertEqual(auto['scores'], dict(topical=0.9, k0=0.9, k1=0.9))
        retrieval = self.evaluate(facets=['A', 'B'], transport=Fake())
        self.assertEqual(retrieval['scores'], dict(c0=1.8, c1=1.8))
        reversed_order = Fake()
        reversed_order.reply = lambda body: openai_reply(body, answers=[openai_answer(q) for q in reversed(body['questions'])])
        answer = self.evaluate('answer_check', '', self.items(), transport=reversed_order)
        self.assertFalse(answer['degraded'], answer['diagnostics'])
        self.assertEqual(answer['relations']['k1']['choice'], 'supports')
        self.assertAlmostEqual(answer['relations']['k1']['probabilities']['supports'], 0.8)
        self.assertFalse(answer['confidence_provenance']['used_for_selection'])

    def test_bad_answers_fall_back_to_the_local_result(self):
        client.set_mode(self.state, 'shadow', provider='openai')

        def edit(change):
            def reply(body):
                raw = openai_reply(body)
                change(raw)
                return raw
            return reply

        def relabel(raw):
            raw['answers'][0]['probabilities'][0]['label'] = '2'

        def duplicate(raw):
            raw['answers'][1]['name'] = raw['answers'][0]['name']

        def unbalanced(raw):
            raw['answers'][0]['probabilities'][0]['probability'] = 0.5

        def foreign_kind(raw):
            raw['answers'][0]['type'] = 'noul'

        cases = ((lambda body: dict(model=LUNA, answers={}), 'answers_not_list'),
                 (lambda body: [], 'answers_not_list'),
                 (lambda body: openai_reply(body, answers=[]), 'answer_keys_mismatch'),
                 (lambda body: openai_reply(body, answers=[dict(type='refusal', name=q['name']) for q in body['questions']]),
                  'answer_refusal'),
                 (edit(relabel), 'probability_keys'), (edit(duplicate), 'answer_keys_mismatch'),
                 (edit(unbalanced), 'probability_sum'), (edit(foreign_kind), 'answer_type'),
                 (lambda body: openai_reply(body, model='gpt-6-sol'), 'model_mismatch'))
        for reply, issue in cases:
            with self.subTest(issue=issue):
                fake = Fake(); fake.reply = reply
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
                fake = Fake(); fake.reply = lambda body: openai_reply(body, model=reported)
                result = self.evaluate(transport=fake)
                self.assertEqual((result['degraded'], result.get('answer_issue')),
                                 (not accepted, None if accepted else 'model_mismatch'))

    def test_an_answer_without_a_model_is_kept_but_never_applied(self):
        self.measured()
        client.set_mode(self.state, 'on', provider='openai')
        fake = Fake()
        fake.reply = lambda body: {k: v for k, v in openai_reply(body).items() if k != 'model'}
        result = self.evaluate(transport=fake)
        self.assertFalse(result['degraded'], result['diagnostics'])
        self.assertIsNone(result['reported_model'])
        self.assertEqual((result['mode'], result['calibration']), ('shadow', 'unverified_for_model'))


class CalibrationTest(Case):
    """No OpenAI model is measured: `on` is read as `shadow` on every path until a row is added."""

    def test_no_openai_row_ships(self):
        self.assertEqual([k for k in client.THRESHOLDS if k[0] == 'openai'], [])
        for model in (LUNA, SNAPSHOT, None):
            with self.subTest(model=model):
                self.assertFalse(client.thresholds('openai', model)['verified'])

    def test_on_runs_as_shadow_on_every_purpose_and_from_the_cache(self):
        status = client.set_mode(self.state, 'on', provider='openai', enable=['auto_context'])
        self.assertEqual((status['mode'], status['calibration'], status['auto_context_applied']),
                         ('on', 'jev_thresholds_unverified_for_openai', False))
        for purpose, query, candidates, facets in self.requests():
            fake = Fake()
            for expected_hit in (False, True):
                with self.subTest(purpose=purpose, cache_hit=expected_hit):
                    result = self.evaluate(purpose, query, candidates, facets, transport=fake)
                    self.assertFalse(result['degraded'], result['diagnostics'])
                    self.assertEqual(result['cache_hit'], expected_hit)
                    self.assertEqual((result['mode'], result['calibration']), ('shadow', 'unverified_for_model'))
                    self.assertIn('model_unverified', result['diagnostics'])
                    self.assertFalse(result['confidence_provenance']['used_for_selection'])
            self.assertEqual(len(fake.calls), 1)

    def test_a_measured_row_applies_only_to_the_model_the_answer_reports(self):
        self.measured(LUNA)
        status = client.set_mode(self.state, 'on', provider='openai')
        self.assertEqual((status['calibration'], status['auto_context_applied']), ('checked_per_answer', True))
        applied = self.evaluate(transport=Fake())
        self.assertEqual((applied['mode'], applied['calibration']), ('on', 'measured'))
        answer = self.evaluate('answer_check', '', self.items(), transport=Fake())
        self.assertTrue(answer['confidence_provenance']['used_for_selection'])
        snapshot = Fake()
        snapshot.reply = lambda body: openai_reply(body, model=SNAPSHOT)
        moved = self.evaluate(facets=['snapshot'], transport=snapshot)
        self.assertFalse(moved['degraded'], moved['diagnostics'])
        self.assertEqual((moved['mode'], moved['calibration'], moved['reported_model']), ('shadow', 'unverified_for_model', SNAPSHOT))

    def test_switching_model_never_reuses_another_models_cached_answer(self):
        client.set_mode(self.state, 'on', provider='openai', laya=dict(model=LUNA))
        self.evaluate(transport=Fake())
        client.set_mode(self.state, 'on', laya=dict(model=SNAPSHOT))
        fake = Fake()
        fake.reply = lambda body: openai_reply(body, model=SNAPSHOT)
        self.assertFalse(self.evaluate(transport=fake)['cache_hit'])
        self.assertEqual(fake.calls[0]['body']['model'], SNAPSHOT)


class KeyAndCacheTest(Case):
    def test_missing_key_degrades_without_a_call_and_never_borrows_another_key(self):
        self.environ(TYPESAFE_API_KEY=TS_KEY, OPENROUTER_API_KEY=OR_KEY, GEMINI_API_KEY=GEMINI_KEY)
        client.set_mode(self.state, 'shadow', provider='openai')
        fake = Fake()
        result = self.evaluate(transport=fake)
        self.assertEqual(result['diagnostics'], ['credentials_missing'])
        self.assertFalse(fake.calls)
        self.assertFalse(client.status(self.state)['key_present'])

    def test_env_file_supplies_the_key_only_for_openai(self):
        self.environ()
        env_file = self.root / 'keys.env'
        env_file.write_text('export OPENAI_API_KEY="%s"\n' % OPENAI_KEY, encoding='utf-8')
        self.write(dict(mode='shadow', provider='openai', openai=dict(model=LUNA), env_file=str(env_file)))
        fake = Fake()
        self.assertFalse(self.evaluate(transport=fake)['degraded'])
        self.assertEqual(fake.calls[0]['key'], OPENAI_KEY)
        for provider in ('typesafe', 'google'):
            with self.subTest(provider=provider):
                self.write(dict(mode='shadow', provider=provider, google={}, env_file=str(env_file)))
                self.assertEqual(self.evaluate(transport=Fake())['diagnostics'], ['credentials_missing'])

    def test_the_key_and_note_text_never_reach_log_or_cache_and_the_cache_is_reused(self):
        client.set_mode(self.state, 'shadow', provider='openai')
        fake = Fake()
        first = self.evaluate(transport=fake)
        second = self.evaluate(transport=fake)
        self.assertTrue(second['cache_hit'])
        self.assertEqual((len(fake.calls), second['scores'], second['reported_model']), (1, first['scores'], LUNA))
        for text in (self.log_text(), self.cache_text()):
            self.assertNotIn(OPENAI_KEY, text)
            self.assertNotIn('MARKERCARD', text)
            self.assertNotIn('MARKERQUERY', text)
        self.assertIn('"provider": "openai"', self.log_text())
        self.assertIn('"reported_model": "%s"' % LUNA, self.log_text())

    def test_a_cached_answer_is_not_shared_with_another_provider(self):
        self.environ(OPENAI_API_KEY=OPENAI_KEY, GEMINI_API_KEY=GEMINI_KEY)
        client.set_mode(self.state, 'shadow', provider='openai')
        self.evaluate(transport=Fake())
        client.set_mode(self.state, 'shadow', provider='google')
        gemini = Fake()
        gemini.reply = lambda body: dict(answers={n: dict(type='score', score=1.8, probabilities={'0': 0.05, '1': 0.08, '2': 0.87})
                                                  for n in body['questions']})
        self.assertFalse(self.evaluate(transport=gemini)['cache_hit'])
        self.assertEqual(len(gemini.calls), 1)


class WireTest(Case):
    def test_the_real_transport_sends_a_bearer_key_and_refuses_redirects(self):
        seen = {}

        class Response:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n): return b'{"answers": []}'

        class Opener:
            def __init__(self, handlers): self.handlers = handlers
            def open(self, request, timeout):
                seen.update(url=request.full_url, headers=dict(request.header_items()), body=request.data, timeout=timeout)
                return Response()

        def build_opener(*handlers):
            seen['handlers'] = handlers
            return Opener(handlers)

        with patch.object(urllib.request, 'build_opener', build_opener):
            client._transport(ENDPOINT, dict(model=LUNA, input='{}', questions=[]), OPENAI_KEY, 2.0)
        self.assertEqual(seen['url'], ENDPOINT)
        headers = {k.lower(): v for k, v in seen['headers'].items()}
        self.assertEqual(headers['authorization'], 'Bearer ' + OPENAI_KEY)
        self.assertNotIn('x-goog-api-key', headers)
        self.assertNotIn(OPENAI_KEY.encode(), seen['body'])
        self.assertTrue(any(isinstance(h, client._NoRedirect) for h in seen['handlers']))

    def test_base_url_and_typesafe_base_url_never_redirect_openai(self):
        self.environ(OPENAI_API_KEY=OPENAI_KEY, TYPESAFE_BASE_URL='https://marker.invalid')
        self.write(dict(mode='shadow', provider='openai', openai=dict(model=LUNA), base_url='https://other.invalid'))
        fake = Fake()
        self.evaluate(transport=fake)
        self.assertEqual(fake.calls[0]['endpoint'], ENDPOINT)


class RollbackTest(Case):
    PREVIOUS = set(client.DEFAULTS) | {'env_file', 'laya', 'openrouter', 'google'}

    def test_an_openai_config_always_carries_a_block_older_releases_reject(self):
        client.set_mode(self.state, 'shadow', provider='openai')
        written = self.saved()
        self.assertIn('openai', written)
        self.assertTrue(set(written) - self.PREVIOUS)
        self.assertNotIn('model', written)

    def test_bad_blocks_turn_the_advisor_off_before_any_call(self):
        fake = Fake()
        for block in (dict(model='gpt-4o'), dict(model='gemini-decision-2'), dict(model=LUNA, url='x'),
                      dict(model=''), [], 'x'):
            with self.subTest(block=block):
                self.write(dict(mode='shadow', provider='openai', openai=block))
                self.assertFalse(client.inspect_config(self.state)['valid'])
                self.assertEqual(self.evaluate(transport=fake)['diagnostics'], ['config_invalid'])
        self.assertFalse(fake.calls)
        # Without a block the name can come from 3.29.0, which sent it to TypeSafe: not a choice of OpenAI.
        self.write(dict(mode='shadow', provider='openai'))
        self.assertEqual(self.evaluate(transport=fake)['diagnostics'], ['config_invalid'])
        self.assertFalse(fake.calls)

    def test_switching_back_keeps_the_block_and_restores_jev(self):
        client.set_mode(self.state, 'shadow', provider='openai')
        client.set_mode(self.state, 'on', provider='typesafe')
        self.assertEqual(self.saved()['openai'], dict(model=LUNA))
        self.assertEqual(client.load_config(self.state)['model'], 'jev-1.13.0')


class EngineTest(Case):
    """auto_context on a real store: an unmeasured model never changes the delivered context."""

    def setUp(self):
        super().setUp()
        unhurried_advisor(self, advisor)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.state = self.store.state_dir
        for ident, text in (('pricing', 'Quartz pricing: deploy the yearly plan at ninety dollars.'),
                            ('deploy', 'Quartz deploy steps: push to main, the site server pulls.'),
                            ('rollback', 'Undo a release: revert the previous commit, then deploy again.')):
            path = self.vault / (ident + '.md')
            path.write_text(text, encoding='utf-8')
            self.store.ingest(dict(id=ident, title=ident, text=text, source=path.name, project='quartz'))

    def fake(self):
        values = dict(pricing=0.05, deploy=0.95, rollback=0.9)

        def reply(body):
            notes = json.loads(body['input']).get('notes', {})
            return openai_reply(body, answers=[
                dict(type='predicate', name=q['name'], probability=values.get(notes.get(q['name'], {}).get('title'), 0.9))
                for q in body['questions']])
        fake = Fake(); fake.reply = reply
        return fake

    def test_auto_context_on_keeps_the_local_context_while_unmeasured(self):
        client.set_mode(self.state, 'on', provider='openai', enable=['auto_context'])
        query = 'how do we deploy the quartz site'
        local = self.store.context_for('claude', query, strict=True)
        fake = self.fake()
        delivered = advisor.auto_context(self.store, 'claude', query, local, budget_chars=6000, transport=fake)
        self.assertEqual(delivered, local)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0]['endpoint'], ENDPOINT)

    def test_on_keeps_a_local_only_result_when_nothing_can_be_sent(self):
        # A loose match that may not leave the machine: with no card to judge, an unmeasured model
        # must not drop it, or `on` would differ from shadow without any answer.
        path = self.vault / 'secretplan.md'
        path.write_text('Harbor migration checklist with server steps.', encoding='utf-8')
        self.store.ingest(dict(id='secretplan', title='secretplan', text=path.read_text(encoding='utf-8'), source=path.name,
                               project='harbor', remote_allowed=False))
        query = 'harbor banana papaya migration'
        ids = lambda result: [r['id'] for r in result['records']]
        local = ids(self.store.retrieve(query, project='harbor', limit=5, budget_chars=8000))
        self.assertEqual(local, ['secretplan'])
        for mode in ('shadow', 'on'):
            with self.subTest(mode=mode):
                client.set_mode(self.state, mode, provider='openai')
                fake = self.fake()
                result = advisor.advise_context(self.store, query, project='harbor', transport=fake)
                self.assertFalse(fake.calls)
                self.assertEqual((ids(result), result['jev']['mode']), (local, 'shadow'))
        # A measured provider keeps its rule: a local-only note needs a strict local match in `on`.
        for provider, model in (('typesafe', None), ('openrouter', '~typesafe/jev-latest'), ('google', 'gemini-decision-2')):
            with self.subTest(provider=provider):
                client.set_mode(self.state, 'on', provider=provider, laya=dict(model=model) if model else None)
                result = advisor.advise_context(self.store, query, project='harbor', transport=self.fake())
                self.assertEqual((ids(result), result['jev']['mode']), ([], 'on'))

    def test_auto_context_on_would_apply_a_measured_reported_model(self):
        query = 'how do we deploy the quartz site'
        local = self.store.context_for('claude', query, strict=True)
        ids = lambda context: [r['id'] for r in context['records']]
        self.assertIn('pricing', ids(local))
        self.measured(LUNA)
        client.set_mode(self.state, 'on', provider='openai', enable=['auto_context'])
        delivered = advisor.auto_context(self.store, 'claude', query, local, budget_chars=6000, transport=self.fake())
        self.assertNotIn('pricing', ids(delivered))
        self.assertIn('deploy', ids(delivered))


def load_module(name, path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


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
        self.assertNotIn(OPENAI_KEY.encode(), result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_the_argument_parser_mirrors_the_client(self):
        cli = load_module('v3_jev_openai_cli', CLI)
        self.assertEqual(cli.JEV_PROVIDERS, client.PROVIDERS)
        self.assertIn('openai', cli.JEV_PROVIDERS)
        self.assertEqual(cli.OPENAI_MODEL.pattern, client.OPENAI_MODEL.pattern)

    def test_on_is_saved_but_named_as_unmeasured(self):
        shadow = self.ok('shadow', '--provider', 'openai', OPENAI_API_KEY=OPENAI_KEY)
        self.assertEqual((shadow['mode'], shadow['provider'], shadow['calibration']),
                         ('shadow', 'openai', 'jev_thresholds_unverified_for_openai'))
        self.assertIn('api.openai.com/v1/decisions', shadow['provider_notice'])
        on = self.ok('on', '--provider', 'openai', OPENAI_API_KEY=OPENAI_KEY)
        self.assertEqual((on['mode'], on['openai']['model'], on['auto_context_applied']), ('on', LUNA, False))
        self.assertIn('even with jev on', on['calibration_notice'])
        entry = load_module('v3_jev_openai_entry', ENTRY)
        human = entry.human_result(on, 'jev')
        self.assertIn('Sağlayıcı: openai (OpenAI Decisions API; model ' + LUNA + ')', human)
        self.assertIn('OpenAI modeli ' + LUNA + ' ölçülmedi', human)
        self.assertTrue(entry.turkish_to_ascii(human).isascii())

    def test_a_snapshot_is_accepted_and_a_foreign_model_is_refused(self):
        pinned = self.ok('on', '--provider', 'openai', '--model', SNAPSHOT, OPENAI_API_KEY=OPENAI_KEY)
        self.assertEqual(pinned['openai']['model'], SNAPSHOT)
        foreign = self.cli('on', '--provider', 'openai', '--model', 'gpt-4o', OPENAI_API_KEY=OPENAI_KEY)
        self.assertEqual(foreign.returncode, 2)
        laya_name = self.cli('on', '--provider', 'openai', '--model', 'multilingual', OPENAI_API_KEY=OPENAI_KEY)
        self.assertEqual(laya_name.returncode, 1)
        self.assertEqual(json.loads(laya_name.stderr)['message'], 'openai_model_invalid')
        self.assertEqual(json.loads((self.state / 'jev.json').read_text(encoding='utf-8'))['openai'], dict(model=SNAPSHOT))

    def test_missing_key_is_named(self):
        result = json.loads(self.cli('shadow', '--provider', 'openai').stdout)
        self.assertEqual(result['warning'], 'OPENAI_API_KEY is not set; calls degrade to local results.')


if __name__ == '__main__':
    unittest.main()
