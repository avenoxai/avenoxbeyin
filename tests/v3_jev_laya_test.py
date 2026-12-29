from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from local_server import ThreadingHTTPServer
from v3_package_helpers import unhurried_advisor
from v3_jev_openrouter_test import Case
from v3_jev_auto_context_test import StoreCase as NoteStore, advisor, client, restricted_notes, runtime
import beyin_v3_jev_contracts as contracts
import beyin_v3_laya as laya
from beyin_v3_memory_assessment import assess_memory

TYPESAFE_KEY = 'MARKERTYPESAFEKEY'
LAYA_KEY = 'MARKERLAYAKEY'
SECRET = 'sk-' + 'a' * 40
PROXY_NAMES = ('HTTP_PROXY', 'http_proxy', 'HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy')

def closed_port():
    probe = socket.socket()
    probe.bind(('127.0.0.1', 0))
    port = probe.getsockname()[1]
    probe.close()
    return port

class FakeLaya:
    def __init__(self, cleanup):
        self.hits, self.gets, self.status = [], [], {}
        self.routing, self.tokens, self.delay, self.wait = None, 50, 0, None
        self.noul = lambda state: 0.9 if 'RELEVANT' in json.dumps(state, ensure_ascii=False) else 0.1
        self.active = self.peak = 0
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, code, payload):
                data = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                outer.gets.append(dict(path=self.path, headers=dict(self.headers)))
                self.reply(200, dict(status='ok', loaded=['english', 'multilingual', 'Bad Name'], device='mps'))

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)))
                with outer.lock:
                    index = len(outer.hits)
                    outer.hits.append(dict(path=self.path, headers=dict(self.headers), body=body))
                    outer.active += 1
                    outer.peak = max(outer.peak, outer.active)
                # Mark completion before the reply lets the client start the next request.
                try:
                    if outer.wait is not None:
                        outer.wait.wait(10)
                    time.sleep(outer.delay)
                    code = outer.status.get(index, 200)
                    payload = outer.answer(body) if code == 200 else dict(detail='PRIVATE server detail')
                finally:
                    with outer.lock:
                        outer.active -= 1
                self.reply(code, payload)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
        cleanup(self.server.server_close)
        cleanup(self.server.shutdown)
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]

    def reset(self):
        self.hits.clear()
        self.gets.clear()
        self.status.clear()
        self.routing, self.tokens, self.delay, self.wait = None, 50, 0, None
        self.noul = lambda state: 0.9 if 'RELEVANT' in json.dumps(state, ensure_ascii=False) else 0.1
        self.active = self.peak = 0

    def answer(self, body):
        answers = {}
        for ident, question in body['questions'].items():
            action = dict(act_probability=1.0)
            if question['type'] == 'noul':
                value = round(self.noul(body['state']), 4)
                answers[ident] = dict(type='noul', noul=value, confidence=max(value, 1 - value),
                                      answer_confidence=max(value, 1 - value), action=action)
            elif question['type'] == 'score':
                answers[ident] = dict(type='score', score=1.6, probabilities={'0': 0.1, '1': 0.2, '2': 0.7},
                                      legend={str(i): c for i, c in enumerate(question['criteria'])},
                                      confidence=0.2345, answer_confidence=0.7, action=action)
            else:
                keys = list(question['criteria'])
                rest = round(0.2 / (len(keys) - 1), 4)
                # Laya's `confidence` on a choice is normalized entropy, deliberately not max(p).
                answers[ident] = dict(type='choice', choice=keys[0], confidence=0.1234, answer_confidence=0.8,
                                      probabilities={k: 0.8 if k == keys[0] else rest for k in keys}, action=action)
        return dict(model='laya-rl-agent', answers=answers, usage=dict(input_tokens=self.tokens, output_tokens=0),
                    routing=dict(model=self.routing or body.get('model'), repo='fake', reason='explicit'))

    def bodies(self):
        return [hit['body'] for hit in self.hits]

