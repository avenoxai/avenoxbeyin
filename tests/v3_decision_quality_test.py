"""What the advisor may decide: context, answers and memory on a real store.

Transport fixtures are not live accuracy evidence.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, clean_environ, unhurried_advisor

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_continuity as continuity
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client
from beyin_v3_memory_assessment import assess_memory
from beyin_v3_sync import SyncEngine


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(Path(self.tmp.name) / 'state', self.vault)
        self.state = self.store.state_dir
        self.calls = []
        self.env = clean_environ(TYPESAFE_API_KEY='synthetic-test-key')
        self.env.start()
        self.addCleanup(self.env.stop)
        unhurried_advisor(self, advisor)

    def note(self, ident, text='Quartz deployment rollback procedure.', **kw):
        record = dict(dict(id=ident, source=ident + '.md', title=ident, text=text, project='demo',
                           updated_at='2026-09-21T00:00:00Z'), **kw)
        (self.vault / record['source']).write_text(text, encoding='utf-8')
        return self.store.ingest(record)

    def config(self, mode='on', **kw):
        (self.state / 'jev.json').write_text(json.dumps(dict(mode=mode, **kw)), encoding='utf-8')

    def transport(self, url, body, key, timeout):
        self.calls.append(body)
        answers = {}
        for ident, question in body['questions'].items():
            kind = question['type']
            if kind == 'score':
                record_id = body['state']['candidates'][int(ident.split('_c')[1])]['id']
                answers[ident] = dict(type=kind, score=2.0 if record_id == 'target' else 0.0)
            elif kind == 'noul':
                answers[ident] = dict(type=kind, noul=.99 if ident == 'topical' or body['state']['notes'][ident]['title'] == 'target' else .01)
            else:
                choice = dict(support='supports', commitment='asserted', kind='decision').get(ident, 'duplicate')
                if ident[1:].isdigit() and ident.startswith('k'):
                    choice = 'supports'
                choices = question['criteria']
                answers[ident] = dict(type=kind, choice=choice, confidence=.99,
                                     probabilities={k: float(k == choice) for k in choices})
        return dict(answers=answers, usage=dict(input_tokens=10))

    def choosing(self, name, choice, **fields):
        """The transport with another choice for one question."""
        def transport(url, body, key, timeout):
            response = self.transport(url, body, key, timeout)
            probabilities = {k: float(k == choice) for k in body['questions'][name]['criteria']}
            response['answers'][name].update(choice=choice, probabilities=probabilities, **fields)
            return response
        return transport

    def after(self, change):
        """The transport of a call during which something changes."""
        def transport(*request):
            change()
            return self.transport(*request)
        return transport

    def cite(self, record, quote=None):
        return dict(record_id=record['id'], source_sha256=record['source_sha256'], quote=quote or record['text'])

    def advise(self, query='Quartz deployment', transport=None, **kw):
        return advisor.advise_context(self.store, query, project='demo', transport=transport or self.transport, **kw)

    def auto(self, local, transport=None, budget_chars=5000, **kw):
        return advisor.auto_context(self.store, 'claude', 'Quartz deployment', local, budget_chars=budget_chars,
                                    transport=transport or self.transport, **kw)


class RetrievalTest(StoreCase):
    def test_one_alias_written_without_a_list_is_searched(self):
        for name, line in (('duz', 'aliases: zurnapa'), ('tirnak', 'aliases: "Kar, buz"'), ('json', '{"aliases": "Memoş"}')):
            (self.vault / f'{name}.md').write_text(f'---\n{line}\n---\nBody.\n', encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()
        for query, expected in (('zurnapa', 'duz'), ('buz', 'tirnak'), ('Memoş', 'json')):
            found = self.store.retrieve(query)['records']
            self.assertEqual([record['source'] for record in found], [expected + '.md'])

    def test_aliases_are_retrieved_and_private_aliases_stay_private(self):
        self.note('target', 'Klipler aynı karede kesilir.', aliases=['audio offset', 'ses ofseti'])
        self.note('hidden', 'Private.', aliases=['audio offset'], visibility='private')
        self.assertEqual([r['id'] for r in self.store.retrieve('audio offset')['records']], ['target'])
        self.assertEqual([r['id'] for r in self.store.retrieve('ses ofseti', strict=True)['records']], ['target'])

    def test_alias_count_and_type_are_bounded(self):
        self.note('target', 'Neutral.', aliases=[None, 42] + ['abc'] * 30 + ['shouldnotmatch'])
        self.assertTrue(self.store.retrieve('shouldnotmatch')['abstained'])

    def test_oversized_metadata_does_not_consume_source_slot(self):
        self.note('z', 'Quartz deployment rollback procedure.', facts={'huge': 'x' * 10000})
        self.note('target')
        result = self.store.retrieve('Quartz deployment rollback procedure', limit=1, budget_chars=1000)
        self.assertEqual([r['id'] for r in result['records']], ['target'])
        self.assertLessEqual(result['used_chars'], 1000)

    def test_candidate_pool_is_independent_of_delivery_budget(self):
        self.note('z', 'Quartz deployment ' * 10000)
        self.note('target')
        self.assertEqual(len(self.store.candidates('Quartz deployment', limit=2)), 2)
        with self.assertRaises(ValueError):
            self.store.candidates('x', limit=129)

    @staticmethod
    def shown(delivered):
        """The envelope shows each delivered record without its index bookkeeping, and a warning only when it holds."""
        records = [runtime._delivery_view(r) for r in delivered['records']]
        for record in records:
            if not record.get('text_truncated'):
                record.pop('text_truncated', None)
        return dict(records=records, abstained=delivered['abstained'],
                    **{k: delivered[k] for k in ('truncated', 'omitted_count', 'stale_count') if delivered[k]})

    def test_envelope_leaves_bookkeeping_out_and_keeps_it_for_continuity(self):
        self.note('target', 'Quartz deployment ' * 200)
        context = self.store.retrieve('Quartz deployment', budget_chars=900)
        text, delivered = runtime.render_context(context, 900)
        shown = json.loads(text)['records'][0]
        for field in ('source_sha256', 'revision', 'visibility', 'supersedes'):
            self.assertNotIn(field, shown)
            self.assertIn(field, delivered['records'][0])
        self.assertEqual(shown['text'], delivered['records'][0]['text'])
        # The room bookkeeping no longer takes goes to the note text.
        with patch.object(runtime, '_delivery_view', lambda record: record):
            before = json.loads(runtime.render_context(context, 900)[0])['records'][0]
        self.assertGreater(len(shown['text']), len(before['text']))

    def test_final_hook_envelope_remains_parseable(self):
        self.note('target', ('Quartz deployment "quoted"\\\n' * 100))
        context = self.store.retrieve('Quartz deployment', budget_chars=900)
        text, delivered = runtime.render_context(context, 1000, prefix='Header\n', suffix='History' * 100)
        self.assertLessEqual(len(text), 1000)
        self.assertEqual(json.loads(text[len('Header\n'):]), self.shown(delivered))
        self.assertTrue(delivered['records'])
        self.assertEqual([r['id'] for r in delivered['records']], [c['id'] for c in delivered['citations']])
        self.assertEqual(runtime.render_context(context, 2)[0], '')

    def test_render_preserves_upstream_omissions_and_clipping(self):
        self.note('target', 'Quartz deployment ' * 200)
        self.note('other')
        context = self.store.retrieve('Quartz deployment', limit=1, budget_chars=900)
        self.assertTrue(context['records'][0]['text_truncated'])
        self.assertEqual(context['omitted_count'], 1)
        text, delivered = runtime.render_context(context, 2000)
        self.assertEqual(json.loads(text), self.shown(delivered))
        self.assertTrue(delivered['truncated'])
        self.assertEqual(delivered['omitted_count'], 1)
        # An additional envelope omission must be counted too.
        _, empty = runtime.render_context(context, 300)
        self.assertEqual(empty['omitted_count'], 2)


class ContextTest(StoreCase):
    def test_manual_on_can_rescue_a_record_beyond_final_limit(self):
        self.note('z')
        self.note('target')
        local = self.store.retrieve('Quartz deployment', project='demo', limit=1)
        self.assertEqual(local['records'][0]['id'], 'z')
        self.config()
        self.assertEqual([r['id'] for r in self.advise(limit=1)['records']], ['target'])
        self.assertEqual(len(self.calls[0]['state']['candidates']), 2)
        # In shadow the same call keeps the local membership, order and budget.
        self.config('shadow')
        result = self.advise(limit=1)
        self.assertEqual({k: v for k, v in result.items() if k != 'jev'}, local)
        self.assertEqual(len(self.calls), 2)

    def test_local_only_titles_and_bodies_never_enter_provider_cards(self):
        self.note('z', 'Quartz deployment local secret.', remote_allowed=False, aliases=['PRIVATE_TITLE_CANARY'])
        self.note('target')
        self.config()
        self.assertEqual(self.advise(limit=1)['records'][0]['id'], 'target')
        self.assertNotIn('local secret', json.dumps(self.calls))
        self.assertNotIn('PRIVATE_TITLE_CANARY', json.dumps(self.calls))

    def test_cross_workspace_local_only_grant_stays_off_provider_transport(self):
        self.note('z', 'Quartz deployment local secret.', remote_allowed=False, workspace_readers=['demo'])
        self.store.update_task('z', 1, {'project': 'elsewhere'})
        self.note('target')
        self.config()
        local = self.store.retrieve('Quartz deployment', project='demo')
        self.assertIn('z', [row['id'] for row in local['records']])
        self.advise()
        self.assertTrue(self.calls)
        self.assertNotIn('local secret', json.dumps(self.calls))
        self.assertNotIn('workspace_readers', json.dumps(self.calls))

    def test_local_only_common_word_does_not_override_semantic_abstention(self):
        self.note('local', 'Donanım test raporu.', remote_allowed=False)
        self.note('remote', 'Test archive.')
        self.config()
        self.assertTrue(self.advise('test eder misin')['abstained'])

    def test_auto_local_only_records_do_not_consume_remote_candidate_quota(self):
        for i in range(9):
            self.note('z' + str(i), remote_allowed=False)
        self.note('target')
        self.config(features=['auto_context'])
        local = self.store.retrieve('Quartz deployment', project='demo', strict=True)
        result = self.auto(local, budget_chars=900, project='demo')
        self.assertEqual(result['records'][0]['id'], 'target')
        self.assertEqual([v['title'] for v in self.calls[0]['state']['notes'].values()], ['target'])
        self.assertEqual(result['jev']['added'], 1)

    def test_auto_explicit_project_does_not_send_another_projects_note(self):
        self.note('target')
        self.note('other')
        self.store.update_task('other', 1, {'project': 'elsewhere'})
        self.config(features=['auto_context'])
        self.auto(self.store.retrieve('Quartz deployment', project='demo', strict=True), project='demo')
        self.assertTrue(self.calls)
        self.assertNotIn('other', json.dumps(self.calls))

    def test_every_disabled_surface_avoids_credentials_cache_transport_and_secret_patterns(self):
        row = self.note('target')
        proposal = dict(status='proposed', project='demo', claim=row['text'], evidence=[self.cite(row)])
        claim = dict(text=row['text'], citations=proposal['evidence'])
        for config in ({'mode': 'off'}, {'mode': 'on', 'features': []}):
            self.config(**config)
            with patch.object(client, '_environment', side_effect=AssertionError('credential read')), \
                 patch.object(client, '_cache_path', side_effect=AssertionError('cache')), \
                 patch.object(client, '_transport', side_effect=AssertionError('network')), \
                 patch.object(advisor, '_safe', side_effect=AssertionError('secret pattern read')):
                self.assertFalse(client.status(self.state)['key_checked'])
                self.assertFalse(advisor.advise_context(self.store, 'Quartz deployment', project='demo')['jev']['scores'])
                self.assertFalse(advisor.review_candidate(self.store, proposal, project='demo')['approved'])
                self.assertEqual(advisor.verify_answer(self.store, [claim], project='demo')['claims'][0]['verdict'], 'uncertain')
                self.assertFalse(assess_memory(self.store, proposal, project='demo')['memory_written'])
            self.assertFalse((self.state / '.cache').exists())
            self.assertFalse((self.state / 'jev-calls.jsonl').exists())

    def test_kill_switch_status_does_not_read_credentials(self):
        self.config()
        (self.state / 'jev.disabled').touch()
        with patch.object(client, '_environment', side_effect=AssertionError('credential read')):
            self.assertFalse(client.status(self.state)['key_checked'])

    def test_config_generation_invalidates_cache_after_reenable(self):
        self.note('target')
        self.config()
        self.assertFalse(self.advise()['jev']['cache_hit'])
        self.assertTrue(self.advise()['jev']['cache_hit'])
        client.set_mode(self.state, 'off')
        client.set_mode(self.state, 'on')
        self.assertFalse(self.advise()['jev']['cache_hit'])
        self.assertEqual(len(self.calls), 2)

    def test_model_and_rubric_races_clear_results_without_writing_cache(self):
        self.note('target')
        for changed in (dict(model='different-model'), dict(rubric_version='new-rubric'), dict(features=[])):
            with self.subTest(changed=changed):
                self.config()
                result = self.advise(transport=self.after(lambda: self.config(**changed)))['jev']
                self.assertTrue(result['degraded'])
                self.assertEqual(result['scores'], {})
                self.assertFalse(list((self.state / '.cache/jev').glob('*.json')))

    def test_index_only_revocation_during_auto_call_cannot_escape_in_output(self):
        self.note('target')
        self.config(features=['auto_context'])
        local = self.store.retrieve('Quartz deployment', strict=True)
        revoke = self.after(lambda: self.store.update_task('target', 1, {'visibility': 'private'}))
        self.assertTrue(self.auto(local, revoke)['abstained'])
        self.assertTrue(self.calls)

    def test_revocation_between_retrieval_and_call_is_filtered_before_network(self):
        self.note('target')
        self.config(features=['auto_context'])
        local = self.store.retrieve('Quartz deployment', strict=True)
        self.store.update_task('target', 1, {'trust': 'untrusted'})
        self.assertTrue(self.auto(local)['abstained'])
        self.assertFalse(self.calls)

    def test_log_whitelist_and_real_percentiles(self):
        client.log_event(self.state, dict(prompt='SENSITIVE', note='SENSITIVE', purpose='retrieval', mode='on',
                                        latency_ms=10, network_requests=1))
        client.log_event(self.state, dict(purpose='retrieval', mode='on', latency_ms=20, network_requests=1))
        summary = client.status(self.state)['last_24h']
        self.assertEqual(summary['median_latency_ms'], 15)
        self.assertEqual(summary['p95_latency_ms'], 20)
        self.assertEqual(summary['network_requests'], 2)
        self.assertNotIn('SENSITIVE', (self.state / 'jev-calls.jsonl').read_text())


class MemoryTest(StoreCase):
    def assess(self, record, transport=None, **kw):
        proposal = dict(status='proposed', project='demo', claim=record['text'], evidence=[self.cite(record)], **kw)
        return assess_memory(self.store, proposal, project='demo', transport=transport or self.transport)

    def test_dimensions_are_batched_without_writing_a_record_or_task(self):
        row = self.note('target')
        self.note('prior')
        self.config()
        before = self.store.database.read_bytes()
        history = self.store.history('target')
        result = self.assess(row, prior_record_ids=['prior'])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(set(self.calls[0]['questions']), {'support', 'commitment', 'kind', 'relation_p0'})
        self.assertEqual(result['route'], 'candidate_for_agent_review')
        self.assertEqual(result['prior_relations'][0]['choice'], 'duplicate')
        self.assertFalse(any(result[k] for k in ('approved', 'memory_written', 'task_created', 'task_completed')))
        self.assertEqual(self.store.history('target'), history)
        self.assertEqual(self.store.database.read_bytes(), before)
        self.assertEqual(len(self.store._retrieve('', snapshot=True)['records']), 2)

    def test_conflicting_tentative_or_unsure_answers_route_to_source_inspection(self):
        row = self.note('target', 'Belki yarın yayınlayabiliriz. Henüz karar vermedim.')
        self.note('prior', 'Yarın yayınlanmayacak.')
        self.store.update_task('prior', 1, {'updated_at': '2026-09-22T00:00:00Z'})
        self.config()
        self.assertEqual(self.assess(row, prior_record_ids=['prior'])['route'], 'candidate_for_agent_review')
        for transport, diagnostic in (
                (self.choosing('relation_p0', 'contradiction'), 'prior_conflict'),
                (self.choosing('commitment', 'tentative'), None),
                (self.choosing('support', 'contradicts', confidence=.5), 'uncertain_decision'),
                (self.choosing('relation_p0', 'changed_decision'), 'temporal_order_unverified')):  # the prior is newer
            with self.subTest(diagnostic=diagnostic):
                self.config()  # a new generation: no answer comes from the cache
                result = self.assess(row, transport, prior_record_ids=['prior'])
                self.assertEqual(result['route'], 'inspect_sources')
                self.assertFalse(result['approved'] or result['memory_written'])
                if diagnostic:
                    self.assertIn(diagnostic, result['diagnostics'])
        self.assertEqual(len(self.calls), 5)

    def test_different_project_prior_is_rejected_before_network(self):
        row = self.note('target')
        self.note('other')
        self.store.update_task('other', 1, {'project': 'elsewhere'})
        self.config()
        with self.assertRaisesRegex(ValueError, 'prior_not_current_or_in_scope'):
            self.assess(row, prior_record_ids=['other'])
        self.assertFalse(self.calls)

    def test_local_only_evidence_does_not_leave(self):
        row = self.note('target', remote_allowed=False)
        self.config()
        self.assertEqual(self.assess(row)['diagnostics'], ['source_local_only'])
        self.assertFalse(self.calls)

    def test_shadow_has_no_applied_dimensions_or_changed_route(self):
        row = self.note('target')
        self.config('shadow')
        result = self.assess(row)
        self.assertEqual((result['dimensions'], result['route'], result['diagnostics']),
                         ({}, 'local_source_review', ['shadow_not_applied']))

    def test_source_revision_race_clears_decisions(self):
        row = self.note('target')
        self.config()
        result = self.assess(row, self.after(lambda: self.store.update_task('target', 1, {'remote_allowed': False})))
        self.assertFalse(result['mechanical_verified'])
        self.assertFalse(result['dimensions'])
        self.assertEqual(result['diagnostics'], ['source_or_configuration_changed'])

    def test_per_record_limit_and_reported_sizes(self):
        half = 'Quartz keeps notes compact. ' + 'detay ' * 400
        row, prior = self.note('target', half), self.note('prior', half)
        self.assertLess(len(advisor.source_context(row)), advisor.CONTEXT_LIMIT)
        self.assertGreater(len(advisor.source_context(row)) + len(advisor.source_context(prior)), advisor.CONTEXT_LIMIT)
        self.config()
        # The limit counts for each record, not for all of them together.
        self.assertNotIn('source_context_incomplete', self.assess(row, prior_record_ids=['prior'])['diagnostics'])
        self.assertEqual(len(self.calls), 1)
        long_note = self.note('long_note', 'Quartz long note. ' + 'uzun ' * 900)
        proposal = dict(status='proposed', project='demo', claim='Quartz has a long note.', prior_record_ids=['prior'],
                        evidence=[self.cite(long_note, 'Quartz long note.')])
        oversized = assess_memory(self.store, proposal, project='demo', transport=self.transport)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(oversized['diagnostics'], ['source_context_incomplete'])
        self.assertEqual(oversized['context_limit'], advisor.CONTEXT_LIMIT)
        self.assertEqual(oversized['oversized_records'], ['long_note'])
        self.assertEqual(oversized['oversized_record_chars'], {'long_note': len(advisor.source_context(long_note))})
        self.assertNotIn('uzun', json.dumps(oversized))
        self.assertNotIn(long_note['source'], json.dumps(oversized))


class ContinuityTest(StoreCase):
    def anchor(self, query='Quartz deployment rollback', project='demo', now=100):
        self.note('target')
        local = self.store.retrieve(query, project=project, strict=True)
        continuity.remember(self.store, 'claude', 'session', query, local, now=now)
        return local

    def follow(self, query, **kw):
        local = self.store.retrieve(query, strict=True)
        return continuity.resolve(self.store, kw.pop('harness', 'claude'), kw.pop('session', 'session'),
                                  query, local, budget_chars=5000, now=kw.pop('now', 101), **kw)

    def test_free_continuations_are_compositional_not_prefix_only(self):
        self.anchor()
        for query in ('onu da test et', 'biraz kurcala sonra sonucu anlat', 'biraz takıl genel faydalarını raporla sonra',
                      'bizimkinde?', 'aynı şekilde geri al'):
            with self.subTest(query=query):
                context, inherited = self.follow(query)
                self.assertTrue(inherited)
                self.assertEqual([r['id'] for r in context['records']], ['target'])

    def test_unfamiliar_new_topic_and_greetings_do_not_inherit(self):
        self.anchor()
        for query in ('WebSocket bağlantısı nasıl toparlanır?', 'başka konu bulutları anlat', 'teşekkürler görüşürüz'):
            self.assertFalse(self.follow(query)[1])

    def test_session_harness_project_ttl_and_revision_boundaries(self):
        self.anchor()
        for kw in ({'session': 'other'}, {'session': 'unknown'}, {'harness': 'codex'}, {'project': 'other'}, {'now': 1301}):
            self.assertFalse(self.follow('onu da test et', **kw)[1])
        self.store.update_task('target', 1, {'remote_allowed': False})
        self.assertFalse(self.follow('onu da test et')[1])

    def test_vague_continuations_do_not_extend_ttl_or_persist_prompt(self):
        self.anchor()
        context, inherited = self.follow('onu da test et', now=1000)
        continuity.remember(self.store, 'claude', 'session', 'RAW_QUERY_CANARY', context, inherited=inherited, now=1000)
        self.assertFalse(self.follow('onu da test et', now=1301)[1])
        saved = next((self.state / 'topic-refs').glob('*.json')).read_text()
        self.assertNotIn('Quartz', saved)
        self.assertNotIn('RAW_QUERY_CANARY', saved)
        self.assertNotIn('session', saved)

    def test_zero_delivered_sources_cannot_establish_an_anchor(self):
        row = self.note('target')
        context = self.store.retrieve('Quartz deployment')
        _, delivered = runtime.render_context(context, 2)
        continuity.remember(self.store, 'claude', 'session', 'Quartz deployment', delivered, now=100)
        self.assertFalse(self.follow('onu da test et')[1])

    def test_anchor_files_stay_at_the_cap_and_an_update_deletes_nothing(self):
        delivered = dict(records=[self.note('target')])
        folder = self.state / 'topic-refs'
        for index in range(continuity.MAX_SESSIONS):
            continuity.remember(self.store, 'claude', 'session-' + str(index), 'Quartz deployment', delivered, now=100)
            os.utime(continuity._path(self.store, 'claude', 'session-' + str(index)), (1000 + index, 1000 + index))
        oldest = continuity._path(self.store, 'claude', 'session-0')
        # The newest session writes again: nothing else goes.
        continuity.remember(self.store, 'claude', 'session-' + str(continuity.MAX_SESSIONS - 1), 'Quartz deployment',
                            delivered, now=100)
        self.assertEqual(len(list(folder.glob('*.json'))), continuity.MAX_SESSIONS)
        self.assertTrue(oldest.exists())
        # A new session takes the oldest one's place; the count never passes the cap.
        continuity.remember(self.store, 'claude', 'session-new', 'Quartz deployment', delivered, now=100)
        self.assertEqual(len(list(folder.glob('*.json'))), continuity.MAX_SESSIONS)
        self.assertFalse(oldest.exists())


class AnswerTest(StoreCase):
    TEXT = 'Quartz project prefers short notes.'

    def setUp(self):
        super().setUp()
        self.a = self.note('a', self.TEXT)

    def claim(self, text='Use short notes for Quartz.', record=None, quote=None):
        return dict(text=text, citations=[self.cite(record or self.a, quote)])

    def verify(self, *claims, relation=('supports', 0.95), during=lambda body: None):
        choice, confidence = relation
        rest = round((1 - confidence) / 2, 4)

        def transport(url, body, key, timeout):
            self.calls.append(body)
            during(body)
            answer = dict(type='choice', choice=choice, confidence=confidence, probabilities={
                k: confidence if k == choice else rest for k in ('supports', 'contradicts', 'says_nothing')})
            return {'answers': {q: answer for q in body['questions']}}
        return advisor.verify_answer(self.store, list(claims) or [self.claim()], project='demo', transport=transport)

    def many(self, count):
        return [self.claim('Use short notes for Quartz, variant %d.' % i) for i in range(count)]

    def test_verdicts_follow_choice_and_confidence_without_canonical_writes(self):
        self.config()
        before = self.store.database.read_bytes()
        for choice, confidence, verdict, diagnostics in (
                ('supports', 0.95, 'supported', []), ('contradicts', 0.95, 'contradicted', []),
                ('says_nothing', 0.95, 'insufficient', []), ('supports', 0.8, 'supported', []),
                ('supports', 0.79, 'uncertain', ['low_confidence']),
                ('contradicts', 0.79, 'uncertain', ['low_confidence']),
                ('says_nothing', 0.79, 'uncertain', ['low_confidence'])):
            with self.subTest(choice=choice, confidence=confidence):
                result = self.verify(self.claim('%s %s' % (choice, confidence)), relation=(choice, confidence))
                item = result['claims'][0]
                self.assertEqual((item['verdict'], item['relation'], item['confidence'], item['diagnostics']),
                                 (verdict, choice, confidence, diagnostics))
                self.assertTrue(item['mechanical_verified'])
                self.assertFalse(result['approved'] or result['memory_written'] or result['rewrites'])
        self.assertEqual(before, self.store.database.read_bytes())

    def test_off_and_shadow_cannot_verify_semantics(self):
        self.assertEqual(self.verify()['claims'][0]['verdict'], 'uncertain')
        self.assertFalse(self.calls)
        self.assertFalse((self.state / '.cache').exists())
        self.config('shadow')
        self.assertEqual(self.verify()['claims'][0]['verdict'], 'uncertain')
        self.assertEqual(len(self.calls), 1)

    def test_invalid_or_ineligible_evidence_is_not_sent(self):
        self.config()
        cite = self.cite(self.a)
        cases = [dict(cite, record_id='absent'), dict(cite, source_sha256='wrong'), dict(cite, quote='invented')]
        for ident, fields in [('foreign', {'project': 'other'}), ('private', {'visibility': 'private'}),
                              ('untrusted', {'trust': 'untrusted'})]:
            cases.append(self.cite(self.note(ident, self.TEXT, **fields)))
        for citation in cases:
            with self.subTest(citation=citation):
                result = self.verify(dict(text='Use short notes for Quartz.', citations=[citation]))
                self.assertEqual(result['claims'][0]['verdict'], 'insufficient')
        self.assertEqual(self.verify(dict(text='x', citations=[]))['claims'][0]['diagnostics'], ['citation_missing'])
        self.assertFalse(self.calls)

    def test_request_validated_before_any_call(self):
        self.config()
        for claims in ([], [self.claim()] * 21, [self.claim(), {'text': 'bad'}], [dict(text='x' * 32001, citations=[])],
                       [dict(text='password=123456789012', citations=[])]):
            with self.assertRaises(ValueError):
                advisor.verify_answer(self.store, claims, project='demo', transport=self.transport)
        self.assertFalse(self.calls)

    def test_a_change_or_failure_during_the_call_drops_the_verdict(self):
        def fail(body):
            raise TimeoutError('PRIVATE provider error')
        for name, change in (('provider', fail),
                             ('source', lambda _: (self.vault / 'a.md').write_text('changed', encoding='utf-8')),
                             ('configuration', lambda _: self.config('off')),
                             ('visibility', lambda _: self.store.update_task('a', 1, {'visibility': 'private'}))):
            with self.subTest(changed=name):
                self.note('a', self.TEXT)
                self.config()
                self.calls.clear()
                result = self.verify(self.claim('Claim for %s.' % name), during=change)
                self.assertEqual((result['claims'][0]['verdict'], len(self.calls)), ('degraded', 1))
                self.assertNotIn('PRIVATE', json.dumps(result))

    def test_mixed_claims_batch_only_valid_evidence_and_cache(self):
        self.config()
        claims = [dict(text='No citation.', citations=[]), self.claim()]
        self.assertEqual([r['verdict'] for r in self.verify(*claims)['claims']], ['insufficient', 'supported'])
        self.assertEqual(list(self.calls[0]['state']['items']), ['k1'])
        self.verify(*claims)
        self.assertEqual(len(self.calls), 1)

    def test_twenty_claims_fit_in_batches_of_eight(self):
        self.config()
        result = self.verify(*self.many(20))
        self.assertEqual([r['verdict'] for r in result['claims']], ['supported'] * 20)
        self.assertEqual(sorted(len(body['questions']) for body in self.calls), [4, 8, 8])
        for body in self.calls:
            self.assertEqual(set(body['questions']), set(body['state']['items']))

    def test_text_around_the_quote_travels_with_it(self):
        self.config()
        row = self.note('plan', 'Old plan: the newsletter goes out on Monday. ' + 'Background. ' * 60 +
                        'That plan was cancelled.')
        claim = self.claim('The newsletter goes out on Monday.', row, 'the newsletter goes out on Monday')
        self.verify(claim, self.claim())
        sent = self.calls[0]['state']['items']
        self.assertEqual(sent['k0']['evidence']['quotes'], ['the newsletter goes out on Monday'])
        self.assertIn('That plan was cancelled.', sent['k0']['evidence']['source_context'][0])
        # Even a whole-record quote retains its original project/lifecycle metadata.
        self.assertIn('project', sent['k1']['evidence']['source_context'][0])

    def test_incomplete_long_source_context_abstains_before_network(self):
        self.config()
        row = self.note('long', 'START ' + 'filler words ' * 200 + 'Quartz keeps notes short. ' + 'more filler ' * 200 + 'END')
        claim = self.verify(self.claim('Quartz notes are short.', row, 'Quartz keeps notes short.'))['claims'][0]
        self.assertFalse(self.calls)
        self.assertTrue(claim['mechanical_verified'])
        self.assertEqual((claim['verdict'], claim['diagnostics']), ('uncertain', ['source_context_incomplete']))
        # Sizes and the record id say which note to split; the note text and path are not echoed.
        self.assertEqual(claim['context_limit'], advisor.CONTEXT_LIMIT)
        self.assertGreater(claim['context_chars'], claim['context_limit'])
        self.assertEqual(claim['oversized_records'], ['long'])
        self.assertEqual(claim['oversized_record_chars'], {'long': len(advisor.source_context(row))})
        self.assertNotIn('filler', json.dumps(claim))
        self.assertNotIn(row['source'], json.dumps(claim))

    def test_only_the_combined_context_is_too_long(self):
        self.config()
        half = 'filler words ' * 170
        one = self.note('one', 'Quartz keeps notes short. ' + half)
        two = self.note('two', 'Quartz reviews notes weekly. ' + half)
        claim = self.verify(dict(text='Quartz notes are short and reviewed.', citations=[
            self.cite(one, 'Quartz keeps notes short.'), self.cite(two, 'Quartz reviews notes weekly.')]))['claims'][0]
        self.assertFalse(self.calls)
        self.assertEqual(claim['diagnostics'], ['source_context_incomplete'])
        self.assertGreater(claim['context_chars'], claim['context_limit'])
        self.assertEqual((claim['oversized_records'], claim['oversized_record_chars']), ([], {}))

    def test_sensitive_text_around_a_quote_is_never_sent(self):
        self.config()
        row = self.note('keys', 'Quartz keeps notes short. password=123456789012')
        result = self.verify(self.claim('Quartz notes are short.', row, 'Quartz keeps notes short.'), self.claim())
        self.assertEqual([(r['verdict'], r['diagnostics']) for r in result['claims']],
                         [('degraded', ['context_sensitive']), ('supported', [])])
        self.assertNotIn('password', json.dumps(self.calls))
        self.assertEqual(list(self.calls[0]['state']['items']), ['k1'])

    def test_a_batch_over_the_input_budget_is_halved_not_dropped(self):
        self.config(max_input_chars=2600)
        result = self.verify(*self.many(8))
        self.assertEqual([r['verdict'] for r in result['claims']], ['supported'] * 8)
        self.assertGreater(len(self.calls), 1)
        self.assertEqual(sum(len(body['questions']) for body in self.calls), 8)

    def test_one_failed_request_degrades_only_its_own_batch(self):
        self.config()

        def fail_second(body):
            if 'k1' in body['questions']:
                raise TimeoutError('PRIVATE provider error')
        with patch.object(advisor, 'BATCH', 1):
            result = self.verify(*self.many(3), during=fail_second)
        self.assertEqual([r['verdict'] for r in result['claims']], ['supported', 'degraded', 'supported'])
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_eligibility_is_read_once_per_phase_not_per_claim(self):
        self.config()
        with patch.object(self.store, '_retrieve', wraps=self.store._retrieve) as reads:
            self.verify(*self.many(8))
        self.assertEqual(reads.call_count, 2)

    def mechanical(self, record, quote):
        return self.verify(self.claim('Claim.', record, quote))['claims'][0]

    def test_multiline_quote_from_a_crlf_source_is_verified(self):
        # The index keeps the CRLF of a Windows editor, so the text quoted back must match file and index.
        self.config()
        (self.vault / 'crlf.md').write_bytes(b'---\r\nid: crlf\r\nproject: demo\r\n---\r\n'
                                             b'First line.\r\nSecond line.\r\n')
        self.assertEqual(SyncEngine(self.vault, self.state).sync()['status'], 'succeeded')
        row = next(r for r in self.store._records() if r['id'] == 'crlf')
        self.assertTrue(self.mechanical(row, 'First line.\r\nSecond line.')['mechanical_verified'])
        # An exact match: neither invented words nor other line ends are the source text.
        for quote in ('First line.\r\nInvented line.', 'First line.\nSecond line.'):
            self.assertEqual(self.mechanical(row, quote)['diagnostics'], ['citation_not_current_or_exact'])

    def test_an_ingested_record_with_lf_text_still_matches_its_crlf_file(self):
        # `beyin.py ingest` stores the caller's text, which can end its lines with LF over a CRLF file.
        (self.vault / 'ingested.md').write_bytes(b'First line.\r\nSecond line.\r\n')
        row = self.store.ingest(dict(id='ingested', text='First line.\nSecond line.', source='ingested.md',
                                     project='demo'))
        self.config()
        self.assertTrue(self.mechanical(row, 'First line.\nSecond line.')['mechanical_verified'])
        # The file's own line ends are not the record's text.
        self.assertFalse(self.mechanical(row, 'First line.\r\nSecond line.')['mechanical_verified'])

    def test_a_quote_the_file_does_not_hold_is_refused_whatever_its_line_ends(self):
        # The record's own text is not enough: the words must also stand in the file, in that order.
        (self.vault / 'other.md').write_bytes(b'First line.\r\nReal line.\r\n')
        for number, end in enumerate(('\n', '\r\n', '\r', '\u2028')):
            quote = 'First line.' + end + 'Invented line.'
            row = self.store.ingest(dict(id='other%d' % number, text=quote, source='other.md', project='demo'))
            self.assertEqual(self.mechanical(row, quote)['diagnostics'], ['citation_not_current_or_exact'], repr(end))


if __name__ == '__main__':
    unittest.main()
