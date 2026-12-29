"""The optional advisor over a synthetic vault: what is sent, what never is, and how an answer is applied.

Offline: every provider is an in-process transport; no key, network or real vault.
"""
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import tempfile
import unittest
import math
import runpy
import threading
from types import SimpleNamespace
import unicodedata
from unittest.mock import patch

from v3_in_process import install_here, run_here
from v3_package_helpers import ROOT, isolated_env, unhurried_advisor

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client
import beyin_v3_jev_client as j
from beyin_v3_memory_assessment import assess_memory


class AdvisorVault(unittest.TestCase):
    """An empty vault with an index, a synthetic key and a transport that keeps every request."""

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(root / 'state', self.vault)
        self.addCleanup(self.store.close)
        self.state = self.store.state_dir
        self.calls = []
        self.enterContext(patch.dict(os.environ, {'TYPESAFE_API_KEY': 'synthetic-key'}, clear=True))
        unhurried_advisor(self, advisor)

    def note(self, ident, text, **extra):
        path = self.vault / (ident + '.md')
        path.write_text(text, encoding='utf-8')
        return self.store.ingest(dict(id=ident, title=ident, text=text, source=path.name, **extra))

    def sent(self):
        return json.dumps(self.calls, ensure_ascii=False)

    def sent_ids(self):
        return {card['id'] for body in self.calls for card in body['state'].get('candidates', [])}

    def sent_titles(self):
        return {note['title'] for body in self.calls for note in body['state'].get('notes', {}).values()}

    def strict(self, query):
        return self.store.context_for('claude', query, strict=True)

    def auto(self, query, local=None, transport=None, **options):
        return advisor.auto_context(self.store, 'claude', query, local or self.strict(query),
                                    transport=transport or self.transport, **dict(dict(budget_chars=6000), **options))


