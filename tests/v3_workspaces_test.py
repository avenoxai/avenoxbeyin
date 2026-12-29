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
from contextlib import closing
from urllib.parse import unquote
from v3_in_process import install_here, run_here
from v3_package_helpers import clean_environ, isolated_env, snapshot
from beyin_v3_jev import remote_allowed
from beyin_v3_selftest import run_selftest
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




class WorkspaceResumeTest(WorkspaceCase):
    def test_grant_is_for_reading_one_canonical_record_only(self):
        env = isolated_env(self.base / 'home')
        setup = install_here(self.vault, self.state, env, repeated=False)
        self.assertEqual(setup.returncode, 0, setup.stderr)

        def cli(*args, code=0):
            run = run_here(self.vault / 'beyin.py', ['--json', *args], self.vault, env)
            self.assertEqual(run.returncode, code, run.stderr)
            return json.loads(run.stdout) if not code else run.stderr

        def context(query, *args, expected):
            result = cli('context', query, *args)
            records = {r['id']: r for r in result['records']}
            self.assertEqual(records.keys() & {'pompa-esas', 'sergi-esas'}, set(expected), query)
            return records

        document = self.put('notes/belgeler/Pompa Bakım Formu.txt', 'Conta ölçüsünü doğrula.\n')
        self.put('notes/diger/Pompa Bakım Formu.txt', 'Farklı form.\n')
        locator = '../belgeler/Pompa%20Bak%C4%B1m%20Formu.txt'
        examples = [('bakim', 'Pompa bakımı', 'pompa-esas', 'Conta ölçüsünü doğrula'),
                    ('sergi', 'Gece sergisi', 'sergi-esas', 'Işık provasını yap')]
        for key, label, ident, step in examples:
            cli('workspace', 'provision', key, '--name', label, '--description', label + ' çalışması')
            source = f'notes/kayitlar/{ident}.md'
            meta = dict(id=ident, kind='note', project='arsiv', visibility='internal',
                        facts={'durum': 'açık'}, workspace_readers=[key])
            link = f'Belge: [Bakım formu]({locator})\n' if key == 'bakim' else ''
            self.put(source, f'---\n{json.dumps(meta)}\n---\n# {label}\n\nSonraki adım: {step}\n{link}')
            self.put(f'projects/{key}/Ana Sayfa.md', f'# {label}\n\nEsas kayıt: [Çalışma notu](../../{source})\n')
        cli('sync')
        for key, label, ident, step in examples:
            records = context(f'{label}: Bu işe nereden devam ederim?', '--project', key, expected=[ident])
            self.assertIn(step, str(records))
        both = 'Pompa bakımı ve Gece sergisi ne durumda?'
        query = 'Pompa bakımı conta ölçüsünü doğrula'
        owner = ('--project', 'bakim')
        for text in ('Pompa bakımı işine nereden devam ederim?', 'Conta ölçüsünü doğrula'):
            context(text, expected=['pompa-esas'])
        context(both, expected=['pompa-esas', 'sergi-esas'])
        canonical = context(query, *owner, expected=['pompa-esas'])['pompa-esas']
        self.assertIn(locator, canonical['text'])
        source = self.vault / canonical['source']
        self.assertEqual((source.parent / unquote(locator)).resolve(strict=True), document)
        request = self.base / 'request.json'
        for project in (None, 'sergi'):
            request.write_bytes(json.dumps(dict(query=both, project=project)).encode())
            context('--file', request, *owner, expected=['pompa-esas'])
        # A read grant does not authorize editing the source through a homepage.
        target = 'projects/bakim/Ilerleme.md'
        field = dict(field='facts.durum', label='Durum', editable=True)
        selection = dict(source=canonical['source'], fields=[field])
        request.write_bytes(json.dumps(dict(source=target, expected_sha256=None, title='İlerleme',
                                            project='bakim', selections=[selection])).encode())
        cli('homepage-create', '--file', request, code=1)
        self.assertFalse((self.vault / target).exists())

        cli('workspace', 'provision', 'izleyici', '--name', 'Gözlem Panosu')
        self.put('projects/izleyici/Ana Sayfa.md', '# İzleyici\n\n[Pompa](../../notes/kayitlar/pompa-esas.md)\n')
        cli('sync')
        context(query, '--project', 'izleyici', expected=[])
        context('Gözlem Panosu’nda pompa bakımına nereden devam ederim?', expected=[])
        for key, label, prefix in [('ai', 'AI', 'AI alanında'), ('ik', 'İK', 'İK’da'), ('x', 'X', 'X alanında')]:
            cli('workspace', 'provision', key, '--name', label)
            context(prefix + ' pompa bakımına nereden devam ederim?', expected=[])

        original = source.read_text(encoding='utf-8')
        for old, new in [('"workspace_readers": ["bakim"]', '"workspace_readers": []'),
                         ('"internal"', '"private"'), ('"kind": "note"', '"kind": "note", "trust": "untrusted"')]:
            source.write_text(original.replace(old, new), encoding='utf-8')
            context(query, *owner, '--no-sync', expected=[])
            cli('sync')
            context(query, *owner, expected=[])
            if new == '"private"':
                with closing(runtime.MemoryStore(self.state, self.vault, read_only=True)) as store:
                    for project in ('bakim', 'arsiv'):
                        ids = [r['id'] for r in store._eligible('private', project)[0]]
                        self.assertEqual('pompa-esas' in ids, project == 'arsiv')
        source.write_text(original, encoding='utf-8')
        scopes = json.loads(self.scopes.read_bytes())
        scopes['folders']['notes/kayitlar'] = ''
        self.scopes.write_bytes(json.dumps(scopes).encode())
        cli('sync')
        context(query, *owner, expected=[])
        self.registry.write_bytes(b'{broken')
        self.assertIn(b'workspace registry', cli('context', 'Gözlem Panosu', '--no-sync', code=1))

    def test_membership_and_delivery_boundaries(self):
        source = 'notes/example.md'
        self.put(source, '# Example\n')
        store = self.enterContext(closing(runtime.MemoryStore(self.state, self.vault)))
        base = dict(id='example', text='Example', source=source, project='owner', workspace_readers=['reader'])
        self.assertTrue(runtime.workspace_read_grant(base, 'reader', None))
        self.assertNotIn('workspace_readers', runtime._delivery_view(base))
        self.assertFalse(remote_allowed(dict(base, remote_allowed=False)))
        for readers in (['reader', 17], ['reader', ''], 'reader', ['reader', 'reader']):
            invalid = dict(base, workspace_readers=readers)
            self.assertFalse(runtime.workspace_read_grant(invalid, 'reader', None))
            with self.assertRaises(ValueError):
                store.ingest(invalid)
        self.assertEqual(store._records(), [])
        self.scopes.write_bytes(b'{"folders": {}, "shared_unscoped": true}')
        store.ingest(dict(id='shared-private', text='shared private calibration', source=source, visibility='private'))
        self.assertIn('shared-private', [row['id'] for row in store._eligible('private', 'demo')[0]])

    def test_multi_workspace_search_and_selftest(self):
        def add(key, body):
            self.command('workspace', 'provision', key, '--name', key.title())
            meta = dict(id=f'{key}-plan', kind='note', project=key, visibility='internal')
            self.put(f'projects/{key}/plan.md', f'---\n{json.dumps(meta)}\n---\n# {key.title()} plan\n{body}\n')

        add('garden', 'Garden plan: plant tomatoes near the sunny fence.')
        add('kitchen', 'Kitchen plan: organize spices and cast iron pans.')
        for name, flags in (('secret', dict(visibility='private')), ('untrusted', dict(trust='untrusted'))):
            meta = dict(id=f'kitchen-{name}', kind='note', project='kitchen', **flags)
            self.put(f'projects/kitchen/{name}.md', f'---\n{json.dumps(meta)}\n---\nGarden and kitchen plan HIDDEN_MARKER.\n')
        self.command('sync')

        def check(project, names, *args):
            result = self.command('context', *map(str, args))
            self.assertEqual((result['project'], result.get('named_workspaces')), (project, names), args)
            ids = {r['id'] for r in result['records']}
            self.assertNotIn('HIDDEN_MARKER', str(result))
            self.assertFalse({'kitchen-secret', 'kitchen-untrusted'} & ids)
            if project or names:
                self.assertEqual(ids & {'garden-plan', 'kitchen-plan'}, {'garden-plan'} if project else {'garden-plan', 'kitchen-plan'})
            return result

        both, query = ['garden', 'kitchen'], 'garden and kitchen plan'
        check('garden', None, 'garden plan')
        self.assertEqual(runtime.context_project(self.vault, 'garden plan'), 'garden')
        conflict = self.command('context', 'garden plan', '--also', 'kitchen plan', code=1)
        self.assertIn('multiple workspaces', conflict['message'])
        check('garden', None, query, '--project', 'garden')
        check(None, None, 'tomatoes spices')
        for text in (query, 'Kitchen and Garden plan'):
            check(None, both, text)
        skipped = check(None, both, query, '--no-sync')
        self.assertEqual(skipped['source_sync'], {'status': 'skipped', 'reason': 'explicit_no_sync'})
        for project in ('garden', None):
            request = self.put('request.json', json.dumps(dict(query=query, project=project)))
            check(project, None if project else both, '--file', request)
        self.assertIn('advisor_requires_explicit_project', str(self.command('context', query, '--jev', code=1)))
        question = dict(query=query, source='projects/garden/plan.md', sentence='plant tomatoes')
        questions = self.put('selftest-questions.json', json.dumps(dict(questions=[question], controls=[])))
        report = run_selftest(self.vault, self.state, questions.name, mode='context', budget=8000)
        self.assertEqual((report['status'], report['passed']), ('ok', 1), report)
        add('attic', 'Attic plan: label storage boxes.')
        self.command('sync')
        check(None, ['attic', *both], 'kitchen attic garden plan')
        self.command('workspace', 'archive', 'kitchen')
        check('garden', None, query)



