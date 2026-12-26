"""Homepages never carry a value over a trust, project or remote boundary. Only fictional notes."""
from contextlib import redirect_stderr
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, ScratchDirectory, isolated_env

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_jev as jev
import beyin_v3_jev_client as client
from beyin_v3_homepages import CELL
from beyin_v3_notes import NoteConflict, NotePartialWrite
from beyin_v3_sync import SyncEngine, parse, render

SPEC = importlib.util.spec_from_file_location('beyin_cli', ROOT / 'scripts/beyin_v3.py')
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)

UNTRUSTED = ({'trust': 'untrusted'}, {'trusted': False},
             {'status': 'untrusted'}, {'kind': 'untrusted'})
CANARY = 'ZirconConfidentialCanary'


class HomepageCase(unittest.TestCase):
    """One source note and the request for a page that shows its value."""

    def setUp(self):
        temporary = ScratchDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.enterContext(patch.dict(os.environ, isolated_env(self.root / 'home'), clear=True))
        self.enterContext(redirect_stderr(io.StringIO()))  # every blocked folder scope is warned about
        self.page = 'notes/home/Page.md'
        self.source = 'notes/source/Record.md'
        for folder in ('notes/home', 'notes/source'):
            (self.vault / folder).mkdir(parents=True)
        self.reset()

    def reset(self, project='chosen'):
        for source in (self.page, self.source):
            (self.vault / source).unlink(missing_ok=True)
        (self.vault / '.beyin-projects.json').unlink(missing_ok=True)
        metadata = {'id': 'record', 'kind': 'note', 'facts': {'value': 'First'}}
        if project is not None:
            metadata['project'] = project
        self.write(self.source, metadata, '# Record\n')
        self.request = dict(source=self.page, expected_sha256=None, title='My page',
                            project=project, selections=[dict(source=self.source, fields=[dict(
                                field='facts.value', label='Value', editable=True)])])

    def write(self, source, metadata, body):
        (self.vault / source).write_text(render(metadata, body), encoding='utf-8')

    def change(self, source, **changes):
        metadata, body = parse((self.vault / source).read_text(encoding='utf-8'))
        self.write(source, dict(metadata, **changes), body)

    def home_edit(self, old, new):
        path = self.vault / self.page
        text = path.read_text(encoding='utf-8')
        self.assertIn(f'-->{old}<!--', text)
        path.write_text(text.replace(f'-->{old}<!--', f'-->{new}<!--'), encoding='utf-8')

    def page_hash(self):
        return hashlib.sha256((self.vault / self.page).read_bytes()).hexdigest()

    def cli(self, *args, ok=True):
        result, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), '--json', *args],
                                return_result=True)
        self.assertEqual(code == 0, ok, result)
        return json.loads(json.dumps(result))

    def send(self, command, request, ok=True):
        path = self.root / 'request.json'
        path.write_text(json.dumps(request), encoding='utf-8')
        return self.cli(command, '--file', str(path), ok=ok)

    def create(self, ok=True):
        return self.send('homepage-create', self.request, ok=ok)

    def snapshot(self):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (self.vault / 'notes').rglob('*.md')}

    def assert_create_rejected(self):
        before = self.snapshot()
        self.create(ok=False)
        self.assertEqual(before, self.snapshot())

    def assert_sync_writes_nothing(self):
        before = self.snapshot()
        self.cli('sync')
        self.assertEqual(before, self.snapshot())

    def scopes(self, folders):
        (self.vault / '.beyin-projects.json').write_text(json.dumps(
            dict(folders=folders, shared_unscoped=True)), encoding='utf-8')


