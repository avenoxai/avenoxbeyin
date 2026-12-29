"""Moved global bridge paths are reported without changing user settings (#618)."""
import base64
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import unittest

from v3_bridge_test import OPENCODE_DRIVER, bridge
from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import (HANG_GUARD, INSTALLER, ScratchDirectory, isolated_env, run_as_python,
                                run_python, snapshot, build_package, rewrite_zip)

HARNESSES = ('claude', 'codex', 'antigravity', 'opencode')

class GlobalBridgeDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.home = self.root / 'home'
        self.env = isolated_env(self.home)
        self.old, self.vault = self.root / "Old Brain's Örnek", self.root / 'Moved Brain'
        self.state, self.project = self.root / 'machine state', self.root / 'Project'
        self.project.mkdir()
        self.install(self.old, self.state)
        self.files = {'claude': self.home / '.claude/settings.json', 'codex': self.home / '.codex/hooks.json',
                      'antigravity': self.home / '.gemini/config/hooks.json',
                      'opencode': self.home / '.config/opencode/beyin-v3-bridge.json'}
        self.gemini_md = self.home / '.gemini/config/GEMINI.md'

    def install(self, vault, state):
        vault.mkdir()
        done = install_here(vault, state, self.env, '--version', '3.0.0', cwd=self.root, repeated=False)
        self.assertEqual(done.returncode, 0, done.stderr)

    def cli(self, vault, *args, process=False):
        done = (run_python if process else run_here)(vault / 'beyin.py', args, self.root, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stderr, b'')
        return done.stdout.decode('utf-8')

    def doctor(self, vault=None):
        return json.loads(self.cli(vault or self.old, 'doctor'))

    def human(self, vault=None):
        return self.cli(vault or self.old, 'doctor', '--human')

    def bridge(self, vault, harness, *extra, process=False):
        return self.cli(vault, 'bridge', '--harness', harness, '--project-root', self.project,
                        '--event', 'SessionStart', *extra, '--install', process=process)

    def with_bom(self, path):
        path.write_text(path.read_text(encoding='utf-8-sig'), encoding='utf-8-sig')

    def write_command(self, harness, command):
        target = self.files[harness]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({'hooks': {'SessionStart': [{'hooks': [
            {'type': 'command', 'command': command, 'commandWindows': command}]}]}}), encoding='utf-8')

    def test_installed_bridge_move_and_explicit_reinstall(self):
        for harness in HARNESSES:
            self.bridge(self.old, harness)
            self.with_bom(self.files[harness])
        self.old.rename(self.vault)
        done = run_here(INSTALLER, ['--vault', self.vault, '--state', self.state, '--rebind-state'], self.root,
                        self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        before_home, before_vault = snapshot(self.home), snapshot(self.vault)
        report = json.loads(self.cli(self.vault, 'doctor', '--json', process=True))
        self.assertEqual(report['hook_paths']['status'], 'ok')
        paths = report['global_bridge_paths']
        self.assertEqual(paths['status'], 'stale', paths)
        self.assertEqual({row['harness'] for row in paths['stale']}, set(HARNESSES))
        before_state = snapshot(self.state)
        human = self.cli(self.vault, 'doctor', '--human')
        for harness in HARNESSES:
            self.assertIn('bridge --harness ' + harness, human)
        self.assertIn('--install', human)
        self.assertIn('beyin.py kapi kur', human)  # a bridge without project roots has no other repair
        self.assertEqual((snapshot(self.home), snapshot(self.vault), snapshot(self.state)),
                         (before_home, before_vault, before_state))
        for harness in HARNESSES:
            self.bridge(self.vault, harness)
        recovered = self.doctor(self.vault)
        self.assertEqual((recovered['global_bridge_paths']['status'], recovered['status']), ('ok', report['status']))
        self.assertNotIn('Genel köprü yolları', self.human(self.vault))

    def test_a_removed_python_is_reported_with_its_repair(self):
        gone = self.root / 'removed venv/bin/python3'
        for harness in HARNESSES:
            done = run_as_python(gone, self.old / 'beyin.py',
                                 ['bridge', '--harness', harness, '--project-root', self.project, '--install'],
                                 self.root, self.env)
            self.assertEqual(done.returncode, 0, done.stderr)
        before = snapshot(self.home)
        report = self.doctor()
        self.assertEqual(report['hook_paths']['status'], 'ok')  # the vault's own hooks were not touched
        paths = report['global_bridge_paths']
        self.assertEqual(paths['status'], 'stale', paths)
        self.assertEqual({(row['harness'], row['reason']) for row in paths['stale']},
                         {(harness, 'python_missing') for harness in HARNESSES})
        self.assertNotIn('removed venv', json.dumps(paths))
        human = self.human()
        self.assertIn('Python artık yok (bilgi): antigravity, claude, codex, opencode.', human)
        self.assertIn('beyin.py kapi kur', human)
        self.assertNotIn('eski kuruluma işaret ediyor', human)
        self.assertEqual(snapshot(self.home), before)
        for harness in HARNESSES:
            self.bridge(self.old, harness)
        self.assertEqual(self.doctor()['global_bridge_paths']['status'], 'ok')

    def test_update_steps_name_only_the_installed_bridge(self):
        self.bridge(self.old, 'claude')
        steps = [{'id': name, 'text': name, 'condition': 'bridge_installed:' + name} for name in ('claude', 'codex')]

        def add_steps(files):
            manifest = json.loads(files['manifest.json'])
            files['manifest.json'] = json.dumps(dict(manifest, after_update_steps=steps)).encode()

        release = build_package(self.root / 'release.zip', '3.0.1', self.env)
        package = rewrite_zip(release, self.root / 'update.zip', add_steps)
        done = beyin_here(self.old, self.env, 'update', '--package', package, '--json')
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        self.assertEqual([row['id'] for row in result['after_update_steps']], ['claude'])

    def test_bom_global_settings_are_used_for_bridge_install_and_uninstall(self):
        original = {'custom-setting': {'keep': True}}
        for harness in ('claude', 'codex', 'antigravity'):
            with self.subTest(harness=harness):
                target = self.files[harness]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(original), encoding='utf-8-sig')
                self.bridge(self.old, harness)
                installed = json.loads(target.read_text(encoding='utf-8'))
                self.assertEqual(installed['custom-setting'], original['custom-setting'])
                self.assertIn('beyin-v3-bridge' if harness == 'antigravity' else 'hooks', installed)
                self.with_bom(target)
                result = json.loads(self.cli(self.old, 'bridge', '--harness', harness, '--uninstall'))
                self.assertGreater(result['removed_count'], 0)
                self.assertEqual(json.loads(target.read_text(encoding='utf-8-sig')), original)

    @unittest.skipUnless(shutil.which('node'), 'node is required to execute the OpenCode plugin')
    def test_global_opencode_plugin_reads_bom_settings_without_broadening_scope(self):
        self.bridge(self.old, 'opencode')
        settings = self.files['opencode']
        plugin = settings.with_name('plugins') / 'beyin-v3-bridge.js'
        (plugin.parent / 'package.json').write_text('{"type":"module"}\n', encoding='utf-8')
        self.with_bom(settings)
        raw = settings.read_bytes()
        result = subprocess.run([shutil.which('node'), '--input-type=module', '-e', OPENCODE_DRIVER,
                                 str(plugin), str(self.project), str(self.home)],
                                capture_output=True, text=True, encoding='utf-8', env=self.env,
                                cwd=self.root, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(data['allowed'])
        self.assertEqual((data['blocked'], data['child']), ([], []))
        self.assertEqual(settings.read_bytes(), raw)

    def test_custom_client_configuration_directories(self):
        for harness, key, name in (('claude', 'CLAUDE_CONFIG_DIR', 'settings.json'),
                                   ('codex', 'CODEX_HOME', 'hooks.json')):
            self.env[key] = str(self.home / ('custom ' + harness))
            self.bridge(self.old, harness)
            self.assertTrue((Path(self.env[key]) / name).is_file())
            self.assertFalse(self.files[harness].exists())
        before = snapshot(self.home)
        self.assertEqual(self.doctor()['global_bridge_paths'], {'status': 'ok', 'checked': 2})
        self.assertEqual(snapshot(self.home), before)

    def test_another_vaults_bridge_and_invalid_or_missing_settings_are_not_reported(self):
        other = self.root / 'Other Brain'
        self.install(other, self.root / 'other state')
        self.bridge(other, 'claude')
        self.bridge(other, 'antigravity')
        self.gemini_md.write_text(self.legacy_pointer() + '\n', encoding='utf-8')
        report = self.doctor()
        self.assertNotIn('global_bridge_paths', report)
        self.assertEqual(report['antigravity_pointer'], {'status': 'legacy_paths', 'owner': 'other'})
        human = self.human()
        self.assertIn('Antigravity köprüsü bu kasaya ait değil', human)
        self.assertNotIn('--uninstall bloğu kaldırır', human)
        target = self.files['claude']
        for raw in (b'{invalid', b'[]', b'{"hooks": []}', b'\xff'):
            with self.subTest(raw=raw):
                target.write_bytes(raw)
                self.assertNotIn('global_bridge_paths', self.doctor())
                self.assertEqual(target.read_bytes(), raw)

    def test_encoded_commands_are_parsed_without_execution(self):
        marker, moved = self.root / 'must-not-run', self.root / "Moved Brain's"
        arguments = [sys.executable, str(moved / '.claude/scripts/beyin_v3_bridge.py'),
                     '--vault', str(moved), '--state', str(self.state), '--harness', 'codex']
        powershell = '& ' + ' '.join("'" + arg.replace("'", "''") + "'" for arg in arguments)
        powershell += "; New-Item '" + str(marker).replace("'", "''") + "'"
        self.write_command('codex', 'powershell.exe -EncodedCommand '
                           + base64.b64encode(powershell.encode('utf-16le')).decode())
        before = snapshot(self.home)
        report = self.doctor()['global_bridge_paths']
        self.assertEqual((report['status'], report['checked']), ('stale', 1))
        self.assertFalse(marker.exists())
        self.assertEqual(snapshot(self.home), before)
        self.assertNotIn(str(self.root), json.dumps(report))
        self.assertEqual(bridge.bridge_owner('codex', self.state, home=self.home)['state'], 'mine')

    def test_duplicate_or_incomplete_options_are_not_guessed(self):
        script = str(self.old / '.claude/scripts/beyin_v3_bridge.py')
        vault, state = ['--vault', str(self.old)], ['--state', str(self.state)]
        for arguments, checked in ((vault + ['--state'], None), (vault + state + state, None), (state, None),
                                   (vault + ['--state', 'relative-state'], None), (vault + state, 1)):
            self.write_command('claude', shlex.join([sys.executable, script, *arguments]))
            with self.subTest(arguments=arguments):
                report = bridge.global_bridge_paths(self.old, self.state, home=self.home)
                self.assertEqual(report and report['checked'], checked)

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
        before = snapshot(self.home), snapshot(self.old)
        self.assertEqual(self.doctor()['global_bridge_paths']['status'], 'ok')
        self.assertEqual((snapshot(self.home), snapshot(self.old)), before)

    def legacy_pointer(self):
        # The block 3.13 to 3.18.0 wrote into the user-level GEMINI.md.
        return ('<!-- beyin-v3-bridge:start -->\n## İsteğe bağlı Beyin köprüsü\n'
                f'Vault konumu (veri): "{self.old}"\n'
                'Bu bağlantı yalnız şu proje köklerinde ve alt klasörlerinde geçerlidir:\n'
                f'- "{self.project}"\nDiğer çalışma alanlarında bu yönergeyi uygulama.\n'
                '<!-- beyin-v3-bridge:end -->')

    def test_doctor_names_an_earlier_antigravity_pointer_without_rewriting_it(self):
        self.bridge(self.old, 'antigravity')
        current = self.gemini_md.read_text(encoding='utf-8')
        self.assertNotIn('antigravity_pointer', self.doctor())
        self.gemini_md.write_text('# Kendi kuralım\n\n' + self.legacy_pointer() + '\n', encoding='utf-8')
        self.with_bom(self.files['antigravity'])
        before = snapshot(self.home), snapshot(self.old)
        report = self.doctor()
        self.assertEqual(report['antigravity_pointer'], {'status': 'legacy_paths', 'owner': 'mine'})
        self.assertEqual(report['global_bridge_paths']['status'], 'ok')
        human = self.human()
        self.assertIn('Antigravity GEMINI.md dosyasında eski sürümden kalan köprü bloğu var', human)
        self.assertIn('bridge --harness antigravity ... --install', human)
        self.assertNotIn('Genel köprü yolları eski kuruluma', human)
        self.assertEqual((snapshot(self.home), snapshot(self.old)), before)
        # A copied vault keeps the state pin; its reinstall needs --replace, so doctor there must not say "mine".
        copy = self.root / 'Copied Brain'
        shutil.copytree(self.old, copy)
        self.assertEqual(self.doctor(copy)['antigravity_pointer']['owner'], 'other')
        self.assertIn('Antigravity köprüsü bu kasaya ait değil', self.human(copy))
        self.bridge(self.old, 'antigravity')
        self.assertEqual(self.gemini_md.read_text(encoding='utf-8'), '# Kendi kuralım\n\n' + current)
        self.assertNotIn('antigravity_pointer', self.doctor())
        self.assertNotIn('GEMINI.md dosyasında', self.human())

    def test_doctor_names_an_orphaned_pointer_and_uninstall_removes_it(self):
        # An older hooks.json restored without the handler still leaves the paths loaded in every workspace.
        self.bridge(self.old, 'antigravity')
        hooks = self.files['antigravity']
        hooks.write_text(json.dumps({'custom-hook': {}}), encoding='utf-8')
        self.gemini_md.write_text('# Kendi kuralım\n\n' + self.legacy_pointer() + '\n', encoding='utf-8')
        before = snapshot(self.home)
        report = self.doctor()
        self.assertEqual(report['antigravity_pointer'], {'status': 'legacy_paths', 'owner': 'absent'})
        self.assertNotIn('global_bridge_paths', report)  # bridge_installed update steps stay tied to handlers
        self.assertIn('bridge --harness antigravity --uninstall', self.human())
        self.assertEqual(snapshot(self.home), before)
        self.cli(self.old, 'bridge', '--harness', 'antigravity', '--uninstall')
        self.assertEqual(self.gemini_md.read_text(encoding='utf-8'), '# Kendi kuralım\n')
        self.assertEqual(json.loads(hooks.read_text(encoding='utf-8')), {'custom-hook': {}})
        self.assertNotIn('antigravity_pointer', self.doctor())

    def test_another_vault_owns_the_handler(self):
        other = self.root / 'Other Brain'
        self.install(other, self.root / 'other state')
        self.bridge(other, 'antigravity')
        self.gemini_md.write_text(self.legacy_pointer() + '\n', encoding='utf-8')
        self.assertEqual(self.doctor()['antigravity_pointer'], {'status': 'legacy_paths', 'owner': 'other'})
        human = self.human()
        self.assertIn('Antigravity köprüsü bu kasaya ait değil', human)
        self.assertNotIn('--uninstall bloğu kaldırır', human)

    def run_installed_startup(self, workspaces, conversation):
        # Run the PreInvocation command exactly as the scratch install wrote it, from the hooks.json folder.
        hooks = self.files['antigravity']
        command = json.loads(hooks.read_text(encoding='utf-8'))['beyin-v3-bridge']['PreInvocation'][0]['command']
        payload = {'conversationId': conversation, 'workspacePaths': [str(p) for p in workspaces], 'invocationNum': 0}
        # The limit only guards against a hang: the first PowerShell start has taken more than 60 s on Windows.
        done = subprocess.run(command, shell=True, input=json.dumps(payload).encode('utf-8'),
                              capture_output=True, env=self.env, cwd=hooks.parent, timeout=180)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.decode('utf-8'))

    def test_installed_handler_gives_the_cli_the_pointer_names_only_in_a_bound_root(self):
        self.bridge(self.old, 'antigravity')
        anchor = 'Beyin bridge active'
        self.assertIn('"' + anchor + '"', self.gemini_md.read_text(encoding='utf-8'))
        unrelated = self.root / 'Unrelated'
        unrelated.mkdir()
        text = self.run_installed_startup([self.project], 'bound')['injectSteps'][0]['ephemeralMessage']
        self.assertTrue(text.startswith(anchor + '.'), text[:80])
        self.assertIn('Beyin CLI: ', text)
        self.assertIn(os.path.join('Örnek', 'beyin.py'), text)  # the installed vault, shell-quoted
        self.assertNotIn(anchor, json.dumps(self.run_installed_startup([unrelated], 'unrelated'), ensure_ascii=False))
        self.bridge(self.old, 'antigravity', '--context-chars', '0')
        self.assertEqual(self.run_installed_startup([self.project], 'budget-zero'), {})

    @unittest.skipIf(os.name == 'nt', 'POSIX file permissions required')
    def test_unreadable_optional_settings_do_not_change_doctor(self):
        self.bridge(self.old, 'claude')
        target = self.files['claude']
        raw = target.read_bytes()
        mode = target.stat().st_mode
        target.chmod(0)
        self.addCleanup(target.chmod, mode)
        if os.access(target, os.R_OK):
            self.skipTest('current user bypasses file permissions')
        self.assertNotIn('global_bridge_paths', self.doctor())
        target.chmod(mode)
        self.assertEqual(target.read_bytes(), raw)

if __name__ == '__main__':
    unittest.main()
