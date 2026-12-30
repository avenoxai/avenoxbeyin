"""Folder project scopes (.beyin-projects.json): which notes an explicit project sees, and who may change the file."""
from contextlib import redirect_stderr
import io
import json
import os
import re
import shutil
import sys
import unicodedata
import unittest

from v3_product_test import InstalledVault, StoreCase
from v3_in_process import as_text, run_here
from v3_package_helpers import ROOT, clean_environ, inherited_env, isolated_env, patient_hook, run_python, snapshot

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path[:0] = [str(SCRIPTS), str(ROOT / 'scripts')]
import beyin_entry
import beyin_v3 as runtime
import beyin_v3_companion as companion
import beyin_v3_jev as advisor
import beyin_v3_projects as projects
import beyin_v3_passage as passage
from beyin_v3_projects import resolve_active_project, resolve_project_from_query
from beyin_v3_sync import SyncEngine
GAME = 'Projeler/Oyun Kanalları'
ARCHIVE = 'Projeler/Arşiv'
BOTH = {GAME: 'oyun', ARCHIVE: 'arsiv'}
BOM = '\ufeff'
COMPANION = '\U0001f52e 850-Companion'

class ScopeFixture(StoreCase):
    def setUp(self):
        super().setUp()
        self.scope_file = self.vault / runtime.PROJECT_SCOPES_FILE
        self.enterContext(clean_environ(TYPESAFE_API_KEY='synthetic-test-key'))

    def folder(self, *names):
        for name in names:
            path = self.vault / name
            path.mkdir(parents=True, exist_ok=True)
        return path

    def write(self, source, text):
        self.seed(source, text)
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
        projects._scope_warning.cache_clear()  # a new file models a new command
        text = prefix + json.dumps({'folders': folders, 'shared_unscoped': shared}, ensure_ascii=False)
        self.scope_file.write_bytes(text.encode('utf-8'))
        return self.scope_file.read_bytes()

    def ids(self, project):
        records, _ = self.store._eligible('internal', project)
        return sorted(r['id'] for r in records)

    def assertSees(self, **expected):
        with redirect_stderr(io.StringIO()) as err:
            for project, notes in expected.items():
                self.assertEqual(self.ids(project), notes, project)
        return err.getvalue()