class AdvisorTest(AdvisorVault):
    def setUp(self):
        AdvisorVault.setUp(self)  # also used as an unbound fixture by v3_jev_answer_test
        self.enterContext(patch.object(client, 'time', wraps=time)).monotonic.return_value = 1.0
        self.a = self.record('a')
        self.b = self.record('b')

    def record(self, ident, **extra):
        text = 'Quartz project prefers short notes.'
        path = self.vault / (ident + '.md')
        path.write_text(text, encoding='utf-8')
        extra.setdefault('updated_at', '2026-01-02' if ident == 'b' else '2026-01-01')  # of two that match alike the later first
        return self.store.ingest(dict(id=ident, text=text, source=path.name,
                                     project=extra.pop('project', 'quartz'), **extra))

    def config(self, mode='shadow', **limits):
        config = dict(mode=mode, timeout=10, **limits)
        (self.state / 'jev.json').write_text(json.dumps(config), encoding='utf-8')

    def transport(self, url, body, key, timeout):
        self.calls.append(body)
        cards = body['state']['candidates']
        return {'answers': {q: {'type': 'score', 'score': 2 if cards[int(q.split('_c')[1])]['id'] == 'a' else 1}
                            for q in body['questions']}}

    def context(self, query='short notes', transport=None, **kw):
        return advisor.advise_context(self.store, query, project='quartz', transport=transport or self.transport, **kw)

    def changing(self, change):
        """The transport, with something changed while the request is on its way."""
        def transport(*args):
            change()
            return self.transport(*args)
        return transport

    def edit_a(self):
        (self.vault / 'a.md').write_text('changed', encoding='utf-8')

    def proposal(self):
        return dict(status='proposed', project='quartz', claim='Use short notes for Quartz.',
                    evidence=[dict(record_id='a', source_sha256=self.a['source_sha256'],
                                   quote='Quartz project prefers short notes.')])

    def review(self, proposal=None, project='quartz', transport=None):
        return advisor.review_candidate(self.store, proposal or self.proposal(), project=project,
                                        transport=transport or self.transport)

    def test_nullable_titles_are_empty_bounded_and_do_not_mutate_records(self):
        self.config()
        for i, title in enumerate((None, '', 'Başlık ' * 40, 123)):
            with self.subTest(title=title):
                ident = 'nullable-' + str(i)
                self.record(ident, title=title)
                self.calls.clear()
                result = self.context()
                cards = {card['id']: card for card in self.calls[-1]['state']['candidates']}
                self.assertEqual((cards[ident]['title'], cards['b']['title']), (str(title or '')[:160], ''))
                self.assertFalse(result['jev']['degraded'])
                indexed = {r['id']: r for r in self.store.candidates('short notes', project='quartz')}
                self.assertEqual(indexed[ident]['title'], title)

    def test_off_has_no_calls_or_cache(self):
        local = self.store.retrieve('short notes', project='quartz')
        self.assertEqual(self.context()['records'], local['records'])
        self.assertFalse(self.calls)
        self.assertFalse((self.state / '.cache').exists())

    def test_shadow_retains_order_on_reranks_same_set(self):
        self.config()
        shadow = self.context()
        self.assertEqual([r['id'] for r in shadow['records']], ['b', 'a'])
        self.config('on')
        selected = self.context()
        for field in ('records', 'citations'):
            self.assertEqual([r['id'] for r in selected[field]], ['a', 'b'])
        self.assertEqual(selected['used_chars'], shadow['used_chars'])

    def test_on_delivers_the_answering_passage_of_a_long_note_like_plain_context(self):
        # Longer than the delivery budget, with the answer at the end.
        text = '# Board meeting\n\n' + ''.join(
            f'## Agenda {i}\n\n' + 'Office plants were watered. ' * 30 + '\n\n' for i in range(14))
        text += '## Storage rent\n\nIt is 42.500 TL a month from January.\n'
        self.note('minutes', text, project='quartz')
        plain = self.store.retrieve('storage rent', project='quartz')
        self.assertIn('42.500 TL', plain['records'][0]['text'])
        self.config('on')
        result = self.context('storage rent')
        self.assertEqual((result['jev']['mode'], result['jev']['degraded']), ('on', False))
        self.assertEqual(result['records'], plain['records'])

    def test_scope_visibility_trust_and_stale_excluded_before_send(self):
        self.record('foreign', project='elsewhere')
        self.record('private', title=None, visibility='private')
        self.record('untrusted', trust='untrusted')
        self.record('stale')
        (self.vault / 'stale.md').write_text('changed', encoding='utf-8')
        self.config()
        self.context()
        self.assertEqual(self.sent_ids(), {'a', 'b'})

    def test_query_secret_stops_call_and_leaves_local_context(self):
        self.config()
        result = self.context('short notes password=123456789012')
        self.assertTrue(result['jev']['degraded'])
        self.assertFalse(self.calls)
        self.assertEqual(result['records'], self.store.retrieve('short notes password=123456789012', project='quartz')['records'])

    def test_private_or_missing_project_rejected(self):
        with self.assertRaises(ValueError):
            self.context(audience='private')
        with self.assertRaises(ValueError):
            advisor.advise_context(self.store, 'notes', project=None)

    def test_an_answer_is_dropped_when_its_basis_changed_or_the_provider_failed(self):
        def fail(*args):
            raise TimeoutError('must not appear')
        source = (self.vault / 'a.md').read_bytes()
        for name, transport, delivered in (
                ('source', self.changing(self.edit_a), ['b']),
                ('mode', self.changing(lambda: self.config('off')), ['b', 'a']),
                ('failure', fail, ['b', 'a'])):
            with self.subTest(name):
                (self.vault / 'a.md').write_bytes(source)
                self.config('on')
                result = self.context(transport=transport)
                self.assertEqual([r['id'] for r in result['records']], delivered)
                self.assertEqual(result['jev']['scores'], {})
                self.assertNotIn('must not appear', json.dumps(result))
                if name != 'mode':
                    self.assertTrue(result['jev']['degraded'])

    def test_review_never_mutates_database_or_source(self):
        self.config()
        before = self.store.database.read_bytes()
        result = self.review()
        self.assertFalse(result['memory_written'])
        self.assertFalse(result['approved'])
        self.assertFalse(result['jev']['degraded'])
        self.assertEqual(before, self.store.database.read_bytes())
        self.assertEqual(hashlib.sha256((self.vault / 'a.md').read_bytes()).hexdigest(), self.a['source_sha256'])

    def test_review_scope_quote_and_hash_are_exact(self):
        self.config()
        for field, value in [('record_id', 'absent'), ('source_sha256', 'wrong'), ('quote', 'invented')]:
            proposal = self.proposal()
            proposal['evidence'][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.review(proposal)
        with self.assertRaises(ValueError):
            self.review(project='elsewhere')
        self.assertFalse(self.calls)

    def test_review_rejects_source_drift_during_io(self):
        self.config()
        result = self.review(transport=self.changing(self.edit_a))
        self.assertTrue(result['jev']['degraded'])
        self.assertEqual(result['jev']['scores'], {})

    def advise_long_pool(self, fail_on=None):
        """Sixteen notes over the 800-character excerpt: too much for one 24,000-character request."""
        for i in range(advisor.MANUAL_POOL):
            text = f'Release planning note {i:02d}. ' + f'Checklist item {i} covers staging and rollback steps. ' * 30
            self.note(f'n{i:02d}', text, project='quartz')

        def transport(url, body, key, timeout):
            ids = [c['id'] for c in body['state']['candidates']]
            self.calls.append(dict(ids=ids, chars=len(json.dumps(body, ensure_ascii=False))))
            if fail_on in ids:
                raise TimeoutError('synthetic')
            return {'answers': {q: {'type': 'score', 'score': 2 if ids[int(q.split('_c')[1])] == 'n15' else 1}
                                for q in body['questions']}}
        local = self.store.retrieve('release planning', project='quartz')
        return local, self.context('release planning', transport)

    def test_large_pool_is_split_into_packages_that_fit(self):
        self.config('on')
        _local, result = self.advise_long_pool()
        jev = result['jev']
        self.assertFalse(jev['degraded'], jev['diagnostics'])
        self.assertNotIn('budget_exceeded', jev['diagnostics'])
        self.assertTrue(2 <= len(self.calls) <= 3, len(self.calls))
        self.assertEqual((jev['packages'], jev['http_requests']), (len(self.calls), len(self.calls)))
        self.assertTrue(all(call['chars'] <= 24000 for call in self.calls))
        sent = [ident for call in self.calls for ident in call['ids']]
        self.assertEqual(len(sent), advisor.MANUAL_POOL)
        self.assertEqual(len(set(sent)), len(sent))
        self.assertEqual(set(jev['scores']), set(sent))
        self.assertEqual(result['records'][0]['id'], 'n15')

    def test_failed_package_keeps_local_order_without_retry(self):
        self.config('on')
        local, result = self.advise_long_pool(fail_on='n15')
        self.assertTrue(result['jev']['degraded'])
        self.assertEqual((result['jev']['scores'], result['records']), ({}, local['records']))
        for field in ('packages', 'http_requests'):
            self.assertEqual(result['jev'][field], len(self.calls))
        self.assertEqual(sum(call['ids'].count('n15') for call in self.calls), 1)

    def test_pool_needing_more_than_three_packages_makes_no_call(self):
        self.config('on', max_input_chars=6000)
        local, result = self.advise_long_pool()
        self.assertTrue(result['jev']['degraded'])
        self.assertIn('budget_exceeded', result['jev']['diagnostics'])
        self.assertFalse(self.calls)
        self.assertEqual(result['records'], local['records'])


class UnscoredStrictRankTest(AdvisorVault):
    """A strict match that may not be sent has no score: it keeps its local place, never rank 0."""

    query = 'quartz deploy pipeline steps'
    secret = 'sk-' + 'b' * 40

    def setUp(self):
        super().setUp()
        self.scores = {'topical': 0.95}
        client.set_mode(self.state, 'on', enable=('auto_context',))

    def scored(self, ident, score, text):
        self.note(ident, text)
        self.scores[ident] = score

    def transport(self, url, body, key, timeout):
        self.calls.append(body)
        titles = {name: note['title'] for name, note in body['state']['notes'].items()}
        return {'answers': {name: {'type': 'noul', 'noul': self.scores[title]}
                            for name, title in dict(titles, topical='topical').items()},
                'usage': {'input_tokens': 256}}

    def deliver(self, *unsent):
        """Local and delivered ids of one turn; the `unsent` notes are strict matches that stay local."""
        local = self.strict(self.query)
        result = self.auto(self.query, local, budget_chars=8000)
        found = [r['id'] for r in local['records'] if r['id'] in unsent]
        self.assertEqual(sorted(found), sorted(unsent))
        self.assertTrue(self.sent_titles().isdisjoint(unsent))
        self.assertNotIn(self.secret, self.sent())
        return found, [r['id'] for r in result['records']], result['jev']

    def test_secret_withheld_strict_record_is_interleaved_not_evicted_at_zero(self):
        self.note('s_secret', f'Quartz deploy pipeline steps token {self.secret}.')
        for i, score in enumerate((0.92, 0.70), start=1):
            self.scored(f's{i}', score, f'Quartz deploy pipeline steps note {i}.')
        # Two loose matches (one shared word only) rescued above AUTO_RESCUE.
        self.scored('l1', 0.90, 'Undo a previous release and deploy safely.')
        self.scored('l2', 0.82, 'Check rollback health and deploy again.')
        _local, delivered, jev = self.deliver('s_secret')
        self.assertEqual(delivered, ['s1', 's_secret', 'l1', 'l2', 's2'])
        self.assertEqual((jev['added'], jev['dropped']), (2, 0))

    def test_policy_local_and_secret_withheld_strict_records_keep_strict_order(self):
        self.note('s_policy', 'Quartz deploy pipeline steps policy local note.', remote_allowed=False)
        self.note('s_secret', f'Quartz deploy pipeline steps secret note {self.secret}.')
        self.scored('s1', 0.94, 'Quartz deploy pipeline steps remote 1.')
        self.scored('l1', 0.91, 'Rollback guide before you deploy.')
        self.scored('l2', 0.84, 'Verify health before you deploy.')
        (first, second), delivered, _jev = self.deliver('s_policy', 's_secret')
        self.assertEqual(delivered, ['s1', first, 'l1', second, 'l2'])

    def test_gate_failure_keeps_secret_withheld_strict_record(self):
        self.note('s_secret', f'Quartz deploy pipeline steps key {self.secret}.')
        self.scored('s1', 0.9, 'Quartz deploy pipeline steps remote one.')
        self.scored('s2', 0.8, 'Quartz deploy pipeline steps remote two.')
        self.scores['topical'] = 0.05
        _local, delivered, jev = self.deliver('s_secret')
        self.assertEqual(delivered, ['s_secret'])
        self.assertEqual(jev, {'dropped': 2, 'added': 0})


class InstalledAdvisorTest(unittest.TestCase):
    def test_installed_cli_keeps_local_default_and_reviews_without_writing_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            vault = root / 'vault'
            vault.mkdir()
            env = isolated_env(root / 'home')
            installed = install_here(vault, root / 'state', env, repeated=False)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            source = vault / 'notes' / 'demo.md'
            source.parent.mkdir(exist_ok=True)
            source.write_text('---\n{"id":"demo-note","project":"demo","visibility":"internal"}\n---\n'
                              'Use short demo notes.\n', encoding='utf-8')
            before = source.read_bytes()

            def run(*args, runner=run_here):
                output = runner(vault / 'beyin.py', [*args, '--project', 'demo', '--json'], vault, env)
                self.assertEqual(output.returncode, 0, output.stderr)
                self.assertEqual(source.read_bytes(), before)
                return json.loads(output.stdout)

            local = run('context', 'short demo notes')
            self.assertNotIn('jev', local)
            advised = run('context', 'short demo notes', '--jev')
            self.assertEqual((advised['records'], advised['jev']['mode']), (local['records'], 'off'))
            rec = local['records'][0]
            evidence = [dict(record_id=rec['id'], source_sha256=rec['source_sha256'], quote='Use short demo notes.')]
            proposal, claims = root / 'proposal.json', root / 'claims.json'
            proposal.write_text(json.dumps(dict(status='proposed', project='demo', claim='Use short demo notes.',
                                                evidence=evidence)), encoding='utf-8')
            claims.write_text(json.dumps([dict(text='Use short demo notes.', citations=evidence)]), encoding='utf-8')
            for bom in (False, True):
                with self.subTest(bom=bom):
                    if bom:
                        for path in (proposal, claims):
                            path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())
                    review = run('jev-review', '--file', proposal)
                    self.assertEqual((review['memory_written'], review['approved']), (False, False))
                    self.assertEqual(review['status'], 'advisory_only')
                    self.assertTrue(run('jev-memory', '--file', proposal)['mechanical_verified'])
                    checked = run('jev-answer', '--file', claims)
                    claim, = checked['claims']
                    self.assertEqual((claim['verdict'], claim['mechanical_verified']), ('uncertain', True))
                    self.assertFalse(checked['memory_written'])