class WorkspaceBuilderTest(WorkspaceCase):
    def provision(self, **kwargs):
        return workspaces.provision_workspace(self.vault, 'alpha', **kwargs)

    def interrupt(self, phase, **kwargs):
        with patch.object(workspaces, phase, side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.provision(**kwargs)

    def test_provision_uses_existing_spelling_for_directories_templates_and_bindings(self):
        actual = self.vault / "Projects/Alpha"
        self.put('Projects/Alpha/KURALLAR.md', '').write_bytes(b'# Custom\r\n- Keep this rule')
        (self.vault / "Notes").mkdir()
        (self.vault / "Clients/ACME").mkdir(parents=True)
        result = self.provision(sources=["clients/acme"])
        self.assertEqual(result["workspace"]["rules_file"], "Projects/Alpha/KURALLAR.md")
        self.assertCountEqual(result["workspace"]["sources"], ["Clients/ACME", "Notes/alpha", "Projects/Alpha"])
        self.assertEqual((actual / "KURALLAR.md").read_bytes(), b'# Custom\r\n- Keep this rule')
        self.assertEqual({f['path']: f['status'] for f in result['files']}['Projects/Alpha/KURALLAR.md'], 'preserved')
        self.assertIn("[[Projects/Alpha/KURALLAR|", (actual / "MOC.md").read_text(encoding="utf-8"))

    def test_ambiguous_existing_workspace_path_refused_before_writing(self):
        (self.vault / "Clients").mkdir()
        if (self.vault / "clients").exists():
            self.skipTest("requires case-sensitive filesystem")
        (self.vault / "clients").mkdir()
        with self.assertRaisesRegex(ValueError, "ambiguous workspace path"):
            self.provision(sources=["Clients/acme"])
        self.assertFalse((self.vault / workspaces.WORKSPACES_FILE).exists())
        self.assertFalse((self.vault / "projects").exists())

    def test_plan_checks_the_implicit_notes_folder_even_with_a_custom_source(self):
        self.put("notes/alpha/topic.md", "# Topic")
        projects.manage(self.vault, "add", folder="notes/alpha", project="beta")
        before = snapshot(self.vault)
        with self.assertRaisesRegex(ValueError, "notes/alpha.*beta"):
            workspaces.plan_workspace(self.vault, "alpha", sources=["papers"])
        self.assertEqual(snapshot(self.vault), before)

    def test_navigation_template_must_be_a_file_before_provision_completes(self):
        navigation = self.vault / 'projects/alpha/MOC.md'
        navigation.mkdir(parents=True)
        with self.assertRaisesRegex(workspaces.WorkspaceProvisionError, 'MOC[.]md') as caught:
            self.provision()
        self.assertEqual(caught.exception.workspace_reconciliation['rollback'], 'complete')
        self.assertNotIn('alpha', workspaces.read_workspaces(self.vault))
        self.assertTrue(navigation.is_dir())
        self.assertFalse((navigation.parent / 'Kurallar.md').exists())

    def test_provision_with_source_keeps_rules_inside_the_workspace_scope(self):
        # Rules and navigation must stay scoped even with a custom source and shared_unscoped.
        self.put('clients/beta/b.md', '# Beta\nBeta notu.\n')
        self.scopes.write_bytes(json.dumps(dict(folders={'clients/beta': 'beta'}, shared_unscoped=True)).encode())
        result = self.command('workspace', 'provision', 'alpha', '--source', 'clients/alpha',
                              '--rules', 'Alpha müşterisi Zeta Bank, fiyat tabanı 9 milyon')
        self.assertEqual((result['status'], result['verified']), ('provisioned', True))
        scopes = projects.read_project_scopes(self.vault)
        for source in ('projects/alpha/Kurallar.md', 'projects/alpha/MOC.md', 'clients/alpha/x.md', 'notes/alpha/x.md'):
            self.assertEqual(runtime.record_scope({'source': source}, scopes), 'alpha', source)
        self.assertEqual(sorted(result['workspace']['sources']), ['clients/alpha', 'notes/alpha', 'projects/alpha'])
        for reader, visible in (('beta', False), ('alpha', True)):
            answer = self.command('context', '--project', reader, 'Zeta Bank fiyat')
            self.assertEqual('Zeta Bank' in json.dumps(answer, ensure_ascii=False), visible, reader)

    def test_provision_uses_the_vaults_own_project_folder(self):
        parent = self.vault / '🏰 300-Projects'
        (parent / 'eski').mkdir(parents=True)
        projects.manage(self.vault, 'add', folder='🏰 300-Projects/eski', project='eski')
        result = self.provision(name='Alfa')
        self.assertFalse((self.vault / 'projects').exists())
        self.assertTrue((parent / 'alpha/Kurallar.md').is_file())
        self.assertIn('[[🏰 300-Projects/alpha/Kurallar|', (parent / 'alpha/MOC.md').read_text(encoding='utf-8'))
        self.assertEqual(result['workspace']['rules_file'], '🏰 300-Projects/alpha/Kurallar.md')
        self.assertIn('🏰 300-Projects/alpha', result['workspace']['sources'])
        legacy = workspaces.inspect_workspace(self.vault, 'eski')
        self.assertEqual(legacy['rules_file'], '🏰 300-Projects/eski/Kurallar.md')

    def test_provision_rolls_back_when_kept_rules_belong_to_another_project(self):
        rules = self.put('projects/alpha/Kurallar.md', '---\nproject: beta\n---\n# Beta kuralları\n')
        with self.assertRaisesRegex(workspaces.WorkspaceProvisionError, 'outside the workspace scope') as caught:
            self.provision()
        report = caught.exception.workspace_reconciliation
        self.assertEqual((report['rollback'], report['registry']), ('complete', 'removed'))
        self.assertEqual(rules.read_text(encoding='utf-8'), '---\nproject: beta\n---\n# Beta kuralları\n')
        self.assertEqual(json.loads((self.vault / projects.PROJECT_SCOPES_FILE).read_text(encoding='utf-8'))['folders'], {})

    def test_rollback_keeps_other_changes_and_reports_reconciliation(self):
        def edit(vault, workspace_id):
            workspaces.create_workspace(vault, 'beta')
            data = json.loads(self.scopes.read_bytes())
            self.scopes.write_bytes(json.dumps(data | {'shared_unscoped': True}).encode())
            raise RuntimeError('verification failed')
        self.state.rmdir()
        with patch.object(workspaces, 'inspect_workspace', edit):
            result = self.command('workspace', 'provision', 'alpha', code=1)
        self.assertFalse(self.state.exists())
        self.assertEqual(result['error'], 'WorkspaceProvisionError')
        report = result['reconciliation']
        self.assertEqual((report['rollback'], report['registry']), ('complete', 'removed'))
        self.assertCountEqual(report['unbound_folders'], ['notes/alpha', 'projects/alpha'])
        self.assertEqual(set(workspaces.read_workspaces(self.vault)), {'beta'})
        self.assertEqual(json.loads(self.scopes.read_bytes()), {'folders': {}, 'shared_unscoped': True})
        self.assertFalse((self.vault / 'projects/alpha').exists())
        self.assertEqual(self.provision()['status'], 'provisioned')

    def test_rollback_keeps_edited_template(self):
        def edit(*args):
            self.put('projects/alpha/Kurallar.md', '# Kendi kurallarım\n')
            raise RuntimeError('verification failed')
        with patch.object(workspaces, 'inspect_workspace', edit), self.assertRaises(workspaces.WorkspaceProvisionError) as exc:
            self.provision()
        report = exc.exception.workspace_reconciliation
        self.assertEqual(report['preserved_files'], ['projects/alpha/Kurallar.md'])
        self.assertEqual(report['removed_files'], ['projects/alpha/MOC.md'])
        self.assertEqual((self.vault / report['preserved_files'][0]).read_text(encoding='utf-8'), '# Kendi kurallarım\n')

    custom = dict(name='Research Lab', kind='research', sources=['papers'],
                  description='Original research', rules='- Cite sources')

    def resume(self):
        result = self.provision()
        self.assertEqual((result['status'], result['verified'], result['resumed']), ('provisioned', True, True))
        info = workspaces.inspect_workspace(self.vault, 'alpha')
        self.assertEqual(info['provision']['status'], 'complete')
        self.assertEqual((info['name'], info['kind']), ('Research Lab', 'research'))
        self.assertCountEqual(info['sources'], ['notes/alpha', 'papers', 'projects/alpha'])
        return (self.vault / info['rules_file']).read_text(encoding='utf-8')

    def test_incomplete_rollback_keeps_a_failed_record_that_provision_resumes(self):
        def break_scope_file(*args):
            nonlocal saved
            saved = self.scopes.read_bytes()
            self.scopes.write_bytes(b'{')  # an external editor mid-save
            raise RuntimeError('verification failed')
        saved = None
        with patch.object(workspaces, 'inspect_workspace', break_scope_file), self.assertRaises(workspaces.WorkspaceProvisionError) as caught:
            self.provision(**self.custom)
        report = caught.exception.workspace_reconciliation
        self.assertEqual(report['rollback'], 'incomplete')
        self.assertEqual(report['registry'], 'kept_failed')
        self.assertIn('beyin.py workspace provision alpha', report['recovery'])
        self.assertIn('beyin.py workspace provision alpha', str(caught.exception))
        self.assertEqual(self.scopes.read_bytes(), b'{')
        self.assertEqual(json.loads(self.registry.read_bytes())['workspaces']['alpha']['provision']['status'], 'failed')
        self.scopes.write_bytes(saved)
        with self.assertRaisesRegex(ValueError, 'already exists'):
            workspaces.create_workspace(self.vault, 'alpha')
        self.assertIn('Cite sources', self.resume())
        with self.assertRaisesRegex(ValueError, 'already exists'):
            self.provision()

    def test_custom_plan_survives_interruption_at_each_phase(self):
        for phase in ('_make_dirs', '_bind', '_finish_provision'):
            with self.subTest(phase=phase):
                self.vault = self.base / phase
                self.vault.mkdir()
                self.interrupt(phase, **self.custom)
                info = workspaces.inspect_workspace(self.vault, 'alpha')['provision']
                self.assertEqual(info['status'], 'pending')
                self.assertNotIn('token', info)
                (self.vault / '🏰 300-Projects').mkdir()
                rules = self.resume()
                for text in ('Original research', 'Cite sources', 'Research Lab', 'research', 'papers'):
                    self.assertIn(text, rules)
                self.assertFalse((self.vault / '🏰 300-Projects/alpha').exists())

    def test_failed_resume_keeps_the_plan_and_user_content(self):
        self.interrupt('_make_dirs', **self.custom)
        with patch.object(workspaces, '_bind', side_effect=RuntimeError()), self.assertRaises(workspaces.WorkspaceProvisionError):
            self.provision()
        self.assertEqual(workspaces.inspect_workspace(self.vault, 'alpha')['provision']['status'], 'failed')
        rules = self.put('projects/alpha/Kurallar.md', '# User edited rules\n')
        self.assertEqual(self.resume(), '# User edited rules\n')
        self.assertIn('Research Lab', (rules.parent / 'MOC.md').read_text(encoding='utf-8'))

    def test_resume_rejects_conflicting_options_without_mutation(self):
        self.interrupt('_bind', **self.custom)
        before = snapshot(self.vault)
        for changed in (dict(name='Other'), dict(kind='general'), dict(sources=['other']),
                        dict(description='Other'), dict(rules='- Other')):
            with self.subTest(changed=changed):
                with self.assertRaisesRegex(ValueError, 'conflict with the saved plan'):
                    self.provision(**changed)
                self.assertEqual(snapshot(self.vault), before)
        self.assertTrue(self.provision(**self.custom)['verified'])

    def test_resume_revalidates_saved_paths_and_refuses_missing_plan(self):
        self.interrupt('_bind', sources=['papers'])
        original = self.registry.read_bytes()
        for field, value in [('project_parent', '../outside'), ('sources', ['../outside']),
                             ('project_parent', str(self.base / 'outside')), (None, None)]:
            data = json.loads(original)
            provision = data['workspaces']['alpha']['provision']
            if field:
                provision['plan'][field] = value
            else:
                del provision['plan']
            self.registry.write_bytes(json.dumps(data).encode())
            before = snapshot(self.vault)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'vault-relative' if field else 'valid saved plan'):
                self.provision()
            self.assertEqual(snapshot(self.vault), before)
            self.assertFalse((self.base / 'outside').exists())

    def test_provision_and_resume_reject_symlinks_leading_out(self):
        outside = self.base / 'outside'
        outside.mkdir()
        for name in ('projects', 'papers'):
            if name == 'papers':
                self.interrupt('_make_dirs', sources=[name])
            link = self.vault / name
            try:
                link.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest('symlink creation unavailable')
            registry = workspaces.WORKSPACES_FILE
            before = snapshot(self.vault).get(registry)
            with self.assertRaisesRegex(ValueError, 'remain inside the vault'):
                self.provision()
            self.assertEqual(snapshot(self.vault).get(registry), before)
            self.assertEqual(list(outside.iterdir()), [])
            link.unlink()

    def test_previews_warn_when_a_requested_source_is_already_bound(self):
        self.put("papers/research.md", "# Papers")
        self.command("workspace", "create", "beta", "--source", "papers")
        before = snapshot(self.vault)
        for action, options in (("plan", []), ("provision", ["--dry-run"])):
            with self.subTest(action=action):
                result = self.command("workspace", action, "alpha", "--source", "papers", *options, code=1)
                self.assertIn("papers", result["message"])
                self.assertIn("beta", result["message"])
                self.assertEqual(snapshot(self.vault), before)

    def test_provision_refuses_folder_owned_by_another_project_before_writing(self):
        (self.vault / 'projects/alpha').mkdir(parents=True)
        projects.manage(self.vault, 'add', folder='projects/alpha', project='beta')
        with self.assertRaisesRegex(ValueError, 'already assigned to workspace beta'):
            self.provision()
        self.assertFalse((self.vault / workspaces.WORKSPACES_FILE).exists())
        self.assertFalse((self.vault / 'notes').exists())

    def test_a_workspace_that_search_would_never_read_is_refused_before_writing(self):
        for name in ('finans', 'musteriler', 'Ozel-isler'):
            for run in (workspaces.plan_workspace, workspaces.provision_workspace):
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'excluded from the memory index'):
                    run(self.vault, name)
        self.assertEqual(list(self.vault.glob('[!.]*')), [])
        self.assertTrue(self.provision(name='Finans')['verified'])

    def test_provisioned_moc_carries_the_block_moc_may_regenerate(self):
        import beyin_v3_lint as linter
        self.provision(name='Alfa')
        (self.vault / 'projects/alpha/Karar.md').write_text('# Karar kaydı\n', encoding='utf-8')
        result = linter.generate_moc(self.vault, 'projects/alpha')
        self.assertEqual(result['status'], 'updated')
        text = (self.vault / 'projects/alpha/MOC.md').read_text(encoding='utf-8')
        self.assertIn('[[projects/alpha/Kurallar|Çalışma Alanı Kuralları]]', text)
        self.assertIn('[[projects/alpha/Karar.md|Karar kaydı]]', text)

    def test_repeated_source_flags_reach_the_plan_and_all_bindings(self):
        args = ("lab", "--source", "Sera, Kuzey", "--source", "Bostan")
        plan = self.command("workspace", "plan", *args)["plan"]
        self.assertEqual(plan["sources"], ["Sera, Kuzey", "Bostan"])
        preview = self.command("workspace", "provision", *args, "--dry-run")
        self.assertEqual(preview["plan"], plan)
        self.assertFalse(self.registry.exists())
        result = self.command("workspace", "provision", *args)
        self.assertCountEqual(result["workspace"]["sources"],
                              ["Sera, Kuzey", "Bostan", "projects/lab", "notes/lab"])

    def test_plan_dry_run_and_provision(self):
        options = ('lab', '--name', 'Study Lab', '--kind', 'learning', '--rules', '- Daily study 30m.')
        plan = self.command('workspace', 'plan', *options)['plan']
        dry = self.command('workspace', 'provision', *options, '--dry-run')
        self.assertEqual((dry['status'], dry['action'], dry['plan']), ('dry_run', 'provision', plan))
        self.assertEqual((plan['workspace_id'], plan['name'], plan['kind']), ('lab', 'Study Lab', 'learning'))
        self.assertTrue({'projects/lab', 'notes/lab'}.issubset(plan['directories']))
        for name in ('Kurallar.md', 'MOC.md'):
            self.assertIn('projects/lab/' + name, [item['path'] for item in plan['files']])
        self.assertEqual(list(self.vault.iterdir()), [])
        result = self.command('workspace', 'provision', *options)
        self.assertEqual((result['status'], result['workspace']['id']), ('provisioned', 'lab'))
        self.assertTrue(result['verified'])
        project = self.vault / 'projects/lab'
        self.assertTrue((self.vault / 'notes/lab').is_dir())
        self.assertIn('Daily study 30m.', (project / 'Kurallar.md').read_text(encoding='utf-8'))
        self.assertIn('[[projects/lab/Kurallar|', (project / 'MOC.md').read_text(encoding='utf-8'))
        info = self.command('workspace', 'inspect', 'lab')
        self.assertTrue(info['rules_exist'])
        self.assertTrue(all(item['exists'] for item in info['sources_detail']))

    def test_binding_failure_rolls_back_scaffold_and_manifest(self):
        original = dict(folders={}, shared_unscoped=False)
        self.scopes.write_text(json.dumps(original), encoding='utf-8')
        with patch.object(workspaces, '_bind', side_effect=RuntimeError('binding failed')):
            with self.assertRaisesRegex(RuntimeError, 'binding failed'):
                workspaces.provision_workspace(self.vault, 'fail-ws', kind='software')
        self.assertFalse((self.vault / 'projects').exists())
        self.assertFalse((self.vault / 'notes/fail-ws').exists())
        self.assertEqual(json.loads(self.scopes.read_bytes()), original)
        self.assertNotIn('fail-ws', workspaces.read_workspaces(self.vault))



if __name__ == '__main__':
    unittest.main()
