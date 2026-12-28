"""Installation as a user or an agent does it: source, release, recovery and rollback."""
import hashlib
import importlib.util
from importlib.machinery import SourceFileLoader
import json
from pathlib import Path, PureWindowsPath
import unittest
from unittest.mock import patch
import zipfile

from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import (BUILDER, INSTALLER, ROOT, ScratchDirectory, install, isolated_env,
                                patient_hook, run_python, snapshot)

def load_script(path):
    spec = importlib.util.spec_from_file_location('test_' + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

class VaultCase(unittest.TestCase):
    NAME = 'vault'

    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / self.NAME, self.root / 'state'
        self.vault.mkdir()

    def seed(self, name, content='# instructions\n'):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode('utf-8'))
        return path

class StoreCase(VaultCase):
    def setUp(self):
        super().setUp()
        from beyin_v3 import MemoryStore
        self.store = MemoryStore(self.state, self.vault)
        self.addCleanup(self.store.close)

class ProductCase(VaultCase):
    NAME = 'Synthetic Beyin Ölçüm'

    def setUp(self):
        super().setUp()
        self.env = isolated_env(self.root / 'home')

    def done(self, result):
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        return result

class InstalledVault(ProductCase):
    NAME = 'vault'
    FILES = {}

    def setUp(self):
        super().setUp()
        self.env['BEYIN_UPDATES_OFF'] = '1'
        for relative, text in self.FILES.items():
            self.seed(relative, text)
        self.done(install(self.vault, self.state, self.env))

    def output(self, *arguments, code=0, process=False, env=None):
        done = (run_python(self.vault / 'beyin.py', arguments, self.vault, env or self.env) if process else
                beyin_here(self.vault, env or self.env, *arguments))
        self.assertEqual(done.returncode, code, done.stderr.decode('utf-8', errors='replace'))
        self.assertTrue(code or not done.stderr, done.stderr)
        return (done.stderr if code else done.stdout).decode('utf-8')

    def beyin(self, *arguments, **options):
        return json.loads(self.output(*arguments, '--json', **options))

    def human(self, command, **options):
        return self.output(command, '--human', **options)

    def session_start(self, process=False, launcher=None):
        payload = {'hook_event_name': 'SessionStart', 'session_id': 'synthetic-refs', 'prompt': 'Kuvars kayitlari',
                   'event_id': 'start', 'cwd': str(self.vault)}
        hook = self.vault / '.claude/scripts/beyin_v3_hook.py'
        run = run_python if process else run_here
        result = run(launcher or (hook if process else patient_hook(self.root, hook)),
                     ['--vault', self.vault, '--state', self.state, '--harness', 'claude'], self.vault, self.env, payload)
        return self.done(result).stdout.decode('utf-8')