class LayaCase(Case):
    KEYS = dict(TYPESAFE_API_KEY=TYPESAFE_KEY, TYPESAFE_BASE_URL='https://marker.invalid')

    @classmethod
    def setUpClass(cls):
        cls.laya = FakeLaya(cls.addClassCleanup)

    def setUp(self):
        super().setUp()
        self.laya.reset()

    def config(self, mode='shadow', url=None, **kw):
        return client.set_mode(self.state, mode, provider='laya', laya=dict(base_url=url or self.laya.url), **kw)

    def hand_edit(self, **changes):
        self.write(dict(self.saved(), **changes))

    def cache_files(self):
        return list((self.state / '.cache/jev').glob('*.json'))

class ConfigTest(LayaCase):
    def test_laya_block_is_written_with_the_pinned_defaults(self):
        status = client.set_mode(self.state, 'shadow', provider='laya')
        self.assertEqual(self.saved(), dict(mode='shadow', provider='laya', laya=dict(base_url='http://127.0.0.1:8765', model='multilingual')))
        self.assertEqual(status['laya'], dict(base_url='http://127.0.0.1:8765', model='multilingual', timeout=8.0))
        self.assertEqual((status['provider'], status['key_required'], status['endpoint_local']), ('laya', False, True))
        self.assertEqual(status['calibration'], 'jev_thresholds_unverified_for_laya')
        self.assertIs(status['auto_context_applied'], False)

    def test_block_validation_rejects_every_non_loopback_or_unknown_value(self):
        bad = [dict(base_url='http://example.com'), dict(base_url='https://api.typesafe.ai'),
               dict(base_url='http://localhost:8765'), dict(base_url='http://user:pw@127.0.0.1:8765'),
               dict(base_url='http://127.0.0.1:8765?x=1'), dict(base_url='http://127.0.0.1:99999'),
               dict(base_url='http://127.0.0.1:8765/other'), dict(base_url=8765), dict(model='jev-1.13.0'),
               dict(model='typed-decisions'), dict(timeout=11), dict(timeout=0), dict(timeout=float('nan')),
               dict(local_only_notes=True), dict(api_key='x')]
        for url in ('http://@127.0.0.1:8765', 'http://:@127.0.0.1:8765', 'https://@127.0.0.1:8765/v1',
                    'http://@[::1]:8765'):
            bad.append(dict(base_url=url))
            self.assertEqual(laya.health(url), {'reachable': False, 'code': 'endpoint_invalid'})
        good = [dict(base_url='http://[::1]:9000/'), dict(base_url='https://127.0.0.1:9000/v1', model='english', timeout=2)]
        for block in bad + [[], 'x'] + good:
            with self.subTest(block=block):
                self.write(dict(mode='shadow', provider='laya', laya=block))
                self.assertEqual(client.inspect_config(self.state)['valid'], block in good)

    def test_switching_back_to_typesafe_keeps_the_block_and_restores_jev(self):
        self.config()
        client.set_mode(self.state, 'shadow', laya=dict(model='english'))
        switched = client.set_mode(self.state, 'on', provider='typesafe')
        self.assertEqual(self.saved()['laya'], dict(base_url=self.laya.url, model='english'))
        config = client.load_config(self.state)
        self.assertEqual((config['base_url'], config['model'], config['timeout']), ('https://api.typesafe.ai', 'jev-1.13.0', 3.0))
        self.assertEqual(switched['provider'], 'typesafe')
        self.assertNotIn('laya', switched)
        self.assertEqual(client.set_mode(self.state, 'shadow', provider='laya')['laya']['model'], 'english')

    def test_saving_on_with_laya_is_refused_on_every_path(self):
        def refuse(**options):
            path = self.state / 'jev.json'
            before = path.read_bytes() if path.exists() else None
            with self.assertRaisesRegex(ValueError, 'laya_shadow_only'):
                client.set_mode(self.state, **options)
            self.assertEqual(path.read_bytes() if path.exists() else None, before)
        refuse(provider='laya', mode='on')
        refuse(provider='laya', mode='on', enable=['auto_context'], laya=dict(model='english'))
        self.config()
        for options in ({}, dict(enable=['auto_context']), dict(laya=dict(model='english'))):
            refuse(mode='on', **options)
        client.set_mode(self.state, 'on', provider='typesafe')
        refuse(provider='laya')
        self.assertEqual(client.set_mode(self.state, 'off', provider='laya')['mode'], 'off')

    def test_a_hand_edited_on_runs_as_shadow_and_status_says_so(self):
        self.config(enable=['auto_context'])
        self.hand_edit(mode='on')
        status = client.status(self.state)
        self.assertEqual((status['mode'], status['saved_mode'], status['config_valid']), ('shadow', 'on', True))
        self.assertIs(status['shadow_only'], True)
        self.assertEqual(status['mode_refused'], 'laya_shadow_only')
        self.assertIs(status['auto_context_applied'], False)
        advice = client.evaluate(self.state, '', self.items(1), purpose='answer_check')
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual(advice['mode'], 'shadow')
        self.assertIs(advice['confidence_provenance']['used_for_selection'], False)
        (self.state / 'jev.disabled').write_text('', encoding='utf-8')
        self.assertEqual(client.status(self.state)['mode'], 'off')
        (self.state / 'jev.disabled').unlink()