class ProjectScopesTest(ScopeFixture):
    def test_folders_assign_untagged_notes_and_shared_adds_only_unscoped_ones(self):
        self.vault_notes()
        everything = ['archive', 'game', 'rules', 'tagged']
        self.assertSees(oyun=['tagged'], arsiv=[])
        self.assertEqual(self.ids(None), everything)
        self.scopes(BOTH)
        self.assertSees(oyun=['game', 'tagged'], arsiv=['archive'], baska=[])
        self.scopes(BOTH, shared=True)
        self.assertSees(oyun=['game', 'rules', 'tagged'], arsiv=['archive', 'rules'], baska=['rules'])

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
        self.note('client', unicodedata.normalize('NFD', 'Projeler/Paylaşım X') + '/Teklif.md')
        self.note('rules', 'Companion/Kurallar.md')
        self.scopes({'projeler/paylaşım x': 'musteri'}, shared=True)
        self.assertSees(musteri=['client', 'rules'], oyun=['rules'])

    def test_missing_folder_is_skipped_and_a_folder_of_two_projects_is_closed(self):
        self.note('archive', ARCHIVE + ' 2025/Plan.md')  # the folder was renamed
        self.note('game', GAME + '/Plan.md')
        self.scopes(BOTH)
        self.assertIn(ARCHIVE, self.assertSees(oyun=['game'], arsiv=[]))  # #317
        self.scopes({GAME: 'oyun', GAME + '/': 'oyun'})
        self.assertSees(oyun=['game'])
        self.scopes({GAME: 'oyun', 'projeler/oyun kanalları': 'arsiv'})
        self.assertIn('assigned twice', self.assertSees(oyun=[], arsiv=[]))

    def test_missing_folder_keeps_stale_index_rows_out_of_shared_scope(self):
        self.note('private-project', ARCHIVE + '/Plan.md')
        self.note('game', GAME + '/Plan.md')
        self.scopes(BOTH, shared=True)
        shutil.rmtree(self.vault / ARCHIVE)
        self.assertSees(oyun=['game'])
        self.assertIn((runtime._scope_key(ARCHIVE), 'arsiv'), projects.read_project_scopes(self.vault)['folders'])

    def test_invalid_entries_are_skipped_without_widening_any_scope(self):
        # #419, #496. Skip bad entries and stop sharing unscoped notes.
        self.vault_notes()
        for bad in ('../Disari', '/mutlak', 'C:/Users', '', 'Projeler/./Oyun', '../../Disari/Arşiv',
                    '\\\\sunucu\\paylasim'):
            for project in ('oyun', 'diger'):
                with self.subTest(bad=bad, project=project):
                    self.scopes(dict(BOTH, **{bad: project}), shared=True)
                    said = self.assertSees(oyun=['game', 'tagged'], arsiv=['archive'], diger=[])
                    self.assertIn(repr(bad), said)
                    self.assertIn('shared_unscoped stays off', said)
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
        self.scopes({'Projeler': 'genel', GAME: 'oyun'}, shared=True)
        self.assertSees(genel=['archive', 'rules'], oyun=['game', 'rules', 'tagged'])

    def test_invalid_folder_warning_names_the_entry_in_both_readers(self):
        self.vault_notes()
        for folders in ({'../Disari': 'oyun', GAME: 'oyun', 'Projeler': 'genel', 'Projeler/./Arşiv': 'arsiv'},
                        {GAME: 'oyun', 'projeler/oyun kanalları/': 'arsiv', ARCHIVE: ''},
                        {'': 'oyun', '/mutlak': 'x', str(self.vault / ARCHIVE): 'arsiv'}):
            with self.subTest(folders=folders):
                self.scopes(folders, shared=True)
                with redirect_stderr(io.StringIO()) as err:
                    report = runtime.read_project_scopes(self.vault)
                self.assertIn('Warning: ', err.getvalue())
                with redirect_stderr(io.StringIO()) as repeated:
                    self.assertEqual(projects.read_project_scopes(self.vault), report)
                self.assertFalse(repeated.getvalue())
                self.assertFalse(report['shared_unscoped'])
                self.assertTrue(report['blocked'])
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
    def cli(self, *args, state=None, run=run_here):
        return as_text(run(ROOT / 'scripts/beyin_v3.py',
                           ['--vault', self.vault, '--state', state or self.store.state_dir, *args],
                           ROOT, inherited_env(PYTHONIOENCODING='utf-8')))

    def context(self, run=run_here):
        return self.cli('context', 'Kaynak notu', '--project', 'oyun', '--no-sync', run=run)

    def test_context_accepts_a_bom_and_skips_bad_entries_without_widening(self):
        self.vault_notes()
        self.note('private', GAME + '/Private.md', visibility='private')
        self.note('stale', GAME + '/Stale.md')
        self.write(GAME + '/Stale.md', 'Changed after indexing')
        for bad, prefix in ((None, ''), (None, BOM), ('../escape', BOM)):
            with self.subTest(bad=bad, bom=bool(prefix)):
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
        self.vault_notes()
        self.scope_file.write_text('{broken', encoding='utf-8')
        self.assertEqual(self.ids(None), ['archive', 'game', 'rules', 'tagged'])
        self.assertTrue(self.store.retrieve('kaynak notu', limit=10)['records'])
        valid = json.dumps(BOTH, ensure_ascii=False)
        cases = ['', '{broken', '{"folders": {', '[]', '{"folders": []}', '{"other": 1}', '{"shared_unscoped": "yes"}',
                 '{"folders": %s, "shared_unscoped": "yes"}' % valid, '{"folders": %s, "workspaces": {}}' % valid]
        cases = [(prefix + text).encode('utf-8') for text in cases for prefix in ('', BOM)]
        for raw in (*cases, ('{"folders": %s}' % valid).encode('cp1254')):
            with self.subTest(raw=raw):
                self.scope_file.write_bytes(raw)
                self.assertEqual(projects.check_project_scopes(self.vault)['status'], 'error')
                self.assertRaises(ValueError, self.ids, 'oyun')
                for call in (lambda: projects.manage(self.vault, 'add', folder=GAME, project='yeni'),
                             lambda: projects.manage(self.vault, 'remove', folder=GAME),
                             lambda: projects.manage(self.vault, 'prune'),
                             lambda: projects.read_project_scopes(self.vault),
                             lambda: runtime.read_project_scopes(self.vault)):
                    self.assertRaisesRegex(ValueError, re.escape(runtime.PROJECT_SCOPES_FILE), call)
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
        # Bad mappings used to break the opening and per-turn context (#419).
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
    def test_list_and_invalid_sharing_option_create_no_writer_files(self):
        self.scope_file.write_text('{broken', encoding='utf-8')
        before = snapshot(self.vault)
        report = projects.manage(self.vault, 'list')
        doctor = beyin_entry.human_result({'status': 'needs_attention', 'project_scopes': report}, 'doctor')
        self.assertIn('.beyin-projects.json) geçersiz: invalid JSON', doctor)
        with self.assertRaisesRegex(ValueError, '--shared-unscoped'):
            projects.manage(self.vault, 'remove', folder=FOLDER, shared_unscoped='off')
        self.assertEqual(snapshot(self.vault), before)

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
        self.assertRaises(ValueError, projects.manage, self.vault, 'add', **beta)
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
        self.assertRaises(ValueError, projects.manage, self.vault, 'add', folder='Projeler/Alpha', project='alpha')
        self.assertTrue(self.scope_file.is_symlink())
        self.assertEqual(outside.read_text(encoding='utf-8'), '{"folders": {}}')

    def test_list_and_doctor_explain_why_sharing_is_off(self):
        self.folder('Projeler/Alpha')
        self.scopes({'Projeler/Alpha': 'alpha', '../Dışarı': 'disari', 'Projeler/Alpha/': 'beta'}, shared=True)
        report = projects.manage(self.vault, 'list')
        self.assertEqual((report['folders'], report['blocked_folders']), ({}, ['projeler/alpha']))
        self.assertEqual((report['shared_unscoped'], report['shared_unscoped_effective']), (True, False))
        doctor = {'status': 'needs_attention', 'project_scopes': report}
        for data, command in ((doctor, 'doctor'), (report, 'project-scope')):
            text = beyin_entry.human_result(data, command, '3.12.0')
            for keyword in ('../Dışarı', 'Projeler/Alpha', 'shared_unscoped', 'kapalı'):
                self.assertIn(keyword, text)
        with self.assertRaisesRegex(ValueError, r'Dışarı.*\.beyin-projects\.json.*project-scope prune'):
            projects.manage(self.vault, 'add', folder='Projeler/Alpha', project='alpha')

