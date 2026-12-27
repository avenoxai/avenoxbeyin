# Adapted from Forn hafiza-os; see docs/v3/THIRD-PARTY-JEV.txt.
import json
import math
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_jev_client as j

class ClientTests(unittest.TestCase):
    def setUp(self):
        self.vault = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cards=[dict(id='one',title='A',statement='B',scope='user',domains=['all'],secret_extra='never send')]
        self.calls=[]
        self.enterContext(patch.dict(os.environ, {'TYPESAFE_API_KEY': 'test-key'}, clear=True))

    def config(self,**kw):
        (self.vault/'jev.json').write_text(json.dumps(dict(mode='shadow',**kw)))
    def transport(self,url,body,key,timeout):
        self.calls.append(body)
        self.assertNotIn('secret_extra',json.dumps(body))
        return dict(answers={q:dict(type='score',score=1.8,confidence='ignored') for q in body['questions']},usage=dict(input_tokens=3,output_tokens=2))
    def run_client(self,**kw):
        return j.evaluate(self.vault,'question',self.cards,transport=self.transport,**kw)
    def test_default_off(self):
        self.assertEqual(self.run_client()['mode'],'off');self.assertFalse(self.calls)

    def test_status_uses_one_settings_snapshot(self):
        self.config(provider='laya')
        read = Path.read_text
        def switch_after_read(path, *args, **kwargs):
            data = read(path, *args, **kwargs)
            if path.name == 'jev.json':
                path.write_text('{"mode":"off"}', encoding='utf-8')
            return data

        with patch.object(Path, 'read_text', switch_after_read):
            status = j.status(self.vault)
        self.assertEqual((status['saved_mode'], status['mode']), ('shadow', 'shadow'))
        self.assertEqual(status['laya']['model'], 'multilingual')
        self.assertEqual(j.status(self.vault)['mode'], 'off')

    def test_cache_source_and_scope_binding(self):
        self.config()
        a=self.run_client(source_versions={'a':'1'});self.assertEqual(a['scores'],{'one':1.8})
        cached = self.run_client(source_versions={'a': '1'})
        self.assertTrue(cached['cache_hit'])
        self.assertEqual((a['http_requests'], cached['http_requests']), (1, 0))
        raw = (self.vault / 'jev-calls.jsonl').read_text(encoding='utf-8')
        self.assertNotIn('test-key', raw)
        rows = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual([(r['provider'], r['network_requests'], r['http_requests']) for r in rows],
                         [('typesafe', 1, 1), ('typesafe', 0, 0)])
        self.assertEqual(j._recent(self.vault)['network_requests'], 1)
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

    def test_free_text_provider_is_not_logged(self):
        j.log_event(self.vault, dict(purpose='retrieval', mode='on', provider='Https://x.invalid', http_requests=2))
        row = json.loads((self.vault / 'jev-calls.jsonl').read_text(encoding='utf-8'))
        self.assertNotIn('provider', row)
        self.assertEqual(row['http_requests'], 2)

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
    def test_error_redaction(self):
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
        self.config(timeout=0.05)
        release=threading.Event();self.addCleanup(release.set)
        def slow(*args): release.wait(10); return {}
        start=time.monotonic()
        result=j.evaluate(self.vault,'q',self.cards,transport=slow)
        self.assertLess(time.monotonic()-start,5)
        self.assertIn('deadline_exceeded',result['diagnostics'])
    def test_metadata_and_config(self):
        self.config()
        result=j.evaluate(self.vault,'q',self.cards,transport=lambda *a:dict(model='jev-1.13.0',answers={
            'f0_c0':dict(type='score',score=1,confidence=0.8)}))
        self.assertEqual((result['reported_model'], result['confidence_provenance']['present']), ('jev-1.13.0', 1))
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
        variants = [
            ({}, 'answer_keys_mismatch'),
            ({'f0_c0':dict(type='choice',score=1)}, 'answer_type'),
            ({'other': dict(type='score', score=2)}, 'answer_keys_mismatch'),
            *(({'f0_c0': dict(type='score', score=v)}, 'score_range_or_type') for v in (True, float('nan'), 3, -1)),
            ({'f0_c0':dict(type='score',score=1,probabilities={'bad':1})}, 'probability_keys'),
            ({'f0_c0':dict(type='score',score=1,probabilities=[.5,.5])}, 'probability_shape'),
            ({'f0_c0':dict(type='score',score=1,probabilities=[-.1,.1,1])}, 'probability_range_or_type'),
            ({'f0_c0':dict(type='score',score=1,probabilities=[.33,.33,.33])}, 'probability_sum')]
        for answers,issue in variants:
            result=j.evaluate(self.vault,'q',self.cards,transport=lambda *a:dict(answers=answers,private='DO NOT LOG',usage={'input_tokens':5,'output_tokens':2}))
            self.assertTrue(result['degraded']); self.assertEqual(result['answer_issue'],issue)
            self.assertEqual(result['usage'],{'input_tokens':5,'output_tokens':2})
            self.assertNotIn('DO NOT LOG',json.dumps(result))
            self.assertEqual(result['scores'],{})
        self.assertFalse(list((self.vault/'.cache/jev').glob('*.json')))

    def test_purpose_profiles_and_cache_separation(self):
        self.config()
        for purpose in ('retrieval','evidence_review'):
            result=self.run_client(purpose=purpose,facets=['Requested relationship'])
            self.assertFalse(result['degraded']);self.assertFalse(result['cache_hit'])
            self.assertEqual(result['purpose'],purpose)
            self.assertTrue(self.run_client(purpose=purpose,facets=['Requested relationship'])['cache_hit'])
        self.assertEqual(len(self.calls),2)
        self.assertEqual(self.calls[0]['questions']['f0_c0']['criteria'],j.CRITERIA)
        self.assertEqual(self.calls[1]['questions']['f0_c0']['criteria'],j.REVIEW_CRITERIA)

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

    def test_http_status_only_no_response_body_or_retry(self):
        import urllib.error
        self.config()
        for status, code in [(401, 'http_unauthorized'), (429, 'http_rate_limited'), (502, 'http_server_error')]:
            with patch.object(self, 'transport', side_effect=urllib.error.HTTPError(
                    'https://example.com/private', status, 'PRIVATE', {}, None)) as failed:
                result = self.run_client()
            failed.assert_called_once()
            self.assertTrue(result['degraded'])
            self.assertEqual(result['http_status'], status)
            self.assertIn(code, result['diagnostics'])
            self.assertNotIn('PRIVATE', json.dumps(result))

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
        rounded=self.choice(probabilities=dict(supports=.93,contradicts=.03,says_nothing=.03))
        self.assertEqual([self.answer_client(rounded)['cache_hit'] for _ in range(2)],[False,True])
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

    def test_malformed_addresses_and_loopback_lookalikes_never_reach_the_transport(self):
        for base in ('http://127.1:8765', 'http://[::ffff:127.0.0.1]:8765', 'http://example.com', 'ftp://127.0.0.1',
                     'http://localhost..:8765', 'http://sub.localhost:8765', 'http://localhost.localdomain:8765',
                     'http://LocalHost.localdomain', 'http://localhost.example.com', 'http://\u217clocalhost:8765',
                     'http://\u217cocalhost:8765', 'http://localhost\u3002:8765', 'http://user@localhost:8765',
                     'http://localhost:8765?x=1', 'http://localhost:99999', 'http://localhost%2e:8765',
                     'https://api.typesafe.ai:99999', 'https://api.typesafe.ai:notaport', 'https://api.typesafe.ai:-1',
                     'https://[::1', 'https://[notip]/v1'):
            with self.subTest(base=base):
                self.config(base_url=base)
                result = self.run_client()
                self.assertTrue(result['degraded'])
                self.assertIn('endpoint_invalid', result['diagnostics'])
                self.assertEqual((result['scores'], self.calls), ({}, []))

    def test_policy_changes_during_a_cache_hit_never_return_stale_scores(self):
        self.config()
        self.assertEqual(self.run_client()['scores'], {'one': 1.8})
        original = j.inspect_config
        for step in (3, 4):  # during lookup and at the final check
            def changed(vault):
                policy = original(vault)
                if inspect.call_count >= step:
                    policy['policy_revision'] = 'changed'
                return policy
            with self.subTest(step=step), patch.dict(os.environ, {}, clear=True), \
                    patch.object(j, 'inspect_config', side_effect=changed) as inspect:
                result = self.run_client()
                self.assertTrue(result['degraded'])
                self.assertEqual((result['scores'], result['diagnostics']), ({}, ['configuration_changed']))
                self.assertEqual(len(self.calls), 1)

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
            wire = j.chat_wire(provider, BODY)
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
            answers = j.chat_answers(provider, raw, BODY)['answers']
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
                j.chat_answers('openai-compatible', raw, BODY)

    def test_messages_rejects_partial_or_invalid_distributions(self):
        for rows in [[], ROWS[:-1], [[True, 0], *ROWS[1:]], [[1.1, -.1], *ROWS[1:]],
                     [[.6, .6], *ROWS[1:]], [[1], *ROWS[1:]]]:
            with self.assertRaisesRegex(ValueError, 'answers_invalid'):
                j.chat_answers('anthropic', messages(rows), BODY)
        with self.assertRaisesRegex(ValueError, 'answers_invalid'):
            j.chat_answers('anthropic', dict(messages(ROWS), stop_reason='max_tokens'), BODY)

if __name__ == '__main__':
    unittest.main()