class HomepageBoundariesTest(HomepageCase):
    def unscoped_existing(self):
        # Empty project fields are valid legacy metadata and defer to folders.
        self.reset(project='')
        self.write(self.page, {'project': ''}, '# My page\nMy personal note.\n')
        self.request.pop('project')
        self.request['expected_sha256'] = self.page_hash()

    def deny_flow(self, side, metadata=None, folders=None):
        self.unscoped_existing() if folders else self.reset()
        self.create()
        if metadata:
            self.change(side, **metadata)
        if folders:
            self.scopes(folders)
        # Both directions are pending; neither may cross an invalid boundary.
        self.change(self.source, facts={'value': 'Remote'})
        self.home_edit('First', 'Local')
        self.assert_create_rejected()
        self.assert_sync_writes_nothing()
        # Also isolate each direction: a divergent value alone would be a normal conflict.
        self.home_edit('Local', 'First')
        self.assert_sync_writes_nothing()
        self.change(self.source, facts={'value': 'First'})
        self.home_edit('First', 'Local')
        self.assert_sync_writes_nothing()

    def test_trust_markers_reject_creation_attachment_and_both_sync_directions(self):
        for marker in UNTRUSTED:
            with self.subTest('source', marker=marker):
                self.reset()
                self.change(self.source, **marker)
                self.assert_create_rejected()
            with self.subTest('existing page', marker=marker):
                self.reset()
                self.write(self.page, marker, '# My original heading\nMy note.\n')
                self.request['expected_sha256'] = self.page_hash()
                self.assert_create_rejected()
            for side in (self.source, self.page):
                with self.subTest('binding', side=side, marker=marker):
                    self.deny_flow(side, metadata=marker)

    def test_different_or_blocked_folder_projects_reject_creation_and_existing_bindings(self):
        for folders in ({'notes/home': 'alpha', 'notes/source': 'beta'},
                        {'notes': 'alpha', 'notes/home': 'alpha', 'notes/home/': 'beta'},
                        {'notes': 'alpha', 'notes/source': 'alpha', 'notes/source/': 'beta'}):
            with self.subTest('create', folders=folders):
                self.unscoped_existing()
                self.scopes(folders)
                self.assert_create_rejected()
            with self.subTest('existing', folders=folders):
                self.deny_flow(self.source, folders=folders)

    def test_equal_effective_scope_and_explicit_project_precedence(self):
        for explicit in (None, 'chosen'):
            with self.subTest(explicit=explicit):
                self.reset(project=explicit)
                self.scopes({'notes/home': 'alpha', 'notes/source': 'alpha' if explicit is None else 'beta'})
                self.create()
                before = self.snapshot()
                self.assertEqual(self.create()['status'], 'unchanged')
                self.assertEqual(before, self.snapshot())
                self.change(self.source, facts={'value': 'Remote'})
                self.cli('sync')
                self.home_edit('Remote', 'Local')
                self.cli('sync')
                metadata, _ = parse((self.vault / self.source).read_text(encoding='utf-8'))
                self.assertEqual(metadata['facts']['value'], 'Local')

    def test_explicit_source_matches_folder_home_and_deeper_valid_scope_overrides_block(self):
        self.reset(project=None)
        self.change(self.source, project='alpha')
        self.scopes({'notes/home': 'alpha', 'notes/source': 'beta'})
        self.create()
        self.reset(project=None)
        nested = 'notes/source/Nested/Record.md'
        (self.vault / nested).parent.mkdir()
        (self.vault / self.source).rename(self.vault / nested)
        self.request['selections'][0]['source'] = nested
        self.scopes({'notes/home': 'alpha', 'notes/source': 'alpha',
                     'notes/source/': 'beta', 'notes/source/Nested': 'alpha'})
        self.create()
        before = self.snapshot()
        self.assertEqual(self.create()['status'], 'unchanged')
        self.cli('sync')
        self.assertEqual(before, self.snapshot())


class KeyedHomepageEditTest(HomepageCase):
    def setUp(self):
        super().setUp()
        self.create()
        self.home = self.vault / self.page
        first = CELL.search(self.home.read_text(encoding='utf-8'))[0]
        self.edit = dict(source=self.page, expected_sha256=self.page_hash(), idempotency_key='homepage-edit',
                         edits=[dict(old=first, new=first.replace('-->First<!--', '-->Next<!--'))])

    def test_replay_returns_the_final_hash_and_detects_a_newer_edit(self):
        self.assertEqual(self.send('note-edit', self.edit)['sha256'], self.page_hash())
        before = self.snapshot()
        replay = self.send('note-edit', self.edit)
        self.assertTrue(replay['idempotent'])
        self.assertEqual(replay['sha256'], self.page_hash())
        self.assertEqual(before, self.snapshot())
        self.home.write_bytes(self.home.read_bytes() + b'\nMy newer personal note.\n')
        before = self.snapshot()
        self.send('note-edit', self.edit, ok=False)
        self.assertEqual(before, self.snapshot())

    def interrupt(self, after_refresh):
        """Apply the edit, but run `after_refresh` when its cells are already verified."""
        engine = SyncEngine(self.vault, self.state)
        refresh = engine._refresh_homepages

        def interrupted(result, **kwargs):
            refresh(result, **kwargs)
            after_refresh()

        with patch.object(engine, '_refresh_homepages', interrupted), self.assertRaises(NotePartialWrite):
            engine.note_edit(self.edit)
        return engine

    def test_retry_recovers_an_interruption_after_the_cell_refresh(self):
        def stop():
            raise RuntimeError('interrupted after verified cell refresh')

        engine = self.interrupt(stop)
        before = self.snapshot()
        answer = engine.note_edit(self.edit)
        self.assertTrue(answer['idempotent'])
        self.assertEqual(answer['sha256'], self.page_hash())
        self.assertEqual(before, self.snapshot())

    def test_external_edit_after_the_refresh_is_not_accepted_as_completion(self):
        engine = self.interrupt(lambda: self.home.write_bytes(
            self.home.read_bytes() + b'\nMy latest personal note.\n'))
        before = self.snapshot()
        with self.assertRaises(NoteConflict):
            engine.note_edit(self.edit)
        self.assertEqual(before, self.snapshot())


