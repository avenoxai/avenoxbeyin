"""Human entrypoint smoke: a novice sees an honest short status, tools retain JSON."""
import importlib.util, io, hashlib, json, os
from pathlib import Path
import shutil, subprocess, sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from v3_package_helpers import ScratchDirectory, build_package, install, isolated_env, run_python, snapshot
ROOT = Path(__file__).resolve().parents[1]
from v3_in_process import install_here, run_here
sys.path.append(str(ROOT / 'template/.claude/scripts'))  # beyin_v3_human, as beside an installed beyin.py

def load_entry(name='beyin_entry'):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

class InstalledCase(unittest.TestCase):
    def includes(self, text, *parts):
        for part in parts:
            self.assertIn(part, text)
    vault_name = 'vault'

    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory(prefix='v3-installed-'))).resolve()
        self.home = self.root / 'home'
        self.env = isolated_env(self.home)
        self.vault, self.state = self.root / self.vault_name, self.root / 'state'
        self.vault.mkdir()
        self.install()
    def install(self):
        done = install(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
    def beyin_at(self, cwd, *args):
        done = run_here(self.vault / 'beyin.py', args, cwd, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done
    def beyin(self, *args):
        return self.beyin_at(self.vault, *args).stdout.decode()
    def beyin_json(self, *args):
        return json.loads(self.beyin(*args, '--json'))
    def doctor(self):
        return self.beyin_json('doctor')
    def observe(self, *clients):
        folder = self.state / 'hook-done'
        folder.mkdir(parents=True, exist_ok=True)
        for client in clients:
            key = hashlib.sha256(f'{client}:SessionStart'.encode()).hexdigest()
            (folder / f'{key}.json').write_text(json.dumps(
                {'harness': client, 'event': 'SessionStart', 'session': 'synthetic', 'at': 1}), encoding='utf-8')

class EntryPresentationTest(InstalledCase):
    def test_version_flag_prints_the_installed_version_without_opening_state(self):
        vault, state, env = self.vault, self.state, self.env
        stamp = (vault / '.beyin-version').read_text(encoding='utf-8').strip()
        shutil.rmtree(state)  # nothing may be read from or created in the state folder
        self.assertEqual(self.beyin('--version').strip(), 'Beyin ' + stamp)
        self.assertEqual(self.beyin_json('--version'), {'version': stamp})
        self.assertFalse(state.exists())
        (vault / '.beyin-version').unlink()
        missing = run_here(vault / 'beyin.py', ['--version'], vault, env)
        self.assertEqual((missing.returncode, missing.stdout), (1, b''))
        self.assertIn('bilinmiyor', missing.stderr.decode())
    def test_version_flag_reports_a_damaged_stamp_as_unknown(self):
        vault, env = self.vault, self.env
        legacy = dict(env, PYTHONIOENCODING='cp1252')  # a redirected Windows console
        stamps = {'bom': b'\xef\xbb\xbf3.22.0\n', 'second line': '3.22.0\nişaret\n'.encode(),
                  'escape': b'3.22.0\x1b[31m\n', 'not a version': b'latest\n', 'prerelease': b'3.22.0-rc1\n',
                  'non-ascii digits': '٣.٢٢.٠\n'.encode()}
        for name, stamp in stamps.items():
            (vault / '.beyin-version').write_bytes(stamp)
            for args in (['--version'], ['--version', '--json']):
                with self.subTest(stamp=name, args=args):
                    done = run_python(vault / 'beyin.py', args, vault, legacy)
                    self.assertEqual((done.returncode, done.stdout), (1, b''))
                    self.assertNotIn(b'Traceback', done.stderr)
                    self.assertIn(b'bilinmiyor', done.stderr)
                    if '--json' in args:
                        self.assertEqual(json.loads(done.stderr)['error'], 'VersionUnknown')
    def test_human_mode_prints_unshaped_results_and_shows_usage_errors(self):
        (self.vault / 'Synthetic.md').write_text('# Synthetic\nQuartz shape canary.', encoding='utf-8')
        records = self.beyin_json('context', 'Quartz shape canary')['records']
        record = next(r['id'] for r in records if r['source'] == 'Synthetic.md')
        self.assertEqual(json.loads(self.beyin('history', record, '--human'))[0]['record_id'], record)
        usage = run_here(self.vault / 'beyin.py', ['receipt', '--event-id', 'x', '--human'], self.vault, self.env)
        self.assertEqual(usage.returncode, 2)
        self.assertIn('--summary or --summary-file is required', usage.stderr.decode())

    def test_human_moc_and_lint_say_what_happened(self):
        vault = self.vault
        (vault / 'knowledge').mkdir(exist_ok=True)

        def human(*args):
            return self.beyin(*args, '--human')
        (vault / 'knowledge/bir.md').write_text('# Bir\n', encoding='utf-8')
        self.assertIn('oluşturuldu: knowledge/MOC.md (1 not', human('moc'))
        # The second write returns status "updated", which is not a Beyin version update.
        (vault / 'knowledge/iki.md').write_text('# Iki\n', encoding='utf-8')
        self.assertIn('güncellendi: knowledge/MOC.md (2 not', human('moc'))
        self.assertIn('knowledge/iki.md', (vault / 'knowledge/MOC.md').read_text(encoding='utf-8'))
        self.assertIn('zaten güncel: knowledge/MOC.md (2 not', human('moc'))
        clean = human('lint', '--folder', 'knowledge')
        self.assertEqual(len(clean.splitlines()), 1, clean)
        self.assertIn('0 kırık, 0 belirsiz', clean)
        (vault / 'knowledge/sakli.md').write_text('---\nvisibility: private\n---\n# Sakli\n', encoding='utf-8')
        (vault / 'knowledge/bir.md').write_text('# Bir\n\n[[olmayan-hedef]]\n[[sakli]]\n', encoding='utf-8')
        text = human('lint', '--folder', 'knowledge')
        self.assertIn('1 kırık, 0 belirsiz', text)
        self.assertIn('  knowledge/bir.md:3 -> [[olmayan-hedef]]', text.splitlines())
        self.assertIn('giden 1 bağlantı kırık sayılmadı', text)
        self.assertNotIn('sakli', text)

    def test_project_companion_over_limit(self):
        project = self.vault / 'projects/demo'
        project.mkdir(parents=True)
        (project / 'Last-Session.md').write_text('x' * 3500, encoding='utf-8')
        text = self.beyin('doctor', '--human')
        line = next(line for line in text.splitlines() if 'projects/demo/Last-Session.md' in line)
        self.includes(line, '3500 karakter', 'bu proje dosyasını kapsamaz')
        self.assertNotIn('çalıştırmasını söyleyin', line)
        self.assertNotIn('projects/demo', self.beyin('companion-compact', '--dry-run', '--json'))

class EntryFormattingTest(unittest.TestCase):
    def test_human_mode_keeps_the_lists_and_settings_that_were_asked_for(self):
        entry = load_entry()
        cases = (('learn', {'candidates': [{'id': 'a1', 'candidate': 'Kira vadesi hatırlansın'}]}, 'Kira vadesi hatırlansın'),
                 ('workspace', {'status': 'ok', 'action': 'list', 'workspaces': [{'id': 'liman'}], 'count': 1}, 'liman'),
                 ('workspace', {'id': 'liman', 'rules_file': 'projects/liman/Kurallar.md'}, 'projects/liman/Kurallar.md'),
                 ('workspace', {'id': 'liman', 'status': 'archived', 'sources': ['notes/kira.md']}, 'notes/kira.md'),
                 ('chat-trace', {'enabled': False, 'config_valid': True}, '"enabled": false'),
                 ('chat-trace', {'status': 'dry_run', 'pending': [{'session': 'abc123'}]}, 'abc123'))
        for command, result, expected in cases:
            with self.subTest(command=command, expected=expected):
                self.assertIn(expected, entry.human_result(result, command))
    def test_a_removed_bridge_is_not_a_removed_beyin(self):
        entry = load_entry()
        text = entry.human_result({'status': 'uninstalled', 'harness': 'codex', 'hook_file': '/ev/.codex/hooks.json',
                                   'removed_count': 2, 'gemini_md_manual_cleanup': '/ev/GEMINI.md'}, 'bridge')
        self.assertIn('Global köprü kaldırıldı (codex)', text)
        self.assertIn('GEMINI.md elle temizlenmeli', text)
        self.assertNotIn('bu klasörden', text)
        self.assertIn('Beyin bu klasörden kaldırıldı', entry.human_result({'status': 'uninstalled'}, 'rollback'))

    def test_trust_review_names_only_the_clients_whose_hooks_changed(self):
        entry = load_entry()
        updated = {'status': 'updated', 'from_version': '3.10.0', 'version': '3.11.0', 'trust_review_required': True}
        kiro = entry.human_result(dict(updated, trust_review_files=['.kiro/hooks/beyin-v3.json']), 'update')
        self.assertIn('.kiro/hooks/beyin-v3.json', kiro)
        self.assertIn('Kiro: Agent Hooks', kiro)
        self.assertNotIn('Codex', kiro)
        both = entry.human_result(dict(updated, trust_review_files=['.kiro/hooks/beyin-v3.json', '.codex/hooks.json']),
                                  'update')
        self.assertLess(both.index('Codex: /hooks'), both.index('Kiro: Agent Hooks'))
        self.assertIn('Settings > Hooks', both)  # the desktop app has no /hooks
        # An updater from before the file list names no client rather than a wrong one.
        older = entry.human_result(updated, 'update')
        self.assertIn('kullandığın istemcide güven incelemesini', older)
        self.assertNotIn('Codex', older)
        self.assertNotIn('Hook tanımı', entry.human_result(dict(updated, trust_review_required=False), 'update'))
    def test_human_lint_limits_the_list_and_cleans_note_text(self):
        entry = load_entry()
        broken = [{'source': 'a.md', 'line': n, 'target': f'yok-{n}', 'raw': f'[[yok-{n}]]'} for n in range(1, 101)]
        broken[0]['raw'] = '[[yok\x1b[2J\nsahte satir]]'
        broken[1].update(target='iki', raw='[[iki#Baslik]]')  # the note exists, its heading does not
        result = {'status': 'issues_found', 'scanned_files_count': 4, 'total_links_count': 300,
                  'broken_links_count': 250, 'broken_links': broken, 'ambiguous_links_count': 1,
                  'ambiguous_links': [{'source': 'b.md', 'line': 7, 'target': 'plan', 'candidate_count': 2}],
                  'orphan_count': 3, 'withheld_targets_count': 0}
        lines = entry.human_result(result, 'lint').splitlines()
        self.assertIn('250 kırık, 1 belirsiz bağlantı, 3 yetim not', lines[0])
        self.assertIn('  a.md:1 -> [[yok?[2J / sahte satir]]', lines)
        self.assertIn('  a.md:2 -> [[iki#Baslik]]', lines)
        self.assertEqual(sum(line.startswith('  a.md:') for line in lines), 5)
        self.assertTrue(any(line.startswith('+245 tane daha') for line in lines), lines)
        self.assertIn('  b.md:7 -> plan (2 aday)', lines)
# The installer pins a resolved absolute path; this is one another OS wrote into a synced vault (#249).
FOREIGN_PIN = ('/home/ada/.local/state/beyin-v3/ab12' if sys.platform == 'win32' else
               chr(92).join(('C:', 'Users', 'ada', 'AppData', 'Local', 'beyin-v3', 'ab12')))

def pin(vault, value):
    path = vault / '.beyin-runtime.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    data['state'] = value
    path.write_text(json.dumps(data), encoding='utf-8')

def codes(location):
    return [warning.split(':', 1)[0] for warning in location['warnings']]

class CrossPlatformPinTest(InstalledCase):
    """A runtime pin from another OS (#249): beyin.py uses this machine's default state, a reinstall repins."""

    def test_installed_entry_and_doctor_read_a_bom_runtime_pin(self):
        runtime = self.vault / '.beyin-runtime.json'
        location = self.doctor()['state_location']
        self.assertEqual((Path(location['effective_state']).resolve(), location['pin_status']), (self.state, 'present'))
        bom_pin = b'\xef\xbb\xbf' + runtime.read_bytes()
        runtime.write_bytes(bom_pin)
        self.assertEqual((self.doctor()['state_location'], runtime.read_bytes()), (location, bom_pin))

    def test_installed_adapters_register_with_a_bom_runtime_pin(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node is required to execute the installed JavaScript adapters')
        driver = """
            import { pathToFileURL } from "node:url"
            const [path, harness, vault] = process.argv.slice(1)
            const plugin = await import(pathToFileURL(path).href)
            let hooks = {}
            if (harness === "opencode") {
              hooks = await plugin.BeyinV3({directory: vault})
            } else {
              plugin.default({on: (name, fn) => { hooks[name] = fn }, registerFlag: () => {}, getFlag: () => undefined})
            }
            console.log(JSON.stringify(Object.keys(hooks).sort()))
        """
        (self.vault / '.opencode/plugins/package.json').write_text('{"type":"module"}\n', encoding='utf-8')
        pin = self.vault / '.beyin-runtime.json'
        config, bom = pin.read_bytes(), b'\xef\xbb\xbf'
        paths = {'opencode': '.opencode/plugins/beyin-v3.js', 'omp': '.omp/hooks/pre/beyin-v3.ts',
            'pi': '.pi/extensions/beyin-v3.ts' }
        for harness, relative in paths.items():
            with self.subTest(harness=harness):
                path = self.vault / relative
                command = [node, '--input-type=module', '-e', driver, str(path), harness, str(self.vault)]
                expected = None
                for payload, absolute in ((config, True), (bom + config, True),
                        (bom + b'{"state":"relative/state"}', False)):
                    pin.write_bytes(payload)
                    result = subprocess.run(command, cwd=self.vault, env=self.env, capture_output=True, timeout=30)
                    if path.suffix == '.ts' and b'ERR_UNKNOWN_FILE_EXTENSION' in result.stderr:
                        self.skipTest('node cannot import the installed TypeScript extension')
                    self.assertEqual(result.returncode, 0, result.stderr)
                    hooks = json.loads(result.stdout)
                    if expected is None:
                        self.assertTrue(hooks)
                        expected = hooks
                    else:
                        self.assertEqual(hooks, expected if absolute else [])
                    self.assertEqual(pin.read_bytes(), payload)

    def test_foreign_pin_reads_the_default_state_and_doctor_names_it(self):
        pin(self.vault, FOREIGN_PIN)
        elsewhere = self.root / 'elsewhere'
        elsewhere.mkdir()
        for cwd in (self.vault, elsewhere):
            location = json.loads(self.beyin_at(cwd, 'doctor').stdout)['state_location']
            self.assertIn('pinned_state_not_absolute', codes(location))
            # This machine's default state lives under the isolated home, not under the working directory.
            self.assertIn(self.root / 'home', Path(location['effective_state']).parents)
        self.beyin_at(elsewhere, 'sync')
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertIn('mutlak bir yol değil', self.beyin_at(elsewhere, 'doctor', '--human').stdout.decode())
    def test_every_command_says_it_on_stderr_and_stdout_stays_the_result(self):
        # #205: the fallback was visible only in doctor; sync, context and receipt changed state silently.
        valid = self.beyin_at(self.vault, 'sync')
        self.assertNotIn(b'.beyin-runtime.json', valid.stderr, 'a usable pin adds nothing')
        pin(self.vault, FOREIGN_PIN)
        for argv in (['sync'], ['context', 'nebula'], ['sync', '--human']):
            with self.subTest(argv=argv):
                done = self.beyin_at(self.vault, *argv)
                stderr = done.stderr.decode()
                self.assertEqual(stderr.count('\n'), 1, stderr)
                self.includes(stderr, 'mutlak bir yol değil', 'install_v3.py')
                self.assertNotIn(b'mutlak bir yol degil', done.stdout)
                if '--human' not in argv:
                    json.loads(done.stdout)  # the JSON contract holds
    def test_explicit_state_is_used_and_the_foreign_pin_is_not_mentioned(self):
        # #1769: --state chooses the folder for this run, so there is no fallback to warn about.
        pin(self.vault, FOREIGN_PIN)
        before = (self.vault / '.beyin-runtime.json').read_bytes()
        chosen = self.root / 'secilen-state'
        for args in (['--state', str(chosen)], [f'--state={chosen}']):
            for command in (['init'], ['sync'], ['recover']):
                with self.subTest(args=args, command=command):
                    done = self.beyin_at(self.vault, *args, *command)
                    self.assertEqual(done.stderr, b'')
                    if command == ['init']:
                        self.assertEqual(json.loads(done.stdout)['state'], str(chosen))
        self.assertEqual((self.vault / '.beyin-runtime.json').read_bytes(), before)
        self.assertEqual(list((self.root / 'home').rglob('beyin-v3')), [], 'the default state folder is not touched')
    def test_messages_do_not_send_a_shared_vault_to_the_installer_or_reconcile(self):
        # #1768: each of these named only the step that takes the vault away from the other system.
        advice = 'iki işletim sistemi kullanıyorsa'
        self.assertNotIn(advice, self.beyin('doctor', '--human'))
        pin(self.vault, FOREIGN_PIN)
        doctor = run_here(self.vault / 'beyin.py', ['doctor', '--human'], self.vault, self.env)
        (line,) = [row for row in doctor.stdout.decode().splitlines() if 'hook-reconcile' in row]
        self.assertIn(advice, line)
        self.assertIn('MULTI-MACHINE.md', line)
        self.assertIn('--state', doctor.stderr.decode())
        entry = load_entry()
        self.assertIn(advice, entry.update_conflict_text('Unmanaged file conflict .beyin-runtime.json'))
        self.assertNotIn(advice, entry.update_conflict_text('Unmanaged file conflict .claude/scripts/notlarim.py'))

    @unittest.skipIf(sys.platform == 'win32', 'a colon is not a valid Windows path character')
    def test_absolute_posix_pin_with_colon_and_backslash_is_used_as_is(self):
        vault, state = self.root / 'other-vault', self.root / ('st:a' + chr(92) + 'te')
        vault.mkdir()
        installed = install_here(vault, state, self.env, '--version', '3.0.0', repeated=False)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        doctor = run_here(vault / 'beyin.py', ['doctor'], vault, self.env)
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        location = json.loads(doctor.stdout)['state_location']
        self.assertEqual((location['effective_state'], location['warnings']), (str(state), []))
    def test_reinstall_replaces_a_foreign_pin_and_keeps_protecting_an_edited_one(self):
        pin(self.vault, FOREIGN_PIN)
        installed = install_here(self.vault, self.state, self.env, '--version', '3.0.0', repeated=False)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        runtime = json.loads((self.vault / '.beyin-runtime.json').read_text(encoding='utf-8'))
        self.assertEqual(runtime['state'], str(self.state.resolve()))
        pin(self.vault, str(self.root / 'moved-state'))
        refused = install_here(self.vault, self.state, self.env, '--version', '3.0.0', repeated=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Reinstall conflict: managed file changed .beyin-runtime.json', refused.stderr.decode())
    def test_same_os_foreign_user_pin_uses_this_machine_default_state(self):
        if sys.platform != 'win32':
            self.skipTest('The regression is Windows user-profile path portability')
        expected = Path(self.env['LOCALAPPDATA']) / 'beyin-v3' / hashlib.sha256(
            str(self.vault.resolve()).encode()).hexdigest()[:16]
        foreign = Path('C:/Users/foreign-user/AppData/Local/beyin-v3') / expected.name
        pin(self.vault, str(foreign))
        location = self.doctor()['state_location']
        self.assertEqual(Path(location['effective_state']).resolve(), expected.resolve())
        self.assertIn('effective_state_differs', codes(location))
    def test_resolve_state_across_linux_macos_and_windows(self):
        cli = load_entry('beyin_v3')
        expected = cli.default_state(self.vault).resolve()
        key, changed = expected.name, 'fedcba9876543210'
        for pin in (Path(r'C:\Users\other\AppData\Local\beyin-v3') / key,
                    Path('/home/other/.local/state/beyin-v3') / key,
                    Path('/Users/other/Library/Application Support/beyin-v3') / key,
                    Path('/home/foreign/.local/state/beyin-v3') / changed):
            self.assertEqual(cli.resolve_state(self.vault, pin), expected)
        for custom in (self.root / 'custom-state', self.root / 'state/beyin-v3' / key, expected.parent / changed):
            self.assertEqual(cli.resolve_state(self.vault, custom), custom)
    def test_only_the_pin_may_differ(self):
        installer = load_entry('install_v3')
        baseline = json.dumps({'state': str(self.state.resolve()), 'schema': 1}).encode()
        def same(data):
            return installer.semantic_unchanged('.beyin-runtime.json', baseline, json.dumps(data).encode(), [])
        self.assertTrue(same({'state': FOREIGN_PIN, 'schema': 1}))
        self.assertFalse(same({'state': FOREIGN_PIN, 'schema': 2}))
        self.assertFalse(same({'state': FOREIGN_PIN, 'schema': 1, 'extra': True}))
        self.assertFalse(same({'state': str(self.root / 'moved-state'), 'schema': 1}))
        self.assertFalse(same({'schema': 1}))

class OlderCliTest(InstalledCase):
    """An interrupted update can leave this beyin.py beside the CLI of any older release: here one with the few names
    that 3.8.1 had."""
    CLI = '''
import importlib.util, pathlib
spec = importlib.util.spec_from_file_location('newer_cli', pathlib.Path(__file__).with_name('yeni_cli.py'))
newer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(newer)
load_engine, default_state = newer.load_engine, newer.default_state
def parser():
    return newer.parser()
def main(argv=None):
    return newer.main(argv)
'''
    def setUp(self):
        super().setUp()
        (self.vault / 'kahve.md').write_text('# Kahve\n\nOn beş gram.\n', encoding='utf-8')
        self.beyin('sync')
        cli = self.vault / '.claude/scripts/beyin_v3_cli.py'
        cli.replace(cli.with_name('yeni_cli.py'))
        cli.write_text(self.CLI, encoding='utf-8')
    def refusal(self, *args):
        done = run_here(self.vault / 'beyin.py', [*args, '--json'], self.vault, self.env)
        self.assertEqual(done.returncode, 1, done.stdout)
        return json.loads(done.stderr)
    def test_the_older_cli_answers_the_commands_it_knows(self):
        for args in (['doctor'], ['doctor', '--human'], ['context', 'kahve', '--human'], ['ara', 'kahve'], ['note-read', 'kahve.md']):
            with self.subTest(args=args):
                self.assertIn('kahve.md' if 'doctor' not in args else 'status', self.beyin(*args))
    def test_recovery_works_with_the_state_it_is_given(self):
        for args in (['recover'], ['durum']):
            with self.subTest(args=args):
                self.beyin(*args)
                self.beyin('--state', str(self.state), *args)
        self.assertIn('outside the vault', self.refusal('--state', str(self.vault / 'alt'), 'recover')['message'])
        if os.name != 'nt':
            self.assertIn('Windows drive', self.refusal('--state', 'C:/yok', 'recover')['message'])
    def test_a_moved_vault_and_a_refused_write_are_named(self):
        journal = self.state / 'update-journal.json'
        journal.write_text(json.dumps({'vault': str(self.root / 'eski'), 'operations': []}), encoding='utf-8')
        self.assertIn('belongs to another vault', self.refusal('recover')['message'])
        journal.write_text('{', encoding='utf-8')
        self.assertIn('error', self.refusal('recover'))

class DoctorEnvOverridesTest(InstalledCase):
    """#961: report only allowlisted toggles."""
    def setUp(self):
        super().setUp()
        self.clean_env = {k: v for k, v in self.env.items() if not k.upper().startswith('BEYIN_V3_')}
        self.clean_env['BEYIN_UPDATES_OFF'] = '1'
    def env_report(self, env, mode):
        done = run_here(self.vault / 'beyin.py', ['doctor', mode], self.vault, env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode()

    def test_environment_overrides_and_silence_when_unset(self):
        changes = dict(BEYIN_V3_RECEIPT_REMINDER='context', BEYIN_V3_ABSTAIN_COVERAGE='0.6')
        for supplied, expected in [(changes, changes), ({'BEYIN_V3_SKIP': ''}, {})]:
            env = dict(self.clean_env, **supplied)
            data = json.loads(self.env_report(env, '--json'))
            self.assertEqual((data['status'], data['env_overrides']), ('never_seen', expected))
            human = self.env_report(env, '--human')
            self.assertEqual(human.count('Ortam ayarları'), int(bool(expected)))
            for key, value in expected.items():
                self.assertIn(f'{key.removeprefix("BEYIN_V3_")}={value}', human)
    def test_doctor_env_overrides_strict_allowlist_blocks_unknown_and_secret_vars(self):
        env = dict(self.clean_env, BEYIN_V3_SKIP='1', BEYIN_V3_SECRET_TOKEN='xyz-secret-value',
                   BEYIN_V3_SESSION_ID='synthetic-session-id-999', BEYIN_INGEST_TOKEN='synthetic-ingest-secret',
                   TYPESAFE_API_KEY='synthetic-api-secret')
        machine = self.env_report(env, '--json')
        self.assertEqual(json.loads(machine)['env_overrides'], {'BEYIN_V3_SKIP': '1'})
        human = self.env_report(env, '--human')
        self.assertIn('SKIP=1', human)
        for forbidden in ('SECRET_TOKEN', 'xyz-secret-value', 'SESSION_ID', 'synthetic-session-id-999',
                          'synthetic-ingest-secret', 'synthetic-api-secret'):
            self.assertNotIn(forbidden, human + machine)

    def test_doctor_env_overrides_sanitizes_control_chars_newlines_bidi_and_bounds_length(self):
        env = dict(self.clean_env, BEYIN_V3_RECEIPT_REMINDER='context\nINJECTED_LINE\r\n',
                   BEYIN_V3_ABSTAIN_COVERAGE='\x1b[31m0.6\x07\u202e', BEYIN_V3_INTERNAL='x' * 120)
        machine = self.env_report(env, '--json')
        overrides = json.loads(machine)['env_overrides']
        self.assertEqual(overrides['BEYIN_V3_RECEIPT_REMINDER'], 'context INJECTED_LINE')
        self.assertEqual((overrides['BEYIN_V3_ABSTAIN_COVERAGE'], len(overrides['BEYIN_V3_INTERNAL'])), ('[31m0.6', 64))
        self.assertTrue(overrides['BEYIN_V3_INTERNAL'].endswith('...'))
        for value in overrides.values():
            self.assertLessEqual(len(value), 64)
            for bad in ('\n', '\r', '\x1b', '\x07', '\u202e'):
                self.assertNotIn(bad, value)
        text = self.env_report(env, '--human')
        env_lines = [line for line in text.splitlines() if line.startswith('Ortam ayarları (bilgi): ')]
        self.assertEqual(len(env_lines), 1, text)
        self.assertIn('INJECTED_LINE', env_lines[0])
        self.assertNotIn('INJECTED_LINE', '\n'.join(line for line in text.splitlines() if not line.startswith('Ortam ayarları (bilgi): ')))
        for bad in ('\x1b', '\x07', '\u202e'):
            self.assertNotIn(bad, text)
        cli = load_entry('beyin_v3')
        self.assertEqual(cli.read_env_overrides({'BEYIN_V3_INTERNAL': '\x00\x1b\n\r\t'}), {'BEYIN_V3_INTERNAL': '?'})
        entry = load_entry()
        rendered = entry.human_result(
            {'status': 'never_seen', 'env_overrides': {'BEYIN_V3_SKIP': '1\nRAW_INJECT\r\n' + 'z' * 80}}, 'doctor' )
        rendered_env_lines = [line for line in rendered.splitlines() if line.startswith('Ortam ayarları (bilgi): ')]
        self.assertEqual(len(rendered_env_lines), 1, rendered)
        self.assertNotIn('RAW_INJECT', '\n'.join(line for line in rendered.splitlines() if not line.startswith('Ortam ayarları (bilgi): ')))
        self.assertIn('...', rendered_env_lines[0])

class LeadingGlobalOptionsTest(unittest.TestCase):
    """Leading global options (--vault, --state, --json, --human) preserve subcommand detection (#955)."""

    @classmethod
    def setUpClass(cls):
        cls.root = Path(cls.enterClassContext(ScratchDirectory(prefix='v3-entry-'))).resolve()
        cls.vault, cls.state = cls.root / 'vault', cls.root / 'state'
        cls.vault.mkdir()
        cls.env = dict(isolated_env(cls.root / 'home'), BEYIN_UPDATES_OFF='1')
        installed = install_here(cls.vault, cls.state, cls.env, '--version', '3.0.0', repeated=False)
        if installed.returncode != 0:
            raise AssertionError(installed.stderr.decode('utf-8', errors='replace'))
    def run_entry(self, *args, payload=None):
        return run_here(self.vault / 'beyin.py', args, self.vault, self.env, payload)
    def output(self, *args):
        res = self.run_entry(*args)
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout.decode()

    def test_leading_options_keep_human_report(self):
        vault, state = str(self.vault), str(self.state)
        doctor = self.output('doctor', '--human')
        self.assertIn('Beyin 3.0.0', doctor)
        for args in [('--vault', vault, '--human'), ('--human', '--vault', vault, 'doctor'),
                     (f'--vault={vault}', 'doctor', '--human'), ('--vault', vault, '--human', 'doctor')]:
            self.assertEqual(self.output(*args), doctor)
        triage = self.output('triage', '--human')
        self.assertIn('Triage', triage)
        for args in [('--vault', vault, '--state', state), (f'--vault={vault}', f'--state={state}')]:
            self.assertEqual(self.output(*args, 'triage', '--human'), triage)

    def test_launcher_command_accepts_human_and_json_flags(self):
        for args in (['--human', 'launcher'], ['--json', 'launcher'], ['launcher', '--human']):
            with self.subTest(args=args):
                done = self.run_entry(*args)
                stderr = done.stderr.decode('utf-8', errors='replace')
                self.assertEqual(done.returncode, 0, stderr)
                self.assertNotIn('diye bir komut yok', stderr)
                self.assertNotIn('invalid choice', stderr)

    def test_vault_before_note_commands_preserves_json_contract(self):
        self.assertEqual(load_entry()._scan_leading_argv(['--', 'note-read', 'notes/a.md'])[0], 'note-read')
        source = 'notes/LeadingOpt.md'
        create_req = {'source': source, 'expected_sha256': None, 'content': '# Leading Option Test\n'}
        edited = self.run_entry('--vault', str(self.vault), 'note-edit', '--human', '--file', '-', payload=create_req)
        self.assertEqual(edited.returncode, 0, edited.stdout + edited.stderr)
        edit_data = json.loads(edited.stdout)
        self.assertEqual((edit_data['status'], edit_data['source']), ('written', source))
        for args in (('--vault', str(self.vault), 'note-read', source, '--human'),
            (f'--vault={self.vault}', '--human', 'note-read', source),
            ('--vault', str(self.vault), '--state', str(self.state), 'note-read', source, '--human'),):
            read = json.loads(self.output(*args))
            self.assertEqual((read['exists'], read['content']), (True, create_req['content']))
        for command, code, status in [(('note-read',), 64, 'usage_error'),
                                      (('homepage-create', '--file', 'missing.json'), 1, 'error')]:
            result = self.run_entry('--vault', str(self.vault), *command, '--human')
            self.assertEqual((result.returncode, result.stderr, json.loads(result.stdout)['status']), (code, b'', status))
    def test_vault_before_note_read_preserves_json_when_stdout_is_tty(self):
        note_path = self.vault / 'notes' / 'TtyRead.md'
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_path.write_bytes(b'# TTY Note\n')
        def tty(*args):
            def prepare():
                sys.stdout.isatty = lambda: True
            argv = ['--vault', self.vault, *args]
            result = run_here(self.vault / 'beyin.py', argv, self.vault, self.env, prepare=prepare)
            self.assertEqual((result.returncode, result.stderr), (0, b''))
            return json.loads(result.stdout)
        payload = tty('note-read', 'notes/TtyRead.md')
        self.assertEqual((payload['exists'], payload['content']), (True, '# TTY Note\n'))
        req_file = self.root / 'tty-edit.json'
        req_file.write_text(json.dumps({'source': 'notes/TtyRead.md', 'expected_sha256': payload['sha256'],
            'edits': [{'old': '# TTY Note', 'new': '# TTY Note Updated'}],
        }), encoding='utf-8')
        self.assertEqual(tty('note-edit', '--file', req_file)['status'], 'written')
        self.assertEqual(note_path.read_bytes(), b'# TTY Note Updated\n')
    def test_leading_state_and_vault_reach_the_entry_commands(self):
        # #1769: update, kapi and the others are dispatched here, not by the installed CLI's parser.
        other = self.root / 'baska-state'
        for args in (['--state', str(other)], [f'--state={other}'], ['--vault', str(self.vault), '--state', str(other)]):
            for command, expected in ((['durum'], 0), (['recover'], 0), (['rollback'], 1)):
                with self.subTest(args=args, command=command):
                    result = self.run_entry(*args, '--json', *command)
                    self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                    self.assertNotIn(b'invalid choice', result.stderr)
        inside = self.run_entry('--state', str(self.vault / 'icerde'), 'recover')
        self.assertEqual(inside.returncode, 1)
        self.assertIn('--state must be outside the vault', inside.stderr.decode())
        self.assertFalse((self.vault / 'icerde').exists())

    def test_entry_commands_get_the_given_state_and_their_own_arguments(self):
        entry = load_entry()
        other, calls = self.root / 'verilen-state', []
        kapi = SimpleNamespace(main=lambda argv, vault, state, **_: calls.append((argv, vault, state)) or 0)
        updater = SimpleNamespace(rollback=lambda vault, state: calls.append((['rollback'], vault, state)) or {},
                                  recover=lambda vault, state: calls.append((['recover'], vault, state)) or {},
                                  update=lambda vault, state, *_: calls.append((['update'], vault, state)) or {})
        original_path = sys.path[:]
        try:
            with patch.object(entry, '__file__', str(self.vault / 'beyin.py')), \
                 patch.dict(sys.modules, {'beyin_v3_kapi': kapi, 'beyin_v3_update': updater}), \
                 patch.object(sys, 'stdout', io.StringIO()), patch.dict(os.environ, self.env, clear=False):
                for command in (['durum', '--hepsi'], ['ayir'], ['kapi', 'baglam'], ['kapi', 'kaldir'], ['update'],
                                ['rollback'], ['recover']):
                    for leading, state in (([], self.state), (['--state', str(other)], other), ([f'--state={other}'], other),
                                           (['--state', str(self.root / 'x'), '--vault', str(self.vault), '--state', str(other)], other)):
                        with self.subTest(command=command, leading=leading):
                            calls.clear()
                            self.assertEqual(entry.main([*leading, *command]), 0)
                            self.assertEqual(calls, [(command, self.vault, state)])
        finally:
            sys.path[:] = original_path

    def second_vault(self, name):
        vault, state = self.root / name, self.root / (name + '-state')
        vault.mkdir()
        installed = install_here(vault, state, self.env, '--version', '3.0.0', repeated=False)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        return vault, state

    def test_entry_command_stops_at_the_state_of_another_vault(self):
        vault, state = self.second_vault('ikinci-kasa')
        for stage in ('kurulu', 'indeksli'):
            if stage == 'indeksli':
                self.assertEqual(run_here(vault / 'beyin.py', ['sync'], vault, self.env).returncode, 0)
            before = snapshot(state)
            for command in (['update', '--dismiss', '9.9.9'], ['ayir'], ['kapi', 'kaldir'], ['rollback']):
                with self.subTest(stage=stage, command=command):
                    result = self.run_entry('--state', str(state), '--json', *command)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertRegex(result.stderr.decode(), 'başka bir kasaya ait|belongs to another vault')
                    self.assertEqual(snapshot(state), before)
        fresh = self.run_entry('--state', str(self.root / 'yepyeni'), 'update', '--dismiss', '9.9.9')
        self.assertEqual(fresh.returncode, 0, fresh.stderr)
        self.assertTrue((self.root / 'yepyeni').is_dir())
    def test_a_copied_vault_cannot_claim_the_pinned_state_of_the_original(self):
        vault, state = self.second_vault('asil-kasa')
        copy = self.root / 'kopya-kasa'
        shutil.copytree(vault, copy)
        before = snapshot(state)
        for command in (['kapi', 'kur', '--istemci', 'claude'], ['update', '--dismiss', '9.9.9'], ['recover'], ['rollback']):
            with self.subTest(command=command):
                result = run_here(copy / 'beyin.py', ['--vault', str(copy), '--json', *command], copy, self.env)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('başka bir kasaya ait', json.loads(result.stderr)['message'])
                self.assertEqual(snapshot(state), before)
    def test_ownership_is_read_before_any_lock_and_from_a_pending_update(self):
        vault, _ = self.second_vault('dorduncu-kasa')
        indexed, pending = self.root / 'yalniz-indeks', self.root / 'yalniz-gunluk'
        made = run_here(vault / 'beyin.py', ['--state', str(indexed), 'init'], vault, self.env)
        self.assertEqual(made.returncode, 0, made.stderr)
        pending.mkdir()
        (pending / 'update-journal.json').write_text(json.dumps({'vault': str(vault), 'operations': []}), encoding='utf-8')
        for state in (indexed, pending):
            before = snapshot(state)
            for command in (['recover'], ['rollback'], ['update', '--dismiss', '9.9.9']):
                with self.subTest(state=state.name, command=command):
                    result = self.run_entry('--state', str(state), '--json', *command)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn('başka bir kasaya ait', json.loads(result.stderr)['message'])
                    self.assertEqual(snapshot(state), before)

    def test_leading_state_and_vault_flags_allow_update_rebind_state(self):
        vault_old, state_moved = self.second_vault('tasinacak-kasa')
        synced = run_here(vault_old / 'beyin.py', ['--state', str(state_moved), 'sync'], vault_old, self.env)
        self.assertEqual(synced.returncode, 0, synced.stderr)
        vault_new = self.root / 'tasinmis-kasa'
        vault_old.rename(vault_new)
        missing = str(self.root / 'missing.zip')
        for leading in (['--vault', str(vault_new)], ['--state', str(state_moved)]):
            with self.subTest(leading=leading):
                result = run_here(
                    vault_new / 'beyin.py',
                    [*leading, '--json', 'update', '--plan', '--rebind-state', '--package', missing],
                    vault_new, self.env,
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                payload = json.loads(result.stderr)
                self.assertEqual(payload.get('error'), 'FileNotFoundError', payload)
                self.assertNotIn('başka bir kasaya ait', payload.get('message', ''))
        for args in (
            ['--state', str(state_moved), '--json', 'update', '--dismiss', '9.9.9'],
            ['--state', str(state_moved), '--json', 'update', '--plan', '--package', './--rebind-state'],
        ):
            with self.subTest(refused=args):
                refused = run_here(vault_new / 'beyin.py', args, vault_new, self.env)
                self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
                self.assertIn('başka bir kasaya ait', json.loads(refused.stderr)['message'])
        # A vault that is still in its place keeps its state, whatever the flag says.
        other, state = self.second_vault('duran-kasa')
        self.assertEqual(run_here(other / 'beyin.py', ['sync'], other, self.env).returncode, 0)
        package = build_package(self.root / 'paket.zip', '9.9.9', self.env)
        before = snapshot(state)
        for plan in (['--plan'], []):
            refused = run_here(vault_new / 'beyin.py', ['--state', str(state), '--json', 'update', *plan, '--rebind-state',
                                                        '--package', str(package)], vault_new, self.env)
            self.assertEqual(refused.returncode, 1, refused.stdout)
            self.assertIn(str(other), json.loads(refused.stderr)['message'])
        self.assertEqual({k: v for k, v in snapshot(state).items() if 'lock' not in str(k)},
                         {k: v for k, v in before.items() if 'lock' not in str(k)})
        moved = run_here(vault_new / 'beyin.py', ['--state', str(state_moved), '--json', 'update', '--rebind-state',
                                                  '--package', str(package)], vault_new, self.env)
        self.assertEqual(moved.returncode, 0, moved.stderr)
        synced = run_here(vault_new / 'beyin.py', ['--json', 'sync'], vault_new, self.env)
        self.assertEqual(synced.returncode, 0, synced.stderr)

    def test_own_state_is_recognized_without_the_engine(self):
        entry = load_entry()
        def broken():
            raise ImportError('half replaced engine')
        cli = SimpleNamespace(load_engine=broken)
        entry._refuse_other_vaults_state(cli, self.vault, self.state)
        pending = self.root / 'kendi-gunlugu'
        pending.mkdir()
        (pending / 'update-journal.json').write_text(json.dumps({'vault': str(self.vault)}), encoding='utf-8')
        entry._refuse_other_vaults_state(cli, self.vault, pending)
    def test_short_json_flag_does_not_hide_the_other_values(self):
        vault, state = self.second_vault('besinci-kasa')
        before, refused = snapshot(self.state), self.run_entry('--j', '--vault', str(vault), 'jev', 'off')
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn(str(vault), json.loads(refused.stderr)['message'])
        self.assertEqual(snapshot(self.state), before)
        both = self.run_entry('--vault', str(vault), '--js', '--state', str(state), 'jev', 'status')
        self.assertEqual(both.returncode, 0, both.stderr)
    def test_another_vault_never_gets_the_pinned_state(self):
        vault, state = self.second_vault('ucuncu-kasa')
        before = snapshot(self.state), snapshot(state), snapshot(vault)
        for leading in (['--vault', str(vault)], [f'--v={vault}']):
            for command in (['jev', 'off'], ['doctor'], [], ['recover'], ['durum']):
                with self.subTest(leading=leading, command=command):
                    result = self.run_entry(*leading, '--json', *command)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn(str(vault), json.loads(result.stderr)['message'])
        self.assertEqual((snapshot(self.state), snapshot(state), snapshot(vault)), before)
        both = self.run_entry('--vault', str(vault), '--state', str(state), 'jev', 'status')
        self.assertEqual(both.returncode, 0, both.stderr)
    def test_yakala_and_web_refuse_leading_flags_and_say_so(self):
        other = self.root / 'secilen'
        for leading in (['--state', str(other)], ['--vault', str(self.vault)], [f'--st={other}']):
            for command in (['yakala', 'ekle', '--metin', 'merhaba'], ['web', 'durdur'],
                            ['yakala', '_ajan-worker', '--state', str(self.vault / 'icerde')]):
                with self.subTest(leading=leading, command=command):
                    before, result = snapshot(self.vault), self.run_entry(*leading, '--json', *command)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn(command[0] + ' komutu --state ve --vault almaz', json.loads(result.stderr)['message'])
                    self.assertEqual(snapshot(self.vault), before)
        self.assertFalse(other.exists())
    def test_kapi_setup_refuses_a_state_its_written_commands_cannot_name(self):
        other = self.root / 'kapi-state'
        for command in (['kapi', 'kur', '--istemci', 'claude'], ['bagla', str(self.root)]):
            with self.subTest(command=command):
                result = self.run_entry('--state', str(other), '--json', *command)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(str(self.state), json.loads(result.stderr)['message'])
        self.assertFalse(other.exists())
        own = self.run_entry('--state', str(self.state), '--json', 'kapi', 'kur', '--istemci', 'claude')
        self.assertEqual(own.returncode, 0, own.stdout + own.stderr)
    def test_empty_and_dash_led_values_are_read_as_typed(self):
        for args in (['--state=', 'update', '--dismiss', '1.2.3'], ['--vault=', 'recover'], ['--state', '', 'sync']):
            with self.subTest(args=args):
                result = self.run_entry('--json', *args)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn('boş olamaz', json.loads(result.stderr)['message'])
        outside = self.root / 'disarida'
        outside.mkdir()
        for args in (['--state=-cache'], ['--state', os.path.join('.', '-cache')]):
            with self.subTest(args=args):
                result = run_here(self.vault / 'beyin.py', [*args, 'init'], outside, self.env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)['state'], str(outside / '-cache'))
    def test_no_subcommand_with_vault_defaults_to_doctor_and_preserves_help_and_errors(self):
        for args in [('--vault', self.vault), (f'--vault={self.vault}',), ('--vault', self.vault, '--state', self.state)]:
            self.assertEqual(json.loads(self.output(*args))['status'], 'never_seen')
        self.assertIn('--vault VAULT', self.output('--vault', self.vault, '--help', '--tum'))
        dangling = self.run_entry('--vault')
        self.assertEqual(dangling.returncode, 2)
        self.assertIn('expected one argument', dangling.stderr.decode())
