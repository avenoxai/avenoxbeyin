"""A homepage must never widen the audience for its source."""
import json
import unittest
from unittest.mock import patch

from v3_homepage_boundaries_test import BoundaryCase, SyncEngine, UNTRUSTED
from beyin_v3_jev import remote_allowed, advise_context, auto_context, review_candidate, verify_answer
import beyin_v3_jev_client as client


class HomepagePolicyTest(BoundaryCase):
    def prepare(self, project='chosen'):
        self.reset(project)
        self.change(self.source, facts={'value': 'ZirconConfidentialCanary'})
        self.create()
        self.home = self.vault / self.page
        self.home.write_bytes(self.home.read_bytes() + b'\nMy latest personal note.\n')
        self.cli('sync')
        self.store = SyncEngine(self.vault, self.state).store
        self.addCleanup(self.store.close)

    def probe(self, project='chosen'):
        store = self.store
        records = store.candidates('Record Value', project=project, limit=30)
        sent, automatic = [], []

        def capture(store, query, cards, *args, **kwargs):
            sent.extend(cards)
            return dict(mode='shadow', degraded=False)

        def capture_auto(state, query, cards, **kwargs):
            automatic.extend(cards)
            return dict(mode='shadow', degraded=True, diagnostics=[], scores={})

        config = dict(valid=True, mode='shadow', features=['context', 'auto_context'])
        with patch.object(client, 'inspect_config', return_value=config):
            with patch('beyin_v3_jev._packaged', capture):
                advise_context(store, 'Record Value', project=project)
            with patch.object(client, 'evaluate', capture_auto):
                context = store.context_for('codex', 'Record Value details', project=project, strict=True)
                auto_context(store, 'codex', 'Record Value details', context, project=project, budget_chars=8000)
        snapshot = store.source_snapshot(['Page.md'], budget_chars=10000)
        with store._connect() as db:
            indexed = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records')]
        return dict(local=[r['source'] for r in records], remote=[r['source'] for r in records if remote_allowed(r)],
                    sent=sent, automatic=automatic, snapshot=[r['source'] for r in snapshot['records']],
                    indexed={r['source']: remote_allowed(r) for r in indexed})

    def assert_restricted(self, *, local, project='chosen', indexed=False):
        result = self.probe(project)
        self.assertEqual(self.page in result['local'], local)
        self.assertNotIn(self.page, result['remote'])
        self.assertNotIn('ZirconConfidentialCanary', json.dumps([result['sent'], result['automatic']]))
        self.assertEqual(self.page in result['snapshot'], local)
        if indexed:
            self.assertFalse(result['indexed'][self.page])

    def check_dispatch(self, kind, trigger):
        self.prepare()
        store = self.store
        client.set_mode(self.state, 'shadow', enable=['context', 'auto_context', 'review', 'answer'])
        page = next(r for r in store._records() if r['source'] == self.page)
        evidence = [dict(record_id=page['id'], source_sha256=page['source_sha256'], quote='ZirconConfidentialCanary')]
        sent, narrowed = [], []
        builder = dict(auto='_context_body', answer='_answer_body').get(kind, '_score_body')
        original, bounded = getattr(client, builder), client._bounded_transport

        def narrow():
            if not narrowed:
                narrowed.append(True)
                self.change(self.source, remote_allowed=False)

        def build(*args, **kwargs):
            body = original(*args, **kwargs)
            if trigger == 'serialize':
                narrow()
            return body

        def queued(sender, *args):
            if trigger == 'dispatch':
                narrow()
            return bounded(sender, *args)

        def transport(url, body, key, timeout):
            sent.append(body)
            return dict(answers={})

        options = dict(project='chosen', transport=transport)
        query = 'Record Value details'
        with patch.object(client, builder, build), patch.object(client, '_bounded_transport', queued):
            if kind == 'manual':
                advise_context(store, query, **options)
            elif kind == 'auto':
                context = store.context_for('codex', query, project='chosen', strict=True)
                auto_context(store, 'codex', query, context, budget_chars=8000, timeout_cap=60, **options)
            elif kind == 'review':
                proposal = dict(status='proposed', project='chosen', claim='Record has a value.', evidence=evidence)
                review_candidate(store, proposal, **options)
            else:
                verify_answer(store, [dict(text='Record has a value.', citations=evidence)], **options)
        self.assertTrue(narrowed, 'the requested boundary was not reached')
        self.assertFalse(sent, 'restricted source content reached transport')

    def test_policy_change_during_serialization_or_dispatch_blocks_every_remote_path(self):
        with patch.dict('os.environ', TYPESAFE_API_KEY='synthetic-test-key'):
            for kind in ('manual', 'auto', 'review', 'answer'):
                for trigger in ('serialize', 'dispatch'):
                    with self.subTest(kind=kind, trigger=trigger):
                        self.check_dispatch(kind, trigger)

    def test_removed_selected_fact_withholds_old_copy_until_restored(self):
        self.prepare()
        before = self.home.read_bytes()
        self.change(self.source, facts={})
        self.cli('sync')
        self.assert_restricted(local=False, indexed=True)
        self.assertEqual(before, self.home.read_bytes())
        self.change(self.source, facts={'value': 'ZirconConfidentialCanary'})
        self.cli('sync')
        self.assertIn(self.page, self.probe()['local'])

    def check_obsolete_source(self):
        self.home.write_bytes(self.home.read_bytes().replace(b'-->ZirconConfidentialCanary<!--', b'-->EditedCanary<!--'))
        before = self.snapshot()
        self.cli('sync')
        self.assert_restricted(local=False, indexed=True)
        self.assertEqual(before, self.snapshot())

    def test_retired_source_withholds_copy_and_prevents_back_write(self):
        self.prepare()
        self.change(self.source, status='retired')
        self.check_obsolete_source()

    def test_superseded_source_withholds_copy_and_prevents_back_write(self):
        self.prepare()
        self.write('notes/source/Replacement.md', {
            'id': 'replacement', 'kind': 'note', 'project': 'chosen',
            'supersedes': ['record'], 'facts': {'value': 'Current value'}}, '# Replacement\n')
        self.check_obsolete_source()
        before = self.snapshot()
        self.create(ok=False)
        self.request['source'] = 'notes/home/Another.md'
        self.create(ok=False)
        self.assertEqual(before, self.snapshot())

    def test_source_policy_narrowing_restricts_existing_copy_before_and_after_sync(self):
        for policy in ({'remote_allowed': False}, {'visibility': 'private'},
                       *UNTRUSTED, {'project': 'other'}):
            with self.subTest(policy=policy):
                self.prepare()
                self.assertIn(self.page, self.probe()['remote'])
                before = self.home.read_bytes()
                self.change(self.source, **policy)
                # Before indexing, the changed dependency is stale: withhold the page.
                self.assert_restricted(local=False)
                self.cli('sync')
                self.assert_restricted(local=policy == {'remote_allowed': False}, indexed=True)
                self.assertEqual(before, self.home.read_bytes())
                self.write(self.source, {'id': 'record', 'kind': 'note', 'project': 'chosen',
                              'facts': {'value': 'ZirconConfidentialCanary'}}, '# Record\n')
                self.cli('sync')
                self.assertIn(self.page, self.probe()['remote'])
                self.assertEqual(before, self.home.read_bytes())

    def test_folder_scope_change_and_block_withhold_existing_copy(self):
        for folders in ({'notes/home': 'alpha', 'notes/source': 'beta'},
                        {'notes': 'alpha', 'notes/source': 'alpha', 'notes/source/': 'beta'}):
            with self.subTest(folders=folders):
                self.prepare(project=None)
                self.scopes({'notes/home': 'alpha', 'notes/source': 'alpha'})
                self.cli('sync')
                before = self.home.read_bytes()
                self.assertIn(self.page, self.probe('alpha')['remote'])
                self.scopes(folders)
                self.assert_restricted(local=False, project='alpha')
                self.cli('sync')
                self.assert_restricted(local=False, project='alpha', indexed=True)
                self.assertEqual(before, self.home.read_bytes())

    def test_local_only_page_and_derived_source_cannot_promote_information(self):
        self.prepare()
        self.change(self.page, remote_allowed=False)
        self.cli('sync')
        self.assert_restricted(local=True, indexed=True)
        self.change(self.page, remote_allowed=True, facts={'value': 'AnotherCanary'})
        self.request.update(source='notes/home/Second.md', expected_sha256=None)
        self.request['selections'][0]['source'] = self.page
        before = self.snapshot()
        self.create(ok=False)
        self.assertEqual(before, self.snapshot())


if __name__ == '__main__':
    unittest.main()