class JevCompatibleEndpointErrorTest(unittest.TestCase):
    def test_missing_or_invalid_base_url_raises_endpoint_invalid_not_model_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            with self.assertRaisesRegex(ValueError, '^endpoint_invalid$'):
                client.set_mode(state, 'shadow', provider='openai-compatible', laya={'model': 'org/gpt-4o'})
            self.assertFalse((state / 'jev.json').exists())

            with self.assertRaisesRegex(ValueError, '^endpoint_invalid$'):
                client.set_mode(
                    state,
                    'shadow',
                    provider='openai-compatible',
                    laya={'model': 'org/gpt-4o', 'base_url': 'http://example.invalid/v1'},
                )
            self.assertFalse((state / 'jev.json').exists())

    def test_negative_control_invalid_model_still_reports_model_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            with self.assertRaisesRegex(ValueError, '^openai-compatible_model_invalid$'):
                client.set_mode(state, 'shadow', provider='openai-compatible', laya={'model': 'bad model with spaces'})
            with self.assertRaisesRegex(ValueError, '^google_model_invalid$'):
                client.set_mode(state, 'shadow', provider='google', laya={'model': 'english'})


class AnswerTest(unittest.TestCase):
    def setUp(self):
        AdvisorTest.setUp(self)
        self.config('on')

    record = AdvisorTest.record
    config = AdvisorTest.config
    proposal = AdvisorTest.proposal

    def claims(self):
        return [dict(text='Use short notes for Quartz.', citations=self.proposal()['evidence'])]

    def answer(self, relation):
        choice, confidence = relation
        rest = round((1 - confidence) / 2, 4)
        return dict(type='choice', choice=choice, confidence=confidence,
                    probabilities={k: confidence if k == choice else rest
                                   for k in ('supports', 'contradicts', 'says_nothing')})

    def verify(self, claims=None, relation=('supports', 0.95), mutate=None):
        import beyin_v3_jev as advisor
        def transport(url, body, key, timeout):
            self.calls.append(body)
            if mutate:
                mutate()
            return {'answers': {q: self.answer(relation) for q in body['questions']}}
        return advisor.verify_answer(self.store, self.claims() if claims is None else claims,
                                     project='quartz', transport=transport)

    def note(self, ident, text):
        path = self.vault / (ident + '.md')
        path.write_text(text, encoding='utf-8')
        return self.store.ingest(dict(id=ident, text=text, source=path.name, project='quartz'))

    def many(self, count):
        return [dict(text='Use short notes for Quartz, variant %d.' % i,
                     citations=self.proposal()['evidence']) for i in range(count)]

    def test_real_client_verdicts_and_no_canonical_writes(self):
        before = self.store.database.read_bytes()
        for relation, expected in [(('supports', 0.95), 'supported'), (('contradicts', 0.95), 'contradicted'),
                                   (('says_nothing', 0.95), 'insufficient'), (('supports', 0.8), 'supported')]:
            claims = self.claims()
            claims[0]['text'] += str(relation)  # separate cache keys
            result = self.verify(claims, relation)
            item = result['claims'][0]
            self.assertEqual((item['verdict'], item['relation'], item['confidence']), (expected, *relation))
            self.assertTrue(item['mechanical_verified'])
            self.assertFalse(result['approved'] or result['memory_written'] or result['rewrites'])
        self.assertEqual(before, self.store.database.read_bytes())
        for choice in ('supports', 'contradicts', 'says_nothing'):
            claims = self.claims()
            claims[0]['text'] += choice
            item = self.verify(claims, (choice, 0.79))['claims'][0]
            self.assertEqual((item['verdict'], item['relation'], item['diagnostics']),
                             ('uncertain', choice, ['low_confidence']))

    def test_off_and_shadow_cannot_verify_semantics(self):
        self.config('off')
        self.assertEqual(self.verify()['claims'][0]['verdict'], 'uncertain')
        self.assertFalse(self.calls)
        self.assertFalse((self.store.state_dir / '.cache').exists())
        self.config('shadow')
        self.assertEqual(self.verify()['claims'][0]['verdict'], 'uncertain')
        self.assertEqual(len(self.calls), 1)

    def test_invalid_evidence_is_not_sent(self):
        for field, value in [('record_id', 'absent'), ('source_sha256', 'wrong'), ('quote', 'invented')]:
            claims = self.claims()
            claims[0]['citations'][0][field] = value
            self.assertEqual(self.verify(claims)['claims'][0]['verdict'], 'insufficient')
        claims = self.claims()
        claims[0]['citations'] = []
        self.assertEqual(self.verify(claims)['claims'][0]['diagnostics'], ['citation_missing'])
        self.assertFalse(self.calls)

    def test_ineligible_sources_are_not_sent(self):
        for ident, fields in [('foreign', {'project': 'other'}), ('private', {'visibility': 'private'}),
                              ('untrusted', {'trust': 'untrusted'})]:
            row = self.record(ident, **fields)
            claims = self.claims()
            claims[0]['citations'][0].update(record_id=ident, source_sha256=row['source_sha256'])
            self.assertEqual(self.verify(claims)['claims'][0]['verdict'], 'insufficient')
        self.assertFalse(self.calls)

    def test_request_validated_before_any_call(self):
        for claims in [[], self.claims() * 21, self.claims() + [{'text': 'bad'}],
                       [dict(text='x' * 32001, citations=[])],
                       [dict(text='password=123456789012', citations=[])]]:
            with self.assertRaises(ValueError):
                self.verify(claims)
        self.assertFalse(self.calls)

    def test_source_and_config_races_drop_verdicts(self):
        result = self.verify(mutate=lambda: (self.vault / 'a.md').write_text('changed', encoding='utf-8'))
        self.assertEqual(result['claims'][0]['verdict'], 'degraded')
        self.record('a')
        result = self.verify(mutate=lambda: self.config('off'), relation=('contradicts', 0.95),
                             claims=[dict(text='Different claim.', citations=self.proposal()['evidence'])])
        self.assertEqual(result['claims'][0]['verdict'], 'degraded')

    def test_visibility_revoked_during_call_drops_verdict(self):
        result = self.verify(mutate=lambda: self.record('a', visibility='private'))
        self.assertEqual(result['claims'][0]['verdict'], 'degraded')

    def test_failure_is_degraded_and_diagnostics_are_sanitized(self):
        def fail():
            raise TimeoutError('PRIVATE provider error')
        result = self.verify(mutate=fail)
        self.assertEqual(result['claims'][0]['verdict'], 'degraded')
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_mixed_claims_batch_only_valid_evidence_and_cache(self):
        claims = [dict(text='No citation.', citations=[])] + self.claims()
        result = self.verify(claims)
        self.assertEqual([r['verdict'] for r in result['claims']], ['insufficient', 'supported'])
        self.assertEqual(list(self.calls[0]['state']['items']), ['k1'])
        self.verify(claims)
        self.assertEqual(len(self.calls), 1)

    def test_twenty_claims_fit_in_batches_of_eight(self):
        with patch.object(self.store, '_eligible', wraps=self.store._eligible) as eligible:
            result = self.verify(self.many(20))
        self.assertEqual(eligible.call_count, 2)
        self.assertEqual([r['verdict'] for r in result['claims']], ['supported'] * 20)
        self.assertEqual(sorted(len(body['questions']) for body in self.calls), [4, 8, 8])
        for body in self.calls:
            self.assertEqual(set(body['questions']), set(body['state']['items']))

    def test_text_around_the_quote_travels_with_it(self):
        row = self.note('plan', 'Old plan: the newsletter goes out on Monday. That plan was cancelled in March.')
        claims = [dict(text='The newsletter goes out on Monday.', citations=[dict(
            record_id='plan', source_sha256=row['source_sha256'], quote='the newsletter goes out on Monday')])] + self.claims()
        self.verify(claims)
        sent = self.calls[0]['state']['items']
        self.assertEqual(sent['k0']['evidence']['quotes'], ['the newsletter goes out on Monday'])
        self.assertIn('cancelled in March', sent['k0']['evidence']['source_context'][0])
        # Even a whole-record quote retains its original project/lifecycle metadata.
        self.assertIn('project', sent['k1']['evidence']['source_context'][0])

    def test_incomplete_long_source_context_abstains_before_network(self):
        row = self.note('long', 'START ' + 'filler words ' * 200 + 'Quartz keeps notes short. ' + 'more filler ' * 200 + 'END')
        result = self.verify([dict(text='Quartz notes are short.', citations=[dict(
            record_id='long', source_sha256=row['source_sha256'], quote='Quartz keeps notes short.')])])
        self.assertFalse(self.calls)
        self.assertTrue(result['claims'][0]['mechanical_verified'])
        self.assertEqual(result['claims'][0]['verdict'], 'uncertain')
        self.assertEqual(result['claims'][0]['diagnostics'], ['source_context_incomplete'])
        claim = result['claims'][0]
        self.assertEqual(claim['context_limit'], advisor.CONTEXT_LIMIT)
        self.assertGreater(claim['context_chars'], claim['context_limit'])
        self.assertEqual(claim['oversized_records'], ['long'])
        self.assertEqual(claim['oversized_record_chars'], {'long': len(advisor.source_context(row))})
        self.assertNotIn('filler', json.dumps(claim))
        self.assertNotIn(row['source'], json.dumps(claim))

    def test_only_the_combined_context_is_too_long(self):
        half = 'filler words ' * 170
        one = self.note('one', 'Quartz keeps notes short. ' + half)
        two = self.note('two', 'Quartz reviews notes weekly. ' + half)
        result = self.verify([dict(text='Quartz notes are short and reviewed.', citations=[
            dict(record_id='one', source_sha256=one['source_sha256'], quote='Quartz keeps notes short.'),
            dict(record_id='two', source_sha256=two['source_sha256'], quote='Quartz reviews notes weekly.')])])
        self.assertFalse(self.calls)
        claim = result['claims'][0]
        self.assertEqual(claim['diagnostics'], ['source_context_incomplete'])
        self.assertGreater(claim['context_chars'], claim['context_limit'])
        self.assertEqual((claim['oversized_records'], claim['oversized_record_chars']), ([], {}))

    def test_sensitive_text_around_a_quote_is_never_sent(self):
        row = self.note('keys', 'Quartz keeps notes short. password=123456789012')
        claims = [dict(text='Quartz notes are short.', citations=[dict(
            record_id='keys', source_sha256=row['source_sha256'], quote='Quartz keeps notes short.')])] + self.claims()
        result = self.verify(claims)
        self.assertEqual([(r['verdict'], r['diagnostics']) for r in result['claims']],
                         [('degraded', ['context_sensitive']), ('supported', [])])
        self.assertNotIn('password', json.dumps(self.calls))
        self.assertEqual(list(self.calls[0]['state']['items']), ['k1'])

    def test_a_batch_over_the_input_budget_is_halved_not_dropped(self):
        (self.store.state_dir / 'jev.json').write_text(json.dumps({'mode': 'on', 'max_input_chars': 2600}), encoding='utf-8')
        result = self.verify(self.many(8))
        self.assertEqual([r['verdict'] for r in result['claims']], ['supported'] * 8)
        self.assertGreater(len(self.calls), 1)
        self.assertEqual(sum(len(body['questions']) for body in self.calls), 8)

    def test_one_failed_request_degrades_only_its_own_batch(self):
        import beyin_v3_jev as advisor
        def transport(url, body, key, timeout):
            if 'k1' in body['questions']:
                raise TimeoutError('PRIVATE provider error')
            return {'answers': {q: self.answer(('supports', 0.95)) for q in body['questions']}}
        with patch.object(advisor, 'BATCH', 1):
            result = advisor.verify_answer(self.store, self.many(3), project='quartz', transport=transport)
        self.assertEqual([r['verdict'] for r in result['claims']], ['supported', 'degraded', 'supported'])
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_multiline_quotes_must_match_both_the_record_and_the_file(self):
        from beyin_v3_sync import SyncEngine

        def check(row, text):
            ref = dict(record_id=row['id'], source_sha256=row['source_sha256'], quote=text)
            return self.verify([dict(text='Claim.', citations=[ref])])['claims'][0]

        crlf = 'First line.\r\nSecond line.'
        lf = crlf.replace('\r', '')
        (self.vault / 'crlf.md').write_bytes(b'---\r\nid: crlf\r\nproject: quartz\r\n---\r\n' + crlf.encode())
        SyncEngine(self.vault, self.store.state_dir).sync()
        synced = next(r for r in self.store._records() if r['id'] == 'crlf')
        (self.vault / 'ingested.md').write_bytes(crlf.encode())
        ingested = self.store.ingest(dict(id='ingested', text=lf, source='ingested.md', project='quartz'))
        for row, exact, other in ((synced, crlf, lf), (ingested, lf, crlf)):
            self.assertTrue(check(row, exact)['mechanical_verified'])
            self.assertEqual(check(row, other)['diagnostics'], ['citation_not_current_or_exact'])
        for number, end in enumerate(('\n', '\r\n', '\r', '\u2028')):
            quote = 'First line.' + end + 'Invented line.'
            source = f'other{number}.md'
            (self.vault / source).write_bytes(crlf.encode())
            row = self.store.ingest(dict(id=f'other{number}', text=quote, source=source, project='quartz'))
            self.assertEqual(check(row, quote)['diagnostics'], ['citation_not_current_or_exact'], repr(end))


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


