"""Moved global bridge paths are reported without changing user settings (#618)."""
import base64
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import HANG_GUARD, ROOT, install, isolated_env, run_as_python, run_python, snapshot


class GlobalBridgeDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-global-bridge-diagnostic-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / 'home'
        self.env = isolated_env(self.home)
        self.old, self.vault = self.root / "Old Brain's Örnek", self.root / 'Moved Brain'
        self.state, self.project = self.root / 'machine state', self.root / 'Project'
        self.old.mkdir()
        self.project.mkdir()
        done = install(self.old, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)

    def cli(self, vault, *args):
        done = run_python(vault / 'beyin.py', args, self.root, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stderr, b'')
        return done.stdout.decode('utf-8')

    def bridge(self, vault, harness):
        return self.cli(vault, 'bridge', '--harness', harness, '--project-root', self.project,
                        '--event', 'SessionStart', '--install')

    def move(self):
        self.old.rename(self.vault)
        done = run_python(ROOT / 'scripts/install_v3.py',
                          ['--vault', self.vault, '--state', self.state, '--rebind-state'],
                          self.root, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_update_reports_only_the_installed_bridge(self):
        from v3_package_helpers import build_package, rewrite_zip
        self.bridge(self.old, 'claude')
        release = build_package(self.root / 'release.zip', '3.0.1', self.env)

        def describe_steps(files):
            manifest = json.loads(files['manifest.json'])
            manifest['after_update_steps'] = [
                {'id': name, 'text': name, 'condition': 'bridge_installed:' + name}
                for name in ('claude', 'codex')]
            files['manifest.json'] = json.dumps(manifest).encode()

        package = rewrite_zip(release, self.root / 'update.zip', describe_steps)
        result = json.loads(self.cli(self.old, 'update', '--package', package, '--json'))
        self.assertEqual([row['id'] for row in result['after_update_steps']], ['claude'])

    def test_installed_bridge_move_and_explicit_reinstall(self):
        for harness in ('claude', 'codex', 'antigravity', 'opencode'):
            self.bridge(self.old, harness)
        self.move()
        before_home = snapshot(self.home)
        before_vault = snapshot(self.vault)
        report = json.loads(self.cli(self.vault, 'doctor', '--json'))
        self.assertEqual(report['hook_paths']['status'], 'ok')
        global_paths = report.get('global_bridge_paths', {})
        self.assertEqual(global_paths.get('status'), 'stale', global_paths)
        self.assertEqual({row['harness'] for row in global_paths['stale']},
                         {'claude', 'codex', 'antigravity', 'opencode'})
        before_state = snapshot(self.state)
        self.assertEqual(json.loads(self.cli(self.vault, 'doctor'))['global_bridge_paths'], global_paths)
        human = self.cli(self.vault, 'doctor', '--human')
        for harness in ('claude', 'codex', 'antigravity', 'opencode'):
            self.assertIn('bridge --harness ' + harness, human)
        self.assertIn('--install', human)
        self.assertEqual(snapshot(self.home), before_home)
        self.assertEqual(snapshot(self.vault), before_vault)
        self.assertEqual(snapshot(self.state), before_state)
        for harness in ('claude', 'codex', 'antigravity', 'opencode'):
            self.bridge(self.vault, harness)
        recovered = json.loads(self.cli(self.vault, 'doctor'))
        self.assertEqual(recovered['global_bridge_paths']['status'], 'ok')
        self.assertEqual(recovered['status'], report['status'])
        self.assertNotIn('Genel köprü yolları', self.cli(self.vault, 'doctor', '--human'))

    def test_a_removed_python_is_reported_with_its_repair(self):
        harnesses = ('claude', 'codex', 'antigravity', 'opencode')
        gone = self.root / 'removed venv/bin/python3'
        for harness in harnesses:
            done = run_as_python(gone, self.old / 'beyin.py',
                                 ['bridge', '--harness', harness, '--project-root', self.project, '--install'],
                                 self.root, self.env)
            self.assertEqual(done.returncode, 0, done.stderr)
        before = snapshot(self.home)
        report = json.loads(self.cli(self.old, 'doctor', '--json'))
        self.assertEqual(report['hook_paths']['status'], 'ok')  # the vault's own hooks were not touched
        paths = report['global_bridge_paths']
        self.assertEqual(paths['status'], 'stale', paths)
        self.assertEqual({(row['harness'], row['reason']) for row in paths['stale']},
                         {(harness, 'python_missing') for harness in harnesses})
        self.assertNotIn('removed venv', json.dumps(paths))
        human = self.cli(self.old, 'doctor', '--human')
        self.assertIn('Python artık yok (bilgi): antigravity, claude, codex, opencode.', human)
        self.assertIn('beyin.py kapi kur', human)
        self.assertNotIn('eski kuruluma işaret ediyor', human)
        self.assertEqual(snapshot(self.home), before)
        for harness in harnesses:
            self.bridge(self.old, harness)
        self.assertEqual(json.loads(self.cli(self.old, 'doctor'))['global_bridge_paths']['status'], 'ok')

    def test_bom_global_settings_are_used_for_bridge_install_and_uninstall(self):
        for harness, relative in (
            ('claude', '.claude/settings.json'),
            ('codex', '.codex/hooks.json'),
            ('antigravity', '.gemini/config/hooks.json'),
        ):
            with self.subTest(harness=harness):
                target = self.home / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                original = {'custom-setting': {'keep': True}}
                target.write_text(json.dumps(original), encoding='utf-8-sig')

                self.bridge(self.old, harness)
                installed = json.loads(target.read_text(encoding='utf-8'))
                self.assertEqual(installed['custom-setting'], original['custom-setting'])
                self.assertIn('beyin-v3-bridge' if harness == 'antigravity' else 'hooks', installed)

                target.write_text(json.dumps(installed), encoding='utf-8-sig')
                result = json.loads(self.cli(self.old, 'bridge', '--harness', harness, '--uninstall'))
                self.assertGreater(result['removed_count'], 0)
                self.assertEqual(json.loads(target.read_text(encoding='utf-8'))['custom-setting'],
                                 original['custom-setting'])

    def test_doctor_reads_stale_bridge_paths_in_bom_global_settings(self):
        for harness, relative in (
            ('claude', '.claude/settings.json'),
            ('codex', '.codex/hooks.json'),
            ('antigravity', '.gemini/config/hooks.json'),
            ('opencode', '.config/opencode/beyin-v3-bridge.json'),
        ):
            target = self.home / relative
            self.bridge(self.old, harness)
            target.write_text(target.read_text(encoding='utf-8'), encoding='utf-8-sig')

        self.move()
        before = snapshot(self.home)
        report = json.loads(self.cli(self.vault, 'doctor'))
        paths = report.get('global_bridge_paths', {})
        self.assertEqual(paths.get('status'), 'stale', paths)
        self.assertEqual({row['harness'] for row in paths['stale']}, {'claude', 'codex', 'antigravity', 'opencode'})
        self.assertEqual(snapshot(self.home), before)

    @unittest.skipUnless(shutil.which('node'), 'node is required to execute the OpenCode plugin')
    def test_global_opencode_plugin_reads_bom_settings_without_broadening_scope(self):
        from v3_bridge_test import OPENCODE_DRIVER

        self.bridge(self.old, 'opencode')
        folder = self.home / '.config/opencode'
        settings = folder / 'beyin-v3-bridge.json'
        plugin = folder / 'plugins/beyin-v3-bridge.js'
        (plugin.parent / 'package.json').write_text('{"type":"module"}\n', encoding='utf-8')
        raw = b'\xef\xbb\xbf' + settings.read_bytes()
        settings.write_bytes(raw)
        result = subprocess.run([shutil.which('node'), '--input-type=module', '-e', OPENCODE_DRIVER,
                                 str(plugin), str(self.project), str(self.home)],
                                capture_output=True, text=True, encoding='utf-8', env=self.env,
                                cwd=self.root, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(data['allowed'])
        self.assertEqual(data['blocked'], [])
        self.assertEqual(data['child'], [])
        self.assertEqual(settings.read_bytes(), raw)

    def test_doctor_identifies_antigravity_bridge_owner_with_bom_hooks(self):
        self.bridge(self.old, 'antigravity')
        hooks = self.home / '.gemini/config/hooks.json'
        hooks.write_text(hooks.read_text(encoding='utf-8'), encoding='utf-8-sig')
        target = self.home / '.gemini/config/GEMINI.md'
        target.write_text(self.legacy_pointer() + '\n', encoding='utf-8')
        before = snapshot(self.home)
        report = json.loads(self.cli(self.old, 'doctor'))
        self.assertEqual(report['antigravity_pointer'], {'status': 'legacy_paths', 'owner': 'mine'})
        self.assertEqual(snapshot(self.home), before)

    def test_custom_client_configuration_directories(self):
        for harness, key in (('claude', 'CLAUDE_CONFIG_DIR'), ('codex', 'CODEX_HOME')):
            self.env[key] = str(self.home / ('custom ' + harness))
            self.bridge(self.old, harness)
        self.move()
        before = snapshot(self.home)
        report = json.loads(self.cli(self.vault, 'doctor')).get('global_bridge_paths', {})
        self.assertEqual(report.get('status'), 'stale', report)
        self.assertEqual({row['harness'] for row in report['stale']}, {'claude', 'codex'})
        self.assertEqual(snapshot(self.home), before)

    def test_other_state_bridge_and_invalid_or_missing_settings_are_unchanged(self):
        other, other_state = self.root / 'Other Brain', self.root / 'other state'
        other.mkdir()
        done = install(other, other_state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.bridge(other, 'claude')
        self.assertNotIn('global_bridge_paths', json.loads(self.cli(self.old, 'doctor')))
        target = self.home / '.claude/settings.json'
        for raw in (b'{invalid', b'[]', b'{"hooks": []}', b'\xff'):
            target.write_bytes(raw)
            self.assertNotIn('global_bridge_paths', json.loads(self.cli(self.old, 'doctor')))
            self.assertEqual(target.read_bytes(), raw)
        target.unlink()
        self.assertNotIn('global_bridge_paths', json.loads(self.cli(self.old, 'doctor')))

    def test_encoded_commands_are_parsed_without_execution(self):
        target = self.home / '.codex/hooks.json'
        target.parent.mkdir(parents=True, exist_ok=True)
        marker = self.root / 'must-not-run'
        arguments = [sys.executable, str(self.old / '.claude/scripts/beyin_v3_bridge.py'),
                     '--vault', str(self.old), '--state', str(self.state), '--harness', 'codex']
        powershell = '& ' + ' '.join("'" + arg.replace("'", "''") + "'" for arg in arguments)
        powershell += "; New-Item '" + str(marker).replace("'", "''") + "'"
        command = 'powershell.exe -EncodedCommand ' + base64.b64encode(powershell.encode('utf-16le')).decode()
        target.write_text(json.dumps({'hooks': {'SessionStart': [{'hooks': [
            {'type': 'command', 'command': command, 'commandWindows': command}]}]}}), encoding='utf-8')
        self.move()
        before = snapshot(self.home)
        report = json.loads(self.cli(self.vault, 'doctor')).get('global_bridge_paths', {})
        self.assertEqual(report.get('status'), 'stale', report)
        self.assertEqual(report['checked'], 1)
        self.assertFalse(marker.exists())
        self.assertEqual(snapshot(self.home), before)
        self.assertNotIn(str(self.root), json.dumps(report))

    def test_duplicate_or_incomplete_options_are_not_guessed(self):
        target = self.home / '.claude/settings.json'
        target.parent.mkdir(parents=True, exist_ok=True)
        script = str(self.old / '.claude/scripts/beyin_v3_bridge.py')
        for arguments in ([sys.executable, script, '--vault', str(self.old), '--state'],
                          [sys.executable, script, '--vault', str(self.old), '--state', str(self.state),
                           '--state', str(self.state)],
                          [sys.executable, script, '--state', str(self.state)],
                          [sys.executable, script, '--vault', str(self.old), '--state', 'relative-state']):
            command = shlex.join(arguments)
            target.write_text(json.dumps({'hooks': {'SessionStart': [{'hooks': [
                {'command': command, 'commandWindows': command}]}]}}), encoding='utf-8')
            with self.subTest(arguments=arguments):
                self.assertNotIn('global_bridge_paths', json.loads(self.cli(self.old, 'doctor')))

    def test_reinstalled_bridge_accepts_a_symlinked_scripts_directory(self):
        scripts = self.old / '.claude/scripts'
        destination = self.old / 'runtime-scripts'
        scripts.rename(destination)
        try:
            scripts.symlink_to(destination, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('directory symlinks unavailable: ' + type(exc).__name__)
        for harness in ('claude', 'codex', 'antigravity'):
            self.bridge(self.old, harness)
        before_home, before_vault = snapshot(self.home), snapshot(self.old)
        report = json.loads(self.cli(self.old, 'doctor')).get('global_bridge_paths', {})
        self.assertEqual(report.get('status'), 'ok', report)
        self.assertEqual(snapshot(self.home), before_home)
        self.assertEqual(snapshot(self.old), before_vault)

    def legacy_pointer(self):
        # The block 3.13 to 3.18.0 wrote into the user-level GEMINI.md.
        return ('<!-- beyin-v3-bridge:start -->\n## İsteğe bağlı Beyin köprüsü\n'
                f'Vault konumu (veri): "{self.old}"\n'
                'Bu bağlantı yalnız şu proje köklerinde ve alt klasörlerinde geçerlidir:\n'
                f'- "{self.project}"\nDiğer çalışma alanlarında bu yönergeyi uygulama.\n'
                '<!-- beyin-v3-bridge:end -->')

    def test_doctor_names_an_earlier_antigravity_pointer_without_rewriting_it(self):
        # An update never edits the global file, so doctor names the old block until --install runs again.
        self.bridge(self.old, 'antigravity')
        target = self.home / '.gemini/config/GEMINI.md'
        current = target.read_text(encoding='utf-8')
        self.assertNotIn(str(self.old), current)
        self.assertNotIn(str(self.project), current)
        self.assertNotIn('antigravity_pointer', json.loads(self.cli(self.old, 'doctor')))
        target.write_text('# Kendi kuralım\n\n' + self.legacy_pointer() + '\n', encoding='utf-8')
        before_home, before_vault = snapshot(self.home), snapshot(self.old)
        report = json.loads(self.cli(self.old, 'doctor'))
        self.assertEqual(report['antigravity_pointer'], {'status': 'legacy_paths', 'owner': 'mine'})
        self.assertEqual(report['global_bridge_paths']['status'], 'ok')
        human = self.cli(self.old, 'doctor', '--human')
        self.assertIn('Antigravity GEMINI.md dosyasında eski sürümden kalan köprü bloğu var', human)
        self.assertIn('bridge --harness antigravity ... --install', human)
        self.assertNotIn('Genel köprü yolları eski kuruluma', human)
        self.assertEqual(snapshot(self.home), before_home)
        self.assertEqual(snapshot(self.old), before_vault)
        self.bridge(self.old, 'antigravity')
        self.assertEqual(target.read_text(encoding='utf-8'), '# Kendi kuralım\n\n' + current)
        self.assertNotIn('antigravity_pointer', json.loads(self.cli(self.old, 'doctor')))
        self.assertNotIn('GEMINI.md dosyasında', self.cli(self.old, 'doctor', '--human'))

    def test_doctor_in_a_copied_vault_does_not_claim_the_original_antigravity_bridge(self):
        # The copy keeps the state pin; its reinstall needs --replace, so doctor must not say "mine".
        self.bridge(self.old, 'antigravity')
        copy = self.root / 'Copied Brain'
        shutil.copytree(self.old, copy)
        target = self.home / '.gemini/config/GEMINI.md'
        target.write_text('# Kendi kuralım\n\n' + self.legacy_pointer() + '\n', encoding='utf-8')
        self.assertEqual(json.loads(self.cli(self.old, 'doctor'))['antigravity_pointer']['owner'], 'mine')
        self.assertEqual(json.loads(self.cli(copy, 'doctor'))['antigravity_pointer']['owner'], 'other')
        self.assertIn('Antigravity köprüsü bu kasaya ait değil', self.cli(copy, 'doctor', '--human'))

    def test_doctor_names_an_orphaned_pointer_and_uninstall_removes_it(self):
        # An older hooks.json restored without the handler still leaves the paths loaded in every workspace.
        self.bridge(self.old, 'antigravity')
        hooks = self.home / '.gemini/config/hooks.json'
        hooks.write_text(json.dumps({'custom-hook': {}}), encoding='utf-8')
        target = self.home / '.gemini/config/GEMINI.md'
        target.write_text('# Kendi kuralım\n\n' + self.legacy_pointer() + '\n', encoding='utf-8')
        before = snapshot(self.home)
        report = json.loads(self.cli(self.old, 'doctor'))
        self.assertEqual(report['antigravity_pointer'], {'status': 'legacy_paths', 'owner': 'absent'})
        self.assertNotIn('global_bridge_paths', report)  # bridge_installed update steps stay tied to handlers
        self.assertIn('bridge --harness antigravity --uninstall', self.cli(self.old, 'doctor', '--human'))
        self.assertEqual(snapshot(self.home), before)
        self.cli(self.old, 'bridge', '--harness', 'antigravity', '--uninstall')
        self.assertEqual(target.read_text(encoding='utf-8'), '# Kendi kuralım\n')
        self.assertEqual(json.loads(hooks.read_text(encoding='utf-8')), {'custom-hook': {}})
        self.assertNotIn('antigravity_pointer', json.loads(self.cli(self.old, 'doctor')))

    def test_doctor_points_to_the_owning_vault_when_another_vault_holds_the_handler(self):
        other, other_state = self.root / 'Other Brain', self.root / 'other state'
        other.mkdir()
        done = install(other, other_state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.bridge(other, 'antigravity')
        target = self.home / '.gemini/config/GEMINI.md'
        target.write_text(self.legacy_pointer() + '\n', encoding='utf-8')
        report = json.loads(self.cli(self.old, 'doctor'))
        self.assertEqual(report['antigravity_pointer'], {'status': 'legacy_paths', 'owner': 'other'})
        human = self.cli(self.old, 'doctor', '--human')
        self.assertIn('Antigravity köprüsü bu kasaya ait değil', human)
        self.assertNotIn('--uninstall bloğu kaldırır', human)

    def run_installed_startup(self, workspaces, conversation):
        # Run the PreInvocation command exactly as the scratch install wrote it, from the hooks.json folder.
        hooks = self.home / '.gemini/config/hooks.json'
        command = json.loads(hooks.read_text(encoding='utf-8'))['beyin-v3-bridge']['PreInvocation'][0]['command']
        payload = {'conversationId': conversation, 'workspacePaths': [str(p) for p in workspaces], 'invocationNum': 0}
        # The limit only guards against a hang. On a loaded Windows runner the first PowerShell start
        # of this command has taken more than 60 s (the whole module of 13 tests takes about 200 s there).
        done = subprocess.run(command, shell=True, input=json.dumps(payload).encode('utf-8'),
                              capture_output=True, env=self.env, cwd=hooks.parent, timeout=180)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.decode('utf-8'))

    def test_installed_handler_gives_the_cli_the_pointer_names_only_in_a_bound_root(self):
        self.bridge(self.old, 'antigravity')
        anchor = 'Beyin bridge active'
        pointer = (self.home / '.gemini/config/GEMINI.md').read_text(encoding='utf-8')
        self.assertIn('"' + anchor + '"', pointer)
        unrelated = self.root / 'Unrelated'
        unrelated.mkdir()
        text = self.run_installed_startup([self.project], 'bound')['injectSteps'][0]['ephemeralMessage']
        self.assertTrue(text.startswith(anchor + '.'), text[:80])
        self.assertIn('Beyin CLI: ', text)
        self.assertIn(os.path.join('Örnek', 'beyin.py'), text)  # the installed vault, shell-quoted
        self.assertNotIn(anchor, json.dumps(self.run_installed_startup([unrelated], 'unrelated'), ensure_ascii=False))
        self.cli(self.old, 'bridge', '--harness', 'antigravity', '--project-root', self.project,
                 '--event', 'SessionStart', '--context-chars', '0', '--install')
        self.assertEqual(self.run_installed_startup([self.project], 'budget-zero'), {})

    @unittest.skipIf(os.name == 'nt', 'POSIX file permissions required')
    def test_unreadable_optional_settings_do_not_change_doctor(self):
        self.bridge(self.old, 'claude')
        target = self.home / '.claude/settings.json'
        raw = target.read_bytes()
        mode = target.stat().st_mode
        target.chmod(0)
        self.addCleanup(target.chmod, mode)
        try:
            target.read_bytes()
        except PermissionError:
            pass
        else:
            self.skipTest('current user bypasses file permissions')
        self.assertNotIn('global_bridge_paths', json.loads(self.cli(self.old, 'doctor')))
        target.chmod(mode)
        self.assertEqual(target.read_bytes(), raw)


if __name__ == '__main__':
    unittest.main()
