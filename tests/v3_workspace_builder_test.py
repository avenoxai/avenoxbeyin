"""Tests for Conversational Workspace Builder (RFC #368 P0-D)."""
import json
import unittest
from unittest.mock import patch

from v3_workspaces_test import WorkspaceCase, projects, runtime, workspaces
from v3_package_helpers import snapshot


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

    def test_workspace_path_rejects_directory_junction(self):
        import os
        import stat
        import subprocess
        from types import SimpleNamespace

        workspaces.create_workspace(self.vault, 'ws1')
        alias = self.vault / 'alias_dir'
        alias.mkdir()
        real_lstat = os.lstat

        def fake_lstat(path, *args, **kwargs):
            if os.fspath(path) == str(alias):
                return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=0xA0000003)
            return real_lstat(path, *args, **kwargs)

        with patch('beyin_v3_workspaces.os.lstat', side_effect=fake_lstat):
            with self.assertRaisesRegex(ValueError, 'remain inside the vault'):
                workspaces.plan_workspace(self.vault, 'beta', sources=['alias_dir'])
            with self.assertRaisesRegex(ValueError, 'remain inside the vault'):
                workspaces.connect_source(self.vault, 'ws1', 'alias_dir')

        if os.name == 'nt':
            alias.rmdir()
            outside = self.base / 'outside_junc'
            outside.mkdir()
            kasa = self.vault / 'Kasa'
            kasa.mkdir()
            alias_out = self.vault / 'alias_out'
            alias_kasa = self.vault / 'alias_kasa'
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(alias_out), str(outside)], check=True, capture_output=True)
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(alias_kasa), str(kasa)], check=True, capture_output=True)
            self.addCleanup(lambda: alias_out.rmdir() if alias_out.exists() else None)
            self.addCleanup(lambda: alias_kasa.rmdir() if alias_kasa.exists() else None)
            for name in ('alias_out', 'alias_kasa'):
                with self.assertRaisesRegex(ValueError, 'remain inside the vault'):
                    workspaces.plan_workspace(self.vault, 'beta', sources=[name])
                with self.assertRaisesRegex(ValueError, 'remain inside the vault'):
                    workspaces.create_workspace(self.vault, 'beta', sources=[name])
                with self.assertRaisesRegex(ValueError, 'remain inside the vault'):
                    workspaces.connect_source(self.vault, 'ws1', name)

    def test_workspace_path_rejects_regular_file_parent(self):
        workspaces.create_workspace(self.vault, 'ws1')
        (self.vault / 'plain.txt').write_text('not a directory\n', encoding='utf-8')
        for call in (
            lambda: workspaces.plan_workspace(self.vault, 'beta', sources=['plain.txt/sub']),
            lambda: workspaces.create_workspace(self.vault, 'beta', sources=['plain.txt/sub']),
            lambda: workspaces.connect_source(self.vault, 'ws1', 'plain.txt/sub'),
        ):
            with self.assertRaises(ValueError):
                call()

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