class ProjectOfFolderOrQuestionTest(ScopeFixture):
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
            for cwd, project in ((self.vault / 'projects/alpha', 'alpha'), (self.vault / 'projects/alpha/src', 'alpha'),
                                 (self.vault / 'Projeler/Beta/nested', 'Beta'),
                                 (self.vault / '\U0001f3f0 300-Projects/sentinel', 'sentinel'),
                                 (self.vault / '42-projects/lumen', 'lumen'),
                                 (self.vault / 'other/folder', None), (self.vault, None), (self.vault.resolve().anchor, None),
                                 (self.outside('alpha'), 'alpha'), (self.outside('alpha/tests/unit'), 'alpha'),
                                 (self.outside('sentinel'), 'sentinel'), (self.outside('lumen'), 'lumen'),
                                 (self.outside('alpha/Beta'), 'Beta'), (self.outside('unrelated'), None)):
                with self.subTest(file=text, cwd=cwd):
                    self.assertEqual(self.active(cwd), project)

    def test_mapped_folders_resolve_and_skipped_entries_keep_the_rest(self):
        self.folder('Musteri/Kod/inside', 'Musteri/Gizli', 'Musteri/Diger', 'projects/beta')
        self.scopes({'Musteri/Kod': 'alfa-repo', '../alfa-repo': 'alfa-repo', 'Musteri': 'genel',
                     'Musteri/./Gizli': 'gizli'})
        for cwd, project in ((self.vault / 'Musteri/Kod/inside', 'alfa-repo'), (self.vault / 'Musteri/Diger', 'genel'),
                             (self.vault / 'Musteri/Gizli', None),
                             (self.outside('alfa-repo/src'), 'alfa-repo'), (self.outside('alfa-repo/beta'), 'beta'),
                             (self.outside('baska-repo'), None)):
            self.assertEqual(self.active(cwd), project, cwd)
        projects._scope_warning.cache_clear()
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(resolve_project_from_query(self.vault, 'alfa-repo testleri'), 'alfa-repo')
        self.assertIn("skipped project scope entry '../alfa-repo'", err.getvalue())

    def test_blocked_scope_under_project_parent_does_not_leak_parent_or_disk_name(self):
        self.folder('Projeler/Parent/Sub', 'Projeler/Dup/Sub')
        ext_dup = self.outside('Dup')
        self.scopes({
            'Projeler/Parent': 'parent-proj',
            'Projeler/Parent/Sub': '',
            'Projeler/Dup': 'dup-a',
            'projeler/dup': 'dup-b',
        })
        self.assertEqual(self.active(self.vault / 'Projeler/Parent/Sub'), 'Parent')
        self.assertIsNone(self.active(self.vault / 'Projeler/Dup'))
        self.assertIsNone(self.active(self.vault / 'Projeler/Dup/Sub'))
        self.assertIsNone(self.active(ext_dup))
        self.assertIsNone(resolve_project_from_query(self.vault, 'Dup durumu'))

    def test_external_folder_takes_the_vaults_own_spelling(self):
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

    def test_external_folder_resolves_turkish_dotted_i_and_keeps_dotless_i_distinct(self):
        self.folder('\U0001f3f0 300-Projects/İzmir', '\U0001f3f0 300-Projects/kir')
        self.assertEqual(self.active(self.outside('kod/izmir')), 'İzmir')
        self.assertEqual(self.active(self.outside('kod/İZMİR')), 'İzmir')
        # Dotless ı stays distinct from i.
        self.assertIsNone(self.active(self.outside('kod/kır')))
        # Ambiguous siblings differing only by Turkish İ/i resolve only on exact spelling.
        try:
            self.folder('\U0001f3f0 300-Projects/izmir')
        except OSError:
            return
        if len([entry for entry in (self.vault / '\U0001f3f0 300-Projects').iterdir()
                if entry.name in ('İzmir', 'izmir')]) == 2:
            self.assertEqual(self.active(self.outside('kod/izmir')), 'izmir')
            self.assertIsNone(self.active(self.outside('kod/İZMİR')))

    def test_symlink_loop(self):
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
                               ('izmir-ofis notları', 'İzmir-Ofis'), ('İZMİR-OFİS NOTLARI', 'İzmir-Ofis'),
                               ('ışık ne durumda', 'Işık'), ('IŞIK ne durumda', 'Işık'),
                               ('MİHENK ne durumda', 'Mihenk'), ('mihenk ne durumda', 'Mihenk'), ('izmirli ofis', None)):
            self.assertEqual(resolve_project_from_query(self.vault, query), project, query)

    def test_unicode_hyphenated_project_does_not_conflict_with_its_parts(self):
        # The folder may have the pasted hyphen itself, or the question about a folder with the plain one.
        self.folder('projects/Atlas', 'projects/Mobil', 'projects/Atlas\u2011Mobil', 'projects/Atlas-Web')
        for hyphen in ('-', '\u2010', '\u2011'):
            for part, project in (('Mobil', 'Atlas\u2011Mobil'), ('Web', 'Atlas-Web')):
                with self.subTest(hyphen=ascii(hyphen), part=part):
                    name = 'Atlas' + hyphen + part
                    self.assertEqual(resolve_project_from_query(self.vault, name + ' için planı aç'), project)
                    self.assertIsNone(resolve_project_from_query(self.vault, name + ' ve Atlas'))

    def test_unicode_hyphens_keep_partial_project_names_from_matching(self):
        self.folder('projects/Atlas', 'projects/Mobil')
        for hyphen in ('-', '\u2010', '\u2011'):
            for query in ('Atlas' + hyphen + 'Web planı', 'Yeni' + hyphen + 'Mobil planı'):
                with self.subTest(query=ascii(query)):
                    self.assertIsNone(resolve_project_from_query(self.vault, query))
        self.assertEqual(resolve_project_from_query(self.vault, 'Atlas, planı aç'), 'Atlas')
        self.assertEqual(resolve_project_from_query(self.vault, 'Mobil — son durum'), 'Mobil')
        self.assertIsNone(resolve_project_from_query(self.vault, 'Atlas ve Mobil'))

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
        # #288, #403, #467 cover mapped, nested and numbered template folders.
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
                self.write('Custom/MiXeD/Kurallar.md', '---\n' + front + '\n---\n- **kural:** MAPPED_RULE_SENTINEL\n')
                SyncEngine(self.vault, self.store.state_dir).sync()
                text = companion.context(self.store, 10000, 'mapped-rules', 'claude', rules_project='alpha')
                self.assertEqual('\n[Custom/MiXeD/Kurallar.md]\n' in text, visible)
                self.assertEqual('MAPPED_RULE_SENTINEL' in text, visible)
                self.assertLessEqual(len(text), 10000)

    def test_unmapped_name_conflicts_but_an_explicit_mapping_can_disambiguate(self):
        self.folder('clients/web', 'projects/web', 'clients/acme', 'projects/acme')
        self.scopes({'clients/web': 'Acme'})
        query = 'web projesinde ne var?'
        self.assertIsNone(resolve_project_from_query(self.vault, query))
        self.assertEqual(projects.diagnose_project_query(self.vault, query)['mention']['status'], 'ambiguous')
        self.scopes({'clients/web': 'Acme', 'projects/web': 'Acme'})
        self.assertEqual(resolve_project_from_query(self.vault, query), 'Acme')
        self.scopes({'clients/acme': 'Acme'})
        self.assertEqual(resolve_project_from_query(self.vault, 'acme projesinde menüyü düzeltelim'), 'Acme')

