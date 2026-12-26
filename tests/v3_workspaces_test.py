"""Workspaces: the registry, the conversational builder, and context that names one or more of them."""
from collections import namedtuple
from contextlib import redirect_stderr
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, install, isolated_env, run_python

sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
import beyin_v3 as runtime
import beyin_v3_jev as jev
import beyin_v3_lint as linter
import beyin_v3_projects as projects
import beyin_v3_selftest as selftest
import beyin_v3_workspaces as workspaces

SPEC = importlib.util.spec_from_file_location("beyin_cli", ROOT / "scripts/beyin_v3.py")
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)
OBSIDIAN = ROOT / 'docs/v3/examples/obsidian'


class WorkspaceCase(unittest.TestCase):
    """An empty vault and state. Commands run in this process."""

    def setUp(self):
        temporary = ScratchDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault, self.state = self.root / "vault", self.root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self.env = isolated_env(self.root / 'home')
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.enterContext(redirect_stderr(io.StringIO()))  # missing scope folders are warned about
        self.scope_file = self.vault / projects.PROJECT_SCOPES_FILE
        self.registry_file = self.vault / workspaces.WORKSPACES_FILE

    def run_cli(self, *args):
        result, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), '--json', *args],
                                return_result=True)
        return json.loads(json.dumps(result)), code

    def cli(self, *args):
        result, code = self.run_cli(*args)
        self.assertEqual(code, 0, result)
        return result

    def folder(self, name):
        (self.vault / name).mkdir(parents=True)

    def scopes(self):
        return json.loads(self.scope_file.read_text(encoding='utf-8'))

    def registry(self):
        return json.loads(self.registry_file.read_text(encoding='utf-8'))


