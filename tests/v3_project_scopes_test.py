#!/usr/bin/env python3
"""Folder project scopes (.beyin-projects.json): which notes an explicit project sees, and who may change the file."""
from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unicodedata
import unittest

from v3_in_process import as_text, run_here
from v3_package_helpers import (ROOT, ScratchDirectory, clean_environ, inherited_env, install, isolated_env,
                                patient_hook, run_python, snapshot)

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path[:0] = [str(SCRIPTS), str(ROOT / 'scripts')]
import beyin_entry  # noqa: E402
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_companion as companion  # noqa: E402
import beyin_v3_jev as advisor  # noqa: E402
import beyin_v3_projects as projects  # noqa: E402
from beyin_v3_projects import resolve_active_project, resolve_project_from_query  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

GAME = 'Projeler/Oyun Kanalları'
ARCHIVE = 'Projeler/Arşiv'
BOTH = {GAME: 'oyun', ARCHIVE: 'arsiv'}
BOM = '\ufeff'
COMPANION = '\U0001f52e 850-Companion'


class ScopeFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.scope_file = self.vault / runtime.PROJECT_SCOPES_FILE
        self.store = runtime.MemoryStore(self.root / 'state', self.vault)
        environment = clean_environ(TYPESAFE_API_KEY='synthetic-test-key')
        environment.start()
        self.addCleanup(environment.stop)

    def folder(self, *names):
        """Make these folders below the vault and return the last one."""
        for name in names:
            path = self.vault / name
            path.mkdir(parents=True, exist_ok=True)
        return path

    def write(self, source, text):
        self.folder(Path(source).parent)
        (self.vault / source).write_text(text, encoding='utf-8')
        return text

    def note(self, ident, source, text=None, **fields):
        text = self.write(source, text or 'Kaynak notu ' + ident + ' kısa tercih kaydı içerir.')
        return self.store.ingest(dict(id=ident, source=source, text=text, updated_at='2026-09-28T00:00:00Z', **fields))

    def vault_notes(self):
        self.note('game', GAME + '/Plan.md')
        self.note('archive', ARCHIVE + '/Plan.md')
        self.note('rules', 'Companion/Kurallar.md')
        self.note('tagged', 'Inbox/Etiketli.md', project='oyun')

    def scopes(self, folders, shared=False, prefix=''):
        """Save this mapping and return the exact bytes of the file."""
        text = prefix + json.dumps({'folders': folders, 'shared_unscoped': shared}, ensure_ascii=False)
        self.scope_file.write_bytes(text.encode('utf-8'))
        return self.scope_file.read_bytes()

    def ids(self, project):
        records, _ = self.store._eligible('internal', project)
        return sorted(r['id'] for r in records)

    def assertSees(self, **expected):
        """The notes each explicit project sees; returns what was said on stderr."""
        with redirect_stderr(io.StringIO()) as err:
            for project, notes in expected.items():
                self.assertEqual(self.ids(project), notes, project)
        return err.getvalue()