FOLDER, PROJECT = 'Projeler/Deneme', 'deneme'
ADD = ('add', '--folder', FOLDER, '--project', PROJECT)

class SharedOptionTest(InstalledVault):
    # #607
    FILES = {FOLDER + '/Not.md': '# Sentetik not\n'}

    def setUp(self):
        super().setUp()
        self.scope_file = self.vault / projects.PROJECT_SCOPES_FILE

    def scopes(self, shared):
        # The user's BOM, whitespace and line endings stay on rejected and read-only calls.
        data = {'folders': {FOLDER: PROJECT, 'Projeler/Kayip': 'kayip'}, 'shared_unscoped': shared}
        self.scope_file.write_bytes((BOM + json.dumps(data, ensure_ascii=False, indent=4) + '\r\n').encode('utf-8'))

    def others(self):
        return {name: data for name, data in snapshot(self.root).items() if not name.endswith(self.scope_file.name)}

    def filesystem(self):
        def facts(info):
            return info.st_mode, info.st_mtime_ns, info.st_ino
        return snapshot(self.root), {p: facts(p.stat()) for p in [self.root, *self.root.rglob('*')]}

    def cli(self, *args, run=run_here):
        return as_text(run(self.vault / 'beyin.py', ['project-scope', *args], self.vault, self.env))

    def accepted(self, *args):
        return self.output('project-scope', *args)

    def test_prune_does_not_silently_discard_a_folder_or_project_filter(self):
        for flag, value in (("--folder", FOLDER), ("--project", PROJECT)):
            with self.subTest(flag=flag):
                self.scopes(False)
                before = self.filesystem()
                done = self.cli("prune", flag, value, "--json")
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn(flag, json.loads(done.stderr)["message"])
                self.assertEqual(self.filesystem(), before)

    def test_remove_does_not_ignore_the_supplied_project(self):
        self.scopes(True)
        before = self.filesystem()
        done = self.cli("remove", "--folder", FOLDER, "--project", "eski", "--human")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("--project", done.stderr)
        self.assertEqual(self.filesystem(), before)

    def test_remove_with_matching_project_keeps_other_bindings(self):
        self.scopes(True)
        result = json.loads(self.accepted("remove", "--folder", FOLDER, "--project", PROJECT, "--json"))
        self.assertEqual(result["folders"], {"Projeler/Kayip": "kayip"})
        self.assertTrue(result["shared_unscoped"])

    def test_only_add_accepts_a_sharing_choice(self):
        self.assertIn('add only:', self.cli('--help', run=run_python).stdout)
        for shared in (False, True, None):
            if shared is None:
                self.scope_file.unlink()
                shutil.rmtree(self.state)
            else:
                self.scopes(shared)
            before = self.filesystem()
            for action in ((), ('list',), ('remove', '--folder', FOLDER), ('prune',)):
                with self.subTest(shared=shared, action=action):
                    if action in ((), ('list',)):
                        result = json.loads(self.accepted(*action, '--json'))
                        self.assertEqual((result['action'], result['shared_unscoped']), ('list', bool(shared)))
                    mode = '--human' if shared else '--json'
                    run = run_python if shared and action == ('prune',) else run_here
                    done = self.cli(*action, '--shared-unscoped', 'off' if shared else 'on', mode, run=run)
                    self.assertEqual((done.returncode, done.stdout), (1, ''), done.stderr)
                    error = done.stderr if shared else json.loads(done.stderr)['message']
                    for part in ('project-scope add', '--folder', '--project', '--shared-unscoped on|off'):
                        self.assertIn(part, error)
                    self.assertEqual(self.filesystem(), before)
        self.assertFalse(self.state.exists() or self.scope_file.exists())

    def test_add_sets_the_choice_preserves_other_data_and_confirms_it(self):
        self.assertIs(json.loads(self.accepted(*ADD, '--json'))['shared_unscoped'], False)
        before = self.others()
        for shared, flag, after in ((False, (), False), (True, (), True), (False, ('--shared-unscoped', 'on'), True),
                                    (True, ('--shared-unscoped', 'off'), False)):
            with self.subTest(shared=shared, flag=flag):
                expected = {'folders': {FOLDER: PROJECT, 'Projeler/Kayip': 'kayip'}, 'shared_unscoped': after}
                for mode in ('--json', '--human'):
                    self.scopes(shared)
                    text = self.accepted(*ADD, *flag, mode)
                    if mode == '--json':
                        self.assertEqual(json.loads(text)['shared_unscoped'], after)
                    else:
                        self.assertIn(f'{FOLDER} -> {PROJECT}', text)
                        self.assertIn('açık' if after else 'kapalı', text)
                    self.assertEqual(json.loads(self.scope_file.read_bytes()), expected)
        self.assertEqual(self.others(), before)