class ProductInstallationTest(ProductCase):
    def installed(self):
        return self.done(install_here(self.vault, self.state, self.env, '--version', '3.0.0'))

    def command(self, *args, payload=None):
        return json.loads(self.done(run_python(self.vault / 'beyin.py', args, self.vault, self.env, payload)).stdout)

    def here(self, *args):
        return json.loads(self.done(beyin_here(self.vault, self.env, *args)).stdout)

    def test_plan_manifest_uses_portable_paths_under_windows_path_semantics(self):
        installer = load_script(INSTALLER)
        original_relative = Path.relative_to

        def windows_relative(path, *args, **kwargs):
            return PureWindowsPath(*original_relative(path, *args, **kwargs).parts)
        with patch.object(Path, 'relative_to', windows_relative):
            plan = installer.install(self.vault, self.state, plan_only=True)
        self.assertIn('.claude/settings.local.json', plan['planned'])
        self.assertIn('.codex/hooks.json', plan['manifest']['files'])
        self.assertTrue(all('\\' not in name for name in plan['planned']))
        seed = installer.PERSON_TEMPLATE_PATH
        self.assertIn(seed, plan['planned'])
        self.assertNotIn(seed, plan['manifest']['files'])
        self.assertEqual(set(plan['planned']) - {seed}, set(plan['manifest']['files']))

    def test_installer_retry_recovers_before_root_entrypoint_exists(self):
        installer = load_script(INSTALLER)
        original_exec = SourceFileLoader.exec_module

        def crash(phase, index=None):
            if phase == 'after_replace' and index == 0:
                raise OSError('Synthetic first install interruption')

        def load_with_fault(loader, module):
            original_exec(loader, module)
            if module.__name__ == 'beyin_install_transaction':
                module.transaction_hook = crash
        with patch.object(SourceFileLoader, 'exec_module', load_with_fault), self.assertRaises(OSError):
            installer.install(self.vault, self.state)
        self.assertFalse((self.vault / 'beyin.py').exists())
        self.assertTrue((self.state / 'update-journal.json').exists())
        note = self.seed('user-after-interruption.md', 'Synthetic note created while installation was interrupted.')
        installer.install(self.vault, self.state)
        self.assertEqual((self.vault / '.beyin-version').read_text().strip(),
                         (ROOT / 'VERSION').read_text(encoding='utf-8-sig').strip())
        self.assertTrue((self.vault / 'beyin.py').is_file())
        self.assertFalse((self.state / 'update-journal.json').exists())
        self.assertEqual(note.read_text(), 'Synthetic note created while installation was interrupted.')

    def build_release(self, *args):
        package = self.root / 'release.zip'
        self.done(run_python(BUILDER, ['--output', package, *args], self.root, self.env))
        expected = hashlib.sha256(package.read_bytes()).hexdigest()
        self.assertEqual((self.root / 'release.zip.sha256').read_text(encoding='utf-8'), f'{expected}  release.zip\n')
        return package

    def test_release_builder_defaults_to_the_version_file_and_writes_the_checksum(self):
        with zipfile.ZipFile(self.build_release()) as archive:
            manifest = json.loads(archive.read('manifest.json'))
        self.assertEqual(manifest['version'], (ROOT / 'VERSION').read_text(encoding='utf-8-sig').strip())

    def test_extracted_release_installs_over_the_stock_files_of_v2(self):
        workers = [self.seed('.claude/scripts/' + name, (ROOT / 'template/.claude/scripts' / name).read_bytes())
                   for name in ('flush.py', 'compile.py')]
        skill = self.seed('.claude/skills/beyin-doktor/SKILL.md',
                          (ROOT / 'template/.claude/skills/beyin-doktor/SKILL.md').read_bytes())
        self.seed('.beyin-version', '2.3.0')
        extracted = self.root / 'extracted'
        with zipfile.ZipFile(self.build_release('--version', '3.0.1')) as archive:
            archive.extractall(extracted)
        self.done(run_python(extracted / 'scripts/install_v3.py', ['--vault', self.vault, '--state', self.state],
                             extracted, self.env))
        for worker in workers:
            self.assertIn(b'BEYIN_V3_LEGACY_RETIRED', worker.read_bytes())
        self.assertEqual(skill.read_bytes(), (self.vault / '.agents/skills/beyin-doktor/SKILL.md').read_bytes())
        self.assertEqual((self.vault / '.beyin-version').read_text().strip(), '3.0.1')

    def test_clean_install_entrypoint_version_skills_and_doctor(self):
        self.installed()
        self.assertEqual((self.vault / '.beyin-version').read_text(encoding='utf-8').strip(), '3.0.0')
        for name in ('beyin', 'beyin-doktor', 'beyin-guncelle'):
            canonical = self.vault / '.agents/skills' / name / 'SKILL.md'
            mirror = self.vault / '.claude/skills' / name / 'SKILL.md'
            self.assertEqual(canonical.read_bytes(), mirror.read_bytes())
            self.assertIn('beyin.py', canonical.read_text(encoding='utf-8'))
        self.assertIn('pending_events', self.command('doctor'))
        instructions = (self.vault / 'AGENTS.md').read_text(encoding='utf-8')
        for name in ('beyin-doktor', 'beyin-guncelle'):
            self.assertIn(name, instructions)

    def test_custom_sources_settings_skills_preserved_on_install_and_reinstall(self):
        note = self.seed('custom.md', 'Synthetic personal source retained.\n')
        skill = self.seed('.agents/skills/custom/SKILL.md', 'Synthetic custom skill retained.\n')
        custom = {'permissions': {'allow': ['Read']}, 'synthetic': 'ölçüm'}
        config = self.seed('.claude/settings.local.json', json.dumps(custom, ensure_ascii=False))
        self.installed()
        new = json.loads(config.read_text(encoding='utf-8'))
        extra = {'hooks': [{'type': 'command', 'command': 'synthetic-user-added-handler'}]}
        new['hooks'].setdefault('SessionStart', []).append(extra)
        config.write_text(json.dumps(new, ensure_ascii=False), encoding='utf-8')
        self.installed()
        final = json.loads(config.read_text(encoding='utf-8'))
        self.assertEqual((final['permissions'], final['synthetic']), (custom['permissions'], custom['synthetic']))
        self.assertIn(extra, final['hooks']['SessionStart'])
        self.assertEqual(note.read_text(), 'Synthetic personal source retained.\n')
        self.assertEqual(skill.read_text(), 'Synthetic custom skill retained.\n')

    def test_bundled_skill_name_collision_preserves_user_content(self):
        skill = self.seed('.agents/skills/beyin/SKILL.md', 'User-owned existing beyin skill.\n')
        result = install(self.vault, self.state, self.env)
        self.assertNotEqual(result.returncode, 0, 'Same-name user skill must be an explicit conflict')
        self.assertEqual(skill.read_text(), 'User-owned existing beyin skill.\n')
        self.assertFalse((self.vault / '.beyin-version').exists(), 'Conflicted install cannot stamp success')

    def test_installed_first_note_task_receipt_workflow(self):
        self.installed()
        task = {'id': 'first-task', 'kind': 'task', 'revision': 1, 'status': 'active', 'project': 'demo'}
        note = self.seed('task.md', '---\n' + json.dumps(task) + '\n---\nDemo spectroscope next step is calibration.\n')
        self.command('sync')
        context = self.command('context', 'Demo spectroscope', '--project', 'demo')
        self.assertIn('first-task', [record['id'] for record in context['records']])
        self.command('task-update', payload={'id': 'first-task', 'expected_revision': 1, 'changes': {'status': 'done'}})
        self.assertIn('"done"', note.read_text())
        receipt = self.command('receipt', payload={'event_id': 'product-first-run', 'refs': ['task.md'],
                                                   'summary': 'Synthetic calibration marked done.'})
        self.assertTrue((self.vault / receipt['source']).is_file())

    def test_context_no_sync_reads_existing_index_without_mutation(self):
        def context():
            before = snapshot(self.vault), snapshot(self.state)
            answer = self.here('context', 'Quartz read-only context', '--project', 'demo', '--no-sync')
            self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)
            return answer
        self.installed()
        note = self.seed('indexed.md', '---\n' + json.dumps({'id': 'indexed-note', 'project': 'demo'}) +
                         '\n---\nQuartz read-only context remains source-backed.\n')
        self.here('sync')
        found = context()
        self.assertEqual([record['id'] for record in found['records']], ['indexed-note'])
        self.assertEqual(found['source_sync'], {'status': 'skipped', 'reason': 'explicit_no_sync'})
        for change in (lambda: self.seed('indexed.md', note.read_text(encoding='utf-8').replace('remains', 'changed')),
                       note.unlink):
            change()
            stale = context()
            self.assertEqual((stale['records'], stale['stale_count']), ([], 1))

    def test_v2_sources_retained_and_old_writer_handlers_retired(self):
        sources = {'daily/2026-01-01.md': 'Legacy starlight daily source.',
                   'knowledge/legacy.md': 'Legacy starlight knowledge source.',
                   '🔮 850-Companion/Last-Session.md': '# Son Oturum\nLegacy starlight companion source.'}
        for name, body in sources.items():
            self.seed(name, body)
        self.seed('.beyin-version', '2.3.0\n')

        def handlers(*commands):
            return json.dumps({'hooks': {'SessionStart': [{'hooks': [
                {'type': 'command', 'command': command} for command in commands]}]}})
        config = self.seed('.claude/settings.json', handlers(
            '"${CLAUDE_PROJECT_DIR}/.claude/hooks/session-start.sh"', 'synthetic-custom-command'))
        codex = self.seed('.codex/hooks.json', handlers(
            "bash '/synthetic/vault/.codex/hooks/session-start.sh'", 'synthetic-codex-command'))
        self.installed()
        for name, body in sources.items():
            self.assertEqual((self.vault / name).read_text(encoding='utf-8'), body)
        text = codex.read_text(encoding='utf-8')
        self.assertNotIn('.codex/hooks/session-start.sh', text)
        self.assertIn('synthetic-codex-command', text)
        self.here('sync')
        context = self.here('context', 'Legacy starlight')
        self.assertTrue(set(sources).issubset({record['source'] for record in context['records']}))
        text = json.dumps(json.loads(config.read_text())['hooks']['SessionStart'])
        self.assertNotIn('session-start.sh', text)
        self.assertIn('synthetic-custom-command', text)

    def test_initial_v2_upgrade_rollback_restores_legacy_system_and_keeps_new_note(self):
        hook = {'type': 'command', 'command': '"${CLAUDE_PROJECT_DIR}/.claude/hooks/session-start.sh"'}
        originals = {'.beyin-version': b'2.3.0\n',
                     '.claude/settings.json': json.dumps({'hooks': {'SessionStart': [{'hooks': [hook]}]}}).encode(),
                     '.claude/scripts/flush.py': (ROOT / 'template/.claude/scripts/flush.py').read_bytes()}
        for name, content in originals.items():
            self.seed(name, content)
        self.installed()
        note = self.seed('created-after-upgrade.md', 'New user note must survive rollback.\n')
        self.assertEqual(self.here('rollback')['status'], 'rolled_back')
        self.assertEqual({name: (self.vault / name).read_bytes() for name in originals}, originals)
        self.assertEqual(note.read_text(), 'New user note must survive rollback.\n')

    def test_fresh_install_rollback_is_honest_uninstall_not_invented_prior_version(self):
        self.installed()
        note = self.seed('new-note.md', 'Fresh user note retained.\n')
        self.assertEqual(self.command('rollback')['status'], 'uninstalled')
        self.assertFalse((self.vault / '.beyin-version').exists())
        self.assertFalse((self.vault / 'beyin.py').exists())
        self.assertEqual(note.read_text(), 'Fresh user note retained.\n')

    def test_cached_stock_legacy_worker_paths_are_inert_after_cutover(self):
        self.seed('.beyin-version', '2.3.0\n')
        scripts = '.claude/scripts/'
        flush, compiler, _ = [self.seed(scripts + name, (ROOT / 'template' / scripts / name).read_bytes())
                              for name in ('flush.py', 'compile.py', '_portalock.py')]
        self.installed()
        before = snapshot(self.vault), snapshot(self.state)
        for worker, args in ((flush, ['--hook-input', 'missing-synthetic-input.json', '--reason', 'sessionend']),
                             (compiler, ['--dry-run'])):
            self.done(run_python(worker, args, self.vault, self.env))
            self.assertIn(b'BEYIN_V3_LEGACY_RETIRED', worker.read_bytes())
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    def test_verified_install_and_first_session(self):
        text = (ROOT / 'beyin.md').read_text(encoding='utf-8')
        for phrase in ('releases/latest', '.zip.sha256', 'install_v3.py --vault', 'beyin.py doctor --human',
                       'beyin.py preferences --human', 'notlarini silme', '.agents/skills/beyin/SKILL.md',
                       'yeni bir oturum', 'dogrulandi" deme'):
            self.assertIn(phrase, text)
        self.assertNotIn('git reset --hard', text)

    def test_windows_hook_renderer_writes_turkish_paths_to_a_cp1252_pipe(self):
        self.vault = self.seed('kasa-Şule/Not.md', 'Selam').parent
        script = ROOT / 'template/.claude/scripts/render_codex_hooks.py'
        env = dict(self.env, PYTHONIOENCODING='cp1252', PYTHONUTF8='0')
        done = self.done(run_python(script, ['--vault', self.vault, '--platform', 'windows'], self.root, env))
        self.assertIn(self.vault.name, done.stdout.decode('utf-8'))
        self.assertTrue((self.vault / '.codex/hooks.json').is_file())

if __name__ == '__main__':
    unittest.main()