class ProjectScopesTest(ScopeFixture):
    def test_folders_assign_untagged_notes_and_shared_adds_only_unscoped_ones(self):
        self.vault_notes()
        everything = ['archive', 'game', 'rules', 'tagged']
        # Without the file explicit projects keep the exact field gate.
        self.assertSees(oyun=['tagged'], arsiv=[])
        self.assertEqual(self.ids(None), everything)
        self.scopes(BOTH)
        self.assertSees(oyun=['game', 'tagged'], arsiv=['archive'], baska=[])
        # A project unknown to the file still sees the shared notes, never another project.
        self.scopes(BOTH, shared=True)
        self.assertSees(oyun=['game', 'rules', 'tagged'], arsiv=['archive', 'rules'], baska=['rules'])
        # A search without a project ignores the file, even an invalid one.
        self.scope_file.write_text('{broken', encoding='utf-8')
        self.assertEqual(self.ids(None), everything)
        self.assertTrue(self.store.retrieve('kaynak notu', limit=10)['records'])

    def test_record_field_wins_over_folder(self):
        self.note('moved', GAME + '/Eski.md', project='arsiv')
        self.scopes({GAME: 'oyun'}, shared=True)
        self.assertSees(oyun=[], arsiv=['moved'])

    def test_nested_folder_prefers_the_longest_mapping(self):
        self.note('outer', 'Projeler/Plan.md')
        self.note('inner', GAME + '/Plan.md')
        self.scopes({'Projeler': 'genel', GAME: 'oyun'})
        self.assertSees(genel=['outer'], oyun=['inner'])

    def test_folder_match_stops_at_a_path_boundary(self):
        self.note('sibling', GAME + ' Eski/Plan.md')
        self.note('root', 'Oyun.md')
        self.folder(GAME, 'Oyun')  # both mapped folders exist, so only the path boundary keeps them apart
        self.scopes({GAME: 'oyun', 'Oyun': 'kok'})
        self.assertSees(oyun=[], kok=[])

    def test_folder_spelling_is_normalized(self):
        self.note('game', GAME + '/Plan.md')
        for spelling in ({unicodedata.normalize('NFD', GAME).replace('/', '\\') + '/': 'oyun'},
                         {GAME: 'oyun', 'projeler/oyun kanalları/': 'oyun'}):
            self.scopes(spelling)
            self.assertSees(oyun=['game'])

    def test_folder_case_and_decomposed_disk_names_still_claim_their_notes(self):
        # macOS keeps names as typed (often NFD) and matches case-insensitively; a folder
        # typed in another case must not leave its notes in the shared scope.
        self.note('client', unicodedata.normalize('NFD', 'Projeler/Paylaşım X') + '/Teklif.md')
        self.note('rules', 'Companion/Kurallar.md')
        self.scopes({'projeler/paylaşım x': 'musteri'}, shared=True)
        self.assertSees(musteri=['client', 'rules'], oyun=['rules'])

    def test_missing_folder_is_skipped_and_a_folder_of_two_projects_is_closed(self):
        self.note('archive', ARCHIVE + ' 2025/Plan.md')  # the folder was renamed
        self.note('game', GAME + '/Plan.md')
        self.scopes(BOTH)
        self.assertSees(oyun=['game'], arsiv=[])
        self.scopes({GAME: 'oyun', 'projeler/oyun kanalları': 'arsiv'})
        self.assertIn('assigned twice', self.assertSees(oyun=[], arsiv=[]))

    def test_missing_folder_keeps_stale_index_rows_out_of_shared_scope(self):
        self.note('private-project', ARCHIVE + '/Plan.md')
        self.note('game', GAME + '/Plan.md')
        self.scopes(BOTH, shared=True)
        shutil.rmtree(self.vault / ARCHIVE)
        # Exercise actual persisted rows with the deleted folder, as --no-sync does.
        self.assertSees(oyun=['game'])
        self.assertIn((runtime._scope_key(ARCHIVE), 'arsiv'), projects.read_project_scopes(self.vault)['folders'])

    def test_visibility_and_freshness_gates_still_apply_inside_a_scope(self):
        self.note('secret', GAME + '/Gizli.md', visibility='private')
        self.note('stale', GAME + '/Eski.md')
        self.write(GAME + '/Eski.md', 'changed')
        self.scopes({GAME: 'oyun'}, shared=True)
        self.assertSees(oyun=[])

    def test_invalid_entries_are_skipped_without_widening_any_scope(self):
        # #419/#496: one bad entry no longer stops every explicit project. It is skipped
        # with a warning, shared_unscoped stays off, and a folder it may name is closed.
        self.vault_notes()
        for bad in ('../Disari', '/mutlak', 'C:/Users', '', 'Projeler/./Oyun', '../../Disari/Arşiv',
                    '\\\\sunucu\\paylasim'):
            for project in ('oyun', 'diger'):
                with self.subTest(bad=bad, project=project):
                    self.scopes(dict(BOTH, **{bad: project}), shared=True)
                    said = self.assertSees(oyun=['game', 'tagged'], arsiv=['archive'], diger=[])
                    self.assertIn('skipped project scope entry ' + repr(bad), said)
                    self.assertIn('shared_unscoped stays off', said)
        # An empty or non-string project on a real folder closes that folder to everyone.
        for bad in ({GAME: ''}, {GAME: 3}, {GAME: 'oyun', GAME + '/': 'arsiv'}):
            with self.subTest(bad=bad):
                self.scopes(dict({ARCHIVE: 'arsiv'}, **bad), shared=True)
                self.assertSees(oyun=['tagged'], arsiv=['archive'], baska=[])

    def test_skipped_nested_entry_never_falls_back_to_the_parent_project(self):
        # Otherwise a typo would hand a nested project's notes to its parent's project.
        self.vault_notes()
        inside = str(self.vault / GAME)
        for spelling in ('Projeler/./Oyun Kanalları', inside, inside.replace('/', '\\'),
                         '../' + self.vault.name + '/' + GAME,
                         unicodedata.normalize('NFD', GAME) + '/../Oyun Kanalları/.'):
            with self.subTest(spelling=spelling):
                self.scopes({'Projeler': 'genel', spelling: 'oyun'}, shared=True)
                self.assertSees(genel=['archive'], oyun=['tagged'])
        # Control: the valid spelling of the same nested folder still selects it.
        self.scopes({'Projeler': 'genel', GAME: 'oyun'}, shared=True)
        self.assertSees(genel=['archive', 'rules'], oyun=['game', 'rules', 'tagged'])

    def test_invalid_folder_warning_names_the_entry_in_both_readers(self):
        self.vault_notes()
        for folders in ({'../Disari': 'oyun', GAME: 'oyun', 'Projeler': 'genel', 'Projeler/./Arşiv': 'arsiv'},
                        {GAME: 'oyun', 'projeler/oyun kanalları/': 'arsiv', ARCHIVE: ''},
                        {'': 'oyun', '/mutlak': 'x', str(self.vault / ARCHIVE): 'arsiv'}):
            with self.subTest(folders=folders):
                self.scopes(folders, shared=True)
                answers = []
                for reader in (runtime, projects):
                    with redirect_stderr(io.StringIO()) as err:
                        read = reader.read_project_scopes(self.vault)
                    answers.append((err.getvalue(), read['folders'], read['shared_unscoped'], read['blocked']))
                self.assertEqual(answers[0], answers[1])
                self.assertFalse(answers[0][2])
                self.assertTrue(answers[0][3])
        self.scopes({'../Disari': 'oyun', GAME: 'oyun'})
        self.assertIn("skipped project scope entry '../Disari' in .beyin-projects.json: "
                      "project scope folder must be vault-relative", self.assertSees(oyun=['game', 'tagged']))
        self.scopes({'../' + 'x' * 500: 'oyun', GAME: 'oyun'})
        self.assertLess(len(self.assertSees(oyun=['game', 'tagged'])), 400)

    def cite(self, record):
        [sha] = [r['source_sha256'] for r in self.store._eligible('internal', None)[0] if r['id'] == record]
        return dict(record_id=record, source_sha256=sha, quote='kısa tercih kaydı')

    def test_answer_check_and_review_accept_shared_evidence_and_reject_other_projects(self):
        self.vault_notes()
        self.scopes(BOTH, shared=True)

        def offline(*args):
            raise AssertionError('jev is off; no provider call expected')
        result = advisor.verify_answer(self.store, [dict(text='Plan kısa.', citations=[self.cite(record)])
                                                    for record in ('game', 'rules', 'archive')],
                                       project='oyun', transport=offline)
        self.assertEqual([c['mechanical_verified'] for c in result['claims']], [True, True, False])
        self.assertEqual(result['claims'][2]['diagnostics'], ['citation_not_current_or_exact'])
        proposal = dict(status='proposed', project='oyun', claim='Plan kısa.', evidence=[self.cite('archive')])
        with self.assertRaisesRegex(ValueError, 'evidence_not_current_or_exact'):
            advisor.review_candidate(self.store, proposal, project='oyun')

    def test_rejected_matches_follow_the_same_scope(self):
        claim = 'Kullanıcı amber diyagramları tercih ediyor.'
        fields = dict(kind='inference', validity='rejected', rejected_reason='duzeltildi', rejected_at='2026-09-24')
        self.note('shared-old', 'Companion/Cikarim.md', claim, **fields)
        self.note('archive-old', ARCHIVE + '/Cikarim.md', claim, **fields)
        self.scopes({ARCHIVE: 'arsiv'}, shared=True)
        self.assertEqual([m['record_id'] for m in runtime.rejected_matches(self.store, claim, 'oyun')], ['shared-old'])