LALE = 'lale-bahce'
TARGET = 'projects/lale-bahce/Kararlar.md'
DIARY = 'projects/lale-bahce/Saha.md'

class ProjectRequestTest(ScopeFixture):
    # #1549: a question names both a project and a note.
    def setUp(self):
        super().setUp()
        self.scopes({'projects/lale-bahce': LALE, 'projects/deniz': 'deniz'}, shared=True)
        for i in range(10):
            self.note(f'ortak-{i}.md', f'# Ortak kararlar {i}\n\nKararlar ve rapor {i}.\n')
        self.note('projects/deniz/Kararlar.md', '# Deniz kararlar\n\nMercan iskelesi yenileme kararları.\n')
        self.note(DIARY, '# Saha\n\nBugün rapor yazıldı, kuvars taşındı.\n\n## Işık ölçümü\n\nGölge azaldı.\n')

    def note(self, source, text, **extra):
        self.seed(source, text)
        self.store.ingest(dict({'id': source, 'kind': 'note', 'visibility': 'internal', 'text': text, 'facts': {},
                                'source': source, 'updated_at': '2026-09-20T10:00:00Z'}, **extra))

    def decision(self, **extra):
        self.note(TARGET, '# Lale Bahçe kararlar\n\nPlanlama ve tasarım kararları.\n', **extra)

    def sources(self, query, project=LALE, **kwargs):
        return [r['source'] for r in self.store.context_for('claude', query, project=project, strict=True,
                                                            **kwargs)['records']]

    def test_project_and_note_name_across_turkish_spellings(self):
        self.decision()
        for query in ('Lale Bahce kararlar', 'lale-bahce kararları', 'lalebahce kararlar', 'Lale Bahçemizin kararlarımız',
                      "Lale Bahçe'nin kararları", 'Lale Bahçe’deki kararlarımız', 'LALE BAHÇE KARARLARI',
                      'LALE BAHÇENİN KARARLARI', "LALE BAHÇE'NİN KARARLARINI"):
            for form in ('NFC', 'NFD'):
                with self.subTest(query=query, form=form):
                    self.assertEqual(self.sources(unicodedata.normalize(form, query)), [TARGET])
        self.note('projects/isik/Kararlar.md', '# Kararlar\n\nLamba seçildi.\n', project='ışık-istasyonu')
        for query in ('IŞIK İSTASYONU KARARLARI', 'Işık İstasyonu’nun kararları', 'ışık istasyonu kararlar'):
            self.assertEqual(self.sources(query, 'ışık-istasyonu'), ['projects/isik/Kararlar.md'], query)

    def test_a_name_many_notes_share_asks_for_none_of_them(self):
        for i in range(40):  # common enough that the word alone stays below the floor
            self.note(f'gorusme-{i}.md', f'# Toplantı {i}\n\nKonuşma {i}.\n')
        own = [f'projects/lale-bahce/toplanti-{i}.md' for i in range(6)]
        for source in own[:5]:
            self.note(source, '# Toplantı\n\nÇay içildi.\n')
        found = self.sources('Lale Bahçe toplantı')
        self.assertTrue(found and set(found) <= set(own))
        self.note(own[5], '# Toplantı\n\nÇay içildi.\n')
        for query in ('Lale Bahçe toplantı', 'Lale Bahçe toplantı yap'):
            self.assertEqual(self.sources(query), [], query)

    def test_a_request_word_that_is_the_topic_is_kept(self):
        for word in ('Kontrol', 'Konu', 'Dosya'):
            for siblings in (1, 5):
                with self.subTest(word=word, siblings=siblings):
                    for i in range(siblings):
                        self.note(f'projects/lale-bahce/liste-{i}.md', f'# Alan{i} listesi\n\nMadde {i}.\n')
                    target = f'projects/lale-bahce/{word} listesi.md'
                    self.note(target, f'# {word} listesi\n\nBirinci madde.\n')
                    self.assertEqual(self.sources(f'Lale Bahçe {word.lower()} listesi'), [target])

    def test_a_topic_found_only_in_a_body_is_not_replaced_by_a_partial_name(self):
        self.note('projects/lale-bahce/Haftalik.md', '# Haftalık\n\nKontrol listesi burada duruyor.\n')
        self.note('projects/lale-bahce/Teslim listesi.md', '# Teslim listesi\n\nBirinci madde.\n')
        self.assertEqual(self.sources('Lale Bahçe kontrol listesi'), ['projects/lale-bahce/Haftalik.md'])

    def test_a_long_word_after_an_apostrophe_stays_whole(self):
        for i in range(40):
            self.note(f'mimari-{i}.md', f'# Architecture {i}\n\nNot {i}.\n')
        self.note('projects/lale-bahce/Architecture.md', '# Architecture\n\nBir çizim.\n')
        self.assertEqual(self.sources("Lale Bahçe l'architecture"), ['projects/lale-bahce/Architecture.md'])

    def test_a_note_name_comes_before_headings_of_other_notes(self):
        self.decision()
        self.note('projects/lale-bahce/Toplanti.md', '# Toplantı\n\n## Kararlar\n\nÇay alınacak.\n')
        self.assertEqual(self.sources('Lale Bahce kararlar'), [TARGET])

    def test_the_section_whose_body_matches_comes_along(self):
        self.note(TARGET, '# Kayıtlar\n\n## Kısa\n\nTamam.\n\n## Boş\n\nHenüz yok, sonra bakılacak bir konu.\n\n'
                          '## Uzun\n\nSon kararlar şunlar: ' + 'fidan seçimi, sulama düzeni, çit boyası; ' * 8 + '\n')
        text = self.store.context_for('claude', 'Lale Bahce kararlar', project=LALE, strict=True)['records'][0]['text']
        self.assertIn('Son kararlar şunlar', text)

    def test_shared_notes_do_not_push_the_projects_note_out(self):
        self.decision()
        for i in range(120):  # makes "karar" rare enough for shared notes to pass the floor
            self.note(f'diger-{i}.md', f'# Konu{i}\n\nBaşka{i} metin{i}.\n')
        found = self.sources('Lale Bahce kararlar')
        self.assertEqual(found[0], TARGET)
        self.assertEqual(len(found), len(set(found)))
        self.assertLessEqual(len(found), 5)
        self.assertEqual(self.sources('Lale Bahce kararlar', limit=1), [TARGET])
        self.assertEqual(self.sources('Lale Bahce kararlar', limit=0), [])

    def test_unrelated_queries_stay_empty(self):
        self.decision()
        for query in ('Lale Bahce', 'kararlar', 'Lale Bahce kuvars fiyordu', 'Lale Bahce rapor',
                      'Lale Bahce kararlar fiyordu', 'Lale Bahce güncelle', 'Lale Bahce devam', 'Deniz kararlar',
                      'Deniz mercan iskelesi yenileme', 'Lale Bahce projects'):
            self.assertEqual(self.sources(query), [], query)

    def test_gates_still_apply(self):
        for extra in ({'visibility': 'private'}, {'trusted': False}, {'project': 'deniz'}, {'status': 'archived'}):
            with self.subTest(extra=extra):
                self.decision(id='gate-' + next(iter(extra)), **extra)
                self.assertNotIn(TARGET, self.sources('Lale Bahce kararlar'))
        self.decision()
        self.assertEqual(self.sources('Lale Bahce kararlar'), [TARGET])
        (self.vault / TARGET).write_text('# Değişti\n', encoding='utf-8')
        self.assertEqual(self.sources('Lale Bahce kararlar'), [])

    def test_strict_exclude_still_applies(self):
        self.decision()
        (self.store.state_dir / passage.CONFIG_NAME).write_text(
            json.dumps({'strict_exclude': ['projects/lale-bahce/']}), encoding='utf-8')
        self.assertEqual(self.sources('Lale Bahce kararlar'), [])

    def test_records_with_their_own_project_need_no_scope_file(self):
        (self.vault / '.beyin-projects.json').unlink()
        self.decision(project=LALE)
        self.assertEqual(self.sources('Lale Bahce kararlar'), [TARGET])


if __name__ == '__main__':
    unittest.main()
