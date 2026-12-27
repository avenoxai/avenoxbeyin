# Adapted from Forn hafiza-os; see docs/v3/THIRD-PARTY-JEV.txt.
"""The Jev client: requests, answers, cache and log; chat providers; `beyin.py jev`; loopback endpoints.

A plain-http endpoint reaches loopback only, and the name localhost is never resolved: a hosts file, a
search domain or a resolver could send it elsewhere, and getaddrinfo often returns ::1 first, where
another local account can listen on the bridge's port. http://localhost is dialed as 127.0.0.1, then
[::1] when nothing listens there; any other name is refused. Offline: loopback servers only, and a
lookup of localhost would answer with a documentation (TEST-NET-3) address.
"""
import base64
import contextlib
from http.server import BaseHTTPRequestHandler
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
import zlib

from local_server import ThreadingHTTPServer
from v3_in_process import run_here
from v3_jev_openrouter_test import CLI, CommandCase, load_module
from v3_package_helpers import ROOT, run_python, windows_runtime_env

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_jev_client as j
from beyin_v3_jev_client import chat_answers, chat_wire

client = j


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.vault=Path(self.temp.name); None
        self.cards=[dict(id='one',title='A',statement='B',scope='user',domains=['all'],secret_extra='never send')]
        self.calls=[]
        self.env=patch.dict(os.environ,{'TYPESAFE_API_KEY':'test-key'},clear=True);self.env.start();self.addCleanup(self.env.stop)

    def config(self,**kw):
        (self.vault/'jev.json').write_text(json.dumps(dict(mode='shadow',**kw)))

    def transport(self,url,body,key,timeout):
        self.calls.append(body)
        self.assertNotIn('secret_extra',json.dumps(body))
        return dict(answers={q:dict(type='score',score=1.8,confidence='ignored') for q in body['questions']},usage=dict(input_tokens=3,output_tokens=2))

    def run_client(self,**kw):
        return j.evaluate(self.vault,'question',self.cards,transport=self.transport,**kw)

    def cached(self):
        return list((self.vault / '.cache/jev').glob('*.json'))

    def test_default_off(self):
        self.assertEqual(self.run_client()['mode'],'off');self.assertFalse(self.calls)

    def test_cache_source_and_scope_binding(self):
        self.config()
        a=self.run_client(source_versions={'a':'1'});self.assertEqual(a['scores'],{'one':1.8})
        self.assertTrue(self.run_client(source_versions={'a':'1'})['cache_hit'])
        self.assertFalse(self.run_client(source_versions={'a':'2'})['cache_hit'])
        self.assertFalse(self.run_client(source_versions={'a':'2'},scope='project:other')['cache_hit'])
        self.assertEqual(len(self.calls),3)
        for path in (self.vault/'.cache/jev').glob('*.json'):
            if os.name != 'nt':
                self.assertEqual(path.stat().st_mode&0o777,0o600)
            self.assertNotIn('test-key',path.read_text());self.assertNotIn('question',path.read_text())

    @unittest.skipUnless(os.name == 'posix', 'directory locks are POSIX only')
    def test_cache_publication_and_retention_share_lock(self):
        import beyin_v3_retention as retention
        self.config(cache_ttl=1)
        self.run_client()
        path = next((self.vault / '.cache/jev').glob('*.json'))
        cached = json.loads(path.read_text())
        cached['created_at'] = 0
        path.write_text(json.dumps(cached))
        os.utime(path, (0, 0))
        with retention.jev_cache_directory(self.vault) as fd:
            self.assertIsNotNone(fd)
            result = self.run_client()
            self.assertEqual(result['scores'], {'one': 1.8})
            self.assertIn('cache_write_failed', result['diagnostics'])
            self.assertEqual(json.loads(path.read_text())['created_at'], 0)
        replace = j.os.replace
        def publish(source, destination):
            self.assertEqual(retention.sweep_jev_cache(self.vault), 0)
            self.assertTrue(path.exists())
            return replace(source, destination)
        with patch.object(j.os, 'replace', side_effect=publish):
            result = self.run_client()
        self.assertNotIn('cache_write_failed', result['diagnostics'])
        self.assertGreater(json.loads(path.read_text())['created_at'], 0)
        self.assertEqual(retention.sweep_jev_cache(self.vault), 0)

    def test_facets(self):
        self.config()
        r=self.run_client(facets=['A','B']);self.assertEqual(len(r['facet_scores']),2)
        self.assertEqual(set(self.calls[0]['questions']),{'f0_c0','f1_c0'})

    def test_budget_and_bad_config(self):
        self.config(max_questions=1)
        self.assertTrue(self.run_client(facets=['A','B'])['degraded']);self.assertFalse(self.calls)
        (self.vault/'jev.json').write_text('{bad')
        self.assertEqual(j.inspect_config(self.vault)['valid'],False)
        self.assertIn('config_invalid',self.run_client()['diagnostics'])

    def test_endpoint_and_error_redaction(self):
        self.config(base_url='http://example.com')
        self.assertTrue(self.run_client()['degraded']);self.assertFalse(self.calls)
        self.config()
        def bad(*args): raise RuntimeError('test-key PRIVATE')
        r=j.evaluate(self.vault,'q',self.cards,transport=bad)
        self.assertNotIn('PRIVATE',json.dumps(r));self.assertNotIn('test-key',json.dumps(r))

    def test_env_file_literal_not_executed(self):
        keyfile=self.vault/'env';keyfile.write_text('TYPESAFE_API_KEY="$(touch nope)"\n')
        self.config(env_file=str(keyfile))
        with patch.dict(os.environ,{},clear=True):
            self.assertEqual(j._environment(j.load_config(self.vault))['TYPESAFE_API_KEY'],'$(touch nope)')
        self.assertFalse((self.vault/'nope').exists())

    def test_deadline(self):
        # The transport blocks far longer than the deadline, so a loaded CI runner
        # cannot blur "returned at the deadline" into "waited for the transport".
        self.config(timeout=0.05)
        release=threading.Event();self.addCleanup(release.set)
        def slow(*args): release.wait(10); return {}
        start=time.monotonic()
        result=j.evaluate(self.vault,'q',self.cards,transport=slow)
        self.assertLess(time.monotonic()-start,5)
        self.assertIn('deadline_exceeded',result['diagnostics'])

    def test_http_errors_give_a_category_without_the_body_or_a_retry(self):
        self.config()
        for status, expected in [(401, 'http_unauthorized'), (429, 'http_rate_limited'), (502, 'http_server_error'),
                                 (503, 'http_server_error')]:
            with self.subTest(status=status):
                calls = []

                def fail(*args):
                    calls.append(args)
                    raise urllib.error.HTTPError('https://example.com/private', status, 'PRIVATE', {}, None)
                result = j.evaluate(self.vault, 'q', self.cards, transport=fail)
                self.assertTrue(result['degraded'])
                self.assertIn(expected, result['diagnostics'])
                self.assertEqual((result['http_status'], len(calls)), (status, 1))
                self.assertNotIn('PRIVATE', json.dumps(result))

    def test_metadata_and_config(self):
        self.config()
        result=j.evaluate(self.vault,'q',self.cards,transport=lambda *a:dict(model='jev-1.13.0',answers={
            'f0_c0':dict(type='score',score=1,confidence=0.8)}))
        self.assertEqual(result['reported_model'],'jev-1.13.0')
        self.assertEqual(result['confidence_provenance']['present'],1)
        self.assertFalse(result['confidence_provenance']['used_for_selection'])
        for config in [dict(env_file=123),dict(timeout=float('nan')),dict(timeout=float('inf'))]:
            self.config(**config)
            self.assertFalse(j.inspect_config(self.vault)['valid'])

    def test_cache_expiry(self):
        self.config(cache_ttl=1);self.run_client()
        path=next((self.vault/'.cache/jev').glob('*.json'));v=json.loads(path.read_text());v['created_at']=0;path.write_text(json.dumps(v))
        self.assertFalse(self.run_client()['cache_hit'])

    def test_invalid_answer_diagnostics_preserve_usage_without_raw_content(self):
        self.config()

        def score(value, **fields):
            return {'f0_c0': dict(type='score', score=value, **fields)}
        variants = [
            ({}, 'answer_keys_mismatch'),
            ({'other': dict(type='score', score=2)}, 'answer_keys_mismatch'),
            ({'f0_c0': dict(type='choice', score=1)}, 'answer_type'),
            (score(True), 'score_range_or_type'),
            (score(float('nan')), 'score_range_or_type'),
            (score(3), 'score_range_or_type'),
            (score(-1), 'score_range_or_type'),
            (score(1, probabilities={'bad': 1}), 'probability_keys'),
            (score(1, probabilities=[.5, .5]), 'probability_shape'),
            (score(1, probabilities=[-.1, .1, 1]), 'probability_range_or_type'),
            (score(1, probabilities=[.33, .33, .33]), 'probability_sum'),
            (score(1, probabilities=[.1, .1, .1]), 'probability_sum')]
        usage = {'input_tokens': 5, 'output_tokens': 2}
        for answers, issue in variants:
            with self.subTest(answers=answers):
                result = j.evaluate(self.vault, 'q', self.cards,
                                    transport=lambda *a: dict(answers=answers, private='DO NOT LOG', usage=usage))
                self.assertTrue(result['degraded'])
                self.assertEqual((result['answer_issue'], result['usage'], result['scores']), (issue, usage, {}))
                self.assertNotIn('DO NOT LOG', json.dumps(result))
        self.assertFalse(self.cached())

    def test_purpose_profiles_and_cache_separation(self):
        self.config()
        for purpose in ('retrieval','memory_review','evidence_review'):
            result=self.run_client(purpose=purpose,facets=['Requested relationship'])
            self.assertFalse(result['degraded']);self.assertFalse(result['cache_hit'])
            self.assertEqual(result['purpose'],purpose)
            self.assertTrue(self.run_client(purpose=purpose,facets=['Requested relationship'])['cache_hit'])
        self.assertEqual(len(self.calls),3)
        self.assertEqual(self.calls[0]['questions']['f0_c0']['criteria'],j.CRITERIA)
        self.assertEqual(self.calls[1]['questions']['f0_c0']['criteria'],j.REVIEW_CRITERIA)
        self.assertIn('anchor record',self.calls[1]['questions']['f0_c0']['instructions'])
        self.assertIn('unapproved proposal',self.calls[1]['questions']['f0_c0']['instructions'])
        self.assertIn('exact evidence quotes',self.calls[2]['questions']['f0_c0']['instructions'])
        self.assertNotEqual(self.calls[1]['questions'],self.calls[2]['questions'])

    def answer_items(self):
        return [dict(id='k0',claim='Notes are short.',quotes=['prefers short notes'],context=['Quartz prefers short notes. Agreed in March.']),
                dict(id='k1',claim='Notes are long.',quotes=['prefers short notes'],context=[])]

    def choice(self,choice='supports',confidence=.93,**changes):
        rest=round((1-confidence)/2,4)
        return dict(dict(type='choice',choice=choice,confidence=confidence,
                         probabilities={k:confidence if k==choice else rest for k in j.RELATIONS}),**changes)

    def answer_client(self,answer=None,items=None,**kw):
        def transport(url,body,key,timeout):
            self.calls.append(body)
            return dict(answers={q:answer or self.choice() for q in body['questions']})
        return j.evaluate(self.vault,'',self.answer_items() if items is None else items,purpose='answer_check',transport=transport,**kw)

    def test_answer_check_keys_items_and_asks_one_backticked_choice_each(self):
        self.config()
        # This fixture checks the request shape; test_deadline covers real elapsed time.
        with patch.object(j, 'time', wraps=time) as clock:
            clock.monotonic.return_value = 1.0
            result=self.answer_client()
        self.assertFalse(result['degraded'], result['diagnostics'])
        self.assertEqual(result['relations']['k1'],dict(choice='supports',confidence=.93,probabilities=self.choice()['probabilities']))
        body=self.calls[0]
        self.assertEqual(body['state'],dict(items=dict(
            k0=dict(claim='Notes are short.',evidence=dict(quotes=['prefers short notes'],source_context=['Quartz prefers short notes. Agreed in March.'])),
            k1=dict(claim='Notes are long.',evidence=dict(quotes=['prefers short notes'])))))
        self.assertEqual(set(body['questions']),{'k0','k1'})
        self.assertEqual(body['questions']['k1']['criteria'],j.RELATIONS)
        self.assertIn('`items.k1.evidence`',body['questions']['k1']['instructions'])
        self.assertIn('`items.k1.claim`',body['questions']['k1']['instructions'])
        self.assertTrue(self.answer_client()['cache_hit'])
        self.assertEqual(self.answer_client()['relations'],result['relations'])
        self.assertEqual(len(self.calls),1)

    def test_answer_check_rejects_bad_payloads_before_network(self):
        self.config()
        item=self.answer_items()[0]
        for items in ([dict(item,id='K0')],[dict(item,id='a.b')],[item,item],[dict(item,quotes=[])],[dict(item,claim=' ')],
                      [dict(item,context=[''])],[dict(item,extra='x')],[{k:v for k,v in item.items() if k!='context'}]):
            result=self.answer_client(items=items)
            self.assertTrue(result['degraded']);self.assertIn('payload_invalid',result['diagnostics'])
        self.assertIn('payload_invalid',self.answer_client(facets=['Caller question'])['diagnostics'])
        self.assertFalse(self.calls)

    def test_answer_check_bad_choices_do_not_cache(self):
        self.config()
        good=self.choice()['probabilities']
        for answer in (self.choice(type='score'),dict(self.choice(),choice='maybe'),dict(self.choice(),choice='contradicts'),
                       self.choice(confidence=1.2),self.choice(confidence=True),self.choice(probabilities=dict(good,supports=.5)),
                       self.choice(probabilities={k:v for k,v in good.items() if k!='says_nothing'}),self.choice(probabilities=[.9,.05,.05])):
            result=self.answer_client(answer=answer)
            self.assertTrue(result['degraded']);self.assertEqual(result['relations'],{})
        self.assertFalse(list((self.vault/'.cache/jev').glob('*.json')))

    def test_unknown_purpose_rejected_before_network(self):
        self.config()
        for purpose in ('raw_prompt',None,[]):
            result=self.run_client(purpose=purpose)
            self.assertTrue(result['degraded']);self.assertIn('purpose_invalid',result['diagnostics'])
        self.assertFalse(self.calls)

    def test_captured_vercel_quantization_provider_only(self):
        cases=[(.63,{'0':.4,'1':.56,'2':.03}),(.08,{'0':.93,'1':.05,'2':.01})]
        for score,probabilities in cases:
            raw={'answers':{'x':dict(type='score',score=score,probabilities=probabilities)}}
            with self.assertRaises(ValueError):j._scores(raw,['x'])
            count=[]
            self.assertEqual(j._scores(raw,['x'],allow_quantized=True,quantized_counter=count),{'x':score})
            self.assertEqual(count,['x'])
        self.config(provider='vercel')
        def response(*args):return dict(answers={'f0_c0':dict(type='score',score=.63,probabilities={'2':.03,'0':.4,'1':.56})})
        result=j.evaluate(self.vault,'q',self.cards,transport=response)
        self.assertFalse(result['degraded']);self.assertEqual(result['quantized_probability_count'],1)
        self.assertIn('quantized_probability',result['diagnostics']);self.assertEqual(result['scores'],{'one':.63})
        cached=j.evaluate(self.vault,'q',self.cards,transport=response)
        self.assertTrue(cached['cache_hit']);self.assertEqual(cached['quantized_probability_count'],1)
        self.config(provider='typesafe')
        self.assertTrue(j.evaluate(self.vault,'q',self.cards,transport=response)['degraded'])

    def test_quantization_rejects_infeasible_distribution_and_score(self):
        for score,probabilities in [(1,[0,0,0]),(.63,[.4,.56,.0]),(1.2,[.4,.56,.03]),
                                    (.63,[.401,.56,.03]),(.08,[.93,.05,.04]),
                                    (1,[-.01,.5,.5]),(1,[True,.0,.0]),(1,['.4',.56,.03])]:
            raw={'answers':{'x':dict(type='score',score=score,probabilities=probabilities)}}
            with self.assertRaises(ValueError):j._scores(raw,['x'],allow_quantized=True)
        # A sum above one can also be valid independent rounding, not normalization.
        raw={'answers':{'x':dict(type='score',score=1,probabilities=[.34,.34,.33])}}
        self.assertEqual(j._scores(raw,['x'],allow_quantized=True),{'x':1.0})

    def test_an_unusable_endpoint_is_named_as_such(self):
        for url in ('https://api.typesafe.ai:99999', 'https://api.typesafe.ai:notaport', 'https://api.typesafe.ai:-1',
                    'https://[::1', 'https://[notip]/v1'):
            with self.subTest(url=url):
                with self.assertRaisesRegex(ValueError, '^endpoint_invalid$'):
                    j._endpoint(url)
                self.config(base_url=url)
                result = j.evaluate(self.vault, 'test query', self.cards)
                self.assertTrue(result['degraded'])
                self.assertIn('endpoint_invalid', result['diagnostics'])
                self.assertNotIn('request_failed', result['diagnostics'])

    def test_a_configuration_change_during_a_cache_hit_gives_no_stale_scores(self):
        self.config()
        self.assertFalse(self.run_client()['degraded'])
        inspect = j.inspect_config
        for first_changed in (3, 4):  # while the cache is read, and at the final check
            with self.subTest(first_changed=first_changed):
                reads = []

                def changing(vault):
                    reads.append(vault)
                    config = inspect(vault)
                    return dict(config, policy_revision='changed') if len(reads) >= first_changed else config
                with patch.dict(os.environ, {}, clear=True), patch.object(j, 'inspect_config', side_effect=changing):
                    result = self.run_client()
                self.assertTrue(result['degraded'])
                self.assertEqual((result['scores'], result['diagnostics']), ({}, ['configuration_changed']))
        self.assertEqual(len(self.calls), 1)

    def test_transport_names_a_client_user_agent(self):
        # #1548: Cloudflare answers 403 to urllib's default User-Agent. The request carries a fixed
        # product name, never a key or vault detail.
        seen = []

        class Opener:
            def open(self, request, timeout):
                seen.append(request)
                return io.BytesIO(b'{"answers":{}}')
        with patch.object(j, '_opener', lambda endpoint: Opener()):
            answer = j._transport('https://bridge.invalid/v1/systemone', {'q': 1}, 'test-key', 3)
        self.assertEqual(answer, {'answers': {}})
        headers = {k.lower(): v for k, v in seen[0].header_items()}
        self.assertEqual((headers['user-agent'], headers['authorization']), ('beyin-v3-jev/1.0', 'Bearer test-key'))

    def log_rows(self):
        return [json.loads(line) for line in (self.vault / 'jev-calls.jsonl').read_text(encoding='utf-8').splitlines()]

    def test_rows_carry_provider_and_wire_request_count(self):
        self.config()
        first, second = self.run_client(), self.run_client()
        self.assertEqual((first['http_requests'], second['http_requests'], second['cache_hit']), (1, 0, True))
        self.assertEqual([(r['provider'], r['network_requests'], r['http_requests']) for r in self.log_rows()],
                         [('typesafe', 1, 1), ('typesafe', 0, 0)])
        self.assertEqual(j._recent(self.vault)['network_requests'], 1)
        self.assertNotIn('test-key', json.dumps(self.log_rows()))

    def test_free_text_provider_is_not_logged(self):
        j.log_event(self.vault, dict(purpose='retrieval', mode='on', provider='Https://x.invalid', http_requests=2))
        [row] = self.log_rows()
        self.assertNotIn('provider', row)
        self.assertEqual(row['http_requests'], 2)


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