class IsolationTest(LayaCase):
    def test_typesafe_key_and_url_never_reach_laya(self):
        self.config()
        advice = client.evaluate(self.state, 'MARKERQUERY', self.cards(1))
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual(len(self.laya.hits), 1)
        hit = self.laya.hits[0]
        self.assertEqual(hit['path'], '/v1/systemone')
        self.assertNotIn('Authorization', hit['headers'])
        raw = json.dumps(self.laya.hits)
        self.assertNotIn(TYPESAFE_KEY, raw)
        self.assertNotIn('marker.invalid', raw)

    def test_laya_api_key_is_sent_as_bearer_and_never_shown(self):
        self.environ(TYPESAFE_API_KEY=TYPESAFE_KEY, LAYA_API_KEY=LAYA_KEY)
        self.config()
        client.evaluate(self.state, 'MARKERQUERY', self.cards(2))
        self.assertEqual([hit['headers'].get('Authorization') for hit in self.laya.hits], ['Bearer ' + LAYA_KEY] * 2)
        status = client.status(self.state)
        self.assertIs(status['key_present'], True)
        for key in (LAYA_KEY, TYPESAFE_KEY):
            self.assertNotIn(key, json.dumps(status))
            self.assertNotIn(key, (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8'))

    def test_environment_proxies_are_never_used(self):
        proxy = FakeLaya(self.addCleanup)
        self.environ(**{name: proxy.url for name in PROXY_NAMES})
        self.config()
        advice = client.evaluate(self.state, 'MARKERQUERY', self.cards(2))
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertTrue(client.probe(self.state)['reachable'])
        self.assertEqual((len(self.laya.hits), len(self.laya.gets)), (2, 1))
        self.assertEqual((proxy.hits, proxy.gets), ([], []))

class SplitTest(LayaCase):
    def test_digits_and_dense_text_cost_more_than_turkish_letters(self):
        self.assertEqual(laya.size_units('ışğ'), 3)
        self.assertEqual(laya.size_units('2026'), 8)
        self.assertEqual(laya.size_units('日'), 4)

    def test_a_long_prompt_is_clipped_but_each_note_is_whole_and_alone(self):
        notes = self.notes(3)
        prompt = ('MARKERPROMPT ' + 'uzun istem ' * 400)[:2000]
        body = client._context_body(dict(model='x'), prompt, notes)
        requests = laya.plan('auto_context', body, 'multilingual')
        self.assertEqual([outer for _, outer in requests], ['topical', 'k0', 'k1', 'k2'])
        for sub, outer in requests:
            state = sub['state']
            self.assertTrue(state['request'] and prompt.startswith(state['request']))
            expected = dict(request=state['request'])
            if outer != 'topical':
                expected['note'] = body['state']['notes'][outer]
            self.assertEqual(state, expected)
            self.assertLessEqual(laya._units(state), laya.STATE_UNITS['multilingual'])
        notes[0]['excerpt'] = 'x' * 2000
        with self.assertRaisesRegex(ValueError, 'laya_state_too_large'):
            laya.plan('auto_context', client._context_body(dict(model='x'), 'kisa istem burada', notes), 'multilingual')

    def test_review_and_retrieval_send_only_the_requested_candidate(self):
        self.config()
        cards = self.cards(2)
        for purpose, criteria in [('evidence_review', client.REVIEW_CRITERIA), ('retrieval', client.CRITERIA)]:
            self.laya.hits.clear()
            client.evaluate(self.state, 'claim', cards, facets=['check'], purpose=purpose)
            first, second = self.laya.bodies()
            for sub, card in zip([first, second], cards):
                candidate = sub['state']['candidate']
                self.assertEqual(candidate['statement'], card['statement'])
                self.assertNotIn('id', candidate)
                self.assertEqual(sub['questions']['q']['criteria'], list(criteria))
                if purpose == 'evidence_review':
                    self.assertEqual(sub['state']['check'], 'check')

class MergeTest(LayaCase):
    def test_answers_merge_into_the_jev_shape(self):
        self.config()
        advice = client.evaluate(self.state, '', self.items(3), purpose='answer_check')
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual(len(self.laya.hits), 3)
        for i, body in enumerate(self.laya.bodies()):
            self.assertEqual([k for k in range(3) if f'MARKERITEM{k}' in json.dumps(body)], [i])
        for relation in advice['relations'].values():
            # max(p), never the entropy value 0.1234 the server put in `confidence`.
            self.assertEqual((relation['choice'], relation['confidence']), ('supports', 0.8))
        self.assertEqual(advice['reported_model'], 'laya:multilingual')
        self.assertEqual(advice['usage'], dict(input_tokens=150, output_tokens=0))
        self.assertEqual(advice['confidence_provenance']['origin'], 'laya_max_probability')
        self.assertEqual((advice['network_requests'], advice['http_requests']), (1, 3))
        retrieval = client.evaluate(self.state, 'q', self.cards(2), facets=['a', 'b'])
        self.assertEqual(retrieval['scores'], {'c0': 1.6, 'c1': 1.6})
        self.assertEqual(retrieval['facet_scores'], {0: {'c0': 1.6, 'c1': 1.6}, 1: {'c0': 1.6, 'c1': 1.6}})
        rows = self.log()
        self.assertEqual([(r['provider'], r['network_requests'], r['http_requests']) for r in rows], [('laya', 1, 3), ('laya', 1, 4)])

    def test_memory_assessment_merges_five_requests(self):
        self.config()
        advice = client.evaluate(self.state, '', self.memory(2), purpose='memory_assessment')
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual(sorted(advice['relations']), ['commitment', 'kind', 'relation_p0', 'relation_p1', 'support'])
        self.assertEqual(advice['relations']['kind']['choice'], 'task')
        bodies = self.laya.bodies()
        self.assertEqual([b['questions']['q']['criteria'] for b in bodies],
                         [contracts.SUPPORT, contracts.COMMITMENT, contracts.KIND, contracts.RELATION, contracts.RELATION])
        self.assertNotIn('prior', bodies[0]['state'])
        self.assertEqual(bodies[4]['state']['prior']['statement'], 'Eski karar 1.')

class FailClosedTest(LayaCase):
    def degraded(self, advice, code):
        self.assertTrue(advice['degraded'])
        self.assertIn(code, advice['diagnostics'])
        self.assertEqual((advice['scores'], advice['relations']), ({}, {}))
        self.assertNotIn('PRIVATE', json.dumps(advice))

    def test_oversized_state_is_refused_before_any_request(self):
        self.config()
        cards = self.cards(2)
        cards[1]['statement'] = 'x' * 4000
        advice = client.evaluate(self.state, 'q', cards)
        self.degraded(advice, 'laya_state_too_large')
        self.assertEqual((self.laya.hits, advice['network_requests'], advice['http_requests']), ([], 0, 0))

    def test_too_many_requests_are_refused_before_any_request(self):
        body, _ = client._score_body(dict(model='x'), 'q', self.cards(16), ['a', 'b', 'c'], 'retrieval')
        self.assertEqual(len(laya.plan('retrieval', body, 'multilingual')), laya.MAX_REQUESTS)
        self.config()
        advice = client.evaluate(self.state, 'q', self.cards(17), facets=['a', 'b', 'c'])
        self.degraded(advice, 'budget_exceeded')
        self.assertEqual(self.laya.hits, [])

    def test_closed_port_is_provider_unreachable(self):
        self.config(url='http://127.0.0.1:%d' % closed_port())
        self.degraded(client.evaluate(self.state, 'q', self.cards(1)), 'provider_unreachable')

    def test_http_errors_map_to_existing_codes(self):
        self.config()
        for status, code in ((401, 'http_unauthorized'), (413, 'http_error'), (422, 'http_error'), (500, 'http_server_error')):
            with self.subTest(status=status):
                self.laya.status = {len(self.laya.hits): status}
                self.degraded(client.evaluate(self.state, 'q' + str(status), self.cards(1)), code)

    def test_other_checkpoint_or_cut_row_is_discarded(self):
        self.config()
        self.laya.routing = 'english'
        self.degraded(client.evaluate(self.state, 'q1', self.cards(1)), 'laya_checkpoint_mismatch')
        self.laya.routing, self.laya.tokens = None, laya.MAX_TOKENS['multilingual']
        self.degraded(client.evaluate(self.state, 'q2', self.cards(1)), 'laya_state_truncated')
        self.assertEqual(self.cache_files(), [])

    def test_a_failure_on_request_k_of_n_discards_everything(self):
        self.config()
        self.laya.status = {2: 500}
        advice = client.evaluate(self.state, 'q', self.cards(5))
        self.degraded(advice, 'http_server_error')
        self.assertEqual((len(self.laya.hits), advice['http_requests']), (3, 3))
        self.assertEqual(self.cache_files(), [])

    def test_one_deadline_covers_preparation_and_all_requests(self):
        self.config()
        for delay, timeout in [(0, 0.2), (0.2, 1)]:
            with self.subTest(delay=delay):
                self.laya.hits.clear()
                self.laya.wait = threading.Event()
                started = time.monotonic()
                before = set(threading.enumerate())
                try:
                    advice = client.evaluate(self.state, 'q', self.cards(5), timeout_cap=timeout,
                                             source_guard=(lambda: time.sleep(delay) or True) if delay else None)
                finally:
                    self.laya.wait.set()
                self.assertLess(time.monotonic() - started, 5)
                self.degraded(advice, 'deadline_exceeded')
                # Not join(): the server may be starting a thread just now, and join() refuses one that has not begun.
                ended = time.monotonic() + 30
                while set(threading.enumerate()) - before and time.monotonic() < ended:
                    time.sleep(0.01)
                self.assertEqual(set(threading.enumerate()) - before, set(), 'a late request may still arrive')
                self.assertLessEqual(len(self.laya.hits), 1)

    def test_a_guard_that_outlasts_the_deadline_sends_nothing(self):
        sent, wire = [], []
        with self.assertRaisesRegex(ValueError, 'deadline_exceeded'):
            laya.call('http://127.0.0.1:9', {}, None, 0.1, requests=[({}, 'c0')], model='m', sent=sent,
                      guard=lambda: time.sleep(0.2) or True, send=lambda *a: wire.append(a))
        self.assertEqual((sent, wire), ([], []))

class CacheTest(LayaCase):
    def test_providers_never_share_cache_and_laya_hits_are_free(self):
        client.set_mode(self.state, 'on')
        seen = []
        def typesafe(url, body, key, timeout):
            seen.append(body)
            return dict(answers={q: dict(type='score', score=0.5) for q in body['questions']})
        first = client.evaluate(self.state, 'MARKERQUERY', self.cards(2), source_versions={'a': '1'}, transport=typesafe)
        self.assertEqual(first['scores'], {'c0': 0.5, 'c1': 0.5})
        self.config()
        second = client.evaluate(self.state, 'MARKERQUERY', self.cards(2), source_versions={'a': '1'})
        self.assertFalse(second['cache_hit'])
        self.assertEqual(second['scores'], {'c0': 1.6, 'c1': 1.6})
        third = client.evaluate(self.state, 'MARKERQUERY', self.cards(2), source_versions={'a': '1'})
        self.assertTrue(third['cache_hit'])
        self.assertEqual((third['scores'], third['http_requests'], len(self.laya.hits)), ({'c0': 1.6, 'c1': 1.6}, 0, 2))
        self.assertEqual(third['confidence_provenance']['origin'], 'cached_laya_max_probability')
        for marker in ('MARKERQUERY', 'MARKERCARD'):
            self.assertNotIn(marker, self.cache_text())

class StoreCase(LayaCase):
    def setUp(self):
        super().setUp()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.state = self.store.state_dir

    record = NoteStore.record

class GateTest(StoreCase):
    QUERY = 'how do we deploy the quartz site'

    def setUp(self):
        super().setUp()
        unhurried_advisor(self, advisor)
        self.record('deploy', 'Quartz deploy steps: push to main, the site server pulls. RELEVANT')
        self.record('pricing', 'Quartz site pricing: deploy the yearly plan at ninety dollars.')
        self.record('rollback', 'Undo a release: revert the previous commit, then deploy again.')

    def local(self, query=None):
        return self.store.context_for('claude', query or self.QUERY, strict=True)

    def auto(self, query=None, context=None):
        return advisor.auto_context(self.store, 'claude', query or self.QUERY, self.local(query) if context is None else context,
                                    budget_chars=6000)

    def test_local_only_sensitive_private_and_session_notes_never_reach_laya(self):
        markers = restricted_notes(self)
        self.config('shadow', enable=['auto_context', 'context'])
        self.auto()
        raw = json.dumps(self.laya.bodies(), ensure_ascii=False)
        self.assertTrue(self.laya.hits)
        for marker in markers:
            self.assertNotIn(marker, raw)

    def test_secret_kill_switch_and_disabled_feature_send_nothing(self):
        self.config(enable=['auto_context'])
        leaking = self.QUERY + ' ' + SECRET
        self.assertEqual(self.auto(leaking), self.local(leaking))
        (self.state / 'jev.disabled').write_text('', encoding='utf-8')
        self.assertEqual(self.auto(), self.local())
        (self.state / 'jev.disabled').unlink()
        self.config(disable=['auto_context'])
        self.assertEqual(self.auto(), self.local())
        item = dict(id='k0', claim='Iddia.', quotes=['alinti'], context=[])
        self.config(disable=['answer'])
        self.assertIn('feature_disabled', client.evaluate(self.state, '', [item], purpose='answer_check')['diagnostics'])
        self.assertEqual(self.laya.hits, [])

    def test_auto_context_with_laya_only_logs_even_from_a_hand_edited_on(self):
        self.config(enable=['auto_context'])
        self.hand_edit(mode='on')
        local = self.local()
        self.assertCountEqual([r['id'] for r in local['records']], ['deploy', 'pricing'])
        self.laya.noul = lambda state: 0.1 if 'pricing' in json.dumps(state) else 0.9
        self.assertEqual(self.auto(), local)
        self.assertEqual(len(self.laya.hits), 4)  # topical + deploy, pricing, rollback
        rows = self.log()
        scored = [row for row in rows if row.get('event') == 'auto_context']
        self.assertEqual((scored[-1]['mode'], scored[-1]['outcome'], scored[-1]['dropped'], scored[-1]['rescued']),
                         ('shadow', 'scored_unverified', 1, 1))
        measured = dict(client.THRESHOLDS[('laya', 'multilingual')], verified=True)
        with patch.dict(client.THRESHOLDS, {('laya', 'multilingual'): measured}):
            self.assertEqual(self.auto(), local)

    def test_manual_context_with_laya_never_reorders_from_a_hand_edited_on(self):
        for ident in ('qdeploy', 'qsteps'):
            self.record(ident, 'Quartz site deploy steps for %s: push to main.' % ident, project='quartz')
        self.config(enable=['context'])
        self.hand_edit(mode='on')
        original = self.laya.answer
        def low(body):
            reply = original(body)
            for answer in reply['answers'].values():
                answer.update(score=0.2, probabilities={'0': 0.8, '1': 0.2, '2': 0.0})
            return reply
        self.laya.answer = low
        plain = [r['id'] for r in self.store.retrieve(self.QUERY, project='quartz', limit=5, budget_chars=8000)['records']]
        self.assertEqual(sorted(plain), ['qdeploy', 'qsteps'])
        advised = advisor.advise_context(self.store, self.QUERY, project='quartz')
        self.assertEqual((advised['jev']['mode'], advised['jev']['degraded']), ('shadow', False))
        self.assertEqual(set(advised['jev']['scores'].values()), {0.2})
        self.assertEqual([r['id'] for r in advised['records']], plain)

class AnswerTest(StoreCase):
    def claim(self, record, text):
        return dict(text=text, citations=[dict(record_id=record['id'], source_sha256=record['source_sha256'], quote=record['text'][:20])])

    def test_one_worker_and_a_provider_sized_context_limit(self):
        short = self.record('short', 'Quartz project prefers short notes.', project='quartz')
        long = self.record('long', 'Quartz long note. ' + 'detay ' * 300, project='quartz')
        self.assertLess(len(advisor.source_context(long)), advisor.CONTEXT_LIMIT)
        self.assertGreater(len(advisor.source_context(long)), laya.CONTEXT_CHARS['multilingual'])
        self.config()
        self.hand_edit(mode='on')
        self.laya.delay = 0.02
        claims = [self.claim(short, 'Short notes %d.' % i) for i in range(10)] + [self.claim(long, 'Long note.')]
        result = advisor.verify_answer(self.store, claims, project='quartz')
        self.assertEqual([c['verdict'] for c in result['claims']], ['uncertain'] * 11)
        self.assertEqual([c['diagnostics'] for c in result['claims'][:10]], [['semantic_shadow']] * 10)
        self.assertNotIn('relation', result['claims'][0])
        self.assertEqual(result['claims'][10]['diagnostics'], ['source_context_incomplete'])
        self.assertEqual(result['claims'][10]['context_limit'], laya.CONTEXT_CHARS['multilingual'])
        self.assertEqual(result['claims'][10]['oversized_records'], ['long'])
        self.assertEqual(result['claims'][10]['oversized_record_chars'], {'long': len(advisor.source_context(long))})
        self.assertEqual((len(self.laya.hits), self.laya.peak), (10, 1))
        self.assertEqual(result['calibration'], 'unverified_for_provider')

    def test_memory_assessment_is_shadow_only_and_marks_unverified_calibration(self):
        note = self.record('note', 'Quartz project prefers short notes.', project='quartz')
        self.config()
        self.hand_edit(mode='on')
        proposal = dict(status='proposed', project='quartz', claim='Quartz prefers short notes.', prior_record_ids=[],
                        evidence=[dict(record_id='note', source_sha256=note['source_sha256'], quote='prefers short notes')])
        result = assess_memory(self.store, proposal, project='quartz')
        self.assertEqual(result['calibration'], 'unverified_for_provider')
        self.assertEqual((result['diagnostics'], result['dimensions'], result['route']), (['shadow_not_applied'], {}, 'local_source_review'))
        self.assertEqual(result['jev']['relations']['support']['confidence'], 0.8)
        self.assertEqual(len(self.laya.hits), 3)
        self.assertFalse(result['memory_written'])

    def test_memory_assessment_reports_each_oversized_record_size_without_calling_provider(self):
        self.config()
        self.hand_edit(mode='on')
        long = self.record('note', 'Quartz long note. ' + 'detay ' * 300, project='quartz')
        short_prior = self.record('short_prior', 'Quartz keeps short summaries.', project='quartz')
        big_prior = self.record('big_prior', 'Quartz prior archive. ' + 'arsiv ' * 250, project='quartz')
        proposal = dict(status='proposed', project='quartz', claim='Quartz has a long note.',
                        prior_record_ids=['short_prior', 'big_prior'],
                        evidence=[dict(record_id='note', source_sha256=long['source_sha256'], quote='Quartz long note.')])
        result = assess_memory(self.store, proposal, project='quartz')
        self.assertEqual(result['diagnostics'], ['source_context_incomplete'])
        self.assertEqual(result['context_limit'], laya.CONTEXT_CHARS['multilingual'])
        self.assertEqual(result['oversized_records'], ['note', 'big_prior'])
        self.assertEqual(result['oversized_record_chars'], {
            'note': len(advisor.source_context(long)),
            'big_prior': len(advisor.source_context(big_prior)),
        })
        serialized = json.dumps(result)
        for leaked in ('detay', 'arsiv', long['source'], big_prior['source'], short_prior['source']):
            self.assertNotIn(leaked, serialized)
        self.assertFalse(self.laya.hits)

class HookTest(unittest.TestCase):
    def test_hook_with_laya_down_keeps_local_context(self):
        from v3_jev_auto_context_test import run_hook
        from beyin_v3_sync import SyncEngine

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        vault, state = root / 'vault', root / 'state'
        (vault / 'notes').mkdir(parents=True)
        (vault / 'notes/deploy.md').write_text('Quartz deploy steps: the site server pulls main.', encoding='utf-8')
        SyncEngine(vault, state).sync()
        client.set_mode(state, 'shadow', provider='laya', enable=['auto_context'],
                        laya=dict(base_url='http://127.0.0.1:%d' % closed_port()))
        config = state / 'jev.json'
        config.write_text(json.dumps(dict(json.loads(config.read_text(encoding='utf-8')), mode='on')), encoding='utf-8')
        report = run_hook(vault, state, 'how do we deploy the quartz site')
        self.assertIn('Quartz deploy steps', report['hookSpecificOutput']['additionalContext'])

def full_reply(body):
    return b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n' % len(body) + body

class LayaProbeTest(Case):
    KEYS = {}

    def probe(self, data, slow=False):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            url = 'http://127.0.0.1:%d' % listener.getsockname()[1]
            client.set_mode(self.state, 'shadow', provider='laya', laya=dict(base_url=url))
            stop = threading.Event()

            def reply():
                try:
                    listener.settimeout(5)
                    conn, _ = listener.accept()
                    with conn:
                        conn.settimeout(5)
                        conn.recv(4096)
                        if not slow:
                            return conn.sendall(data)
                        for byte in data[:80]:
                            if stop.wait(0.2):
                                return
                            conn.sendall(bytes([byte]))
                        conn.sendall(data[80:])
                except OSError:
                    pass  # the probe may reject the response early

            thread = threading.Thread(target=reply, daemon=True)
            thread.start()
            started = time.monotonic()
            try:
                return client.probe(self.state), time.monotonic() - started
            finally:
                stop.set()
                thread.join(5)

    def test_malformed_http_reply_is_reported_as_invalid_not_raised(self):
        # http.client raises HTTPException subclasses for these, and HTTPException is not an OSError.
        head = b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n'
        replies = dict(
            nested_list=full_reply(b'[' * 4000), nested_objects=full_reply(b'{"":' * 1020 + b'1'),
            bad_status_line=b'garbage\r\n\r\n',
            header_line_too_long=head + b'X: ' + b'a' * 70000 + b'\r\n\r\n{}',
            too_many_headers=head + b''.join(b'X%d: y\r\n' % i for i in range(150)) + b'\r\n{}',
            bad_chunk_size=head + b'Transfer-Encoding: chunked\r\n\r\nzz\r\n{}\r\n0\r\n\r\n',
        )
        for name, data in replies.items():
            with self.subTest(name):
                result, _ = self.probe(data)
                self.assertEqual((result['checked'], result['reachable'], result['code']), (True, True, 'response_invalid'))
                self.assertNotIn('status', result)

    def test_dribbling_server_cannot_stretch_the_one_second_probe(self):
        result, elapsed = self.probe(full_reply(b' ' * 4000), slow=True)
        # The dribbled header alone takes about 15 s; generous slack for a loaded CI runner.
        self.assertLess(elapsed, 6, result)
        self.assertEqual((result['checked'], result['reachable'], result['code']), (True, False, 'deadline_exceeded'))

    def test_healthy_reply_still_reports_bounded_fields(self):
        body = json.dumps(dict(status='ok', device='cpu', loaded=['multilingual', 'other'])).encode()
        result, _ = self.probe(full_reply(body))
        self.assertEqual((result['reachable'], result['status'], result['device'], result['loaded']),
                         (True, 'ok', 'cpu', ['multilingual']))
        self.assertIs(result['pinned_model_loaded'], True)
        self.assertNotIn('code', result)

if __name__ == '__main__':
    unittest.main()