class RegistryTest(WorkspaceCase):
    def test_source_aliases_cannot_duplicate_or_steal_legacy_scope(self):
        self.folder('team')
        self.scope_file.write_text(json.dumps({'folders': {'team/': 'legacy'}}), encoding='utf-8')
        with self.assertRaises(ValueError):
            workspaces.create_workspace(self.vault, 'new', sources=['team'])
        self.scope_file.unlink()
        workspaces.create_workspace(self.vault, 'one', sources=['team'])
        workspaces.connect_source(self.vault, 'one', 'TEAM')
        workspaces.disconnect_source(self.vault, 'one', 'team')
        self.assertEqual(self.scopes()['folders'], {})
        self.assertEqual(workspaces.read_workspaces(self.vault)['one']['sources'], [])

    def test_concurrent_creates_preserve_both_workspaces(self):
        original_save = workspaces._save_registry
        first_entered = threading.Event()
        errors = []

        def delayed_save(vault, data):
            if 'one' in data.get('workspaces', {}) and 'two' not in data.get('workspaces', {}):
                first_entered.set()
                time.sleep(0.15)
            original_save(vault, data)

        def create(name):
            try:
                workspaces.create_workspace(self.vault, name)
            except Exception as exc:
                errors.append(exc)

        with patch.object(workspaces, '_save_registry', delayed_save):
            first = threading.Thread(target=create, args=('one',))
            second = threading.Thread(target=create, args=('two',))
            first.start()
            self.assertTrue(first_entered.wait(2))
            second.start()
            # Longer than the vault lock's own 15 second wait: a slow disk must not leave the
            # assertions reading a registry the writers have not finished yet.
            for thread in (first, second):
                thread.join(30)
                self.assertFalse(thread.is_alive(), 'a writer is still running')
        self.assertFalse(errors)
        self.assertEqual({item['id'] for item in workspaces.list_workspaces(self.vault)}, {'one', 'two'})

    def test_query_names_a_workspace_by_its_turkish_letters(self):
        for ident, name in (('izm-1', 'İzmir Ofisi'), ('isik', 'Işık'), ('ank-1', 'Ankara Ofisi'), ('hr', 'İK'),
                            ('tip-fak', 'Tıp'), ('snr', 'Sınır'), ('w-3', 'kir'), ('w-4', 'kır')):
            workspaces.create_workspace(self.vault, ident, name=name)
        for query, expected in (
                # casefold() keeps İ as i + U+0307 and ı apart from i; a Turkish keyboard writes both.
                ('İzmir Ofisi kira', ['izm-1']), ('izmir ofisi kira', ['izm-1']), ('İZMİR OFİSİ kira', ['izm-1']),
                ('IZMIR OFISI kira', ['izm-1']), ('I\u0307zmir Ofisi kira', ['izm-1']),
                ('Işık planı', ['isik']), ('ışık planı', ['isik']), ('IŞIK planı', ['isik']),
                ('İK’da izin', ['hr']), ('ik izin', ['hr']), ('IK izin', ['hr']),
                ('izmir ofisi ve ankara ofisi', ['ank-1', 'izm-1']),
                ('izmir ofisinde kira', []), ('ışıklar', []), ('ikinci ofis', []),
                # "tip" (type) and "sinir" (nerve) are words of their own, not the workspaces "Tıp" and "Sınır".
                ('bu tip hatası', []), ('sinir bozucu hata', []), ('tıp sınavı', ['tip-fak']),
                ('TIP sınavı', ['tip-fak']), ('SINIR planı', ['snr']),
                # A name written exactly is not mixed with its dotless twin.
                ('kir planı', ['w-3']), ('kır planı', ['w-4']), ('kır ve kir', ['w-3', 'w-4'])):
            with self.subTest(query=query):
                self.assertEqual(workspaces.matching_workspace_ids(self.vault, query), expected)

    def test_disconnect_preserves_reassigned_folder_owner(self):
        self.folder('team')
        workspaces.create_workspace(self.vault, 'one', sources=['team'])
        projects.manage(self.vault, 'add', folder='team', project='two')
        # The folder now belongs to two; one has nothing to disconnect.
        with self.assertRaisesRegex(ValueError, 'not connected'):
            workspaces.disconnect_source(self.vault, 'one', 'team')
        self.assertEqual(self.scopes()['folders'], {'team': 'two'})
        self.assertEqual(workspaces.read_workspaces(self.vault)['one']['sources'], [])

    def test_scope_file_keeps_the_format_older_releases_read(self):
        # An update rollback restores a reader that accepts only folders and shared_unscoped.
        for folder in ('team', 'docs', 'extra'):
            self.folder(folder)
        workspaces.create_workspace(self.vault, 'one', name='One', kind='software', sources=['team'])
        workspaces.connect_source(self.vault, 'one', 'docs')
        workspaces.archive_workspace(self.vault, 'one')
        workspaces.unarchive_workspace(self.vault, 'one')
        workspaces.create_workspace(self.vault, 'two', sources=['extra'])
        expected = {'team': 'one', 'docs': 'one', 'extra': 'two'}
        self.assertEqual(set(self.scopes()), {'folders', 'shared_unscoped'})
        self.assertEqual(self.scopes()['folders'], expected)
        self.assertEqual(dict(projects.read_project_scopes(self.vault)['folders']), expected)
        report = projects.check_project_scopes(self.vault)
        self.assertEqual((report['status'], report['folders']), ('ok', expected))
        self.assertNotIn('unsupported_keys', report['warnings'])
        registry = self.registry()
        self.assertEqual(registry['schema_version'], workspaces.REGISTRY_SCHEMA_VERSION)
        self.assertEqual(registry['workspaces']['one']['kind'], 'software')
        self.assertNotIn('sources', registry['workspaces']['one'])

    def test_sources_follow_scope_edits_made_without_the_registry(self):
        # project-scope add/remove (or an older release after rollback) only edits folders.
        for folder in ('team', 'later'):
            self.folder(folder)
        workspaces.create_workspace(self.vault, 'one', kind='research', sources=['team'])
        projects.manage(self.vault, 'remove', folder='team')
        projects.manage(self.vault, 'add', folder='later', project='one')
        view = workspaces.read_workspaces(self.vault)['one']
        self.assertEqual((view['sources'], view['kind'], view['registered']), (['later'], 'research', True))
        projects.manage(self.vault, 'add', folder='team', project='fresh')
        fresh = workspaces.read_workspaces(self.vault)['fresh']
        self.assertEqual((fresh['sources'], fresh['registered']), (['team'], False))

    def test_invalid_or_newer_files_are_rejected_without_rewriting_bytes(self):
        for path, contents in (
                (self.registry_file, (json.dumps({'schema_version': 2, 'workspaces': {}}), '{broken',
                                      json.dumps({'schema_version': 1, 'workspaces': []}),
                                      json.dumps({'schema_version': 1,
                                                  'workspaces': {'x': {'note_roots': 'notes/x'}}}))),
                (self.scope_file, (json.dumps({'folders': [], 'shared_unscoped': True}),
                                   json.dumps({'folders': {}, 'shared_unscoped': 'true'}),
                                   json.dumps({'folders': {'../outside': 'one'}})))):
            for raw in contents:
                with self.subTest(path=path.name, raw=raw):
                    path.write_bytes(raw.encode())
                    with self.assertRaises(ValueError):
                        workspaces.create_workspace(self.vault, 'new')
                    self.assertEqual(path.read_bytes(), raw.encode())
            path.unlink()

    def test_workspaces_are_read_from_legacy_folders(self):
        self.assertEqual(workspaces.read_workspaces(self.vault), {})
        self.scope_file.write_text(json.dumps({"folders": {
            "projects/core-engine": "core-engine", "projects/core-engine/sub": "core-engine",
            "learning/rust": "rust-study"}, "shared_unscoped": True}), encoding="utf-8")
        found = workspaces.read_workspaces(self.vault)
        self.assertEqual(found["core-engine"]["kind"], "general")
        self.assertEqual(found["core-engine"]["lifecycle"], "active")
        self.assertEqual(found["core-engine"]["sources"], ["projects/core-engine", "projects/core-engine/sub"])
        self.assertEqual(found["rust-study"]["sources"], ["learning/rust"])

    def test_create_stores_metadata_in_the_registry_only(self):
        created = workspaces.create_workspace(self.vault, "ai-lab", name="AI Research Lab", kind="research")
        self.assertEqual({key: created[key] for key in ("id", "name", "kind", "lifecycle", "sources")},
                         dict(id="ai-lab", name="AI Research Lab", kind="research", lifecycle="active", sources=[]))
        # A workspace without sources never touches the scope file.
        self.assertFalse(self.scope_file.exists())
        self.assertEqual(self.registry()["schema_version"], 1)
        self.assertIn("ai-lab", self.registry()["workspaces"])

    def test_create_and_connect_refuse_invalid_taken_or_missing_values(self):
        self.folder("shared_folder")
        workspaces.create_workspace(self.vault, "ws-one", kind="software", sources=["shared_folder"])
        workspaces.create_workspace(self.vault, "ws-two", kind="research")
        for ident, options, reason in (
                ("invalid name with spaces!", {}, "workspace ID must be 1-64 characters"),
                ("test-ws", dict(kind="nonexistent_kind"), "invalid workspace kind"),
                ("ws-one", dict(kind="software"), "workspace already exists"),
                ("bad-ws", dict(sources=["nonexistent/dir"]), "source folder not found in vault")):
            with self.subTest(ident=ident), self.assertRaisesRegex(ValueError, reason):
                workspaces.create_workspace(self.vault, ident, **options)
        with self.assertRaisesRegex(ValueError, "already assigned to workspace ws-one"):
            workspaces.connect_source(self.vault, "ws-two", "shared_folder")

    def test_disconnect_never_deletes_files(self):
        self.folder("projects/app")
        self.folder("projects/docs")
        workspaces.create_workspace(self.vault, "app-ws", kind="software")
        workspaces.connect_source(self.vault, "app-ws", "projects/app")
        workspaces.connect_source(self.vault, "app-ws", "projects/docs")
        self.assertEqual(workspaces.inspect_workspace(self.vault, "app-ws")["sources_detail"],
                         [{"folder": "projects/app", "exists": True}, {"folder": "projects/docs", "exists": True}])
        note = self.vault / "projects/docs/notes.md"
        note.write_text("# Important Notes", encoding="utf-8")
        workspaces.disconnect_source(self.vault, "app-ws", "projects/docs")
        self.assertEqual(note.read_text(encoding="utf-8"), "# Important Notes")
        self.assertEqual(workspaces.read_workspaces(self.vault)["app-ws"]["sources"], ["projects/app"])
        self.assertNotIn("projects/docs", self.scopes()["folders"])

    def test_inspect_finds_the_rules_in_a_source_folder(self):
        self.folder("projects/omega")
        (self.vault / "projects/omega/Kurallar.md").write_text("# Project Rules\n- Rule 1", encoding="utf-8")
        workspaces.create_workspace(self.vault, "omega", kind="software", sources=["projects/omega"])
        self.assertTrue(workspaces.inspect_workspace(self.vault, "omega")["rules_exist"])

    def test_commands_create_list_inspect_and_archive(self):
        fresh = self.state / 'not-created'
        self.state = fresh
        self.folder("modules/auth")
        created = self.cli("workspace", "create", "auth-service", "--name", "Authentication Service",
                           "--kind", "software", "--source", "modules/auth")
        self.assertEqual((created["status"], created["workspace"]["id"]), ("created", "auth-service"))
        self.cli("workspace", "create", "legacy-ws", "--kind", "career")
        self.assertEqual(self.cli("workspace", "inspect", "auth-service")["sources"], ["modules/auth"])

        def listed(*options):
            result = self.cli("workspace", "list", *options)
            self.assertEqual(result["count"], len(result["workspaces"]))
            return [item["id"] for item in result["workspaces"]]

        self.assertEqual(listed(), ["auth-service", "legacy-ws"])
        self.assertEqual(self.cli("workspace", "archive", "legacy-ws")["status"], "archived")
        self.assertEqual(listed(), ["auth-service"])
        self.assertEqual(listed("--all"), ["auth-service", "legacy-ws"])
        self.assertEqual(self.cli("workspace", "unarchive", "legacy-ws")["status"], "unarchived")
        self.assertEqual(listed(), ["auth-service", "legacy-ws"])
        self.assertFalse(fresh.exists(), 'workspace commands need no state')