class HomepagePolicyTest(HomepageCase):
    """The copied value follows the policy of its source, on this computer and towards a provider."""

    def create_canary(self, project='chosen'):
        self.reset(project=project)
        self.change(self.source, facts={'value': CANARY})
        self.create()
        home = self.vault / self.page
        home.write_bytes(home.read_bytes() + b'\nMy human navigation and latest personal note.\n')
        self.cli('sync')

    def probe(self, project='chosen'):
        """Every way a record can leave the index: sources, and the cards for a provider."""
        store = SyncEngine(self.vault, self.state).store
        self.addCleanup(store.close)
        cards = []

        def packaged(store, query, sent, *args, source_guard=None):
            cards.extend(sent)
            return dict(mode='shadow', degraded=False)

        def evaluate(state, query, sent, **kwargs):
            cards.extend(sent)
            return dict(mode='shadow', degraded=True, diagnostics=[], scores={})

        records = store.candidates('Record Value', project=project, limit=30)
        config = dict(valid=True, mode='shadow', features=['context', 'auto_context'])
        query = 'Record Value details'
        with patch.object(client, 'inspect_config', return_value=config):
            with patch.object(jev, '_packaged', packaged):
                jev.advise_context(store, 'Record Value', project=project)
            with patch.object(client, 'evaluate', evaluate):
                context = store.context_for('codex', query, project=project, strict=True)
                jev.auto_context(store, 'codex', query, context, project=project, budget_chars=8000)
        snapshot = store.source_snapshot(['Page.md'], budget_chars=10000)
        with store._connect() as db:
            indexed = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records')]
        return dict(local=[record['source'] for record in records],
                    remote=[record['source'] for record in records if jev.remote_allowed(record)],
                    snapshot=[record['source'] for record in snapshot['records']], cards=json.dumps(cards),
                    indexed={record['source']: jev.remote_allowed(record) for record in indexed})

    def assert_open(self, project='chosen'):
        result = self.probe(project)
        self.assertIn(self.page, result['remote'])
        self.assertIn(CANARY, result['cards'])

    def assert_restricted(self, *, local=False, project='chosen', indexed=True):
        result = self.probe(project)
        self.assertEqual(self.page in result['local'], local)
        self.assertNotIn(self.page, result['remote'])
        self.assertNotIn(CANARY, result['cards'])
        self.assertEqual(self.page in result['snapshot'], local)
        if indexed:
            self.assertFalse(result['indexed'][self.page])

    def test_source_policy_narrowing_restricts_existing_copy_before_and_after_sync(self):
        for policy in ({'remote_allowed': False}, {'visibility': 'private'}, *UNTRUSTED, {'project': 'other'},
                       {'facts': {}}):
            with self.subTest(policy=policy):
                self.create_canary()
                self.assert_open()
                before = (self.vault / self.page).read_bytes()
                original = (self.vault / self.source).read_bytes()
                self.change(self.source, **policy)
                # Before indexing, the changed dependency is stale: withhold the page.
                self.assert_restricted(indexed=False)
                self.cli('sync')
                self.assert_restricted(local=policy == {'remote_allowed': False})
                self.assertEqual(before, (self.vault / self.page).read_bytes())
                (self.vault / self.source).write_bytes(original)
                self.cli('sync')
                self.assert_open()
                self.assertEqual(before, (self.vault / self.page).read_bytes())

    def test_retired_or_superseded_source_withholds_copy_and_prevents_back_write(self):
        for case in ('retired', 'superseded'):
            with self.subTest(case):
                self.create_canary()
                if case == 'retired':
                    self.change(self.source, status='retired')
                else:
                    self.write('notes/source/Replacement.md', {
                        'id': 'replacement', 'kind': 'note', 'project': 'chosen',
                        'supersedes': ['record'], 'facts': {'value': 'Current value'}}, '# Replacement\n')
                self.home_edit(CANARY, 'EditedCanary')
                self.assert_sync_writes_nothing()
                self.assert_restricted()
        self.assert_create_rejected()
        self.request['source'] = 'notes/home/Another.md'
        self.assert_create_rejected()

    def test_folder_scope_change_and_block_withhold_existing_copy(self):
        for folders in ({'notes/home': 'alpha', 'notes/source': 'beta'},
                        {'notes': 'alpha', 'notes/source': 'alpha', 'notes/source/': 'beta'}):
            with self.subTest(folders=folders):
                self.create_canary(project=None)
                self.scopes({'notes/home': 'alpha', 'notes/source': 'alpha'})
                self.cli('sync')
                before = (self.vault / self.page).read_bytes()
                self.assert_open('alpha')
                self.scopes(folders)
                self.assert_restricted(project='alpha', indexed=False)
                self.cli('sync')
                self.assert_restricted(project='alpha')
                self.assertEqual(before, (self.vault / self.page).read_bytes())

    def test_local_only_page_and_derived_source_cannot_promote_information(self):
        self.create_canary()
        self.change(self.page, remote_allowed=False)
        self.cli('sync')
        self.assert_restricted(local=True)
        self.change(self.page, remote_allowed=True, facts={'value': 'AnotherCanary'})
        self.request.update(source='notes/home/Second.md', expected_sha256=None)
        self.request['selections'][0]['source'] = self.page
        self.assert_create_rejected()

    def ask_provider(self, kind, transport):
        """Send the page to the provider through one of the four features."""
        store = SyncEngine(self.vault, self.state).store
        self.addCleanup(store.close)
        page = next(record for record in store._records() if record['source'] == self.page)
        evidence = [dict(record_id=page['id'], source_sha256=page['source_sha256'], quote=CANARY)]
        query, options = 'Record Value details', dict(project='chosen', transport=transport)
        if kind == 'manual':
            jev.advise_context(store, query, **options)
        elif kind == 'auto':
            context = store.context_for('codex', query, project='chosen', strict=True)
            jev.auto_context(store, 'codex', query, context, budget_chars=8000, timeout_cap=60, **options)
        elif kind == 'review':
            jev.review_candidate(store, dict(status='proposed', project='chosen', claim='Record has a value.',
                                             evidence=evidence), **options)
        else:
            jev.verify_answer(store, [dict(text='Record has a value.', citations=evidence)], **options)

    def test_policy_change_during_serialization_or_dispatch_blocks_every_remote_path(self):
        self.enterContext(patch.dict(os.environ, TYPESAFE_API_KEY='synthetic-test-key'))
        client.set_mode(self.state, 'shadow', enable=['context', 'auto_context', 'review', 'answer'])
        builders = dict(manual='_score_body', auto='_context_body', review='_score_body', answer='_answer_body')
        for kind, builder in builders.items():
            for boundary in (builder, '_bounded_transport'):
                with self.subTest(kind=kind, boundary=boundary):
                    self.create_canary()
                    original = getattr(client, boundary)
                    narrowed, sent = [], []

                    def narrow(*args, **kwargs):
                        """The source becomes local while the request is already being made."""
                        body = original(*args, **kwargs) if boundary == builder else None
                        if not narrowed:
                            narrowed.append(True)
                            self.change(self.source, remote_allowed=False)
                        return body if boundary == builder else original(*args, **kwargs)

                    def transport(url, body, key, timeout):
                        sent.append(body)
                        return dict(answers={})

                    with patch.object(client, boundary, narrow):
                        self.ask_provider(kind, transport)
                    self.assertEqual(narrowed, [True], 'the requested boundary was not reached')
                    self.assertEqual(sent, [])


if __name__ == '__main__':
    unittest.main()