class ScopedClientTest(ScopeFixture):
    """The same gates as the command line and the hook apply them."""

    def cli(self, *args, state=None, run=run_here):
        return as_text(run(ROOT / 'scripts/beyin_v3.py',
                           ['--vault', self.vault, '--state', state or self.store.state_dir, *args],
                           ROOT, inherited_env(PYTHONIOENCODING='utf-8')))

    def context(self, run=run_here):
        return self.cli('context', 'Kaynak notu', '--project', 'oyun', '--no-sync', run=run)

    def test_scope_list_does_not_initialize_runtime(self):
        state, before = self.root / 'uninitialized-runtime', snapshot(self.vault)
        result = self.cli('project-scope', 'list', state=state, run=run_python)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'absent')
        self.assertFalse(state.exists())
        self.assertEqual(snapshot(self.vault), before)

    def test_context_accepts_a_bom_and_skips_bad_entries_without_widening(self):
        self.vault_notes()
        self.note('private', GAME + '/Private.md', visibility='private')
        self.note('stale', GAME + '/Stale.md')
        self.write(GAME + '/Stale.md', 'Changed after indexing')
        for bad, prefix in ((None, ''), (None, BOM), ('../escape', BOM), ('/absolute', BOM),
                            ('Projeler/./Other', BOM)):
            with self.subTest(bad=bad, bom=bool(prefix)):
                # With a bad entry the unscoped rules note stays out although the file shares it.
                original = self.scopes(dict(BOTH, **({bad: 'other'} if bad else {})), bool(bad), prefix)
                self.assertSees(oyun=['game', 'tagged'], arsiv=['archive'])
                result = self.context(run_python if bad == '../escape' else run_here)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn('Traceback', result.stderr)
                records = json.loads(result.stdout)['records']
                self.assertTrue(records)
                self.assertLessEqual({record['id'] for record in records}, {'game', 'tagged'})
                report = projects.check_project_scopes(self.vault)
                if bad:
                    self.assertIn('skipped project scope entry ' + repr(bad), result.stderr)
                    self.assertEqual((report['status'], report['shared_unscoped_effective']), ('error', False))
                else:
                    self.assertEqual((report['status'], result.stderr), ('ok', ''))
                self.assertEqual(self.scope_file.read_bytes(), original)

    def test_a_request_file_saved_with_a_bom_is_read(self):
        self.vault_notes()
        request = self.root / 'request.json'
        request.write_bytes((BOM + '{"query": "Kaynak notu"}').encode('utf-8'))
        result = self.cli('context', '--file', request, '--no-sync')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)['records'])

    def test_a_malformed_file_stops_every_reader_and_writer_and_is_kept(self):
        # It says nothing reliable about any folder: every explicit project stops.
        self.vault_notes()
        valid = json.dumps(BOTH, ensure_ascii=False)
        cases = ['', '{broken', '{"folders": {', '[]', '{"folders": []}', '{"other": 1}', '{"shared_unscoped": "yes"}',
                 '{"folders": %s, "shared_unscoped": "yes"}' % valid, '{"folders": %s, "workspaces": {}}' % valid]
        cases = [(prefix + text).encode('utf-8') for text in cases for prefix in ('', BOM)]
        for raw in (*cases, ('{"folders": %s}' % valid).encode('cp1254')):
            with self.subTest(raw=raw):
                self.scope_file.write_bytes(raw)
                self.assertEqual(projects.check_project_scopes(self.vault)['status'], 'error')
                with self.assertRaises(ValueError):
                    self.ids('oyun')
                for call in (lambda: projects.manage(self.vault, 'add', folder=GAME, project='yeni'),
                             lambda: projects.manage(self.vault, 'remove', folder=GAME),
                             lambda: projects.manage(self.vault, 'prune'),
                             lambda: projects.read_project_scopes(self.vault),
                             lambda: runtime.read_project_scopes(self.vault)):
                    with self.assertRaisesRegex(ValueError, re.escape(runtime.PROJECT_SCOPES_FILE)):
                        call()
                result = self.context()
                self.assertEqual((result.returncode, result.stdout), (1, ''), result.stderr)
                self.assertEqual(json.loads(result.stderr)['error'], 'ValueError')
                self.assertEqual(self.scope_file.read_bytes(), raw)

    def hook(self, event, prompt='', run=run_here, **fields):
        env = inherited_env(**isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1')
        payload = dict(hook_event_name=event, session_id='scope-session', cwd=str(self.vault), prompt=prompt, **fields)
        result = as_text(run(patient_hook(self.root, SCRIPTS / 'beyin_v3_hook.py'),
                             ['--vault', self.vault, '--state', self.store.state_dir, '--harness', 'codex'],
                             ROOT, env, payload))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

    def test_hook_opening_with_explicit_project_survives_a_bad_entry(self):
        # A bad entry used to replace the opening with a sync failure notice, drop
        # per-turn context and record a hook error for doctor (#419).
        self.write(COMPANION + '/Core.md', '# Core\nCORE_SCOPE_CANARY kimlik notu.\n')
        self.write(GAME + '/Takvim.md', 'Oyun yayın takvimi PLAN_SCOPE_CANARY hazırlığı.\n')
        self.write(ARCHIVE + '/Takvim.md', 'Arşiv yayın takvimi ARCHIVE_SCOPE_CANARY hazırlığı.\n')
        self.scopes(dict(BOTH, **{'../Disari': 'disari'}), shared=True)
        SyncEngine(self.vault, self.store.state_dir).sync()
        opening = self.hook('SessionStart', project='oyun', run=run_python)
        turn = self.hook('UserPromptSubmit', 'oyun yayın takvimi hazırlığı', project='oyun', run=run_python)
        self.assertNotIn('source sync failed', opening + turn)
        self.assertIn('CORE_SCOPE_CANARY', opening)
        self.assertIn('PLAN_SCOPE_CANARY', turn)
        self.assertNotIn('ARCHIVE_SCOPE_CANARY', turn)
        self.assertFalse((self.store.state_dir / 'hook-error.json').exists())

    def test_project_rule_triggers_require_unique_visible_current_rule(self):
        for project, fields in (('alpha', 'tetikler: [mutfak, teklif]'), ('beta', 'tetikler: [teklif]'),
                                ('hidden', 'tetikler: [mutfak, secret]\nvisibility: private'),
                                ('retired', 'tetikler: [mutfak, dinosaur]\nstatus: retired'), ('ordinary', '')):
            self.write(f'projects/{project}/Kurallar.md', f'---\n{fields}\n---\n# Rules\n- RULE_{project}_CANARY\n')
        self.write(COMPANION + '/Core.md', '# Core\nPRIVATE_CONTEXT_CANARY\n')
        SyncEngine(self.vault, self.store.state_dir).sync()

        def resolve(query):
            return resolve_project_from_query(self.vault, query, store=self.store)
        for query, project in (('Mutfak dolabı', 'alpha'), ('ordinary question', 'ordinary'), ('teklif geldi', None),
                               ('secret', None), ('dinosaur', None), ('mutfaklar', None), ('mutfak-beta', None),
                               ('beta ve mutfak', None)):
            self.assertEqual(resolve(query), project, query)
        for prompt, expected in (('mutfak dolabı için fiyat geldi', True), ('teklif geldi', False),
                                 ('dinosaur sorusu', False)):
            text = self.hook('UserPromptSubmit', prompt)
            self.assertEqual('RULE_alpha_CANARY' in text, expected, text)
            for hidden in ('RULE_hidden_CANARY', 'RULE_retired_CANARY', 'PRIVATE_CONTEXT_CANARY'):
                self.assertNotIn(hidden, text)
        self.write('projects/alpha/Kurallar.md', 'Updated rule')
        self.assertIsNone(resolve('mutfak'))


class ManageScopesTest(ScopeFixture):
    def test_add_list_prune_and_remove(self):
        self.folder('Projeler/Alpha', 'Projeler/Beta')
        self.assertEqual(projects.check_project_scopes(self.vault)['status'], 'absent')
        added = projects.manage(self.vault, 'add', folder='Projeler/Alpha', project='alpha', shared_unscoped='on')
        self.assertEqual((added['status'], added['folders'], added['shared_unscoped']),
                         ('saved', {'Projeler/Alpha': 'alpha'}, True))
        projects.manage(self.vault, 'add', folder='Projeler/Beta', project='beta')
        for report in (projects.manage(self.vault, 'list'), projects.check_project_scopes(self.vault)):
            self.assertEqual((report['status'], report['folders'], report['missing_folders']),
                             ('ok', {'Projeler/Alpha': 'alpha', 'Projeler/Beta': 'beta'}, []))
        shutil.rmtree(self.vault / 'Projeler/Beta')
        report = projects.check_project_scopes(self.vault)
        self.assertEqual((report['status'], report['missing_folders']), ('warning', ['Projeler/Beta']))
        pruned = projects.manage(self.vault, 'prune')
        self.assertEqual((pruned['status'], pruned['pruned'], pruned['folders']),
                         ('saved', ['Projeler/Beta'], {'Projeler/Alpha': 'alpha'}))
        removed = projects.manage(self.vault, 'remove', folder='Projeler/Alpha')
        self.assertEqual((removed['status'], removed['folders']), ('saved', {}))

    def test_add_and_remove_match_a_stored_folder_with_a_trailing_slash(self):
        self.folder('projects/elle')
        for stored in ('projects/elle/', 'projects\\elle\\'):
            with self.subTest(stored=stored):
                self.scopes({stored: 'eski'})
                added = projects.manage(self.vault, 'add', folder='projects/elle', project='yeni')
                self.assertEqual(added['folders'], {'projects/elle': 'yeni'})
                self.assertEqual(projects.check_project_scopes(self.vault)['duplicate_folders'], [])
                self.scopes({stored: 'eski'})
                self.assertEqual(projects.manage(self.vault, 'remove', folder='projects/elle')['folders'], {})

    def test_a_file_saved_with_a_bom_can_be_read_listed_and_changed(self):
        self.folder('Projeler/Alpha', 'Projeler/Gamma')
        self.scopes({'Projeler/Alpha': 'alpha'}, prefix=BOM)
        self.assertEqual(projects.read_project_scopes(self.vault)['folders'], [('projeler/alpha', 'alpha')])
        listed = projects.manage(self.vault, 'list')
        self.assertEqual((listed['status'], listed['folders']), ('ok', {'Projeler/Alpha': 'alpha'}))
        added = projects.manage(self.vault, 'add', folder='Projeler/Gamma', project='gamma')
        self.assertEqual((added['status'], added['folders']),
                         ('saved', {'Projeler/Alpha': 'alpha', 'Projeler/Gamma': 'gamma'}))

    def test_prune_recovers_from_invalid_and_outside_folder_paths(self):
        self.folder('Projeler/Alpha', 'Projeler/Beta')
        beta = dict(folder='Projeler/Beta', project='beta')
        self.scopes({'Projeler/Alpha': 'alpha', '../outside': 'bad_scope', '/absolute/path': 'bad_abs'})
        with self.assertRaises(ValueError):
            projects.manage(self.vault, 'add', **beta)
        pruned = projects.manage(self.vault, 'prune')
        self.assertEqual((pruned['status'], pruned['folders']), ('saved', {'Projeler/Alpha': 'alpha'}))
        self.assertLessEqual({'../outside', '/absolute/path'}, set(pruned['pruned']))
        added = projects.manage(self.vault, 'add', **beta)
        self.assertEqual(added['folders'], {'Projeler/Alpha': 'alpha', 'Projeler/Beta': 'beta'})

    def test_a_linked_scope_file_is_not_written_through(self):
        self.folder('Projeler/Alpha')
        outside = self.root / 'outside-scopes.json'
        outside.write_text('{"folders": {}}', encoding='utf-8')
        try:
            self.scope_file.symlink_to(outside)
        except OSError as error:
            self.skipTest('symlinks unavailable: ' + str(error))
        with self.assertRaises(ValueError):
            projects.manage(self.vault, 'add', folder='Projeler/Alpha', project='alpha')
        self.assertTrue(self.scope_file.is_symlink())
        self.assertEqual(outside.read_text(encoding='utf-8'), '{"folders": {}}')

    def test_list_and_doctor_name_skipped_entries(self):
        self.folder('Projeler/Alpha')
        self.scopes({'Projeler/Alpha': 'alpha', '../Dışarı': 'disari', 'Projeler/Alpha/': 'beta'}, shared=True)
        self.assertEqual(projects.check_project_scopes(self.vault)['status'], 'error')
        report = projects.manage(self.vault, 'list')
        for key, value in (('invalid_entries', ['../Dışarı: project scope folder must be vault-relative']),
                           ('duplicate_folders', ['Projeler/Alpha (assigned to alpha and beta)']), ('folders', {}),
                           ('blocked_folders', ['projeler/alpha']), ('shared_unscoped', True),
                           ('shared_unscoped_effective', False)):
            self.assertEqual(report[key], value, key)

        def doctor(scopes):
            report = {'status': 'needs_attention', 'project_scopes': scopes}
            shown = beyin_entry.human_result(report, 'doctor', '3.12.0')
            return next(line for line in shown.splitlines() if line.startswith('Proje kapsamları'))
        listed = beyin_entry.human_result(report, 'project-scope', '3.12.0')
        self.assertIn('../Dışarı: project scope folder must be vault-relative (atlandı)', listed)
        self.assertIn('shared_unscoped: kapalı (atlanan girdiler düzeltilene kadar)', listed)
        line = doctor(report)
        self.assertNotIn('geçersiz: hata', line)
        for shown in ('../Dışarı', 'Projeler/Alpha (assigned to alpha and beta)',
                      'shared_unscoped düzeltilene kadar kapalı'):
            self.assertIn(shown, line)
        self.assertIn('(.beyin-projects.json) geçersiz: invalid JSON: JSONDecodeError',
                      doctor({'status': 'error', 'error': 'invalid JSON: JSONDecodeError'}))
        # Adding a scope still refuses to rewrite a file with a bad entry, and names it.
        with self.assertRaisesRegex(ValueError, r"'\.\./Dışarı' in \.beyin-projects\.json; "
                                                r"fix it or run project-scope prune"):
            projects.manage(self.vault, 'add', folder='Projeler/Alpha', project='alpha')


class ProjectOfFolderOrQuestionTest(ScopeFixture):
    """The active project of a working directory or of the words in a question."""

    def outside(self, name):
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def active(self, cwd):
        with redirect_stderr(io.StringIO()):
            return resolve_active_project(self.vault, cwd)

    def test_project_folders_resolve_without_a_mapping_file_or_with_a_malformed_one(self):
        self.folder('projects/alpha/src', 'Projeler/Beta/nested', '\U0001f3f0 300-Projects/sentinel',
                    '42-projects/lumen', 'other/folder')
        self.assertIn('42-projects', projects.candidate_project_folders(self.vault))
        for text in (None, '{malformed'):
            if text:
                self.scope_file.write_text(text, encoding='utf-8')
            for cwd, project in ((self.vault / 'projects/alpha', 'alpha'),
                                 (self.vault / 'projects/alpha/src', 'alpha'),
                                 (self.vault / 'Projeler/Beta/nested', 'Beta'),
                                 (self.vault / '\U0001f3f0 300-Projects/sentinel', 'sentinel'),
                                 (self.vault / '42-projects/lumen', 'lumen'),
                                 (self.vault / 'other/folder', None), (self.vault, None),
                                 # A repository beside the vault goes by its name, or its nearest known folder's.
                                 (self.outside('alpha'), 'alpha'), (self.outside('alpha/tests/unit'), 'alpha'),
                                 (self.outside('sentinel'), 'sentinel'), (self.outside('lumen'), 'lumen'),
                                 (self.outside('alpha/Beta'), 'Beta'), (self.outside('unrelated'), None)):
                with self.subTest(file=text, cwd=cwd):
                    self.assertEqual(self.active(cwd), project)

    def test_mapped_folders_resolve_and_skipped_entries_keep_the_rest(self):
        # #496: a sibling repository resolves through its project or mapped folder name,
        # never through a '..' path, and one bad entry no longer drops every mapping.
        self.folder('Musteri/Kod/inside', 'Musteri/Gizli', 'Musteri/Diger', 'projects/beta')
        self.scopes({'Musteri/Kod': 'alfa-repo', '../alfa-repo': 'alfa-repo', 'Musteri': 'genel',
                     'Musteri/./Gizli': 'gizli'})
        for cwd, project in ((self.vault / 'Musteri/Kod/inside', 'alfa-repo'), (self.vault / 'Musteri/Diger', 'genel'),
                             # The folder named by the skipped entry never takes its parent's project.
                             (self.vault / 'Musteri/Gizli', None),
                             (self.outside('alfa-repo/src'), 'alfa-repo'), (self.outside('alfa-repo/beta'), 'beta'),
                             (self.outside('baska-repo'), None)):
            with self.subTest(cwd=cwd):
                self.assertEqual(self.active(cwd), project)
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(resolve_project_from_query(self.vault, 'alfa-repo testleri'), 'alfa-repo')
        self.assertIn("skipped project scope entry '../alfa-repo'", err.getvalue())

    def test_external_folder_takes_the_vaults_own_spelling(self):
        # A volume that ignores letter case or Unicode form opened the project under the outside
        # name, and `context --project` with that name matched none of its notes.
        finder, typed = (unicodedata.normalize(form, 'Mağaza Örnek') for form in ('NFD', 'NFC'))
        tried = 0
        for parent, ours, outside in (('\U0001f3f0 300-Projects', 'Magaza', 'magaza'), ('projects', typed, finder)):
            self.folder(parent + '/' + ours)
            external = self.outside('kod/' + outside)
            if not (self.vault / parent / outside).is_dir():
                continue
            tried += 1
            with self.subTest(outside=ascii(outside)):
                self.assertEqual(ascii(self.active(external)), ascii(ours))
        if not tried:
            self.skipTest('this volume tells letter case and Unicode forms apart')

    def test_symlink_loop(self):
        # A real cycle: a -> b -> a. A link to its own parent resolves normally and is no loop.
        loop = self.folder('projects/dongu')
        try:
            os.symlink(loop / 'b', loop / 'a')
            os.symlink(loop / 'a', loop / 'b')
        except OSError:
            self.skipTest('symlinks unavailable on this platform')
        self.assertIsNone(self.active(loop / 'a'))
        self.assertIsNone(self.active(str(loop / 'a' / 'src')))

    def test_ntfs_junction_and_symlinks_resolve_properly(self):
        self.scopes({'custom': 'my-project'})
        target, link = self.folder('custom'), self.root / 'symlink'
        created = False
        try:
            os.symlink(target, link)
            created = True
        except OSError:
            if os.name == 'nt':
                try:
                    import _winapi
                    _winapi.CreateJunction(str(target), str(link))
                    created = True
                except (ImportError, AttributeError, OSError):
                    pass
        if not created:
            self.skipTest('symlinks and junctions unavailable on this platform')
        self.assertEqual(self.active(link), 'my-project')

    def test_deleted_directory_graceful_handling(self):
        cwd = str(self.folder('projects/deleted-proj/sub'))
        shutil.rmtree(self.vault / 'projects/deleted-proj')
        self.assertIsNone(self.active(cwd))

    def test_a_question_names_one_project_in_any_turkish_i_spelling(self):
        self.folder(*('projects/' + name for name in ('alpha-service', 'beta-service', 'İzmir-Ofis', 'Işık', 'Mihenk')),
                    '\U0001f3f0 300-Projects/sentinel', '42-projects/lumen')
        for query, project in (("alpha-service'de test yapalım", 'alpha-service'),
                               ('ALPHA-SERVICE üzerinde çalışıyoruz.', 'alpha-service'),
                               ('alpha-service ve beta-service entegrasyonu', None), ('alpha-services paketi', None),
                               ('genel bir soru bu', None), ('', None),
                               ('sentinel projesi', 'sentinel'), ('lumen projesi', 'lumen'),
                               # casefold() keeps İ as i + U+0307 and ı apart from i; a Turkish keyboard writes both.
                               ('izmir-ofis notları', 'İzmir-Ofis'), ('İZMİR-OFİS NOTLARI', 'İzmir-Ofis'),
                               ('ışık ne durumda', 'Işık'), ('IŞIK ne durumda', 'Işık'),
                               ('MİHENK ne durumda', 'Mihenk'), ('mihenk ne durumda', 'Mihenk'),
                               ('izmirli ofis', None)):
            with self.subTest(query=query):
                self.assertEqual(resolve_project_from_query(self.vault, query), project)

    def test_query_alias_preserves_mapping_and_rejects_ambiguity(self):
        self.folder('projects/client', 'other/client')
        self.scopes({'projects/client': 'alpha'})
        self.assertEqual(resolve_project_from_query(self.vault, 'client projesi'), 'alpha')
        self.scopes({'projects/client': 'alpha', 'other/client': 'beta'})
        for query in ('client projesi', 'alphaş sözcüğü', 'alpha ve beta'):
            self.assertIsNone(resolve_project_from_query(self.vault, query), query)

    def test_companion_loads_the_rules_of_the_active_project(self):
        for name, text in (('Core.md', '# Core\nKimlik.\n'), ('Last-Session.md', '# Son oturum\n'),
                           ('Threads.md', '# Threads\n'),
                           ('Kurallar.md', '# Kurallar\n- **kural:** GLOBAL_RULE\n- [kapsam: other] OTHER_RULE\n')):
            self.note(name, COMPANION + '/' + name, text)
        self.folder('Ekip/serai')
        self.scopes({'Ekip/serai': 'serai'})
        for folder, option in (('Ekip/serai', 'project'), ('\U0001f3f0 300-Projects/sentinel', 'rules_project'),
                               ('42-projects/lumen', 'rules_project')):
            with self.subTest(folder=folder):
                project = folder.split('/')[1]
                self.note(project, folder + '/Kurallar.md', f'# Kurallar\n- **kural:** {project}_RULE\n')
                self.assertEqual(self.active(self.vault / folder), project)
                text = companion.context(self.store, 8000, 'session-' + project, 'claude', **{option: project})
                self.assertIn(project + '_RULE', text)
                self.assertIn('GLOBAL_RULE', text)
                self.assertNotIn('OTHER_RULE', text)

    def test_mapped_rules_preserve_path_spelling_and_visibility(self):
        self.folder('Custom/MiXeD')
        self.scopes({'CUSTOM/mixed': 'alpha'})
        for fields, visible in (({'visibility': 'internal'}, True), ({'visibility': 'private'}, False),
                                ({'visibility': 'internal', 'trust': 'untrusted'}, False)):
            with self.subTest(fields=fields):
                front = json.dumps(dict(id='alpha-rules', kind='note', **fields))
                self.write('Custom/MiXeD/Kurallar.md',
                           '---\n' + front + '\n---\n- **kural:** MAPPED_RULE_SENTINEL\n')
                SyncEngine(self.vault, self.store.state_dir).sync()
                text = companion.context(self.store, 10000, 'mapped-rules', 'claude', rules_project='alpha')
                self.assertEqual('\n[Custom/MiXeD/Kurallar.md]\n' in text, visible)
                self.assertEqual('MAPPED_RULE_SENTINEL' in text, visible)
                self.assertLessEqual(len(text), 10000)


FOLDER, PROJECT = 'Projeler/Deneme', 'deneme'
ADD = ('add', '--folder', FOLDER, '--project', PROJECT)
ADD_ONLY = '--shared-unscoped is only supported with project-scope add'


class SharedOptionTest(unittest.TestCase):
    """--shared-unscoped works with add only; elsewhere it must not look successful or change anything (#607)."""

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-project-scope-options-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        (self.vault / FOLDER).mkdir(parents=True)
        (self.vault / FOLDER / 'Not.md').write_text('# Sentetik not\n', encoding='utf-8')
        self.scope_file = self.vault / projects.PROJECT_SCOPES_FILE
        self.env = isolated_env(self.root / 'home')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

    def scopes(self, shared):
        # The user's BOM, whitespace and line endings stay on rejected and read-only calls.
        data = {'folders': {FOLDER: PROJECT, 'Projeler/Kayip': 'kayip'}, 'shared_unscoped': shared}
        self.scope_file.write_bytes((BOM + json.dumps(data, ensure_ascii=False, indent=4) + '\r\n').encode('utf-8'))

    def others(self):
        return {name: data for name, data in snapshot(self.root).items() if not name.endswith(self.scope_file.name)}

    def saved(self):
        return json.loads(self.scope_file.read_text(encoding='utf-8'))

    def filesystem(self):
        """Bytes, file identity, mtime and permissions, and empty folders."""
        facts = {}
        for path in [self.root, *self.root.rglob('*')]:
            info = path.stat()
            facts[str(path)] = (path.is_dir(), info.st_mode, info.st_mtime_ns, info.st_ino)
        return snapshot(self.root), facts

    def cli(self, *args, run=run_here):
        return as_text(run(self.vault / 'beyin.py', ['project-scope', *args], self.vault, self.env))

    def accepted(self, *args):
        done = self.cli(*args)
        self.assertEqual((done.returncode, done.stderr), (0, ''))
        return done.stdout

    def assertRefused(self, *args, run=run_here):
        before = self.filesystem()
        done = self.cli(*args, run=run)
        self.assertEqual(self.filesystem(), before)
        self.assertEqual((done.returncode, done.stdout), (1, ''), done.stderr)
        message = done.stderr
        if '--json' in args:
            error = json.loads(message)
            self.assertEqual(error['error'], 'ValueError')
            message = error['message']
        for required in (ADD_ONLY, '--folder', '--project', '--shared-unscoped on|off'):
            self.assertIn(required, message)
        self.assertNotIn('Traceback', message)

    def test_manage_rejects_non_add_before_inspecting_or_writing_configuration(self):
        for raw in (None, '{broken', '{"folders": {}, "shared_unscoped": false}'):
            if raw is not None:
                self.scope_file.write_text(raw, encoding='utf-8')
            before = self.filesystem()
            for action in ('list', 'remove', 'prune', 'unknown'):
                for value in ('on', 'off'):
                    with self.subTest(raw=raw, action=action, value=value):
                        with self.assertRaisesRegex(ValueError, ADD_ONLY):
                            projects.manage(self.vault, action, folder=FOLDER, project=PROJECT, shared_unscoped=value)
            self.assertEqual(self.filesystem(), before)

    def test_other_actions_refuse_it_before_any_change_of_their_own(self):
        actions = ((), ('list',), ('remove', '--folder', FOLDER), ('prune',))
        for shared, value in ((False, 'on'), (True, 'off')):
            self.scopes(shared)
            for action in actions:
                for mode in ('--json', '--human'):
                    with self.subTest(action=action, value=value, mode=mode):
                        run = run_python if action == ('prune',) and not shared else run_here
                        self.assertRefused(*action, '--shared-unscoped', value, mode, run=run)
        # Nor does a refusal create the file or the runtime.
        self.scope_file.rename(self.root / 'aside.json')
        shutil.rmtree(self.state)
        for action in actions:
            with self.subTest(action=action):
                self.assertRefused(*action, '--shared-unscoped', 'on', '--json')
                self.assertFalse(self.state.exists() or self.scope_file.exists())

    def test_default_and_list_without_flag_stay_read_only(self):
        shutil.rmtree(self.state)
        for shared in (None, False, True):
            if shared is not None:
                self.scopes(shared)
            for action in ((), ('list',)):
                with self.subTest(shared=shared, action=action):
                    before = self.filesystem()
                    result = json.loads(self.accepted(*action, '--json'))
                    self.accepted(*action, '--human')
                    self.assertEqual(self.filesystem(), before)
                    self.assertEqual((result['status'], result['action'], result['shared_unscoped']),
                                     ('absent' if shared is None else 'warning', 'list', bool(shared)))
                    self.assertFalse(self.state.exists())

    def test_add_sets_the_choice_preserves_other_data_and_confirms_it(self):
        # Without a file and without the flag nothing is shared.
        self.assertIs(json.loads(self.accepted(*ADD, '--json'))['shared_unscoped'], False)
        before = self.others()
        for shared, flag, after in ((False, (), False), (True, (), True), (False, ('--shared-unscoped', 'on'), True),
                                    (True, ('--shared-unscoped', 'off'), False)):
            with self.subTest(shared=shared, flag=flag):
                expected = {'folders': {FOLDER: PROJECT, 'Projeler/Kayip': 'kayip'}, 'shared_unscoped': after}
                self.scopes(shared)
                result = json.loads(self.accepted(*ADD, *flag, '--json'))
                self.assertEqual((result['status'], result['action'], result['shared_unscoped']),
                                 ('saved', 'add', after))
                self.assertEqual(self.saved(), expected)
                self.scopes(shared)
                lines = self.accepted(*ADD, *flag, '--human').splitlines()
                self.assertEqual(lines, ['Klasör proje kapsamına eklendi: ' + FOLDER + ' -> ' + PROJECT,
                                         '  shared_unscoped: ' + ('açık' if after else 'kapalı')])
                self.assertEqual(self.saved(), expected)
        self.assertEqual(self.others(), before)

    def test_help_identifies_the_add_only_flag(self):
        self.assertIn('add only:', self.accepted('--help'))


if __name__ == '__main__':
    unittest.main()