POLICY = '.beyin-remote.json'
TEXT = 'Quartz project prefers short notes.'
AUTO_QUERY = 'what were the quartz deploy steps when the site server pulls'
AUTO_TEXT = 'Quartz deploy steps: push to main, the site server pulls.'
MARKER = 'MARKERLOCALONLY'  # appears only in local-only note bodies


class RemotePolicyTest(AdvisorVault):
    def setUp(self):
        super().setUp()
        self.note('open', 'Acik/open.md')
        self.hidden = self.note('hidden', 'Yerel/hidden.md', TEXT + ' ' + MARKER + ' hidden.')

    def note(self, ident, source, text=None, **extra):
        # Distinct bodies: identical notes would be collapsed before any request.
        text = text or TEXT + ' Synthetic note ' + ident + '.'
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return self.store.ingest(dict(id=ident, title=ident, text=text, source=source,
                                      project=extra.pop('project', 'quartz'), **extra))

    def policy(self, value):
        raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        (self.vault / POLICY).write_text(raw, encoding='utf-8')

    def status(self):
        return advisor.remote_policy_status(self.vault)

    def config(self, mode='shadow', features=('auto_context',)):
        client.set_mode(self.state, mode, enable=list(features))

    def transport(self, url, body, key, timeout):
        self.calls.append(body)
        return {'answers': {name: (dict(type='score', score=2) if question['type'] == 'score'
                                    else dict(type='noul', noul=0.9))
                            for name, question in body['questions'].items()}}

    def refuse(self, url, body, key, timeout):
        self.calls.append(body)
        raise AssertionError('no remote request expected')

    def manual(self, transport=None):
        return advisor.advise_context(self.store, 'short notes', project='quartz',
                                      transport=transport or self.transport)

    def turn(self):
        return self.store.context_for('claude', AUTO_QUERY, project='quartz', strict=True)

    def per_turn(self, transport=None):
        return self.auto(AUTO_QUERY, self.turn(), transport, project='quartz')

    def explicit(self, record, quote=TEXT):
        """The diagnostics of jev-review, jev-answer and jev-memory about this source, with no request allowed."""
        evidence = [dict(record_id=record['id'], source_sha256=record['source_sha256'], quote=quote)]
        proposal = dict(status='proposed', project='quartz', claim='Use short notes for Quartz.', evidence=evidence)
        claims = [dict(text='Use short notes for Quartz.', citations=evidence)]
        options = dict(project='quartz', transport=self.refuse)
        return [advisor.review_candidate(self.store, proposal, **options)['jev']['diagnostics'],
                advisor.verify_answer(self.store, claims, **options)['claims'][0]['diagnostics'],
                assess_memory(self.store, proposal, **options)['diagnostics']]

    def assert_only_sent(self, *idents):
        self.manual()
        self.assertEqual(self.sent_ids(), set(idents))

    def assert_blocked(self):
        """The policy file is unusable: no request, and status and result say why."""
        result = self.manual(self.refuse)
        self.assertFalse(self.calls)
        self.assertTrue(result['jev']['degraded'])
        self.assertEqual(result['jev']['diagnostics'], ['remote_policy_invalid'])
        self.assertEqual(self.status()['status'], 'error')
        return result

    def test_manual_context_never_sends_a_listed_folder_but_keeps_it_local(self):
        self.config()
        first = self.manual()
        self.assertEqual(self.sent_ids(), {'open', 'hidden'})
        self.assertIn('hidden', first['jev']['scores'])
        self.assertIn(MARKER, self.sent())
        self.assertEqual(len(self.calls), 1)
        self.calls.clear()
        self.policy({'local_only_folders': ['Yerel']})
        second = self.manual()
        self.assertFalse(second['jev']['cache_hit'])
        self.assertEqual(self.sent_ids(), {'open'})
        self.assertNotIn('hidden', second['jev']['scores'])
        # Restore the original cache key before adding new notes.
        (self.vault / POLICY).unlink()
        self.calls.clear()
        self.assertTrue(self.manual(self.refuse)['jev']['cache_hit'])
        self.assertFalse(self.calls)
        self.policy({'local_only_folders': ['Yerel']})
        self.note('later', 'Yerel/alt/later.md')  # created after the policy
        # The folder rule only narrows: a note's own permission never overrides it.
        self.note('opted-in', 'Yerel/opted-in.md', TEXT + ' ' + MARKER + ' opted in.', remote_allowed=True)
        result = self.manual()
        self.assertEqual(self.sent_ids(), {'open'})
        self.assertNotIn(MARKER, self.sent())
        self.assertNotIn('hidden', result['jev']['scores'])
        # Only remote sharing narrows: the local result still carries the note.
        self.assertIn('hidden', {r['id'] for r in result['records']})

    def test_matching_follows_project_scope_rules(self):
        # Case, NFC and folder boundary as .beyin-projects.json; files match whole paths.
        for name, path in (('nested', 'arsiv/kapali/nested.md'), ('sibling', 'arsiv/kapalixyz/sibling.md'),
                           ('prefix', 'Yerelxyz/prefix.md'), ('single', 'tek.md'), ('single-elsewhere', 'Acik/tek.md'),
                           ('accented', 'Çalışma/accented.md')):
            self.note(name, path)
        self.policy({'local_only_folders': ['yerel', 'Arsiv\\Kapali/', unicodedata.normalize('NFD', 'çalışma')],
                     'local_only_files': ['TEK.md']})
        self.config()
        self.assert_only_sent('open', 'sibling', 'prefix', 'single-elsewhere')

    def test_turkish_i_and_repeated_separators_match_in_status_and_at_send_time(self):
        self.note('upper', 'KALDIK/upper.md')
        self.note('dotted', 'İZMİR/dotted.md')
        self.note('lower', 'arşiv/lower.md')
        self.note('nested', 'Yerel/alt/nested.md')
        self.policy({'local_only_folders': ['kaldık', 'izmir', 'ARŞİV', 'Yerel//alt'],
                     'local_only_files': ['Yerel//hidden.md']})
        self.config()
        self.assert_only_sent('open')
        self.assertEqual(self.status()['missing_folders'], [])

    def test_homepage_carrying_a_listed_source_stays_local(self):
        # A workspace homepage copies fields from its dependencies; one listed dependency keeps it local.
        self.policy({'local_only_folders': ['Yerel']})
        allowed = advisor.remote_gate(self.store)
        home = dict(source='Acik/home.md', homepage_dependencies=[dict(source='Acik/open.md'),
                                                                  dict(source='yerel/hidden.md')])
        self.assertFalse(allowed(home))
        self.assertTrue(allowed(dict(home, homepage_dependencies=[dict(source='Acik/open.md')])))

    def test_session_logs_never_leave_on_any_path(self):
        # JEV.md promises it for every path; search used to drop daily/ only from strict matches.
        text = 'Use short notes for Quartz. Quartz deploy steps: the site server pulls. LOGTEXT'
        logs = [self.note('log', 'daily/2026-01-01.md', text + ' a'),
                self.note('log-v3', 'daily/v3/2026-01-02.md', text + ' b')]
        self.note('dailyplan', 'daily-plan/open.md', 'Quartz project prefers short notes in daily plans.')
        (self.state / 'retrieval.json').write_text(json.dumps({'strict_keep': ['daily/']}), encoding='utf-8')
        for policy in (None, {'local_only_folders': ['Baska']}):
            with self.subTest(policy=policy):
                if policy:
                    self.policy(policy)
                self.config()
                self.calls.clear()
                manual = self.manual()
                self.assertIn('dailyplan', self.sent_ids())
                self.assertIn('log', {r['id'] for r in manual['records']})  # still a local result
                self.assertIn('log', {r['id'] for r in self.turn()['records']})
                self.per_turn()
                for log in logs:
                    self.assertEqual(self.explicit(log, text), [['source_local_only']] * 3)
                self.assertNotIn('LOGTEXT', self.sent())
        self.assertFalse(advisor.advisor_gate(self.store)(dict(source='../disari.md')))  # with a policy, as before
        (self.vault / POLICY).unlink()
        allowed = advisor.advisor_gate(self.store)
        page = dict(source='Acik/home.md', homepage_dependencies=[dict(source='daily/2026-01-01.md')])
        self.assertFalse(allowed(page))
        for source, expected in (('Daily/x.md', False), ('Acik/daily/x.md', True), ('daily.md', True),
                                 ('../disari.md', True)):
            with self.subTest(source=source):
                self.assertEqual(allowed(dict(source=source)), expected)

    @unittest.skipUnless(os.name == 'posix', 'directory links need a privilege on Windows')
    def test_a_link_to_the_session_logs_stays_local(self):
        self.note('log', 'daily/2026-01-01.md')
        (self.vault / 'Takma').symlink_to(self.vault / 'daily', target_is_directory=True)
        self.assertFalse(advisor.advisor_gate(self.store)(dict(source='Takma/2026-01-01.md')))

    def test_policy_never_widens_existing_gates(self):
        self.note('private', 'Acik/private.md', visibility='private')
        self.note('flagged', 'Acik/flagged.md', remote_allowed=False)
        self.note('sensitive', 'Acik/sensitive.md', sensitivity='sensitive')
        self.policy({'local_only_folders': [], 'local_only_files': []})
        self.config()
        self.assert_only_sent('open', 'hidden')

    def test_auto_context_never_sends_a_listed_folder(self):
        self.note('deploy', 'Acik/deploy.md', AUTO_TEXT)
        self.note('deploy-private', 'Yerel/deploy.md', 'Quartz site deploy steps: the server pulls main after a push. ' + MARKER)
        self.note('loose-private', 'Yerel/loose.md', 'Undo a release: revert the commit, then deploy again. ' + MARKER)
        self.config('on')
        self.per_turn()
        self.assertIn('deploy-private', self.sent_titles())
        self.assertIn(MARKER, self.sent())
        # The earlier answer stays cached: the narrower card set is a new request, never that answer.
        self.calls.clear()
        self.policy({'local_only_folders': ['Yerel']})
        self.note('deploy-new', 'Yerel/new/deploy.md', 'Quartz site deploy: the server pulls main at night.')
        result = self.per_turn()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.sent_titles() - {'open'}, {'deploy'})
        self.assertNotIn(MARKER, self.sent())
        # A local-only strict match is still delivered locally.
        self.assertIn('deploy-private', {r['id'] for r in result['records']})

    def test_note_moved_into_a_listed_folder_before_sync_is_not_sent(self):
        self.note('moved', 'Acik/moved.md', AUTO_TEXT + ' MARKERMOVED')
        self.policy({'local_only_folders': ['Yerel']})
        self.config('on', features=('context', 'auto_context'))
        # The index still names the old, open path; the file now lives in the listed folder.
        (self.vault / 'Acik/moved.md').rename(self.vault / 'Yerel/moved.md')
        self.manual()
        self.per_turn()
        self.assertTrue(self.calls)
        self.assertNotIn('MARKERMOVED', self.sent())

    def test_review_answer_and_memory_refuse_a_listed_source(self):
        self.config('on')
        # Positive control: without the policy each of the three requests carries the source.
        self.explicit(self.hidden)
        self.assertEqual([MARKER in json.dumps(body) for body in self.calls], [True] * 3)
        self.calls.clear()
        self.policy({'local_only_files': ['Yerel/hidden.md']})
        self.assertEqual(self.explicit(self.hidden), [['source_local_only']] * 3)
        self.assertFalse(self.calls)

    INVALID = (
        '{"local_only_folders": ["Yerel"]',           # not JSON
        '["Yerel"]',                                  # not an object
        '{"local_only_folders": "Yerel"}',            # not a list
        '{"local_only_folders": [1]}',                # not a path
        '{"folders": ["Yerel"]}',                     # unknown key
        '{"local_only_folders": ["Yerel"], "local_only_files": ["../disari.md"]}',  # escapes the vault
        '{"local_only_folders": ["/Yerel"]}',         # absolute
        '{"local_only_folders": ["."]}',              # the whole vault is not a folder rule
        '{"local_only_folders": ["Yerel/*"]}',        # a pattern would match nothing as a literal path
        '{"local_only_files": ["Yerel/hidden.m?"]}',  # same for ?
        '{"local_only_folders": ["Yerel"], "local_only_folders": []}',  # duplicate key
        '{"local_only_files": [' + ', '.join(['"a.md"'] * 15000) + ']}',  # over 64 KB
        '{"local_only_folders":' + '[' * 1500 + '0' + ']' * 1500 + '}',
        r'{"local_only_folders": ["Yerel\u0000"]}',
        r'{"local_only_files": ["Yerel/hidden\ud800.md"]}',
    )

    def test_unusable_policy_makes_no_remote_request_on_any_path(self):
        open_note = self.note('deploy', 'Acik/deploy.md', TEXT + ' ' + AUTO_TEXT)
        self.config('on')
        local = self.store.retrieve('short notes', project='quartz')
        for raw in self.INVALID:
            with self.subTest(policy=raw[:80]):
                self.policy(raw)
                self.assertEqual(self.assert_blocked()['records'], local['records'])
                self.assertEqual(self.per_turn(self.refuse), self.turn())
                self.assertEqual(self.explicit(open_note), [['remote_policy_invalid']] * 3)
                self.assertFalse(self.calls)
        self.assertIn('skipped_remote_policy', (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8'))

    def test_redirected_or_unreadable_policy_fails_closed(self):
        self.config()
        path = self.vault / POLICY
        path.mkdir()
        self.assert_blocked()
        path.rmdir()
        target = self.vault / 'policy-target.json'
        target.write_text('{"local_only_folders": []}', encoding='utf-8')
        try:
            path.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.assert_blocked()

    def test_directory_link_into_a_listed_folder_is_not_sent(self):
        try:
            (self.vault / 'Takma').symlink_to(self.vault / 'Yerel', target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.note('linked', 'Takma/linked.md', TEXT + ' ' + MARKER + ' linked.')
        self.policy({'local_only_folders': ['Yerel']})
        self.config()
        self.assert_only_sent('open')
        self.assertNotIn(MARKER, self.sent())
        self.policy({'local_only_files': ['Yerel/linked.md']})
        self.calls.clear()
        self.assert_only_sent('open', 'hidden')

    def test_policy_changed_while_read_is_invalid(self):
        self.policy({'local_only_folders': []})
        real_fstat = os.fstat
        seen = []

        def later_fstat(fd):
            result = real_fstat(fd)
            seen.append(result)
            if len(seen) == 1:
                return result
            # The second look at the same handle sees a newer write.
            return SimpleNamespace(st_mode=result.st_mode, st_size=result.st_size,
                                   st_mtime_ns=result.st_mtime_ns + 1)
        for change in (patch.object(advisor.os, 'fstat', later_fstat),
                       patch.object(advisor.os.path, 'samestat', return_value=False)):
            with change:
                status = self.status()
            self.assertEqual((status['status'], status.get('error')),
                             ('error', 'remote policy file changed while it was read'))
        self.assertEqual(self.status()['status'], 'ok')

    def test_unreadable_policy_is_invalid_not_absent(self):
        self.policy({'local_only_folders': []})
        self.config()
        real_open = os.open

        def refused(path, *args, **kwargs):
            if str(path).endswith(POLICY):
                raise PermissionError(13, 'synthetic', str(path))
            return real_open(path, *args, **kwargs)
        with patch.object(advisor.os, 'open', refused):
            self.assert_blocked()

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'POSIX FIFO')
    def test_fifo_policy_is_rejected_without_blocking(self):
        os.mkfifo(self.vault / POLICY)
        self.config()
        self.assert_blocked()

    def test_jev_off_never_reads_the_policy(self):
        self.policy('{not json')
        local = self.store.retrieve('short notes', project='quartz')
        with patch.object(advisor, 'read_remote_policy', side_effect=AssertionError('read')) as reader:
            result = self.manual(self.refuse)
            self.per_turn(self.refuse)
            self.explicit(self.hidden)
        reader.assert_not_called()
        self.assertFalse(self.calls)
        self.assertEqual((result['records'], result['jev']['mode']), (local['records'], 'off'))


class PolicyStatusTest(unittest.TestCase):
    """`jev status` and doctor name the entries that keep nothing local; that is a warning, never a block."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault = self.root / 'vault'
        for source in ('Notlar/Taslak v2.md', 'Kartal/brief.md', 'Acik/open.md', 'Kök.md'):
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('Synthetic note.', encoding='utf-8')
        self.env = isolated_env(self.root / 'home')

    policy = RemotePolicyTest.policy
    status = RemotePolicyTest.status

    def cli(self, *arguments, runner=run_here):
        output = runner(ROOT / 'scripts/beyin_v3.py',
                        ['--vault', self.vault, '--state', self.root / 'state', *arguments], ROOT, self.env)
        self.assertEqual(output.returncode, 0, output.stderr)
        return json.loads(output.stdout)

    def human(self, status):
        render = runpy.run_path(str(ROOT / 'scripts/beyin_entry.py'))['human_result']
        return render(status, 'jev')

    def test_cli_status_and_doctor_show_the_policy(self):
        self.cli('jev', 'shadow')
        # A renamed note and a folder written as a file entry, next to two entries that do match.
        self.policy({'local_only_folders': ['Yerell'],
                     'local_only_files': ['Notlar/Taslak.md', 'Kartal', 'acik/OPEN.md', 'kök.md']})
        status = self.cli('jev', 'status')
        expected = {'status': 'ok', 'local_only_folders': ['Yerell'],
                    'local_only_files': ['Notlar/Taslak.md', 'Kartal', 'acik/OPEN.md', 'kök.md'],
                    'missing_folders': ['Yerell'], 'missing_files': ['Notlar/Taslak.md', 'Kartal'],
                    'files_naming_folders': ['Kartal']}
        self.assertEqual(status['remote_policy'], expected)
        self.assertEqual(self.cli('doctor')['jev']['remote_policy'], expected)
        self.assertIn('Yalnız yerelde kalan (.beyin-remote.json): 1 klasör, 4 dosya; bulunamayan: 3',
                      self.human(status))
        self.policy({'local_only_folders': 'Yerel'})
        status = self.cli('jev', 'status')
        self.assertEqual((status['remote_policy']['status'], status['remote_policy']['remote_requests']),
                         ('error', 'blocked'))
        self.assertEqual(self.cli('doctor')['jev']['remote_policy']['status'], 'error')
        self.assertIn('(.beyin-remote.json) geçersiz', self.human(status))
        (self.vault / POLICY).unlink()
        self.assertNotIn('remote_policy', self.cli('doctor')['jev'])
        self.assertNotIn('remote_policy', self.cli('jev', 'status'))
        self.assertEqual(self.status(), {'status': 'absent'})

    def test_entries_match_a_file_as_at_send_time(self):
        # Case, Turkish i, NFD spelling and backslashes name the same note; `x.md/y.md` walks through a file.
        nfd = unicodedata.normalize('NFD', 'Kök.md')
        for files, missing, folders in (
                (['NOTLAR/taslak V2.md', 'kartal\\BRİEF.md', nfd], [], []),
                (['Notlar/Taslak v2.md/x.md', 'Notlar', 'Yok/x.md'],
                 ['Notlar/Taslak v2.md/x.md', 'Notlar', 'Yok/x.md'], ['Notlar'])):
            with self.subTest(files=files):
                self.policy({'local_only_files': files, 'local_only_folders': ['Acik']})
                status = self.status()
                self.assertEqual((status['missing_files'], status['files_naming_folders'], status['missing_folders']),
                                 (missing, folders, []))
        self.policy({'local_only_files': ['Kök.md']})
        self.assertIn('0 klasör, 1 dosya.', self.human(dict(remote_policy=self.status())))
        self.policy({'local_only_files': ['Yok.md']})
        self.assertIn('bulunamayan: 1', self.human(dict(remote_policy=self.status())))

    def test_an_entry_written_through_a_link_is_missing(self):
        # Sync never indexes a note under a link spelling and the gate does not resolve entries,
        # so an entry through a folder link or naming a file link keeps nothing local.
        try:
            os.symlink('Notlar', self.vault / 'Takma', target_is_directory=True)
            os.symlink('Kök.md', self.vault / 'kisayol.md')
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks unavailable: ' + str(exc))
        self.policy({'local_only_files': ['Takma/Taslak v2.md', 'kisayol.md', 'Takma', 'Notlar/Taslak v2.md']})
        self.cli('sync')
        self.cli('jev', 'shadow')
        policy = self.cli('jev', 'status')['remote_policy']
        self.assertEqual(policy['status'], 'ok')
        self.assertEqual(policy['missing_files'], ['Takma/Taslak v2.md', 'kisayol.md', 'Takma'])
        self.assertEqual(policy['files_naming_folders'], [])
        # The gate agrees: none of the link spellings keeps a note local, the real path does.
        store = runtime.MemoryStore(self.root / 'state', self.vault)
        self.addCleanup(store.close)
        records = {record['source']: record for record in store._records()}
        self.assertNotIn('Takma/Taslak v2.md', records)
        self.assertNotIn('kisayol.md', records)
        gate = advisor.remote_gate(store)
        self.assertFalse(gate(records['Notlar/Taslak v2.md']))
        self.assertTrue(gate(records['Kök.md']))

    def test_a_folder_entry_naming_a_link_or_junction_is_missing(self):
        target, link = self.vault / 'Notlar', self.vault / 'Takma'
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            self.addCleanup(link.rmdir)
        else:
            try:
                os.symlink('Notlar', link, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest('symlinks unavailable: ' + str(exc))
        self.policy({'local_only_folders': ['Takma', 'Notlar', 'Kök.md']})
        self.cli('sync')
        self.cli('jev', 'shadow')
        self.assertEqual(self.cli('jev', 'status')['remote_policy']['missing_folders'], ['Takma', 'Kök.md'])
        self.assertEqual(self.cli('doctor')['jev']['remote_policy']['missing_folders'], ['Takma', 'Kök.md'])
        self.policy({'local_only_folders': ['Takma']})
        self.assertEqual(self.status()['missing_folders'], ['Takma'])
        store = runtime.MemoryStore(self.root / 'state', self.vault)
        self.addCleanup(store.close)
        records = {record['source']: record for record in store._records()}
        self.assertTrue(advisor.remote_gate(store)(records['Notlar/Taslak v2.md']))


if __name__ == '__main__':
    unittest.main()
