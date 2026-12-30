"""Tests for Unified Workspace Registry (RFC #368 P0-C)."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

sys.path.append(str(ROOT / 'scripts'))
from beyin_entry import human_result
import beyin_v3 as runtime
import beyin_v3_projects as projects
import beyin_v3_workspaces as workspaces
from v3_package_helpers import clean_environ
from v3_write_log_test import source_cli

cli = source_cli()


class WorkspaceCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(clean_environ(BEYIN_UPDATES_OFF='1', BEYIN_V3_NO_SPAWN='1'))
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = self.base / 'vault', self.base / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.registry = self.vault / workspaces.WORKSPACES_FILE
        self.scopes = self.vault / projects.PROJECT_SCOPES_FILE

    def put(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def command(self, *args, code=0):
        argv = ['--vault', str(self.vault), '--state', str(self.state), *args]
        result, actual = cli.main(argv, return_result=True)
        self.assertEqual(actual, code, result)
        return result


class WorkspacesTest(WorkspaceCase):
    def test_dry_run_never_creates_or_rebinds_a_workspace(self):
        self.put("notes/focus/topic.md", "# Topic")
        args = ("workspace", "create", "focus", "--source", "notes/focus", "--dry-run")
        result = self.command(*args, code=1)
        self.assertIn("--dry-run", result["message"])
        self.assertFalse(self.registry.exists())
        self.assertFalse(self.scopes.exists())

    def test_dry_run_cannot_change_existing_sources_or_lifecycle(self):
        self.put("papers/topic.md", "# Topic")
        self.put("drafts/topic.md", "# Draft")
        self.command("workspace", "create", "lab", "--source", "papers")
        for action, extra in (("connect", ["--source", "drafts"]), ("disconnect", ["--source", "papers"]),
                              ("archive", []), ("unarchive", [])):
            with self.subTest(action=action):
                if action == "unarchive":
                    self.command("workspace", "archive", "lab")
                before = self.registry.read_bytes(), self.scopes.read_bytes()
                result = self.command("workspace", action, "lab", *extra, "--dry-run", code=1)
                self.assertIn("--dry-run", result["message"])
                self.assertEqual((self.registry.read_bytes(), self.scopes.read_bytes()), before)

    def test_concurrent_creates_preserve_both_workspaces(self):
        save = workspaces._save_registry
        writing, competing = Event(), Event()
        def delayed(vault, data):
            if not writing.is_set():
                writing.set()
                self.assertTrue(competing.wait(10))
                time.sleep(0.15)  # leave the first save pending while the second caller attempts to write
            save(vault, data)
        def second():
            self.assertTrue(writing.wait(10))
            competing.set()
            workspaces.create_workspace(self.vault, 'two')
        with patch.object(workspaces, '_save_registry', delayed), ThreadPoolExecutor(2) as pool:
            other = pool.submit(second)
            workspaces.create_workspace(self.vault, 'one')
            other.result()
        self.assertEqual(set(workspaces.read_workspaces(self.vault)), {'one', 'two'})

    def test_workspace_names_in_turkish_questions(self):
        for key, name in [('izm', 'İzmir Ofisi'), ('isik', 'Işık'), ('ank', 'Ankara Ofisi'), ('hr', 'İK'),
                          ('med', 'Tıp'), ('snr', 'Sınır'), ('dotted', 'kir'), ('dotless', 'kır')]:
            workspaces.create_workspace(self.vault, key, name=name)
        for matches, forms in [
            (['izm'], ['İzmir Ofisi kira', 'izmir ofisi kira', 'İZMİR OFİSİ kira', 'IZMIR OFISI kira', 'I\u0307zmir Ofisi kira']),
            (['isik'], ['Işık planı', 'ışık planı', 'IŞIK planı']), (['hr'], ['İK’da izin', 'ik izin', 'IK izin']),
            (['med'], ['tıp sınavı', 'TIP sınavı']), (['snr'], ['SINIR planı']), (['ank', 'izm'], ['izmir ofisi ve ankara ofisi']),
            (['dotted'], ['kir planı']), (['dotless'], ['kır planı']), (['dotless', 'dotted'], ['kır ve kir']),
            ([], ['izmir ofisinde kira', 'ışıklar', 'ikinci ofis', 'bu tip hatası', 'sinir bozucu hata']),
        ]:
            for query in forms:
                self.assertEqual(workspaces.matching_workspace_ids(self.vault, query), matches, query)

    def test_dotted_capital_i_does_not_split_workspace_names(self):
        for key, name in [('first', 'Ali'), ('last', 'Can'), ('full', 'Alican')]:
            workspaces.create_workspace(self.vault, key, name=name)
        for query, expected in [('ALİCAN planı', ['full']), ('ALI\u0307CAN planı', ['full']),
                                ('ALİCAN ve Can', ['full', 'last']), ('ALİ-CAN planı', []),
                                ('ALİ’nin planı', ['first']), ('ALİ ve CAN', ['first', 'last'])]:
            with self.subTest(query=query):
                self.assertEqual(workspaces.matching_workspace_ids(self.vault, query), expected)

    def test_context_scopes_a_dotted_capital_query_to_the_whole_name(self):
        for key, name in [('first', 'Ali'), ('last', 'Can'), ('full', 'Alican')]:
            folder = self.vault / 'notes' / key
            folder.mkdir(parents=True)
            workspaces.create_workspace(self.vault, key, name=name, sources=['notes/' + key])
            (folder / 'k.md').write_text('# Plan\nAlican teslim tarihi\n', encoding='utf-8')
        result = self.command('context', 'ALİCAN teslim tarihi')
        self.assertEqual(result['project'], 'full')
        self.assertEqual([r['source'] for r in result['records']], ['notes/full/k.md'])

    def test_context_keeps_a_hyphenated_workspace_separate_from_its_parts(self):
        for key, name in (("first", "Atlas"), ("last", "Mobil"), ("full", "Atlas\u2011Mobil")):
            folder = "notes/" + key
            self.put(folder + "/plan.md", "# Plan\nAtlas\u2011Mobil teslim tarihi\n")
            self.command("workspace", "create", key, "--name", name, "--source", folder)
        result = self.command("context", "Atlas\u2011Mobil teslim tarihi")
        self.assertEqual(result["project"], "full")
        self.assertEqual([r["source"] for r in result["records"]], ["notes/full/plan.md"])

    def test_hyphens_join_workspace_words_but_an_em_dash_separates_them(self):
        for name in ("Atlas", "Mobil"):
            self.command("workspace", "create", name)
        for hyphen in ("-", "\u2010", "\u2011"):
            query = "Atlas" + hyphen + "Mobil planı"
            self.assertEqual(runtime.context_workspaces(self.vault, query), (None, []))
            self.assertEqual(runtime.context_workspaces(self.vault, query + " ve Mobil"), ("Mobil", ["Mobil"]))
        self.assertEqual(runtime.context_workspaces(self.vault, "Atlas — Mobil"), (None, ["Atlas", "Mobil"]))
        self.command("workspace", "create", "Atlas-Mobil")
        self.assertEqual(runtime.context_workspaces(self.vault, "Atlas\u2011Mobil planı"), ("Atlas-Mobil", ["Atlas-Mobil"]))

    def test_context_scopes_a_lowercase_question_to_the_named_workspace(self):
        for ident, name, folder in (('izm-1', 'İzmir Ofisi', 'izmir'), ('ank-1', 'Ankara Ofisi', 'ankara')):
            (self.vault / 'notes' / folder).mkdir(parents=True)
            workspaces.create_workspace(self.vault, ident, name=name, sources=['notes/' + folder])
            (self.vault / 'notes' / folder / 'k.md').write_text('# Kira\nofisi kira tutarı\n', encoding='utf-8')
        result = self.command('context', 'izmir ofisi kira tutarı')
        self.assertEqual((result['project'], [r['source'] for r in result['records']]), ('izm-1', ['notes/izmir/k.md']))

    def test_legacy_scopes_and_edits_by_an_older_release(self):
        for folder in ('team/sub', 'docs', 'later'):
            (self.vault / folder).mkdir(parents=True)
        folders = {'team/': 'legacy', 'team/sub': 'legacy', 'docs': 'reader'}
        self.scopes.write_text(json.dumps(dict(folders=folders, shared_unscoped=True)), encoding='utf-8')
        old = workspaces.read_workspaces(self.vault)
        self.assertEqual(set(old), {'legacy', 'reader'})
        self.assertEqual((old['legacy']['kind'], old['legacy']['lifecycle']), ('general', 'active'))
        self.assertCountEqual(old['legacy']['sources'], ['team', 'team/sub'])
        with self.assertRaises(ValueError):
            workspaces.create_workspace(self.vault, 'new', sources=['team'])
        self.scopes.unlink()
        workspaces.create_workspace(self.vault, 'one', kind='research', sources=['team'])
        workspaces.connect_source(self.vault, 'one', 'TEAM')
        workspaces.disconnect_source(self.vault, 'one', 'team')
        self.assertEqual(json.loads(self.scopes.read_bytes())['folders'], {})
        workspaces.connect_source(self.vault, 'one', 'team')
        projects.manage(self.vault, 'add', folder='team', project='two')
        with self.assertRaisesRegex(ValueError, 'not connected'):
            workspaces.disconnect_source(self.vault, 'one', 'team')
        self.assertEqual(json.loads(self.scopes.read_bytes())['folders'], {'team': 'two'})
        projects.manage(self.vault, 'add', folder='later', project='one')
        now = workspaces.read_workspaces(self.vault)
        self.assertEqual((now['one']['sources'], now['one']['kind'], now['one']['registered']), (['later'], 'research', True))
        self.assertEqual((now['two']['sources'], now['two']['registered']), (['team'], False))
        projects.manage(self.vault, 'remove', folder='later')
        self.assertEqual(workspaces.read_workspaces(self.vault)['one']['sources'], [])

    def test_invalid_or_newer_registry_and_scopes_are_never_overwritten(self):
        for file, cases in (
            (self.registry, ['{broken', dict(schema_version=2, workspaces={}), dict(schema_version=1, workspaces=[]),
                             dict(schema_version=1, workspaces={'x': {'note_roots': 'notes/x'}})]),
            (self.scopes, [dict(folders=[], shared_unscoped=True), dict(folders={}, shared_unscoped='true'),
                           dict(folders={'../outside': 'one'})]),
        ):
            for data in cases:
                raw = (data if isinstance(data, str) else json.dumps(data)).encode()
                file.write_bytes(raw)
                with self.subTest(data=data), self.assertRaises(ValueError):
                    workspaces.create_workspace(self.vault, 'new')
                self.assertEqual(file.read_bytes(), raw)
                file.unlink()

    def test_reject_bad_parameters_and_duplicates(self):
        for kind in ('career', 'personal'):
            workspaces.create_workspace(self.vault, kind, kind=kind)
        for create in (workspaces.create_workspace, workspaces.plan_workspace):
            for name, kind, error in (('', 'general', 'non-empty'), ('bad name!', 'general', '1-64 characters'),
                                      ('valid', 'invalid', 'kind'), ('career', 'software', 'already exists')):
                with self.subTest(command=create.__name__, name=name, kind=kind), self.assertRaisesRegex(ValueError, error):
                    create(self.vault, name, kind=kind)
        with self.assertRaisesRegex(ValueError, 'source folder not found in vault'):
            workspaces.create_workspace(self.vault, 'missing', sources=['nowhere'])

    def test_create_checks_all_sources_before_registering_any(self):
        self.put("papers/log.md", "# Papers")
        args = ("workspace", "create", "lab", "--source", "drafts", "--source", "papers")
        result = self.command(*args, code=1)
        self.assertIn("drafts", result["message"])
        self.assertFalse(self.registry.exists())
        self.assertFalse(self.scopes.exists())
        self.put("drafts/log.md", "# Drafts")
        self.assertEqual(self.command(*args)["workspace"]["sources"], ["drafts", "papers"])

    def test_single_folder_operations_refuse_repeated_sources_before_editing(self):
        for name in ("papers", "drafts", "letters"):
            self.put(name + "/log.md", "# Log")
        self.command("workspace", "create", "lab", "--source", "papers")
        before = self.scopes.read_bytes()
        for action, last in (("connect", "letters"), ("disconnect", "papers")):
            with self.subTest(action=action):
                result = self.command("workspace", action, "lab", "--source", "drafts", "--source", last, code=1)
                self.assertIn("--source", result["message"])
                self.assertEqual(self.scopes.read_bytes(), before)

    def test_a_source_cannot_silently_target_the_entire_workspace(self):
        self.put("papers/log.md", "# Log")
        self.put("drafts/log.md", "# Draft")
        self.command("workspace", "create", "lab", "--source", "papers")
        for action in ("archive", "unarchive"):
            with self.subTest(action=action):
                if action == "unarchive":
                    self.command("workspace", "archive", "lab")
                original = self.registry.read_bytes(), self.scopes.read_bytes()
                result = self.command("workspace", action, "lab", "--source", "drafts", code=1)
                self.assertIn("--source", result["message"])
                self.assertEqual((self.registry.read_bytes(), self.scopes.read_bytes()), original)

    def test_source_filter_is_not_ignored_by_workspace_views(self):
        self.command("workspace", "create", "lab")
        for args in (("list",), ("inspect", "lab")):
            with self.subTest(args=args):
                result = self.command("workspace", *args, "--source", "papers", code=1)
                self.assertIn("--source", result["message"])

    def test_lifecycle_keeps_user_files_and_rollback_compatible_scopes(self):
        def ws(*args):
            return self.command('workspace', *args)
        def listed(*args):
            response = ws('list', *args)
            self.assertEqual(response['count'], len(response['workspaces']))
            return [item['id'] for item in response['workspaces']]

        self.state.rmdir()
        self.assertEqual(listed(), [])
        self.assertFalse(self.state.exists())
        lab = ws('create', 'lab', '--name', 'Research Lab', '--kind', 'research')['workspace']
        self.assertEqual((lab['name'], lab['kind'], lab['lifecycle'], lab['sources']), ('Research Lab', 'research', 'active', []))
        self.assertFalse(self.scopes.exists())
        self.put('projects/app/Kurallar.md', '# Rules')
        note = self.put('docs/notes.md', '# Important')
        ws('create', 'app', '--kind', 'software', '--source', 'projects/app')
        workspaces.connect_source(self.vault, 'app', 'docs')
        info = ws('inspect', 'app')
        self.assertTrue(info['rules_exist'])
        self.assertCountEqual(info['sources_detail'], [dict(folder=f, exists=True) for f in ('docs', 'projects/app')])
        self.assertEqual(listed(), ['app', 'lab'])
        self.assertEqual(ws('archive', 'app')['status'], 'archived')
        self.assertEqual(listed(), ['lab'])
        self.assertEqual(listed('--all'), ['app', 'lab'])
        self.assertEqual(ws('unarchive', 'app')['status'], 'unarchived')
        self.assertEqual(listed(), ['app', 'lab'])
        with self.assertRaisesRegex(ValueError, 'already assigned'):
            workspaces.connect_source(self.vault, 'lab', 'docs')
        workspaces.disconnect_source(self.vault, 'app', 'docs')
        self.assertEqual(note.read_bytes(), b'# Important')
        self.assertEqual(ws('inspect', 'app')['sources'], ['projects/app'])
        saved = json.loads(self.registry.read_bytes())
        self.assertEqual(saved['schema_version'], 1)
        self.assertEqual(saved['workspaces']['app']['kind'], 'software')
        self.assertNotIn('sources', saved['workspaces']['app'])
        self.assertEqual(set(json.loads(self.scopes.read_bytes())), {'folders', 'shared_unscoped'})
        report = projects.check_project_scopes(self.vault)
        self.assertEqual((report['status'], report['folders']), ('ok', {'projects/app': 'app'}))
        self.assertNotIn('unsupported_keys', report['warnings'])

    def test_duplicate_same_workspace_spellings_are_all_removed_on_disconnect(self):
        (self.vault / 'Projeler/Alpha').mkdir(parents=True)
        workspaces.create_workspace(self.vault, 'ws1')
        self.scopes.write_text(json.dumps({
            'folders': {'Projeler/Alpha': 'ws1', 'projeler/alpha': 'ws1'},
            'shared_unscoped': False,
        }), encoding='utf-8')
        workspaces.disconnect_source(self.vault, 'ws1', 'Projeler/Alpha')
        self.assertEqual(json.loads(self.scopes.read_text(encoding='utf-8'))['folders'], {})
        self.assertEqual(workspaces.read_workspaces(self.vault)['ws1']['sources'], [])

    def test_conflicting_duplicate_folder_spellings_are_blocked(self):
        (self.vault / 'Projeler/Alpha').mkdir(parents=True)
        (self.vault / 'Projeler/Beta').mkdir(parents=True)
        workspaces.create_workspace(self.vault, 'ws1')
        workspaces.create_workspace(self.vault, 'ws2')
        raw = json.dumps({
            'folders': {'Projeler/Alpha': 'ws1', 'projeler/alpha': 'ws2'},
            'shared_unscoped': False,
        }).encode('utf-8')
        self.scopes.write_bytes(raw)
        view = workspaces.read_workspaces(self.vault)
        self.assertEqual(view['ws1']['sources'], [])
        self.assertEqual(view['ws2']['sources'], [])
        with self.assertRaises(ValueError):
            workspaces.disconnect_source(self.vault, 'ws1', 'Projeler/Alpha')
        with self.assertRaises(ValueError):
            workspaces.connect_source(self.vault, 'ws1', 'Projeler/Beta')
        self.assertEqual(self.scopes.read_bytes(), raw)


BAD_ENTRIES = [('/Users/someone/elsewhere', 'beta'), ('./notes/beta', 'beta'), ('notes/../beta', 'beta'),
               ('notes/beta', ['beta']), ('notes/beta', {'id': 'beta'}), ('notes/beta', '')]
DEEP = '[' * 400000 + ']' * 400000


class WorkspaceRegistryInvalidScopeEntryTest(WorkspaceCase):
    """#419. One bad scope must not invalidate, overwrite or hide the others."""
    def setUp(self):
        super().setUp()
        self.put('notes/alpha/plan.md', '# Plan\n\nlaunch checklist for alpha\n')
        for name in ('beta', 'gamma'):
            (self.vault / 'notes' / name).mkdir()

    def write_scopes(self, folder, project, kept=None):
        data = dict(folders=(kept or {'notes/alpha': 'alpha'}) | {folder: project}, shared_unscoped=bool(kept))
        self.scopes.write_text(json.dumps(data, indent=2), encoding='utf-8')

    def test_readers_skip_invalid_entries_and_writers_wait_for_prune(self):
        for folder, project in BAD_ENTRIES:
            with self.subTest(folder=folder, project=project):
                self.write_scopes(folder, project)
                result = self.command('context', 'launch checklist')
                self.assertIsNone(result['project'])
                self.assertIn('notes/alpha/plan.md', [r['source'] for r in result['records']])
                named = self.command('context', 'alpha launch checklist', '--no-sync')
                self.assertEqual(named['project'], 'alpha')
                view, = self.command('workspace', 'list')['workspaces']
                self.assertEqual((view['id'], view['sources']), ('alpha', ['notes/alpha']))
                self.assertEqual(workspaces.inspect_workspace(self.vault, 'alpha')['sources_detail'],
                                 [dict(folder='notes/alpha', exists=True)])

                original = self.scopes.read_bytes()
                attempts = (
                    lambda: workspaces.create_workspace(self.vault, "gamma", sources=["notes/gamma"]),
                    lambda: workspaces.create_workspace(self.vault, "delta"),
                    lambda: workspaces.connect_source(self.vault, "alpha", "notes/gamma"),
                    lambda: workspaces.disconnect_source(self.vault, "alpha", "notes/alpha"),
                    lambda: workspaces.provision_workspace(self.vault, "omega"),
                )
                for attempt in attempts:
                    with self.assertRaises(ValueError) as caught:
                        attempt()
                    self.assertIn(projects.PROJECT_SCOPES_FILE, str(caught.exception))
                    self.assertEqual(self.scopes.read_bytes(), original)
                    self.assertFalse(self.registry.exists())
                self.assertFalse((self.vault / "projects" / "omega").exists())

                kept = {"notes/alpha": "alpha", "notes/Gamma/": " Gamma proje "}
                self.write_scopes(folder, project, kept)
                with self.assertRaisesRegex(ValueError, "project-scope prune"):
                    workspaces.connect_source(self.vault, "alpha", "notes/gamma")
                result = self.command('project-scope', 'prune')
                self.assertEqual(result["pruned"], [folder])
                self.assertEqual(len(result["pruned_invalid"]), 1)
                self.assertIn(repr(folder), result["pruned_invalid"][0])
                saved = json.loads(self.scopes.read_text(encoding="utf-8"))
                # Valid entries stay exactly as written: spelling, padding, order and the other key.
                self.assertEqual(list(saved["folders"].items()), list(kept.items()))
                self.assertIs(saved["shared_unscoped"], True)
                human = human_result(result, "project-scope")
                self.assertIn(repr(folder)[:20], human)
                self.assertIn("geçersiz", human)
                workspaces.connect_source(self.vault, "alpha", "notes/beta")
                self.assertEqual(json.loads(self.scopes.read_text(encoding="utf-8"))["folders"]["notes/beta"], "alpha")
        # A file the reader rejects as a whole is still never rewritten by prune.
        self.scopes.write_text('{"folders": [], "shared_unscoped": false}', encoding="utf-8")
        original = self.scopes.read_bytes()
        self.command('project-scope', 'prune', code=1)
        self.assertEqual(self.scopes.read_bytes(), original)

    def test_deep_nesting_invalidates_the_whole_file(self):
        for file, raw, reason in [(self.registry, DEEP, 'workspace registry'), (self.scopes, DEEP, 'project scopes'),
                                  (self.scopes, '{"folders":{"notes/alpha":"alpha","notes/beta":' + DEEP + '}}', 'project scopes')]:
            file.write_bytes(raw.encode())
            for action in (workspaces.read_workspaces, lambda v: workspaces.create_workspace(v, 'delta')):
                with self.assertRaisesRegex(ValueError, reason):
                    action(self.vault)
            if file == self.registry:
                answer = self.command('context', 'alpha launch checklist', code=1)
                self.assertIn(reason, answer['message'])
                self.assertNotIn('RecursionError', str(answer))
            else:
                self.assertFalse(self.registry.exists())
            self.assertEqual(file.read_bytes(), raw.encode())
            file.unlink()


if __name__ == '__main__':
    unittest.main()
