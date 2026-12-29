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
from unittest.mock import patch

from v3_in_process import install_here, run_here
from v3_package_helpers import ROOT, isolated_env, unhurried_advisor

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client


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


if __name__ == '__main__':
    unittest.main()