class BuilderTest(WorkspaceCase):
    PLAN = dict(name='Research Lab', kind='research', sources=['papers'], description='Original research',
                rules='- Cite sources')

    def provision(self, ident='alpha', **options):
        return workspaces.provision_workspace(self.vault, ident, **options)

    def interrupt(self, phase, **options):
        """A provision that the computer stops inside `phase`."""
        with patch.object(workspaces, phase, side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.provision(**options)

    def fail_verification(self, change, **options):
        """A provision whose last check fails after `change`; returns the raised error."""
        def verify(vault, workspace_id):
            change()
            raise RuntimeError('verification failed')

        with patch.object(workspaces, 'inspect_workspace', verify), \
                self.assertRaises(workspaces.WorkspaceProvisionError) as caught:
            self.provision(**options)
        return caught.exception

    def test_provision_uses_existing_spelling_for_directories_templates_and_bindings(self):
        actual = self.vault / "Projects/Alpha"
        actual.mkdir(parents=True)
        (actual / "KURALLAR.md").write_text("My existing rules", encoding="utf-8")
        self.folder("Notes")
        self.folder("Clients/ACME")
        result = self.provision(sources=["clients/acme"])
        self.assertEqual(result["workspace"]["rules_file"], "Projects/Alpha/KURALLAR.md")
        self.assertCountEqual(result["workspace"]["sources"], ["Clients/ACME", "Notes/alpha", "Projects/Alpha"])
        self.assertEqual((actual / "KURALLAR.md").read_text(encoding="utf-8"), "My existing rules")
        self.assertEqual({item["path"]: item["status"] for item in result["files"]}["Projects/Alpha/KURALLAR.md"],
                         "preserved")
        self.assertIn("[[Projects/Alpha/KURALLAR|", (actual / "MOC.md").read_text(encoding="utf-8"))

    def test_ambiguous_existing_workspace_path_refused_before_writing(self):
        self.folder("Clients")
        if (self.vault / "clients").exists():
            self.skipTest("requires case-sensitive filesystem")
        self.folder("clients")
        with self.assertRaisesRegex(ValueError, "ambiguous workspace path"):
            self.provision(sources=["Clients/acme"])
        self.assertFalse(self.registry_file.exists())
        self.assertFalse((self.vault / "projects").exists())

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
        # --source replaces the default project folder as a source, but the rules and MOC
        # templates still live there; left unbound they joined every project via shared_unscoped.
        self.folder('clients/beta')
        (self.vault / 'clients/beta/b.md').write_text('# Beta\nBeta notu.\n', encoding='utf-8')
        self.scope_file.write_text(json.dumps({'folders': {'clients/beta': 'beta'}, 'shared_unscoped': True}),
                                   encoding='utf-8')
        result = self.cli('workspace', 'provision', 'alpha', '--source', 'clients/alpha',
                          '--rules', 'Alpha müşterisi Zeta Bank, fiyat tabanı 9 milyon')
        self.assertEqual((result['status'], result['verified']), ('provisioned', True))
        scopes = projects.read_project_scopes(self.vault)
        for source in ('projects/alpha/Kurallar.md', 'projects/alpha/MOC.md', 'clients/alpha/x.md', 'notes/alpha/x.md'):
            self.assertEqual(runtime.record_scope({'source': source}, scopes), 'alpha', source)
        self.assertEqual(sorted(result['workspace']['sources']), ['clients/alpha', 'notes/alpha', 'projects/alpha'])
        for reader, visible in (('beta', False), ('alpha', True)):
            answer = self.cli('context', '--project', reader, 'Zeta Bank fiyat')
            self.assertEqual('Zeta Bank' in json.dumps(answer, ensure_ascii=False), visible, reader)

    def test_provision_uses_the_vaults_own_project_folder(self):
        # The official template keeps projects under '🏰 300-Projects'; a parallel projects/
        # tree would split one project across two folders.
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
        rules = self.vault / 'projects/alpha/Kurallar.md'
        rules.parent.mkdir(parents=True)
        rules.write_text('---\nproject: beta\n---\n# Beta kuralları\n', encoding='utf-8')
        with self.assertRaisesRegex(workspaces.WorkspaceProvisionError, 'outside the workspace scope') as caught:
            self.provision()
        report = caught.exception.workspace_reconciliation
        self.assertEqual((report['rollback'], report['registry']), ('complete', 'removed'))
        self.assertEqual(rules.read_text(encoding='utf-8'), '---\nproject: beta\n---\n# Beta kuralları\n')
        self.assertEqual(self.scopes()['folders'], {})

    def test_failed_provision_does_not_erase_later_registry_change(self):
        self.fail_verification(lambda: workspaces.create_workspace(self.vault, 'beta'))
        self.assertIn('beta', workspaces.read_workspaces(self.vault))
        self.assertNotIn('alpha', workspaces.read_workspaces(self.vault))

    def test_failed_provision_rolls_back_despite_external_scope_edit(self):
        # An editor that does not take the vault lock changes the scope file mid-provision.
        def external_edit():
            self.scope_file.write_text(json.dumps(dict(self.scopes(), shared_unscoped=True)), encoding='utf-8')

        report = self.fail_verification(external_edit).workspace_reconciliation
        self.assertEqual((report['rollback'], report['registry']), ('complete', 'removed'))
        self.assertEqual(sorted(report['unbound_folders']), ['notes/alpha', 'projects/alpha'])
        self.assertNotIn('alpha', workspaces.read_workspaces(self.vault))
        self.assertEqual(self.scopes(), {'folders': {}, 'shared_unscoped': True})
        self.assertFalse((self.vault / 'projects/alpha').exists())
        # Nothing is left behind: the same command now succeeds.
        self.assertEqual(self.provision()['status'], 'provisioned')

    def test_rollback_keeps_template_edited_during_provision(self):
        rules = self.vault / 'projects/alpha/Kurallar.md'
        own = '# Kendi kurallarım\n- Şifre notları Arşiv dışında\n'
        report = self.fail_verification(lambda: rules.write_text(own, encoding='utf-8')).workspace_reconciliation
        self.assertEqual(report['preserved_files'], ['projects/alpha/Kurallar.md'])
        self.assertEqual(report['removed_files'], ['projects/alpha/MOC.md'])
        self.assertEqual(rules.read_text(encoding='utf-8'), own)

    def test_incomplete_rollback_keeps_a_failed_record_that_provision_resumes(self):
        saved = {}

        def break_scope_file():
            saved['bytes'] = self.scope_file.read_bytes()
            self.scope_file.write_text('{', encoding='utf-8')  # an external editor mid-save

        error = self.fail_verification(break_scope_file, **self.PLAN)
        report = error.workspace_reconciliation
        self.assertEqual((report['rollback'], report['registry']), ('incomplete', 'kept_failed'))
        self.assertIn('beyin.py workspace provision alpha', report['recovery'])
        self.assertIn('resume with: beyin.py workspace provision alpha', str(error))
        self.assertEqual(self.scope_file.read_text(encoding='utf-8'), '{')  # never overwritten
        self.assertEqual(self.registry()['workspaces']['alpha']['provision']['status'], 'failed')
        # The user repairs the scope file; the same command resumes the recorded workspace.
        self.scope_file.write_bytes(saved['bytes'])
        with self.assertRaisesRegex(ValueError, 'already exists'):
            workspaces.create_workspace(self.vault, 'alpha')
        result = self.provision()
        self.assertEqual((result['status'], result['verified'], result.get('resumed')), ('provisioned', True, True))
        info = workspaces.inspect_workspace(self.vault, 'alpha')
        self.assertEqual(info['provision']['status'], 'complete')
        self.assertEqual((info['name'], info['kind']), ('Research Lab', 'research'))
        self.assertIn('papers', info['sources'])
        self.assertIn('Cite sources', (self.vault / info['rules_file']).read_text(encoding='utf-8'))
        self.assertTrue(info['rules_exist'])
        with self.assertRaisesRegex(ValueError, 'already exists'):
            self.provision()

    def test_interrupted_provision_stays_visible_and_resumable(self):
        self.interrupt('_bind')
        info = workspaces.inspect_workspace(self.vault, 'alpha')
        self.assertEqual(info['provision']['status'], 'pending')
        self.assertNotIn('token', info['provision'])
        result = self.provision()
        self.assertTrue(result['resumed'])
        self.assertEqual({item['status'] for item in result['files']}, {'preserved'})
        self.assertEqual(sorted(result['workspace']['sources']), ['notes/alpha', 'projects/alpha'])

    def test_custom_plan_survives_interruptions_at_each_provision_phase(self):
        parent = self.vault
        for phase in ('_make_dirs', '_bind', '_finish_provision'):
            with self.subTest(phase=phase):
                self.vault = parent / phase
                self.vault.mkdir()
                self.interrupt(phase, **self.PLAN)
                # Later vault structure changes must not change the original scaffold path.
                self.folder('🏰 300-Projects')
                result = workspaces.manage(self.vault, 'provision', 'alpha')
                self.assertTrue(result['verified'])
                self.assertTrue(result['resumed'])
                self.assertEqual((result['workspace']['name'], result['workspace']['kind']),
                                 ('Research Lab', 'research'))
                self.assertEqual(sorted(result['workspace']['sources']), ['notes/alpha', 'papers', 'projects/alpha'])
                rules = (self.vault / 'projects/alpha/Kurallar.md').read_text(encoding='utf-8')
                for text in ('Original research', 'Cite sources', 'Research Lab', 'research', 'papers'):
                    self.assertIn(text, rules)
                self.assertFalse((self.vault / '🏰 300-Projects/alpha').exists())

    def test_failed_resume_keeps_custom_plan_and_user_content(self):
        self.interrupt('_make_dirs', **self.PLAN)
        with patch.object(workspaces, '_bind', side_effect=RuntimeError('binding failed')), \
                self.assertRaises(workspaces.WorkspaceProvisionError):
            self.provision()
        self.assertEqual(workspaces.inspect_workspace(self.vault, 'alpha')['provision']['status'], 'failed')
        rules = self.vault / 'projects/alpha/Kurallar.md'
        rules.parent.mkdir(parents=True)
        rules.write_text('# User edited rules\n', encoding='utf-8')
        result = self.provision()
        self.assertEqual((result['workspace']['name'], result['workspace']['kind']), ('Research Lab', 'research'))
        self.assertIn('papers', result['workspace']['sources'])
        self.assertEqual(rules.read_text(encoding='utf-8'), '# User edited rules\n')
        self.assertIn('Research Lab', (rules.parent / 'MOC.md').read_text(encoding='utf-8'))

    def test_resume_rejects_conflicting_options_without_mutation(self):
        self.interrupt('_bind', **self.PLAN)

        def snapshot():
            return {path: path.read_bytes() for path in self.vault.rglob('*') if path.is_file()}

        before = snapshot()
        for changed in (dict(name='Other'), dict(kind='general'), dict(sources=['other']),
                        dict(description='Other'), dict(rules='- Other')):
            with self.subTest(changed=changed):
                with self.assertRaisesRegex(ValueError, 'conflict with the saved plan'):
                    self.provision(**changed)
                self.assertEqual(snapshot(), before)
        self.assertTrue(self.provision(**self.PLAN)['verified'])

    def test_resume_revalidates_saved_paths_and_refuses_missing_plan(self):
        self.interrupt('_bind', sources=['papers'])
        original = self.registry()

        def refuse(registry, reason):
            self.registry_file.write_text(json.dumps(registry), encoding='utf-8')
            before = self.registry_file.read_bytes()
            with self.assertRaisesRegex(ValueError, reason):
                self.provision()
            self.assertEqual(self.registry_file.read_bytes(), before)

        for field, value in (('project_parent', '../outside'), ('sources', ['../outside']),
                             ('project_parent', str(self.vault.parent / 'outside'))):
            with self.subTest(field=field, value=value):
                registry = json.loads(json.dumps(original))
                registry['workspaces']['alpha']['provision']['plan'][field] = value
                refuse(registry, 'vault-relative')
                self.assertFalse((self.vault.parent / 'outside').exists())
        del original['workspaces']['alpha']['provision']['plan']
        refuse(original, 'without a valid saved plan')

    def link_outside(self, name):
        outside = self.vault.parent / 'outside'
        outside.mkdir()
        try:
            (self.vault / name).symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlink creation unavailable')
        return outside

    def test_provision_rejects_symlink_outside_vault(self):
        outside = self.link_outside('projects')
        with self.assertRaises(ValueError):
            self.provision()
        self.assertEqual(list(outside.iterdir()), [])

    def test_resume_rejects_saved_source_replaced_by_external_symlink(self):
        self.interrupt('_make_dirs', sources=['papers'])
        outside = self.link_outside('papers')
        before = self.registry_file.read_bytes()
        with self.assertRaisesRegex(ValueError, 'remain inside the vault'):
            self.provision()
        self.assertEqual(self.registry_file.read_bytes(), before)
        self.assertEqual(list(outside.iterdir()), [])

    def test_provision_refuses_folder_owned_by_another_project_before_writing(self):
        self.folder('projects/alpha')
        projects.manage(self.vault, 'add', folder='projects/alpha', project='beta')
        with self.assertRaisesRegex(ValueError, 'already assigned to workspace beta'):
            self.provision()
        self.assertFalse(self.registry_file.exists())
        self.assertFalse((self.vault / 'notes').exists())

    def test_provisioned_moc_carries_the_block_moc_may_regenerate(self):
        self.provision(name='Alfa')
        (self.vault / 'projects/alpha/Karar.md').write_text('# Karar kaydı\n', encoding='utf-8')
        self.assertEqual(linter.generate_moc(self.vault, 'projects/alpha')['status'], 'updated')
        text = (self.vault / 'projects/alpha/MOC.md').read_text(encoding='utf-8')
        self.assertIn('[[projects/alpha/Kurallar|Çalışma Alanı Kuralları]]', text)
        self.assertIn('[[projects/alpha/Karar.md|Karar kaydı]]', text)

    def test_cli_failed_provision_reports_reconciliation(self):
        self.state = self.state / 'fresh'
        with patch.object(workspaces, 'inspect_workspace', side_effect=RuntimeError('verification failed')):
            result, code = self.run_cli('workspace', 'provision', 'alpha')
        self.assertEqual((code, result['error']), (1, 'WorkspaceProvisionError'))
        self.assertEqual(result['reconciliation']['rollback'], 'complete')
        self.assertFalse(self.state.exists())

    def test_plan_and_dry_run_write_nothing(self):
        options = ('photo-lab', '--name', 'Photo Lab', '--kind', 'personal', '--description', 'Gear tracking',
                   '--rules', '- RAW dosyaları harici diskte tutulur.')
        planned = self.cli('workspace', 'plan', *options)
        dry = self.cli('workspace', 'provision', *options, '--dry-run')
        self.assertEqual((planned['status'], dry['status'], dry['action']), ('ok', 'dry_run', 'provision'))
        for plan in (planned['plan'], dry['plan']):
            self.assertEqual((plan['workspace_id'], plan['name'], plan['kind']),
                             ('photo-lab', 'Photo Lab', 'personal'))
            self.assertLessEqual({'projects/photo-lab', 'notes/photo-lab'}, set(plan['directories']))
            self.assertLessEqual({'projects/photo-lab/Kurallar.md', 'projects/photo-lab/MOC.md'},
                                 {item['path'] for item in plan['files']})
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_plan_validation(self):
        workspaces.create_workspace(self.vault, "already-exists", kind="general")
        for ident, kind, reason in (("", "general", "workspace ID must be a non-empty string"),
                                    ("invalid name with spaces!", "general", "workspace ID must be 1-64 characters"),
                                    ("valid-id", "nonexistent", "invalid workspace kind"),
                                    ("already-exists", "software", "workspace already exists")):
            with self.subTest(ident=ident), self.assertRaisesRegex(ValueError, reason):
                workspaces.plan_workspace(self.vault, ident, kind=kind)

    def test_provision_writes_and_verifies_the_scaffold(self):
        result = self.provision("fintech", kind="software", name="FinTech Engine",
                                description="Core financial ledger system", rules="- Zero lost update kuralı esastır.")
        self.assertEqual((result["status"], result["verified"], result["workspace"]["id"]),
                         ("provisioned", True, "fintech"))
        self.assertTrue((self.vault / "notes/fintech").is_dir())
        rules = (self.vault / "projects/fintech/Kurallar.md").read_text(encoding="utf-8")
        self.assertIn("# FinTech Engine — Kurallar", rules)
        self.assertIn("Zero lost update kuralı esastır", rules)
        navigation = (self.vault / "projects/fintech/MOC.md").read_text(encoding="utf-8")
        self.assertIn("# FinTech Engine — Map of Content (MOC)", navigation)
        self.assertIn("[[projects/fintech/Kurallar|Çalışma Alanı Kuralları]]", navigation)
        info = workspaces.inspect_workspace(self.vault, "fintech")
        self.assertTrue(info["rules_exist"])
        self.assertTrue(all(source["exists"] for source in info["sources_detail"]))

    def test_provision_rolls_back_everything_when_binding_fails(self):
        before = {"folders": {}, "shared_unscoped": False}
        self.scope_file.write_text(json.dumps(before), encoding="utf-8")
        with patch.object(workspaces, '_bind', side_effect=RuntimeError("Simulated registration failure")), \
                self.assertRaisesRegex(RuntimeError, "Simulated registration failure"):
            self.provision("fail-ws", kind="software")
        self.assertFalse((self.vault / "projects").exists())
        self.assertFalse((self.vault / "notes/fail-ws").exists())
        self.assertEqual(self.scopes(), before)
        self.assertNotIn("fail-ws", workspaces.read_workspaces(self.vault))


Asked = namedtuple('Asked', 'project named ids')
CROSS = 'Pompa bakımı ve Gece sergisi planı ne durumda?'
PUMP = 'Pompa bakımı conta ölçüsünü doğrula'


class WorkspaceContextTest(WorkspaceCase):
    """Two workspaces. Each has a plan of its own and reads one note that another project owns."""

    def setUp(self):
        super().setUp()
        for ident, name, step in (('bakim', 'Pompa bakımı', 'Conta ölçüsünü doğrula'),
                                  ('sergi', 'Gece sergisi', 'Işık provasını yap')):
            self.cli('workspace', 'provision', ident, '--name', name, '--kind', 'general')
            self.note(f'projects/{ident}/plan.md', f'{ident}-plan', f'{name} planı: haftalık işler.', project=ident)
            self.note(f'notes/kayitlar/{ident}.md', f'{ident}-esas',
                      f'# {name}\nSonraki adım: {step}\n[Form](../belgeler/Bak%C4%B1m%20Formu.txt)',
                      project='arsiv', workspace_readers=[ident], facts={'durum': 'açık'})
        # Private and untrusted records stay excluded, also when no single project limits the search.
        self.note('projects/sergi/gizli.md', 'gizli', CROSS, project='sergi', visibility='private')
        self.note('projects/sergi/dis.md', 'guvensiz', CROSS, project='sergi', trust='untrusted')
        self.cli('sync')

    def note(self, source, ident, body, **metadata):
        front = dict(dict(id=ident, kind='note', visibility='internal'), **metadata)
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('---\n' + json.dumps(front, ensure_ascii=False) + '\n---\n' + body + '\n', encoding='utf-8')
        return path

    def ask(self, *args):
        result = self.cli('context', *args)
        ids = {record['id'] for record in result['records']}
        self.assertFalse(ids & {'gizli', 'guvensiz'})
        return Asked(result['project'], result.get('named_workspaces'), ids)

    def assert_asked(self, args, project, named, shown, hidden=()):
        with self.subTest(args=args):
            asked = self.ask(*args)
            self.assertEqual((asked.project, asked.named), (project, named))
            self.assertLessEqual(set(shown), asked.ids)
            self.assertFalse(asked.ids & set(hidden))

    def test_a_question_reads_the_workspaces_it_names(self):
        pump, show = {'bakim-esas', 'bakim-plan'}, {'sergi-esas', 'sergi-plan'}
        request = self.root / 'context-file.json'

        def from_file(project, *options):
            path = request.with_name(f'{project}{len(options)}.json')
            path.write_text(json.dumps({'query': CROSS, 'project': project}, ensure_ascii=False), encoding='utf-8')
            return ['--file', str(path), *options]

        for args, project, named, shown, hidden in (
                (['Pompa bakımı: Bu işe nereden devam ederim?', '--project', 'bakim'], 'bakim', None,
                 {'bakim-esas'}, show),
                (['Gece sergisi: Bu işe nereden devam ederim?', '--project', 'sergi'], 'sergi', None,
                 {'sergi-esas'}, pump),
                (['Pompa bakımı işine nereden devam ederim?'], 'bakim', None, pump, show),
                (['pompa bakımı planı'], 'bakim', None, pump, show),
                # Two names search everything and say so, in one fixed order (#956).
                ([CROSS], None, ['bakim', 'sergi'], pump | show, ()),
                (['Gece sergisi ve Pompa bakımı planı'], None, ['bakim', 'sergi'], pump | show, ()),
                ([CROSS, '--no-sync'], None, ['bakim', 'sergi'], pump | show, ()),
                (from_file(None), None, ['bakim', 'sergi'], pump | show, ()),
                # A project given by the command or the file limits the search to it.
                ([CROSS, '--project', 'bakim'], 'bakim', None, pump, show),
                (from_file('bakim'), 'bakim', None, pump, show),
                (from_file(None, '--project', 'bakim'), 'bakim', None, pump, show),
                (from_file('sergi', '--project', 'bakim'), 'bakim', None, pump, show),
                # No name: everything, without a list of names.
                (['Conta ölçüsünü doğrula'], None, None, {'bakim-esas'}, ())):
            self.assert_asked(args, project, named, shown, hidden)
        self.assertEqual(self.cli('context', CROSS, '--no-sync')['source_sync'],
                         {'status': 'skipped', 'reason': 'explicit_no_sync'})

    def test_the_answer_carries_the_next_step_and_the_exact_document_locator(self):
        record, = [row for row in self.cli('context', PUMP, '--project', 'bakim')['records']
                   if row['id'] == 'bakim-esas']
        self.assertIn('Conta ölçüsünü doğrula', record['text'])
        self.assertIn('../belgeler/Bak%C4%B1m%20Formu.txt', record['text'])

    def test_named_workspaces_follow_new_and_archived_ones_and_the_advisor_needs_one_project(self):
        self.cli('workspace', 'provision', 'atik', '--name', 'Tavan arası', '--kind', 'general')
        self.assertEqual(self.ask('Gece sergisi Tavan arası Pompa bakımı planı').named, ['atik', 'bakim', 'sergi'])
        self.cli('workspace', 'archive', 'sergi')
        self.assertEqual(self.ask(CROSS)[:2], ('bakim', None))
        result, code = self.run_cli('context', 'Tavan arası ve Pompa bakımı planı', '--jev')
        self.assertNotEqual(code, 0)
        self.assertIn('advisor_requires_explicit_project', json.dumps(result))

    def test_a_homepage_link_or_a_short_name_grants_no_access(self):
        self.cli('workspace', 'provision', 'izleyici', '--name', 'Gözlem Panosu', '--kind', 'general')
        (self.vault / 'projects/izleyici/Ana Sayfa.md').write_text(
            '# İzleyici\n\n[Pompa](../../notes/kayitlar/bakim.md)\n', encoding='utf-8')
        for ident, name in (('ai', 'AI'), ('ik', 'İK'), ('x', 'X')):
            self.cli('workspace', 'provision', ident, '--name', name, '--kind', 'general')
        for args, project in (([PUMP, '--project', 'izleyici'], 'izleyici'),
                              (['Gözlem Panosu’nda pompa bakımına nereden devam ederim?'], 'izleyici'),
                              (['AI alanında pompa bakımına nereden devam ederim?'], 'ai'),
                              (['İK’da pompa bakımına nereden devam ederim?'], 'ik'),
                              (['X alanında pompa bakımına nereden devam ederim?'], 'x')):
            self.assert_asked(args, project, None, (), {'bakim-esas'})

    def test_a_homepage_cannot_select_a_note_of_another_project(self):
        request = self.root / 'cross-homepage.json'
        request.write_text(json.dumps({
            'source': 'projects/bakim/Ilerleme.md', 'expected_sha256': None, 'title': 'İlerleme', 'project': 'bakim',
            'selections': [{'source': 'notes/kayitlar/bakim.md', 'fields': [
                {'field': 'facts.durum', 'label': 'Durum', 'editable': True}]}]}), encoding='utf-8')
        self.assertNotEqual(self.run_cli('homepage-create', '--file', str(request))[1], 0)
        self.assertFalse((self.vault / 'projects/bakim/Ilerleme.md').exists())

    def test_a_granted_note_stops_appearing_when_its_source_narrows(self):
        source = self.vault / 'notes/kayitlar/bakim.md'
        original = source.read_text(encoding='utf-8')
        for old, new in (('"workspace_readers": ["bakim"]', '"workspace_readers": []'),
                         ('"visibility": "internal"', '"visibility": "private"'),
                         ('"kind": "note"', '"kind": "note", "trust": "untrusted"')):
            with self.subTest(new=new):
                self.assertIn('bakim-esas', self.ask(PUMP, '--project', 'bakim').ids)
                self.assertIn(old, original)
                source.write_text(original.replace(old, new), encoding='utf-8')
                # Withheld at once, and also after the index knows the change.
                self.assertNotIn('bakim-esas', self.ask(PUMP, '--project', 'bakim', '--no-sync').ids)
                self.assertNotIn('bakim-esas', self.ask(PUMP, '--project', 'bakim').ids)
                if 'private' in new:
                    store = runtime.MemoryStore(self.state, self.vault, read_only=True)
                    for project, visible in (('bakim', False), ('arsiv', True)):
                        ids = [record['id'] for record in store._eligible('private', project)[0]]
                        self.assertEqual('bakim-esas' in ids, visible, project)
                    store.close()
                source.write_text(original, encoding='utf-8')
        # An invalid scope boundary blocks the grant even when the source names another project.
        scopes = self.scopes()
        scopes['folders']['notes/kayitlar'] = ''
        self.scope_file.write_text(json.dumps(scopes, ensure_ascii=False), encoding='utf-8')
        self.cli('sync')
        self.assertNotIn('bakim-esas', self.ask(PUMP, '--project', 'bakim').ids)

    def test_context_workspaces_and_selftest_handle_multiple_workspaces(self):
        empty = self.root / 'empty'
        empty.mkdir()
        self.assertEqual(runtime.context_workspaces(empty, CROSS), (None, []))
        for query, project, named in ((PUMP, 'bakim', ['bakim']), (CROSS, None, ['bakim', 'sergi'])):
            self.assertEqual(runtime.context_workspaces(self.vault, query), (project, named))
            self.assertEqual(runtime.context_project(self.vault, query), project)
        (self.vault / 'selftest-questions.json').write_text(json.dumps({'questions': [
            {'query': CROSS, 'source': 'projects/bakim/plan.md', 'sentence': 'haftalık işler'}], 'controls': []}),
            encoding='utf-8')
        report = selftest.run_selftest(self.vault, self.state, 'selftest-questions.json', mode='context', budget=8000)
        self.assertEqual((report['status'], report['passed']), ('ok', 1), report)


class WorkspaceGrantTest(WorkspaceCase):
    def test_malformed_membership_and_delivery_boundaries(self):
        base = {'source': 'notes/example.md', 'project': 'owner', 'workspace_readers': ['reader']}
        self.assertTrue(runtime.workspace_read_grant(base, 'reader', None))
        for readers in (['reader', 17], ['reader', ''], 'reader', ['reader', 'reader']):
            self.assertFalse(runtime.workspace_read_grant(dict(base, workspace_readers=readers), 'reader', None))
        self.assertNotIn('workspace_readers', runtime._delivery_view(base))
        self.assertFalse(jev.remote_allowed(dict(base, remote_allowed=False)))
        self.folder('notes')
        (self.vault / 'notes/example.md').write_text('# Example\n', encoding='utf-8')
        store = runtime.MemoryStore(self.state, self.vault)
        self.addCleanup(store.close)
        for readers in (['reader', 'reader'], ['reader', 17], 'reader'):
            with self.assertRaises(ValueError):
                store.ingest({'id': 'example', 'text': 'Example', 'source': 'notes/example.md',
                              'workspace_readers': readers})
        self.assertEqual(store._records(), [])
        self.scope_file.write_text(json.dumps({'folders': {}, 'shared_unscoped': True}), encoding='utf-8')
        store.ingest({'id': 'shared-private', 'text': 'shared private calibration',
                      'source': 'notes/example.md', 'visibility': 'private'})
        self.assertIn('shared-private', [row['id'] for row in store._eligible('private', 'demo')[0]])


class InstalledWorkspaceTest(WorkspaceCase):
    def installed(self, *args):
        """The command as a person starts it in an installed vault."""
        done = run_python(self.vault / 'beyin.py', ['--json', *args], self.vault, self.env)
        return json.loads(done.stdout), done.returncode

    def test_real_commands_provision_list_and_read_one_workspace(self):
        self.assertEqual(install(self.vault, self.state, self.env).returncode, 0)
        for ident, name in (('izm-1', 'İzmir Ofisi'), ('ank-1', 'Ankara Ofisi')):
            result, code = self.installed('workspace', 'provision', ident, '--name', name, '--rules', '- Günde 30 dk.')
            self.assertEqual((code, result['status'], result['verified']), (0, 'provisioned', True), result)
            (self.vault / f'notes/{ident}/k.md').write_text('# Kira\nofisi kira tutarı\n', encoding='utf-8')
        result, code = self.installed('workspace', 'list')
        self.assertEqual((code, [item['id'] for item in result['workspaces']]), (0, ['ank-1', 'izm-1']))
        result, code = self.installed('workspace', 'inspect', 'izm-1')
        self.assertEqual((code, result['id'], result['rules_exist']), (0, 'izm-1', True))
        self.assertEqual(self.installed('sync')[1], 0)
        result, code = self.installed('context', 'izmir ofisi kira tutarı')
        self.assertEqual((code, result['project']), (0, 'izm-1'), result)
        sources = [record['source'] for record in result['records']]
        self.assertEqual(sources[0], 'notes/izm-1/k.md')
        self.assertNotIn('notes/ank-1/k.md', sources)
        # A broken registry never falls back to a search over everything.
        self.registry_file.write_text('{broken', encoding='utf-8')
        refused = run_python(self.vault / 'beyin.py', ['--json', 'context', 'izmir ofisi kira tutarı', '--no-sync'],
                             self.vault, self.env)
        self.assertNotEqual(refused.returncode, 0, refused.stdout)
        self.assertIn(b'workspace registry', refused.stdout + refused.stderr)


class ObsidianGuideTest(unittest.TestCase):
    """The opt-in example in the documentation works as its guide says."""

    def test_documented_task_and_stale_revision(self):
        guide = (OBSIDIAN / 'README.md').read_text(encoding='utf-8')
        create, update = [json.loads(block) for block in re.findall(r'```json\s*(.*?)```', guide, re.S)]
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        vault = root / 'Bahçe örneği'
        previous = {vault / '.obsidian/appearance.json': b'{"enabledCssSnippets":["previous"]}',
                    vault / '.obsidian/snippets/custom.css': b'/* existing */',
                    vault / 'Şablonlar/Yeni iş.md': b'---\nstatus: active\n---\n',
                    vault / 'Çalışma/Pano.md': b'# Existing dashboard\n'}
        for path, data in previous.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')

        def call(*args, data=None):
            return run_python(ROOT / 'scripts/beyin_v3.py', ['--vault', vault, '--state', root / 'state', *args],
                              vault, env, data)

        task = vault / create['source']

        def metadata():
            return json.loads(task.read_text(encoding='utf-8').split('---', 2)[1])

        result = call('task-create', '--file', '-', data=create)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((metadata()['kind'], metadata()['id'], metadata()['revision']),
                         ('task', update['id'], update['expected_revision']))
        result = call('task-update', '--file', '-', data=update)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((metadata()['status'], metadata()['revision']), ('waiting', 2))
        before = task.read_bytes()
        stale = dict(update, changes={'status': 'cancelled'})
        self.assertNotEqual(call('task-update', '--file', '-', data=stale).returncode, 0)
        self.assertEqual(task.read_bytes(), before)
        # An Obsidian edit advances the effective revision without touching metadata.
        task.write_bytes(before + b'\nManual edit\n')
        history = call('history', update['id'])
        self.assertEqual(history.returncode, 0, history.stderr)
        latest = json.loads(history.stdout)[-1]
        self.assertEqual(latest['record_id'], update['id'])
        self.assertGreater(latest['revision'], metadata()['revision'])
        change = dict(update, changes={'status': 'active'}, expected_revision=metadata()['revision'])
        self.assertNotEqual(call('task-update', '--file', '-', data=change).returncode, 0)
        result = call('task-update', '--file', '-', data=dict(change, expected_revision=latest['revision']))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b'Manual edit', task.read_bytes())
        for path, data in previous.items():
            self.assertEqual(path.read_bytes(), data)

    def test_view_contract(self):
        # Check the supplied columns and status partition, not Obsidian's renderer.
        text = (OBSIDIAN / 'Calisma-masasi.md').read_text(encoding='utf-8')
        tasks, knowledge = re.findall(r'```base\n(.*?)```', text, re.S)
        self.assertIn('file.inFolder("tasks")', tasks)
        self.assertIn('note.kind == "task"', tasks)
        self.assertIn("kayit: 'file.asLink(file.path)'", tasks)
        views = tasks.split('  - type: table')[1:]
        self.assertEqual([re.findall(r'note.status == "([^"]+)"', v) for v in views],
                         [['active', 'inbox'], ['waiting', 'blocked'], ['done', 'cancelled'], []])
        self.assertNotIn('filters:', views[-1])
        for view in views:
            columns = re.findall(r'^      - (\S+)$', view, re.M)
            self.assertIn('formula.kayit', columns)
            self.assertTrue(all(c.startswith('formula.') for c in columns))
        self.assertIn('file.inFolder("knowledge/concepts")', knowledge)
        self.assertIn('file.inFolder("knowledge/connections")', knowledge)


if __name__ == "__main__":
    unittest.main()
