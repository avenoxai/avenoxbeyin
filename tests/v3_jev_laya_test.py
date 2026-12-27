"""Optional local Laya provider: config, isolation, request split, merge and fail-closed paths.

Offline: every server here is a fake laya-serve bound to 127.0.0.1:0 in a thread. It returns
Laya-shaped answers (4 dp probabilities, entropy `confidence`, `answer_confidence`, `routing`),
so these tests say nothing about model quality.
"""
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from local_server import ThreadingHTTPServer
from v3_package_helpers import ROOT, isolated_env, unhurried_advisor, windows_runtime_env

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client
import beyin_v3_jev_contracts as contracts
import beyin_v3_laya as laya
from beyin_v3_memory_assessment import assess_memory
from beyin_v3_sync import SyncEngine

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
    """A loopback stand-in for laya-serve. Records every request; behaviour is set per test."""

    def __init__(self, test):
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
                # The request leaves the active count before the reply is written: the
                # client may send its next request as soon as it reads the reply, and
                # that request must not overlap a thread that has not yet run finally.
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
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]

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


class LayaCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / 'state'
        self.laya = FakeLaya(self)
        self.environ({'TYPESAFE_API_KEY': TYPESAFE_KEY, 'TYPESAFE_BASE_URL': 'https://marker.invalid'})

    def environ(self, values):
        patcher = patch.dict(os.environ, {**windows_runtime_env(), **values}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def config(self, mode='shadow', url=None, **kw):
        return client.set_mode(self.state, mode, provider='laya', laya=dict(base_url=url or self.laya.url), **kw)

    def saved(self):
        return json.loads((self.state / 'jev.json').read_text(encoding='utf-8'))

    def write(self, config):
        self.state.mkdir(exist_ok=True)
        (self.state / 'jev.json').write_text(json.dumps(config), encoding='utf-8')

    def hand_edit(self, **changes):
        """What a user typing into jev.json gets: set_mode refuses `on` for Laya, the file cannot."""
        self.write(dict(self.saved(), **changes))

    def cards(self, count=3):
        return [dict(id='c%d' % i, title='Kart %d' % i, statement=('RELEVANT ' if i == 0 else '') + 'MARKERCARD%d not metni.' % i,
                     scope='project:demo', domains=['note']) for i in range(count)]

    def items(self, count=2):
        return [dict(id='k%d' % i, claim='Iddia %d.' % i, quotes=['alinti %d' % i], context=['Kaynak MARKERITEM%d metni.' % i])
                for i in range(count)]

    def notes(self, count=3):
        return [dict(id='k%d' % i, title='Not %d' % i, excerpt=('RELEVANT ' if i == 1 else '') + 'MARKERNOTE%d kisa metin.' % i,
                     project='demo', status='active', updated_at='2026-09-20') for i in range(count)]

    def memory_item(self, priors=2):
        return [dict(claim='Kisa notlar tercih ediliyor.', project='demo',
                     evidence=[dict(quote='kisa notlar', context='Demo icin kisa notlar kullanalim.', updated_at='2026-09-20')],
                     prior=[dict(statement='Eski karar %d.' % i, updated_at='2026-09-01') for i in range(priors)])]

    def cache_files(self):
        return list((self.state / '.cache/jev').glob('*.json')) if (self.state / '.cache/jev').exists() else []

    def log(self):
        return [json.loads(line) for line in (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8').splitlines()]


class ConfigTest(LayaCase):
    def test_laya_block_is_written_with_the_pinned_defaults(self):
        status = client.set_mode(self.state, 'shadow', provider='laya')
        block = dict(base_url='http://127.0.0.1:8765', model='multilingual')
        self.assertEqual((self.saved()['provider'], self.saved()['laya']), ('laya', block))
        self.assertEqual(status['laya'], dict(block, timeout=8.0))
        self.assertEqual((status['provider'], status['key_required'], status['endpoint_local']), ('laya', False, True))
        self.assertEqual(status['calibration'], 'jev_thresholds_unverified_for_laya')
        self.assertIs(status['auto_context_applied'], False)

    def test_block_validation_rejects_every_non_loopback_or_unknown_value(self):
        bad = [dict(base_url='http://example.com'), dict(base_url='https://api.typesafe.ai'),
               dict(base_url='http://localhost:8765'), dict(base_url='http://user:pw@127.0.0.1:8765'),
               dict(base_url='http://127.0.0.1:8765?x=1'), dict(base_url='http://127.0.0.1:99999'),
               dict(base_url='http://127.0.0.1:8765/other'), dict(base_url=8765), dict(model='jev-1.13.0'),
               dict(model='typed-decisions'), dict(timeout=11), dict(timeout=0), dict(timeout=float('nan')),
               dict(local_only_notes=True), dict(api_key='x'), [], 'x']
        good = [dict(base_url='http://[::1]:9000/'),
                dict(base_url='https://127.0.0.1:9000/v1', model='english', timeout=2)]
        for block in bad + good:
            with self.subTest(block=block):
                self.write(dict(mode='on', provider='laya', laya=block))
                self.assertIs(client.inspect_config(self.state)['valid'], block in good)
        for url in ('http://@127.0.0.1:8765', 'http://:@127.0.0.1:8765',
                    'https://@127.0.0.1:8765/v1', 'http://@[::1]:8765'):
            with self.subTest(url=url):  # an empty user name
                with self.assertRaisesRegex(ValueError, 'endpoint_invalid'):
                    laya._root(url)
                with self.assertRaisesRegex(ValueError, 'config_invalid'):
                    laya.validate({'base_url': url})
                self.assertEqual(laya.health(url), {'reachable': False, 'code': 'endpoint_invalid'})
                self.write(dict(mode='shadow', provider='laya', laya=dict(base_url=url)))
                self.assertFalse(client.inspect_config(self.state)['valid'])

    def test_cli_options_are_checked_and_need_the_laya_provider(self):
        with self.assertRaisesRegex(ValueError, 'laya_option_invalid'):
            client.set_mode(self.state, 'shadow', provider='laya', laya=dict(base_url='http://example.com'))
        self.assertFalse((self.state / 'jev.json').exists())
        with self.assertRaisesRegex(ValueError, 'laya_option_requires_laya_provider'):
            client.set_mode(self.state, 'on', laya=dict(model='english'))
        with self.assertRaisesRegex(ValueError, 'provider_unknown'):
            client.set_mode(self.state, 'on', provider='other')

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

    def test_threshold_table_has_a_row_for_every_checkpoint(self):
        for model in laya.CHECKPOINTS:
            row = client.thresholds('laya', model)
            self.assertIs(row['verified'], False)
            self.assertEqual(set(row), {'gate', 'keep', 'rescue', 'confidence', 'verified'})
        self.assertIs(client.thresholds('typesafe', 'jev-1.13.0')['verified'], True)
        self.assertEqual(client.thresholds('vercel', 'x'), client.THRESHOLDS[('typesafe', '*')])
        self.assertEqual(client.THRESHOLDS[('typesafe', '*')],
                         dict(gate=0.25, keep=0.4, rescue=0.6, confidence=0.8, verified=True))


class ShadowOnlyTest(LayaCase):
    def test_saving_on_with_laya_is_refused_on_every_path(self):
        with self.assertRaisesRegex(ValueError, 'laya_shadow_only'):
            client.set_mode(self.state, 'on', provider='laya')
        with self.assertRaisesRegex(ValueError, 'laya_shadow_only'):
            client.set_mode(self.state, 'on', provider='laya', laya=dict(model='english'), enable=['auto_context'])
        self.assertFalse((self.state / 'jev.json').exists())
        self.config()
        before = (self.state / 'jev.json').read_bytes()
        for arguments in (dict(mode='on'), dict(mode='on', enable=['auto_context']), dict(mode='on', laya=dict(model='english'))):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(ValueError, 'laya_shadow_only'):
                client.set_mode(self.state, **arguments)
        self.assertEqual((self.state / 'jev.json').read_bytes(), before)
        # A saved typesafe `on` cannot be carried over to laya either.
        client.set_mode(self.state, 'on', provider='typesafe')
        before = (self.state / 'jev.json').read_bytes()
        with self.assertRaisesRegex(ValueError, 'laya_shadow_only'):
            client.set_mode(self.state, provider='laya')
        self.assertEqual((self.state / 'jev.json').read_bytes(), before)
        self.assertEqual(client.set_mode(self.state, 'shadow', provider='laya')['mode'], 'shadow')
        self.assertEqual(client.set_mode(self.state, 'on', provider='typesafe')['mode'], 'on')
        self.assertEqual(client.set_mode(self.state, 'off', provider='laya')['mode'], 'off')

    def test_a_hand_edited_on_runs_as_shadow_and_status_says_so(self):
        self.config(enable=['auto_context'])
        self.hand_edit(mode='on')
        self.assertEqual(client.load_config(self.state)['mode'], 'shadow')
        self.assertEqual(client.inspect_config(self.state)['mode'], 'shadow')
        status = client.status(self.state)
        self.assertEqual((status['mode'], status['saved_mode'], status['config_valid']), ('shadow', 'on', True))
        self.assertIs(status['shadow_only'], True)
        self.assertEqual(status['mode_refused'], 'laya_shadow_only')
        self.assertIs(status['auto_context_applied'], False)
        advice = client.evaluate(self.state, '', self.items(1), purpose='answer_check')
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual(advice['mode'], 'shadow')
        self.assertIs(advice['confidence_provenance']['used_for_selection'], False)
        # Shadow-only is independent of the threshold table: a measured row changes nothing.
        with patch.dict(client.THRESHOLDS, {('laya', 'multilingual'): dict(client.THRESHOLDS[('laya', 'multilingual')], verified=True)}):
            self.assertEqual(client.inspect_config(self.state)['mode'], 'shadow')
            self.assertIs(client.status(self.state)['auto_context_applied'], False)
        (self.state / 'jev.disabled').write_text('', encoding='utf-8')
        self.assertEqual(client.status(self.state)['mode'], 'off')
        (self.state / 'jev.disabled').unlink()
        self.hand_edit(mode='shadow')
        self.assertNotIn('mode_refused', client.status(self.state))
        self.hand_edit(mode='on', provider='typesafe')
        typesafe = client.status(self.state)
        self.assertEqual(typesafe['mode'], 'on')
        self.assertNotIn('shadow_only', typesafe)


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
        self.environ({'TYPESAFE_API_KEY': TYPESAFE_KEY, 'LAYA_API_KEY': LAYA_KEY})
        self.config()
        client.evaluate(self.state, 'MARKERQUERY', self.cards(2))
        self.assertEqual([hit['headers'].get('Authorization') for hit in self.laya.hits], ['Bearer ' + LAYA_KEY] * 2)
        status = client.status(self.state)
        self.assertIs(status['key_present'], True)
        for key in (LAYA_KEY, TYPESAFE_KEY):
            self.assertNotIn(key, json.dumps(status))
            self.assertNotIn(key, (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8'))

    def test_environment_proxies_are_never_used(self):
        proxy = FakeLaya(self)
        self.environ({name: proxy.url for name in PROXY_NAMES})
        self.config()
        advice = client.evaluate(self.state, 'MARKERQUERY', self.cards(2))
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertTrue(client.probe(self.state)['reachable'])
        self.assertEqual((len(self.laya.hits), len(self.laya.gets)), (2, 1))
        self.assertEqual((proxy.hits, proxy.gets), ([], []))


class SplitTest(LayaCase):
    def plan(self, purpose, body, model='multilingual'):
        return laya.plan(purpose, body, model)

    def check_questions(self, requests, template, criteria=None):
        for sub, _ in requests:
            self.assertEqual(sub['model'], 'multilingual')
            self.assertEqual(list(sub['questions']), ['q'])
            question = sub['questions']['q']
            self.assertEqual((question['type'], question['instructions']), laya.QUESTIONS[template])
            self.assertLessEqual(len(question['instructions']), 160)
            self.assertEqual(question.get('criteria'), criteria)

    def test_auto_context_is_one_topical_request_plus_one_per_note(self):
        body = client._context_body(dict(model='multilingual'), 'MARKERPROMPT deploy nasil yapilir', self.notes(3))
        requests = self.plan('auto_context', body)
        self.assertEqual([outer for _, outer in requests], ['topical', 'k0', 'k1', 'k2'])
        self.assertEqual(requests[0][0]['state'], dict(request='MARKERPROMPT deploy nasil yapilir'))
        for i, (sub, _) in enumerate(requests[1:]):
            raw = json.dumps(sub['state'])
            self.assertEqual([m for m in ('MARKERNOTE0', 'MARKERNOTE1', 'MARKERNOTE2') if m in raw], ['MARKERNOTE%d' % i])
            self.assertIn('MARKERPROMPT', raw)
        self.check_questions(requests[:1], 'topical')
        self.check_questions(requests[1:], 'note')

    def test_retrieval_is_one_request_per_candidate_and_facet(self):
        cards = self.cards(3)
        body = dict(model='multilingual', state=dict(query='q', facets=['q'], candidates=cards),
                    questions={'f0_c%d' % i: client._question('retrieval', i, 0) for i in range(3)})
        requests = self.plan('retrieval', body)
        self.assertEqual([outer for _, outer in requests], ['f0_c0', 'f0_c1', 'f0_c2'])
        self.check_questions(requests, 'retrieval', client.CRITERIA)
        for i, (sub, _) in enumerate(requests):
            self.assertEqual(sub['state']['candidate']['statement'], cards[i]['statement'])
            self.assertNotIn('id', sub['state']['candidate'])
        body['state']['facets'] = ['a', 'b']
        body['questions'] = {'f%d_c%d' % (j, i): client._question('retrieval', i, j) for j in range(2) for i in range(3)}
        requests = dict((outer, sub) for sub, outer in self.plan('retrieval', body))
        self.assertEqual(sorted(requests), sorted(body['questions']))
        self.assertEqual((requests['f0_c2']['state']['part'], requests['f1_c2']['state']['part']), ('a', 'b'))
        requests = [(sub, outer) for outer, sub in requests.items()]
        self.check_questions(requests, 'retrieval_part', client.CRITERIA)

    def test_reviews_answers_and_memory_keep_jev_criteria(self):
        card = self.cards(1)
        for purpose in ('evidence_review', 'memory_review'):
            body = dict(model='x', state=dict(query='claim', facets=['check'], candidates=card),
                        questions={'f0_c0': client._question(purpose, 0, 0)})
            requests = self.plan(purpose, body)
            self.assertEqual(requests[0][0]['state']['check'], 'check')
            self.check_questions(requests, purpose, client.REVIEW_CRITERIA)
        requests = self.plan('answer_check', client._answer_body(dict(model='x'), self.items(2)))
        self.assertEqual([outer for _, outer in requests], ['k0', 'k1'])
        self.assertIn('MARKERITEM1', json.dumps(requests[1][0]['state']))
        self.assertNotIn('MARKERITEM0', json.dumps(requests[1][0]['state']))
        self.check_questions(requests, 'relation', client.RELATIONS)
        requests = self.plan('memory_assessment', contracts.memory_body(dict(model='x'), self.memory_item(2)))
        self.assertEqual([outer for _, outer in requests], ['support', 'commitment', 'kind', 'relation_p0', 'relation_p1'])
        for (sub, outer), criteria in zip(requests, [contracts.SUPPORT, contracts.COMMITMENT, contracts.KIND, contracts.RELATION, contracts.RELATION]):
            self.assertEqual(sub['questions']['q']['criteria'], criteria)
        self.assertNotIn('prior', requests[0][0]['state'])
        self.assertEqual(requests[4][0]['state']['prior'], dict(statement='Eski karar 1.', updated_at='2026-09-01'))

    def test_only_the_prompt_share_is_trimmed_and_notes_never_are(self):
        long_prompt = 'MARKERPROMPT ' + 'uzun istem ' * 400
        body = client._context_body(dict(model='x'), long_prompt[:2000], self.notes(2))
        requests = self.plan('auto_context', body)
        for sub, _ in requests:
            self.assertLessEqual(laya._units(sub['state']), laya.STATE_UNITS['multilingual'])
            self.assertTrue(long_prompt.startswith(sub['state']['request']))
        self.assertEqual(requests[1][0]['state']['note'], body['state']['notes']['k0'])
        big = self.notes(1)
        big[0]['excerpt'] = 'x' * 2000
        with self.assertRaisesRegex(ValueError, 'laya_state_too_large'):
            self.plan('auto_context', client._context_body(dict(model='x'), 'kisa istem burada', big))
        with self.assertRaisesRegex(ValueError, 'config_invalid'):
            self.plan('auto_context', body, 'typed-decisions')

    def test_more_than_max_requests_is_refused(self):
        body = dict(model='x', state=dict(query='q', facets=['a', 'b', 'c'], candidates=self.cards(17)),
                    questions={'f%d_c%d' % (j, i): client._question('retrieval', i, j) for j in range(3) for i in range(17)})
        with self.assertRaisesRegex(ValueError, 'budget_exceeded'):
            self.plan('retrieval', body)
        body['state']['candidates'] = self.cards(16)
        body['questions'] = {k: v for k, v in body['questions'].items() if not k.endswith('_c16')}
        self.assertEqual(len(self.plan('retrieval', body)), laya.MAX_REQUESTS)

    def test_size_units_count_dense_text_heavier(self):
        for text, units in (('abc ışğ', 7), ('2026', 8), ('日', 4), ('🍋', 5)):
            self.assertEqual(laya.size_units(text), units)


class MergeTest(LayaCase):
    def test_answers_merge_into_the_jev_shape(self):
        self.config()
        advice = client.evaluate(self.state, '', self.items(3), purpose='answer_check')
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual(len(self.laya.hits), 3)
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
        self.assertEqual([(r['provider'], r['network_requests'], r['http_requests']) for r in self.log()],
                         [('laya', 1, 3), ('laya', 1, 4)])

    def test_memory_assessment_merges_five_requests(self):
        self.config()
        advice = client.evaluate(self.state, '', self.memory_item(2), purpose='memory_assessment')
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual(sorted(advice['relations']), ['commitment', 'kind', 'relation_p0', 'relation_p1', 'support'])
        self.assertEqual(advice['relations']['kind']['choice'], 'task')
        self.assertEqual(len(self.laya.hits), 5)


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

    def test_one_deadline_covers_the_whole_fan_out(self):
        self.config()
        self.laya.wait = threading.Event()
        self.addCleanup(self.laya.wait.set)
        started = time.monotonic()
        advice = client.evaluate(self.state, 'q', self.cards(5), timeout_cap=0.2)
        self.assertLess(time.monotonic() - started, 5)
        self.degraded(advice, 'deadline_exceeded')
        self.laya.wait.set()
        time.sleep(0.5)
        self.assertLessEqual(len(self.laya.hits), 1)  # none after the deadline; a slow machine may send none at all

    def test_time_spent_before_the_first_request_counts_toward_the_deadline(self):
        # On a busy machine the checks and the worker's start take time. The worker counted from its own
        # start, so it still had some left when the caller had given up, and sent one more request.
        self.config()
        self.laya.wait = threading.Event()
        self.addCleanup(self.laya.wait.set)
        advice = client.evaluate(self.state, 'q', self.cards(5), timeout_cap=1,
                                 source_guard=lambda: time.sleep(0.2) or True)
        self.degraded(advice, 'deadline_exceeded')
        self.laya.wait.set()
        time.sleep(0.5)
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
        for path in self.cache_files():
            text = path.read_text(encoding='utf-8')
            self.assertNotIn('MARKERQUERY', text)
            self.assertNotIn('MARKERCARD', text)


class StoreCase(LayaCase):
    def setUp(self):
        super().setUp()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.state = self.store.state_dir

    def record(self, ident, text, **extra):
        path = self.vault / extra.pop('source', ident + '.md')
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return self.store.ingest(dict(id=ident, title=ident, text=text, source=path.relative_to(self.vault).as_posix(), **extra))


class GateTest(StoreCase):
    QUERY = 'how do we deploy the quartz site'

    def setUp(self):
        super().setUp()
        unhurried_advisor(self, advisor)
        self.record('deploy', 'Quartz deploy steps: push to main, the site server pulls. RELEVANT')
        self.record('pricing', 'Quartz pricing: deploy the yearly plan at ninety dollars.')
        self.record('rollback', 'Undo a release: revert the previous commit, then deploy again.')

    def local(self, query=None):
        return self.store.context_for('claude', query or self.QUERY, strict=True)

    def auto(self, query=None, context=None):
        return advisor.auto_context(self.store, 'claude', query or self.QUERY, self.local(query) if context is None else context,
                                    budget_chars=6000)

    def test_local_only_sensitive_private_and_session_notes_never_reach_laya(self):
        self.record('localonly', 'Quartz deploy MARKERLOCALONLY host list.', remote_allowed=False)
        self.record('sensitive', 'Quartz deploy MARKERSENSITIVE token rotation.', sensitivity='sensitive')
        self.record('hidden', 'Quartz deploy MARKERPRIVATE credentials.', visibility='private')
        self.record('journal', 'Today we tried to deploy MARKERDAILY twice.', source='daily/2026-01-01.md')
        self.config('shadow', enable=['auto_context', 'context'])
        self.auto()
        raw = json.dumps(self.laya.bodies(), ensure_ascii=False)
        self.assertTrue(self.laya.hits)
        for marker in ('MARKERLOCALONLY', 'MARKERSENSITIVE', 'MARKERPRIVATE', 'MARKERDAILY'):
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

    def typesafe(self, low, high, kind='noul'):
        """A TypeSafe transport: `low` for every card that names pricing, else `high`."""
        def transport(endpoint, body, key, timeout):
            notes = body['state'].get('notes', {})
            return dict(answers={
                name: {'type': kind, kind: low if 'pricing' in json.dumps(notes.get(name, {})) else high}
                for name in body['questions']})
        return transport

    def test_auto_context_with_laya_only_logs_even_from_a_hand_edited_on(self):
        self.config(enable=['auto_context'])
        self.hand_edit(mode='on')
        local = self.local()
        self.assertEqual(sorted(r['id'] for r in local['records']), ['deploy', 'pricing'])
        self.laya.noul = lambda state: 0.1 if 'pricing' in json.dumps(state) else 0.9
        self.assertEqual(self.auto(), local)
        self.assertEqual(len(self.laya.hits), 4)  # topical + deploy, pricing, rollback
        scored = [row for row in self.log() if row.get('event') == 'auto_context']
        self.assertEqual((scored[-1]['mode'], scored[-1]['outcome'], scored[-1]['dropped'], scored[-1]['rescued']),
                         ('shadow', 'scored_unverified', 1, 1))
        # Even a measured threshold row never applies Laya scores: the provider is shadow-only.
        measured = dict(client.THRESHOLDS[('laya', 'multilingual')], verified=True)
        with patch.dict(client.THRESHOLDS, {('laya', 'multilingual'): measured}):
            self.assertEqual(self.auto(), local)
        # The same scores and a measured row would change a typesafe `on` context: the gate is the provider.
        self.hand_edit(mode='on', provider='typesafe')
        applied = advisor.auto_context(self.store, 'claude', self.QUERY, local, budget_chars=6000,
                                       transport=self.typesafe(0.1, 0.9))
        self.assertEqual(sorted(r['id'] for r in applied['records']), ['deploy', 'rollback'])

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
        # The same low scores drop every card from a typesafe `on` result.
        self.hand_edit(mode='on', provider='typesafe')
        dropped = advisor.advise_context(self.store, self.QUERY, project='quartz',
                                         transport=self.typesafe(0.2, 0.2, 'score'))
        self.assertEqual(dropped['records'], [])

    def test_server_down_keeps_the_local_result(self):
        self.config(url='http://127.0.0.1:%d' % closed_port(), enable=['auto_context'])
        self.assertEqual(self.auto(), self.local())


class AnswerTest(StoreCase):
    def setUp(self):
        super().setUp()
        self.config()
        self.hand_edit(mode='on')

    def cite(self, record):
        return dict(record_id=record['id'], source_sha256=record['source_sha256'], quote=record['text'][:18].strip())

    def test_one_worker_and_a_provider_sized_context_limit(self):
        short = self.record('short', 'Quartz project prefers short notes.', project='quartz')
        long = self.record('long', 'Quartz long note. ' + 'detay ' * 300, project='quartz')
        self.assertLess(len(advisor.source_context(long)), advisor.CONTEXT_LIMIT)
        self.assertGreater(len(advisor.source_context(long)), laya.CONTEXT_CHARS['multilingual'])
        self.laya.delay = 0.02
        claims = [dict(text='Short notes %d.' % i, citations=[self.cite(short)]) for i in range(10)]
        claims.append(dict(text='Long note.', citations=[self.cite(long)]))
        result = advisor.verify_answer(self.store, claims, project='quartz')
        # Scored by the fake server (supports, 0.8) but never turned into a verdict: shadow-only.
        self.assertEqual([c['verdict'] for c in result['claims']], ['uncertain'] * 11)
        self.assertEqual([c['diagnostics'] for c in result['claims'][:10]], [['semantic_shadow']] * 10)
        self.assertNotIn('relation', result['claims'][0])
        self.assertEqual(result['claims'][10]['diagnostics'], ['source_context_incomplete'])
        self.assertEqual(result['claims'][10]['context_limit'], laya.CONTEXT_CHARS['multilingual'])
        self.assertEqual(result['claims'][10]['oversized_records'], ['long'])
        self.assertEqual(result['claims'][10]['oversized_record_chars'], {'long': len(advisor.source_context(long))})
        self.assertEqual((len(self.laya.hits), self.laya.peak), (10, 1))
        self.assertEqual(result['calibration'], 'unverified_for_provider')

    def assess(self, record, claim, *priors):
        proposal = dict(status='proposed', project='quartz', claim=claim, prior_record_ids=[p['id'] for p in priors],
                        evidence=[self.cite(record)])
        return assess_memory(self.store, proposal, project='quartz')

    def test_memory_assessment_is_shadow_only_and_marks_unverified_calibration(self):
        note = self.record('note', 'Quartz project prefers short notes.', project='quartz')
        result = self.assess(note, 'Quartz prefers short notes.')
        self.assertEqual(result['calibration'], 'unverified_for_provider')
        self.assertEqual((result['diagnostics'], result['dimensions'], result['route']), (['shadow_not_applied'], {}, 'local_source_review'))
        # The logged shadow scores stay visible for measurement.
        self.assertEqual(result['jev']['relations']['support']['confidence'], 0.8)
        self.assertEqual(len(self.laya.hits), 3)
        self.assertFalse(result['memory_written'])

    def test_memory_assessment_reports_each_oversized_record_size_without_calling_provider(self):
        long = self.record('note', 'Quartz long note. ' + 'detay ' * 300, project='quartz')
        short_prior = self.record('short_prior', 'Quartz keeps short summaries.', project='quartz')
        big_prior = self.record('big_prior', 'Quartz prior archive. ' + 'arsiv ' * 250, project='quartz')
        result = self.assess(long, 'Quartz has a long note.', short_prior, big_prior)
        self.assertEqual(result['diagnostics'], ['source_context_incomplete'])
        self.assertEqual(result['context_limit'], laya.CONTEXT_CHARS['multilingual'])
        self.assertEqual(result['oversized_records'], ['note', 'big_prior'])
        self.assertEqual(result['oversized_record_chars'], {'note': len(advisor.source_context(long)),
                                                            'big_prior': len(advisor.source_context(big_prior))})
        for leaked in ('detay', 'arsiv', long['source'], big_prior['source'], short_prior['source']):
            self.assertNotIn(leaked, json.dumps(result))
        self.assertFalse(self.laya.hits)


class RawServer:
    """Answers every connection with `reply(conn, stop)`; stopped and closed on cleanup."""

    def __init__(self, test, reply):
        self.stop = threading.Event()
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(8)
        self.sock.settimeout(0.1)
        self.url = 'http://127.0.0.1:%d' % self.sock.getsockname()[1]
        self.reply = reply
        threading.Thread(target=self.serve, daemon=True).start()
        test.addCleanup(self.close)

    def serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                continue
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn):
        try:
            conn.settimeout(5)
            conn.recv(4096)
            self.reply(conn, self.stop)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.stop.set()
        self.sock.close()


def full_reply(body):
    def reply(conn, stop):
        conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n'
                     b'Connection: close\r\n\r\n' % len(body) + body)
    return reply


def dribble_reply(conn, stop):
    # The header one byte every 0.2 s (about 15 s in all): each recv succeeds well inside a
    # one-second socket timeout. A real peer can keep this up far longer; the cap only keeps
    # the red run of this test short.
    head = b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 4000\r\n\r\n'
    for byte in head:
        if stop.wait(0.2):
            return
        conn.sendall(bytes([byte]))
    conn.sendall(b' ' * 4000)


class LayaProbeTest(LayaCase):
    """`jev status --check`: whatever listens on the port controls the /health reply.

    The probe returns a bounded status, never raises, and keeps its one second in total, not per recv.
    """

    def probe(self, server):
        client.set_mode(self.state, 'shadow', provider='laya', laya=dict(base_url=server.url))
        started = time.monotonic()
        result = client.probe(self.state)
        return result, time.monotonic() - started

    def test_a_broken_reply_is_reported_as_invalid_not_raised(self):
        # http.client raises HTTPException subclasses for some of these, and HTTPException is not an OSError.
        head = b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n'
        replies = dict(
            nested_lists=full_reply(b'[' * 4000),
            nested_objects=full_reply(b'{"":' * 1020 + b'1'),
            bad_status_line=b'garbage\r\n\r\n',
            header_line_too_long=head + b'X: ' + b'a' * 70000 + b'\r\n\r\n{}',
            too_many_headers=head + b''.join(b'X%d: y\r\n' % i for i in range(150)) + b'\r\n{}',
            bad_chunk_size=head + b'Transfer-Encoding: chunked\r\n\r\nzz\r\n{}\r\n0\r\n\r\n',
        )
        for name, data in replies.items():
            with self.subTest(name):
                reply = data if callable(data) else lambda conn, stop, data=data: conn.sendall(data)
                result, _ = self.probe(RawServer(self, reply))
                self.assertEqual((result['checked'], result['reachable'], result['code']), (True, True, 'response_invalid'))
                self.assertNotIn('status', result)

    def test_dribbling_server_cannot_stretch_the_one_second_probe(self):
        result, elapsed = self.probe(RawServer(self, dribble_reply))
        # The dribbled header alone takes about 15 s; generous slack for a loaded CI runner.
        self.assertLess(elapsed, 6, result)
        self.assertEqual((result['checked'], result['reachable'], result['code']), (True, False, 'deadline_exceeded'))

    def test_healthy_reply_still_reports_bounded_fields(self):
        body = json.dumps(dict(status='ok', device='cpu', loaded=['multilingual', 'other'])).encode()
        result, _ = self.probe(RawServer(self, full_reply(body)))
        self.assertEqual((result['reachable'], result['status'], result['device'], result['loaded']),
                         (True, 'ok', 'cpu', ['multilingual']))
        self.assertIs(result['pinned_model_loaded'], True)
        self.assertNotIn('code', result)


HOOK_WRAPPER = '''import contextlib, importlib.util, io, json, sys
scripts, hook, vault, state = sys.argv[1:5]
sys.path.insert(0, scripts)
spec = importlib.util.spec_from_file_location('hook_under_test', hook)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
module.HOOK_BUDGET = 60  # what the turn says, not how fast
sys.argv = ['hook', '--vault', vault, '--state', state, '--harness', 'claude']
sys.stdin = io.StringIO(json.dumps({'hook_event_name': 'UserPromptSubmit', 'prompt': 'how do we deploy the quartz site',
                                    'session_id': 'sentetik'}))
buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    module.main()
sys.stdout.write('REPORT:' + json.dumps({'output': buffer.getvalue(), 'modules': sorted(sys.modules)}))
'''


class HookTest(LayaCase):
    def test_hook_with_laya_down_keeps_local_context_and_never_loads_torch(self):
        vault, self.state = self.root / 'vault', self.state.resolve()
        (vault / 'notes').mkdir(parents=True)
        (vault / 'notes/deploy.md').write_text('---\nid: deploy\n---\nQuartz deploy steps: push to main.\n', encoding='utf-8')
        SyncEngine(vault.resolve(), self.state).sync()
        self.config(url='http://127.0.0.1:%d' % closed_port(), enable=['auto_context'])
        self.hand_edit(mode='on')
        wrapper = self.root / 'wrapper.py'
        wrapper.write_text(HOOK_WRAPPER, encoding='utf-8')
        command = [sys.executable, wrapper, SCRIPTS, SCRIPTS / 'beyin_v3_hook.py', vault, self.state]
        result = subprocess.run(list(map(str, command)), capture_output=True, timeout=60,
                                env=isolated_env(self.root / 'home'))
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout.decode('utf-8').split('REPORT:', 1)[1])
        self.assertIn('Quartz deploy steps', json.loads(report['output'])['hookSpecificOutput']['additionalContext'])
        self.assertIn('beyin_v3_laya', report['modules'])
        for name in ('laya', 'torch', 'transformers'):
            self.assertNotIn(name, report['modules'])


if __name__ == '__main__':
    unittest.main()