PUBLIC = '203.0.113.7'  # TEST-NET-3: what a hijacked lookup of localhost answers here
KEY = 'MARKERLOCALHOSTKEY'
NOTE = 'MARKERLOCALHOSTNOTE'
PROXY_NAMES = ('HTTP_PROXY', 'http_proxy', 'HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy')


def tiny_png(width=4, height=2):
    """A valid RGB PNG, so the cover pack can finish a run against the stub bridge."""
    def chunk(kind, data):
        return len(data).to_bytes(4, 'big') + kind + data + zlib.crc32(kind + data).to_bytes(4, 'big')
    header = width.to_bytes(4, 'big') + height.to_bytes(4, 'big') + bytes([8, 2, 0, 0, 0])
    raw = b''.join(b'\x00' + b'\x80\x40\x20' * width for _ in range(height))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(raw))
            + chunk(b'IEND', b''))


def serve(test, label, hits, family=socket.AF_INET, port=0, redirect=None):
    """A loopback server that answers every question with 1.5, or sends every call to `redirect`."""
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
            hits.append(dict(who=label, auth=self.headers.get('Authorization', ''), path=self.path,
                             host=self.headers.get('Host', '')))
            if '/images/' in self.path:  # the cover pack's API call: answer with an image
                reply = dict(data=[dict(b64_json=base64.b64encode(tiny_png()).decode())], size='4x2')
            else:
                reply = dict(answers={name: dict(type='score', score=1.5) for name in body.get('questions', {})},
                             usage=dict(input_tokens=4, output_tokens=1))
            data = json.dumps(reply).encode()
            self.send_response(307 if redirect else 200)
            if redirect:
                self.send_header('Location', redirect)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        address_family = family

        def server_bind(self):
            if family == socket.AF_INET6 and hasattr(socket, 'IPV6_V6ONLY'):
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            self.socket.bind(self.server_address)
            self.server_address = self.socket.getsockname()

    server = Server(('127.0.0.1' if family == socket.AF_INET else '::1', port), Handler)
    threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return server.server_address[1]


def serve_ipv6(test, label, hits, port=0):
    """serve() on [::1], or None where the host has no IPv6 loopback."""
    if socket.has_ipv6:
        try:
            return serve(test, label, hits, socket.AF_INET6, port)
        except OSError:
            pass


def hijack_resolution(test):
    """Any lookup of a name answers PUBLIC; connects off loopback fail without leaving the host.

    Returns (lookups, dials): the names that were resolved and the addresses that were dialed.
    """
    lookups, dials = [], []
    real_getaddrinfo, real_connect = socket.getaddrinfo, socket.socket.connect
    literal = ('127.0.0.1', '::1', PUBLIC)

    def getaddrinfo(host, port, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        if name not in literal and name is not None:
            lookups.append(name)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (PUBLIC, port))]
        return real_getaddrinfo(host, port, *args, **kwargs)

    def connect(sock, address):
        dials.append(address[0])
        if address[0] not in ('127.0.0.1', '::1'):
            raise ConnectionRefusedError('test: off-loopback dial blocked')
        return real_connect(sock, address)

    for patcher in (patch('socket.getaddrinfo', getaddrinfo), patch.object(socket.socket, 'connect', connect)):
        patcher.start()
        test.addCleanup(patcher.stop)
    return lookups, dials


class LocalhostEndpointTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        patcher = patch.dict(os.environ, {'TYPESAFE_API_KEY': KEY, **windows_runtime_env()}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.hits = []
        # The user's bridge on IPv4 loopback and, where the host has IPv6 loopback, another listener
        # on [::1] with the same port number.
        self.port = serve(self, 'bridge', self.hits)
        self.squatter = serve_ipv6(self, 'squatter', self.hits, self.port)

    def card(self):
        return dict(id='one', title='Banka notu', statement='Ozel ' + NOTE + ' icerik.', scope='user', domains=['demo'])

    def evaluate(self, base_url=None, env_url=None):
        if base_url:
            (self.state / 'jev.json').write_text(json.dumps(dict(mode='shadow', base_url=base_url)), encoding='utf-8')
        else:
            client.set_mode(self.state, 'shadow')
        if env_url:
            os.environ['TYPESAFE_BASE_URL'] = env_url
        return client.evaluate(self.state, 'banka', [self.card()])

    def assert_bridge_only(self, advice):
        # The user's bridge on 127.0.0.1 answers; the [::1] listener on the same port gets nothing.
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual(advice['scores'], {'one': 1.5})
        self.assertEqual([(hit['who'], hit['path']) for hit in self.hits], [('bridge', '/v1/systemone')])
        self.assertIn(KEY, self.hits[0]['auth'])

    def test_a_local_base_url_reaches_the_bridge_not_the_squatter(self):
        for base in ('http://localhost:%d', 'http://LocalHost:%d', 'http://localhost.:%d', 'http://127.0.0.1:%d'):
            with self.subTest(base=base):
                self.hits.clear()
                self.assert_bridge_only(self.evaluate(base_url=base % self.port))
                if base == 'http://localhost:%d':  # the server sees the name the user wrote
                    self.assertEqual(self.hits[0]['host'], 'localhost:%d' % self.port)

    def test_localhost_in_typesafe_base_url_reaches_the_bridge_not_the_squatter(self):
        self.assert_bridge_only(self.evaluate(env_url='http://localhost:%d/v1' % self.port))

    def test_localhost_is_never_resolved_and_dials_loopback(self):
        # A hosts file or resolver that answers a public address for localhost changes nothing.
        lookups, dials = hijack_resolution(self)
        self.assertEqual(socket.getaddrinfo('localhost', 80)[0][4][0], PUBLIC)  # the fake is live
        lookups.clear()
        for base in ('http://localhost:%d', 'http://LOCALHOST.:%d/v1'):
            self.hits.clear()
            self.assert_bridge_only(self.evaluate(base_url=base % self.port))
        self.assertEqual(lookups, [])
        self.assertTrue(dials)
        self.assertEqual(set(dials), {'127.0.0.1'})

    def test_localhost_falls_back_to_ipv6_loopback_when_ipv4_refuses(self):
        hits = []
        port = serve_ipv6(self, 'v6-bridge', hits)
        if port is None:
            self.skipTest('IPv6 loopback is not available on this host')
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if probe.connect_ex(('127.0.0.1', port)) == 0:
                self.skipTest('the same IPv4 port is taken on this host')
        lookups, dials = hijack_resolution(self)
        advice = self.evaluate(base_url='http://localhost:%d' % port)
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual([hit['who'] for hit in hits], ['v6-bridge'])
        self.assertEqual((lookups, dials), ([], ['127.0.0.1', '::1']))

    def test_other_local_names_are_refused(self):
        for base in ('http://sub.localhost:%d', 'http://localhost.localdomain:%d', 'http://localhost..:%d'):
            with self.subTest(base=base):
                advice = self.evaluate(base_url=base % self.port)
                self.assertTrue(advice['degraded'])
                self.assertIn('endpoint_invalid', advice['diagnostics'])
                self.assertEqual(advice['scores'], {})
                self.assertEqual(self.hits, [])  # neither the key nor the note text left the process

    def test_redirect_off_loopback_is_not_followed(self):
        port = serve(self, 'redirect', self.hits, redirect='http://%s:%d/v1/systemone' % (PUBLIC, 80))
        lookups, dials = hijack_resolution(self)
        advice = self.evaluate(base_url='http://localhost:%d' % port)
        self.assertEqual([hit['who'] for hit in self.hits], ['redirect'])
        self.assertTrue(advice['degraded'])
        self.assertEqual(advice['scores'], {})
        self.assertNotIn(PUBLIC, dials)

    def test_plain_http_connection_dials_loopback_only(self):
        # Even a URL that got past _endpoint cannot make the Jev opener dial another address.
        lookups, dials = hijack_resolution(self)
        for url in ('http://%s:%d/v1/systemone' % (PUBLIC, self.port), 'http://example.invalid:%d/' % self.port):
            with self.assertRaises(urllib.error.URLError, msg=url):
                client._opener('http://localhost:%d' % self.port).open(
                    urllib.request.Request(url, data=b'{}', method='POST'), timeout=2)
        self.assertEqual((lookups, dials, self.hits), ([], [], []))

    def test_literal_ipv6_loopback_is_accepted(self):
        if not self.squatter:
            self.skipTest('IPv6 loopback is not available on this host')
        advice = self.evaluate(base_url='http://[::1]:%d' % self.port)
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual([hit['who'] for hit in self.hits], ['squatter'])

    def test_endpoint_rule(self):
        for base in ('http://127.1:8765', 'http://[::ffff:127.0.0.1]:8765', 'http://example.com', 'ftp://127.0.0.1',
                     'http://localhost..:8765', 'http://sub.localhost:8765', 'http://localhost.localdomain:8765',
                     'http://LocalHost.localdomain', 'http://localhost.example.com', 'http://\u217clocalhost:8765',
                     'http://\u217cocalhost:8765', 'http://localhost\u3002:8765', 'http://user@localhost:8765',
                     'http://localhost:8765?x=1', 'http://localhost:99999', 'http://localhost%2e:8765'):
            with self.assertRaises(ValueError, msg=base):
                client._endpoint(base)
        for base in ('http://127.0.0.1:8765', 'http://[::1]:8765', 'https://localhost:8443', 'https://api.typesafe.ai',
                     'http://localhost:8765', 'http://localhost.:8765', 'http://LOCALHOST', 'HTTP://LocalHost.:1/v1'):
            self.assertTrue(client._endpoint(base).endswith('/v1/systemone'), base)

    def test_loopback_never_goes_through_a_configured_proxy(self):
        proxied = []
        proxy = 'http://127.0.0.1:%d' % serve(self, 'proxy', proxied)
        os.environ.update({name: proxy for name in PROXY_NAMES})
        # Control: urllib by itself sends http://127.0.0.1 through HTTP_PROXY.
        request = urllib.request.Request('http://127.0.0.1:%d/v1/systemone' % self.port, data=b'{}', method='POST')
        with urllib.request.build_opener().open(request, timeout=5) as response:
            response.read()
        self.assertEqual((len(proxied), self.hits), (1, []))
        proxied.clear()
        for base in ('http://localhost:%d', 'http://localhost.:%d', 'http://127.0.0.1:%d'):
            self.hits.clear()
            self.assert_bridge_only(self.evaluate(base_url=base % self.port))
        self.assertEqual(proxied, [])

        def proxies(endpoint):
            handlers = [h for h in client._opener(endpoint).handlers if isinstance(h, urllib.request.ProxyHandler)]
            self.assertLessEqual(len(handlers), 1)
            return handlers[0].proxies if handlers else {}
        for endpoint in ('http://127.0.0.1:8765/v1/systemone', 'http://localhost:8765/v1/systemone',
                         'http://[::1]:8765/v1/systemone', 'https://127.0.0.1/v1/systemone',
                         'https://localhost:8443/v1/systemone'):
            self.assertEqual(proxies(endpoint), {}, endpoint)
        # A remote provider behind a corporate proxy keeps working.
        self.assertEqual(proxies('https://api.typesafe.ai/v1/systemone').get('https'), proxy)


class KapakApiUrlTest(unittest.TestCase):
    """Same rule for the cover pack, which sends OPENAI_API_KEY to its --api-url."""

    def run_api(self, url, env=None):
        # uret.py builds its openers at import time and urllib reads *_PROXY then, as in the real CLI;
        # so the module is imported under the same environment the run uses.
        spec = importlib.util.spec_from_file_location('kapak_uretimi_uret_localhost',
                                                      ROOT / 'extras/kapak-uretimi/uret.py')
        uret = importlib.util.module_from_spec(spec)
        hits = []
        port = serve(self, 'bridge', hits)
        serve_ipv6(self, 'squatter', hits, port)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        (folder / 'temel.txt').write_text('Sakin bir masa.\n', encoding='utf-8')
        err = io.StringIO()
        with patch.dict(os.environ, {'OPENAI_API_KEY': KEY, **windows_runtime_env(), **(env or {})}, clear=True), \
                patch.object(sys, 'dont_write_bytecode', True), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            spec.loader.exec_module(uret)
            try:
                code = uret.main(['api', '--prompts', str(folder / 'temel.txt'), '--out', str(folder / 'o'),
                                  '--api-url', url % port, '--paralel', '1'])
            except SystemExit as exc:
                code = exc.code
        return code, err.getvalue(), hits

    def test_localhost_api_url_is_dialed_as_loopback_without_a_lookup(self):
        lookups, dials = hijack_resolution(self)
        code, err, hits = self.run_api('http://localhost:%d/v1')
        self.assertEqual(code, 0, err)
        self.assertEqual(lookups, [])
        self.assertTrue(dials)
        self.assertEqual(set(dials), {'127.0.0.1'})
        self.assertEqual([hit['who'] for hit in hits], ['bridge'])
        self.assertIn(KEY, hits[0]['auth'])
        self.assertTrue(hits[0]['host'].startswith('localhost:'), hits[0]['host'])

    def test_localhost_api_url_skips_a_configured_proxy(self):
        proxied = []
        proxy = 'http://127.0.0.1:%d' % serve(self, 'proxy', proxied)
        code, err, hits = self.run_api('http://localhost:%d/v1', env={name: proxy for name in PROXY_NAMES})
        self.assertEqual(proxied, [])
        self.assertEqual([hit['who'] for hit in hits], ['bridge'])
        self.assertEqual(code, 0, err)

    def test_other_local_names_are_refused_before_any_call(self):
        for url in ('http://sub.localhost:%d/v1', 'http://localhost.localdomain:%d/v1'):
            code, err, hits = self.run_api(url)
            self.assertEqual(code, 2, url)
            self.assertIn('https', err)
            self.assertEqual(hits, [])


class ProviderCommandTest(CommandCase):
    """`beyin.py jev`: explicit provider selection and credential isolation."""

    def cli(self, *arguments, keys=(), **options):
        return super().cli(*arguments, **{name: 'SYNTHETIC_' + name + '_MARKER' for name in keys}, **options)

    def test_parser_observes_new_registrations_without_rebuilding(self):
        parser = load_module(CLI).parser()
        with patch.dict(client.PROVIDER_SPECS):
            client.register_provider(client.ProviderSpec('fixture', 'FIXTURE_API_KEY',
                                                         'https://example.invalid/chat/completions', 'fixture-model'))
            parsed = parser.parse_args(['--vault', str(self.vault), 'jev', 'shadow', '--provider', 'fixture'])
        self.assertEqual(parsed.provider, 'fixture')

    def test_help_tracks_providers_and_unknown_names_fail_before_writing(self):
        help_text = self.cli('--help', run=run_python).stdout.decode()
        for provider in client.PROVIDERS:
            self.assertIn(provider, help_text)
        self.assertEqual(self.cli('shadow', '--provider', 'not-a-provider', run=run_python).returncode, 2)
        self.assertFalse((self.state / 'jev.json').exists())

    def test_keys_do_not_select_or_replace_a_provider(self):
        names = [client.key_variable(p) for p in ('anthropic', 'openai-compatible', 'openai')]
        self.assertEqual(len(set(names)), len(names))
        result = self.ok('shadow', keys=names)
        self.assertEqual(result['provider'], 'typesafe')
        self.assertFalse(result['key_present'])
        other = self.ok('shadow', '--provider', 'anthropic', keys=names[1:])
        self.assertFalse(other['key_present'])
        self.assertIn(names[0], other['warning'])
        saved = self.ok('status', keys=names[:1])
        self.assertEqual(saved['provider'], 'anthropic')
        self.assertTrue(saved['key_present'])
        self.assertIn('shadow', saved['calibration_notice'])

    def test_a_missing_key_is_named(self):
        for provider, variable in (('google', 'GEMINI_API_KEY'), ('openai', 'OPENAI_API_KEY')):
            with self.subTest(provider=provider):
                self.assertEqual(self.ok('shadow', '--provider', provider)['warning'],
                                 variable + ' is not set; calls degrade to local results.')
        vercel = self.ok('shadow', '--provider', 'vercel')
        self.assertIn('VERCEL_API_KEY', vercel['warning'])
        self.assertNotIn('TYPESAFE_API_KEY', self.human(vercel))

    def test_vercel_output_names_the_variables_and_the_address_in_use(self):
        missing = self.ok('shadow', '--provider', 'vercel', keys=['VERCEL_API_KEY', 'TYPESAFE_API_KEY'])
        self.assertIn('VERCEL_BASE_URL', missing['warning'])
        self.assertNotIn('provider_notice', missing)
        self.assertNotIn('VERCEL_API_KEY,', missing['warning'])
        for command, shown in (('jev', missing), ('doctor', {'jev': missing})):
            self.assertIn('kullanilamaz: VERCEL_BASE_URL.', self.human(shown, command).replace('ı', 'i'))
        self.env['VERCEL_BASE_URL'] = 'https://bridge.invalid/private-path'
        ready = self.ok('status', keys=['VERCEL_API_KEY'])
        self.assertNotIn('warning', ready)
        self.assertIn('https://bridge.invalid,', ready['provider_notice'])
        self.assertNotIn('private-path', json.dumps(ready) + self.human(ready))
        self.assertIn('Anahtar (VERCEL_API_KEY): var', self.human(ready))
        # A file from 3.29.0 reads the TypeSafe variables; the output must say so.
        (self.state / 'jev.json').write_text('{"mode":"shadow","provider":"vercel"}')
        saved = self.ok('status', keys=['TYPESAFE_API_KEY', 'VERCEL_API_KEY'])
        self.assertEqual((saved['key_variable'], saved['key_present']), ('TYPESAFE_API_KEY', True))
        self.assertIn('api.typesafe.ai', saved['provider_notice'])
        self.assertIn('Anahtar (TYPESAFE_API_KEY): var', self.human(saved))
        # Choosing Vercel again without its pair changes nothing and says what is missing.
        del self.env['VERCEL_BASE_URL']
        refused = self.refused('on', '--provider', 'vercel', keys=['TYPESAFE_API_KEY', 'VERCEL_API_KEY'])
        self.assertEqual(refused['message'], 'vercel_pair_missing')
        self.assertIn('kullanilamaz: VERCEL_BASE_URL.', refused['hint'])
        self.assertIn('Hicbir sey degismedi', refused['hint'])

    def test_a_name_from_an_older_file_is_explained_with_the_next_step(self):
        self.state.mkdir()
        (self.state / 'jev.json').write_text('{"mode":"on","provider":"google"}')
        status = self.ok('status', keys=['GEMINI_API_KEY'])
        self.assertEqual(status['mode'], 'off')
        self.assertIn('--provider <ad>', self.human(status))
        self.assertNotIn('bozuk', self.human(status))
        self.assertIn('jev shadow --provider <ad>', self.human({'jev': status}, 'doctor'))
        refused = self.refused('on', keys=['GEMINI_API_KEY'])
        self.assertEqual(refused['message'], 'provider_not_chosen')
        self.assertIn('--provider', refused['hint'])
        self.assertIn('Anahtar: yok', self.human(self.ok('off')))

    def test_a_key_written_into_the_file_is_named_but_not_shown(self):
        self.state.mkdir()
        self.env['ANTHROPIC_API_KEY'] = 'SYNTHETIC_ANTHROPIC_API_KEY_MARKER'
        for model in (self.env['ANTHROPIC_API_KEY'], 'sk-' + 'abcdefghijklmnopqrstuvwxyz'):
            (self.state / 'jev.json').write_text(json.dumps(dict(mode='on', provider='anthropic', anthropic=dict(model=model))))
            result = self.cli('status')
            self.assertNotIn(model.encode(), result.stdout + result.stderr)
            status = json.loads(result.stdout)
            for command, shown in (('jev', status), ('doctor', {'jev': status})):
                self.assertIn('bir anahtar var', self.human(shown, command))

    def test_a_key_typed_as_the_model_is_never_repeated(self):
        known = 'ab/cdefgh12-ijkl3456'  # the shape of a model name, but the value of a key variable
        self.env['GEMINI_API_KEY'] = known
        for model in ('sk-' + 'abcdefghijklmnopqrstuvwxyz', 'Zq81LmPx77TtVw20', 'org/Zq81LmPx77TtVw20', 'gpt-4o', known):
            for provider in ('openai', 'google', 'openrouter', 'typesafe', 'laya'):
                with self.subTest(model=model, provider=provider):
                    result = self.cli('shadow', '--provider', provider, '--model', model)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertNotIn(model.encode(), result.stdout + result.stderr)
                    self.assertIn(b"invalid choice: (value not repeated) (choose from 'multilingual', 'english')", result.stderr)
        self.assertFalse((self.state / 'jev.json').exists())
        shown = self.cli('shadow', '--provider', 'google', '--model', 'openai/gpt-5')
        self.assertEqual(shown.returncode, 2)
        self.assertIn(b"'openai/gpt-5'", shown.stderr)

    def test_a_key_typed_anywhere_else_is_never_repeated(self):
        # --key does not exist, but people try it.
        key = 'sk-' + 'abcdefghijklmnopqrstuvwxyz'
        for arguments, said in (
                (('jev', 'shadow', '--key', key), '--key'), (('jev', 'shadow', '--api-key=' + key), '--api-key'),
                (('jev', 'shadow', key), 'unrecognized'), (('jev', 'shadow', '--provider', key), '--provider'),
                (('jev', key), 'argument mode'), (('jev', 'shadow', '--check=' + key), '--check'),
                (('jev', 'shadow', '--enable', key), '--enable'),
                (('--json', 'jev', 'shadow', '--key', key), '--key')):
            with self.subTest(arguments=arguments):
                result = run_here(CLI, ['--vault', self.vault, '--state', self.state, *arguments], ROOT, self.env)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(key.encode(), result.stdout + result.stderr)
                self.assertIn(said.encode(), result.stdout + result.stderr)

    def test_compatible_service_saves_model_and_never_uses_openai_credentials(self):
        provider = 'openai-compatible'
        base = 'https://example.invalid/v1'
        result = self.ok('shadow', '--base-url', base, '--model', 'org/model-v1', '--provider', provider,
                         keys=['OPENAI_API_KEY'])
        self.assertEqual(result[provider]['model'], 'org/model-v1')
        self.assertIn(base, result['provider_notice'])
        self.assertFalse(result['key_present'])
        key = client.key_variable(provider)
        saved = self.ok('shadow', '--model', 'org/model-v2', keys=[key])
        self.assertTrue(saved['key_present'])
        self.assertEqual(saved[provider]['model'], 'org/model-v2')
        for part in (provider, key, base, 'org/model-v2', 'ölçülmedi'):
            self.assertIn(part, self.human(saved))
        self.refused('shadow', '--provider', provider, '--base-url', 'https://user@example.invalid/v1')
        secret = 'sk-' + 'abcdefghijklmnopqrstuvwxyz'
        refused = self.refused('shadow', '--provider', provider, '--base-url', base + '/' + secret)
        self.assertNotIn(secret, json.dumps(refused))
        self.assertIn('ortam değişkenine', refused['hint'])


if __name__ == '__main__':
    unittest.main()
