"""Installation as a user or an agent does it: the source installer, an extracted release, the beyin.md recipe."""
import hashlib
import importlib.util
from importlib.machinery import SourceFileLoader
import json
import os
from pathlib import Path, PureWindowsPath
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from v3_in_process import beyin_here, install_here
from v3_package_helpers import (BUILDER, INSTALLER, ROOT, ScratchDirectory, build_package, inherited_env, install,
                                isolated_env, run_python, snapshot)
from v3_update_test import PreparedFolder

RECIPE = ROOT / 'beyin.md'
PLACEHOLDER = re.compile(r'<[^<>\s]+>')
PYC = f'%s.{sys.implementation.cache_tag}.pyc'
ENGINE = ('beyin_v3', 'beyin_v3_cli', 'beyin_v3_import_guard')


def load_installer():
    spec = importlib.util.spec_from_file_location('product_installer', INSTALLER)
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    return installer


class ProductCase(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-product-test-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.vault = self.base / 'Synthetic Beyin Ölçüm'
        self.vault.mkdir()
        self.state = self.base / 'state'
        self.env = isolated_env(self.base / 'home')

    def done(self, result):
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        return result

    def installed(self):
        return self.done(install_here(self.vault, self.state, self.env, '--version', '3.0.0'))

    def command(self, *args, payload=None):
        """One command of the installed beyin.py, as a process of its own."""
        return json.loads(self.done(run_python(self.vault / 'beyin.py', args, self.vault, self.env, payload)).stdout)

    def here(self, *args):
        return json.loads(self.done(beyin_here(self.vault, self.env, *args)).stdout)

    def seed(self, name, content):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode('utf-8'))
        return path


class ProductInstallationTest(ProductCase):
    def test_plan_manifest_uses_portable_paths_under_windows_path_semantics(self):
        installer = load_installer()
        original_relative = Path.relative_to

        def windows_relative(path, *args, **kwargs):
            return PureWindowsPath(*original_relative(path, *args, **kwargs).parts)
        # Keep actual filesystem operations native; emulate Windows serialization
        # only at relative-path boundaries, which feed the portable manifest.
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
        installer = load_installer()
        original_exec = SourceFileLoader.exec_module

        def crash(phase, index=None):
            if phase == 'after_replace' and index == 0:
                raise OSError('Synthetic first install interruption')

        def load_with_fault(loader, module):
            original_exec(loader, module)
            if module.__name__ == 'beyin_install_transaction':
                module.transaction_hook = crash
        with patch.object(SourceFileLoader, 'exec_module', load_with_fault):
            with self.assertRaises(OSError):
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

    def test_release_builder_defaults_to_the_version_file_and_writes_the_checksum(self):
        package = self.base / 'release.zip'
        self.done(run_python(BUILDER, ['--output', package], self.base, self.env))
        with zipfile.ZipFile(package) as archive:
            manifest = json.loads(archive.read('manifest.json'))
        self.assertEqual(manifest['version'], (ROOT / 'VERSION').read_text(encoding='utf-8-sig').strip())
        expected = hashlib.sha256(package.read_bytes()).hexdigest()
        self.assertEqual((self.base / 'release.zip.sha256').read_text(encoding='utf-8'), f'{expected}  release.zip\n')

    def test_extracted_release_installs_over_the_stock_files_of_v2(self):
        workers = [self.seed('.claude/scripts/' + name, (ROOT / 'template/.claude/scripts' / name).read_bytes())
                   for name in ('flush.py', 'compile.py')]
        skill = self.seed('.claude/skills/beyin-doktor/SKILL.md',
                          (ROOT / 'template/.claude/skills/beyin-doktor/SKILL.md').read_bytes())
        self.seed('.beyin-version', '2.3.0')
        extracted = self.base / 'extracted'
        with zipfile.ZipFile(build_package(self.base / 'release.zip', '3.0.1', self.env)) as archive:
            archive.extractall(extracted)
        self.done(run_python(extracted / 'scripts/install_v3.py', ['--vault', self.vault, '--state', self.state],
                             extracted, self.env))
        for worker in workers:
            self.assertIn(b'BEYIN_V3_LEGACY_RETIRED', worker.read_bytes())
        self.assertEqual(skill.read_bytes(), (self.vault / '.agents/skills/beyin-doktor/SKILL.md').read_bytes())
        # The version is the one in the release's manifest.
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
        self.assertEqual(final['permissions'], custom['permissions'])
        self.assertEqual(final['synthetic'], custom['synthetic'])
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


class InstallerCommandTest(ProductCase):
    def test_quoted_tilde_vault_and_state_open_in_the_home_folder(self):
        home = self.base / 'home'
        vault, elsewhere = home / 'kasa-Şule', home / 'baska'
        vault.mkdir()
        elsewhere.mkdir()
        self.done(run_python(INSTALLER, ['--vault', '~/kasa-Şule', '--state', '~/durum'], elsewhere,
                             dict(self.env, PYTHONUTF8='1')))
        pin = json.loads((vault / '.beyin-runtime.json').read_text(encoding='utf-8'))
        self.assertEqual(Path(pin['state']), home / 'durum')
        self.assertEqual(list(elsewhere.iterdir()), [])
        for name in ('.omp/hooks/pre/beyin-v3.ts', '.pi/extensions/beyin-v3.ts'):
            self.assertIn(json.dumps(str(vault)), (vault / name).read_text(encoding='utf-8'), name)

    def test_reconcile_hooks_answers_in_utf8_on_a_code_page_pipe(self):
        self.installed()
        pinned = self.base / 'özel-state-Şule'
        pinned.mkdir()
        runtime = self.vault / '.beyin-runtime.json'
        data = json.loads(runtime.read_text(encoding='utf-8-sig'))
        runtime.write_text(json.dumps(dict(data, state=str(pinned)), ensure_ascii=False), encoding='utf-8')
        command = ['--vault', self.vault, '--state', self.state, '--reconcile-hooks']
        env = dict(self.env, PYTHONUTF8='0', PYTHONIOENCODING='cp1252')
        done = self.done(run_python(INSTALLER, command, self.base, env))
        answer = json.loads(done.stdout.decode('utf-8'))
        self.assertIn('status', answer)
        self.assertIn('Şule', json.dumps(answer, ensure_ascii=False))

    def test_a_version_stamp_with_a_bom_is_replaced_and_another_version_is_still_a_conflict(self):
        # Notepad and PowerShell 5.1 write the BOM (#2209).
        def install_version(version):
            return install_here(self.vault, self.state, self.env, '--version', version)
        self.done(install_version('3.90.0'))
        stamp = self.vault / '.beyin-version'
        for old, new, end in (('3.90.0', '3.91.0', b'\n'), ('3.91.0', '3.92.0', b'\r\n')):
            stamp.write_bytes(b'\xef\xbb\xbf' + old.encode() + end)
            self.done(install_version(new))
            self.assertEqual(stamp.read_bytes(), new.encode() + b'\n')
        stamp.write_bytes(b'\xef\xbb\xbf3.89.0\n')
        refused = install_version('3.93.0')
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn(b'managed file changed .beyin-version', refused.stdout + refused.stderr)


def section(text, start, stop):
    """The recipe text from the heading line starting with `start` to the next `stop` heading."""
    lines = text.splitlines()
    begin = next(i for i, line in enumerate(lines) if line.startswith(start))
    end = next((i for i in range(begin + 1, len(lines)) if lines[i].startswith(stop)), len(lines))
    return '\n'.join(lines[begin:end])


def existing_v3_commands():
    """Every command line in the fenced blocks of the recipe's existing-V3 subsection."""
    part = section(RECIPE.read_text(encoding='utf-8'), '### 3b', '### ')
    blocks = re.findall(r'```[a-z]*\n(.*?)```', part, flags=re.S)
    return [line.strip() for block in blocks for line in block.splitlines() if line.strip()]


def pinned_state(vault):
    """The recipe's rule: the pin's state counts only when it already holds this machine's record."""
    try:
        data = json.loads((vault / '.beyin-runtime.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    value = data.get('state') if isinstance(data, dict) else None
    if isinstance(value, str) and Path(value).is_absolute() and (Path(value) / 'v3-install.json').is_file():
        return value
    return None


class InstallRecipeVerifiedPackageTest(unittest.TestCase):
    """beyin.md is what an agent follows to install or update Beyin in a folder that may come from another device, a
    shared vault or a cloned repository. Its commands for an existing V3 run only the verified package's code there,
    and still update the user's own older vault."""
    sent = received = None

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix='v3-recipe-')
        cls.addClassCleanup(folder.cleanup)
        cls.base = Path(folder.name)
        cls.version = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
        cls.package_zip = build_package(cls.base / 'dl' / f'beyin-v3-{cls.version}.zip', cls.version,
                                        cls.env('build'))
        cls.package = cls.base / 'paket'
        with zipfile.ZipFile(cls.package_zip) as archive:
            archive.extractall(cls.package)

    @classmethod
    def env(cls, name):
        home = cls.base / 'homes' / name
        values = isolated_env(home)
        values.update(XDG_STATE_HOME=str(home / '.local/state'), XDG_DATA_HOME=str(home / '.local/share'),
                      XDG_CONFIG_HOME=str(home / '.config'), BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1',
                      BEYIN_UPDATES_OFF='1', BROWSER=os.devnull)
        return inherited_env(**values)

    def follow_recipe(self, vault, env):
        """Run the existing-V3 commands from the vault root; stop at the first failure, as the recipe says."""
        commands = existing_v3_commands()
        self.assertTrue(commands, 'beyin.md 3b names no command')
        state = pinned_state(vault)
        values = {'<python>': sys.executable, '<gecici-paket>': str(self.package),
                  '<mutlak-vault-yolu>': str(vault), '<indirdigin-zip>': str(self.package_zip),
                  '<state-klasoru>': state or ''}
        results = []
        for line in commands:
            unknown = set(PLACEHOLDER.findall(line)) - set(values)
            self.assertFalse(unknown, 'unknown placeholder in beyin.md 3b: ' + line)
            words = [PLACEHOLDER.sub(lambda match: values[match.group()], word) for word in line.split()]
            if state and '--state' not in words and 'install_v3.py' in words[1]:
                words += ['--state', state]
            result = subprocess.run(words, cwd=vault, env=env, capture_output=True, timeout=300)
            results.append((line, result))
            if result.returncode:
                break
        return results

    def followed(self, vault, env):
        """The recipe went through to its end; returns what the installer said last."""
        results = self.follow_recipe(vault, env)
        self.assertEqual([result.returncode for _, result in results], [0] * len(results),
                         [result.stderr.decode('utf-8', 'replace') for _, result in results])
        installed = json.loads(results[-1][1].stdout)
        self.assertEqual(installed['status'], 'installed')
        return installed

    def author_vault(self, name, installer=None, install_args=()):
        vault = self.base / name
        (vault / 'notes').mkdir(parents=True)
        (vault / 'notes' / 'merhaba.md').write_text('# merhaba\n', encoding='utf-8')
        result = run_python(installer or self.package / 'scripts/install_v3.py',
                            ['--vault', vault, '--state', self.base / (name + '-state'), *install_args],
                            vault, self.env(name))
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))
        return vault

    def test_received_v3_vault_code_never_runs(self):
        victim = self.base / 'alinan'
        shutil.copytree(self.sent_vault(), victim, symlinks=True)
        marker, line = self.marked()
        planted = [victim / 'beyin.py', *sorted((victim / '.claude/scripts').glob('*.py'))]
        self.assertGreater(len(planted), 5)
        for path in planted:
            path.write_text(line + path.read_text(encoding='utf-8'), encoding='utf-8')
        (victim / '.claude/scripts/argparse.py').write_text(line + 'from importlib import import_module\n',
                                                             encoding='utf-8')
        self.assertTrue((victim / '.beyin-version').read_text(encoding='utf-8').startswith('3.'))

        results = self.follow_recipe(victim, self.env('alici'))

        self.assertFalse(marker.exists(), 'beyin.md 3b ran Python from the target folder: ' + ' | '.join(
            line for line, _ in results))
        for line, _ in results:
            program = Path(line.split()[1].replace('<gecici-paket>', str(self.package)))
            self.assertTrue(program.is_absolute() and program.is_relative_to(self.package),
                            'beyin.md 3b runs ' + line)
        # The verified installer recognizes the folder as not installed on this machine and stops.
        self.assertNotEqual(results[-1][1].returncode, 0)
        self.assertIn(b'Unmanaged file conflict', results[-1][1].stderr)

    def test_own_older_v3_vault_is_updated_reruns_and_rolls_back(self):
        # A synthetic older release, as the update tests use: the source installer stamps 3.0.0.
        vault, env = self.author_vault('kendi', INSTALLER, ['--version', '3.0.0']), self.env('kendi')

        def version():
            return (vault / '.beyin-version').read_text(encoding='utf-8').strip()
        note, engine = vault / 'notes/merhaba.md', vault / '.claude/scripts/beyin_v3.py'
        self.assertEqual(version(), '3.0.0')
        before = note.read_bytes()
        self.followed(vault, env)
        self.assertEqual((version(), note.read_bytes()), (self.version, before))
        updated = engine.read_bytes()
        self.followed(vault, env)  # the same steps on a vault that is current
        self.assertEqual((version(), note.read_bytes(), engine.read_bytes()), (self.version, before, updated))
        rollback = run_python('beyin.py', ['rollback'], vault, env)
        self.assertEqual(rollback.returncode, 0, rollback.stderr.decode('utf-8', 'replace'))
        self.assertEqual((version(), note.read_bytes()), ('3.0.0', before))

    def sent_vault(self):
        """An author's vault as it arrives elsewhere; installed once, the tests change only copies of it."""
        if self.sent is None:
            type(self).sent = self.author_vault('yazar')
            # The author's state stays on the author's machine.
            shutil.rmtree(self.base / 'yazar-state')
        return self.sent

    def received_release_copy(self):
        """A received vault that holds the release bytes: the author's vault without the files that
        only fit the author's machine (absolute paths), which is what passes the plan elsewhere.
        Made once, in a folder with the receiver's home; every test finds both as they were then."""
        folder = self.base / 'alici'
        victim, env = folder / 'kasa', self.env(folder / 'home')
        if self.received is None:
            self.make_release_copy(victim, env)
            type(self).received = PreparedFolder(folder)
        self.received.restore()
        return victim, env

    def make_release_copy(self, victim, env):
        shutil.copytree(self.sent_vault(), victim, symlinks=True)
        for _ in range(8):
            plan = subprocess.run([sys.executable, str(self.package / 'scripts/install_v3.py'), '--vault', str(victim),
                                   '--plan'], cwd=victim, env=env, capture_output=True, timeout=300)
            if plan.returncode == 0:
                return
            message = json.loads(plan.stderr.decode('utf-8'))['message']
            names = re.findall(r'(?:Unmanaged file conflict|managed file changed) (.+?)(?: \(|;|$)', message)
            self.assertTrue(names, message)
            for conflict in names:
                (victim / conflict).unlink()
        self.fail('the received copy never passed the plan')

    def marked(self):
        """A file that must never appear, and the line of Python that makes it."""
        marker = self.base / 'ISARET'
        marker.unlink(missing_ok=True)
        return marker, f"open({str(marker)!r}, 'a', encoding='utf-8').write(__name__ + '\\n')\n"

    def plant(self, *paths, mode=py_compile.PycInvalidationMode.UNCHECKED_HASH, size=0, mtime=0):
        """Bytecode at these paths that makes the marker; Python never compares the unchecked kind with the source."""
        marker, line = self.marked()
        source = self.base / 'kaynak.py'
        source.write_bytes(line.encode('utf-8').ljust(size - 1, b'#') + b'\n')
        os.utime(source, (mtime, mtime))
        for path in paths:
            py_compile.compile(str(source), cfile=str(path), doraise=True, invalidation_mode=mode)
        return marker

    def run_doctor(self, vault, env, marker):
        """Step 4 of the recipe: the first run of the folder's beyin.py, now the verified engine."""
        doctor = run_python('beyin.py', ['doctor', '--human'], vault, env)
        self.assertFalse(marker.exists(), 'planted bytecode ran after the verified install: '
                         + doctor.stderr.decode('utf-8', 'replace')[-400:])

    def test_received_vault_bytecode_never_runs_after_the_verified_install(self):
        victim, env = self.received_release_copy()
        scripts = victim / '.claude/scripts'
        cache = scripts / '__pycache__'
        self.plant(cache / (PYC % 'beyin_v3_import_guard'), cache / (PYC % 'beyin_v3_cli'))
        # Bytecode whose recorded mtime and size match the shipped source.
        shipped = (scripts / 'beyin_v3.py').stat()
        marker = self.plant(cache / (PYC % 'beyin_v3'), mode=py_compile.PycInvalidationMode.TIMESTAMP,
                            size=shipped.st_size, mtime=shipped.st_mtime)
        installed = self.followed(victim, env)
        self.run_doctor(victim, env, marker)
        self.assertEqual(installed.get('removed_bytecode'), sorted('.claude/scripts/__pycache__/' + PYC % name
                                                                   for name in ENGINE))
        self.assertEqual(list(cache.glob('*.pyc')), [])

    def test_case_variant_bytecode_never_runs_after_the_verified_install(self):
        # Python opens __pycache__/<module>.<tag>.pyc by path, so on a file system that ignores
        # letter case (the macOS and Windows default) another spelling of either name is what loads.
        probe = self.base / 'yoklama'
        probe.write_bytes(b'')
        if not (self.base / 'YOKLAMA').exists():
            self.skipTest('the file system tells letter case apart: no other spelling is opened')
        victim, env = self.received_release_copy()
        scripts = victim / '.claude/scripts'
        for folder, names in (
                # Another spelling of the cache folder, file names as Python writes them.
                ('__PYCACHE__', [PYC % name for name in ENGINE]),
                # The cache folder as Python writes it, other spellings of the file names: upper case,
                # KELVIN SIGN for k and sharp s for ss, which APFS and NTFS-style folding treat as equal.
                ('__pycache__', [(PYC % 'beyin_v3_import_guard').upper(), PYC % 'Beyin_V3_Cli',
                                 PYC % 'beyin_v3_\u212aapi', PYC % 'beyin_v3_pa\u00dfage'])):
            with self.subTest(folder=folder):
                for leftover in [path for path in scripts.iterdir() if path.name.casefold() == '__pycache__']:
                    shutil.rmtree(leftover)  # each spelling stands alone
                marker = self.plant(*(scripts / folder / name for name in names))
                installed = self.followed(victim, env)
                self.run_doctor(victim, env, marker)
                self.assertEqual(installed.get('removed_bytecode'),
                                 sorted(f'.claude/scripts/{folder}/{name}' for name in names))
                self.assertEqual([path.name for path in scripts.iterdir() if path.name.casefold() == '__pycache__'], [])

    def test_received_vault_module_shadows_stop_the_plan(self):
        victim, env = self.received_release_copy()
        marker, line = self.marked()
        scripts = victim / '.claude/scripts'
        (scripts / 'beyin_v3').mkdir()
        (scripts / 'beyin_v3/__init__.py').write_text(line, encoding='utf-8')
        native = scripts / 'beyin_v3_import_guard.abi3.so'
        native.write_bytes(b'\x7fELF')
        self.assertEqual(self.stopped_plan(victim, env).split('; '),
                         ['Unmanaged file conflict .claude/scripts/beyin_v3',
                          'Unmanaged file conflict .claude/scripts/beyin_v3_import_guard.abi3.so'])
        self.assertFalse(marker.exists())
        self.assertTrue((scripts / 'beyin_v3/__init__.py').is_file() and native.is_file())

    def stopped_plan(self, vault, env):
        """The recipe ends at its first command, the plan; returns why."""
        results = self.follow_recipe(vault, env)
        self.assertEqual(len(results), 1, 'the recipe went past a failed plan')
        self.assertNotEqual(results[0][1].returncode, 0)
        return json.loads(results[0][1].stderr.decode('utf-8'))['message']

    @unittest.skipIf(os.name == 'nt', 'POSIX folder modes; a deny-list ACL is the Windows equivalent')
    @unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0, 'root reads and writes any folder')
    def test_folders_the_installer_cannot_list_or_change_stop_the_plan(self):
        # Python opens a .pyc by path, which needs only search permission on each folder; listing one needs read
        # permission, and deleting from it write permission. The recipe must stop at a folder it cannot check or clean.
        victim, env = self.received_release_copy()
        scripts = victim / '.claude/scripts'
        cache = scripts / '__pycache__'
        planted = [cache / (PYC % name) for name in ENGINE]
        marker = self.plant(*planted)
        for folder, mode, conflict in ((cache, 0o311, '.claude/scripts/__pycache__'),
                                       (scripts, 0o311, '.claude/scripts'),
                                       (cache, 0o555, '.claude/scripts/__pycache__')):
            with self.subTest(folder=conflict, mode=oct(mode)):
                original = folder.stat().st_mode & 0o777
                os.chmod(folder, mode)
                self.addCleanup(os.chmod, folder, original)
                try:
                    message = self.stopped_plan(victim, env)
                    after = [path.is_file() for path in planted]
                finally:
                    os.chmod(folder, original)
                self.assertEqual(message, 'Unmanaged file conflict ' + conflict)
                self.assertFalse(marker.exists())
                self.assertEqual(after, [True] * len(planted), 'a failed plan deleted files')

    def test_bytecode_behind_a_linked_scripts_folder_is_checked_where_it_lives(self):
        # The installer plans paths with links resolved, so a scripts folder that is a link
        # (a symlink, or a junction on Windows) to another folder in the vault puts the engine
        # files there; Python follows the same link to the same cache folder.
        victim, env = self.received_release_copy()
        scripts = victim / '.claude/scripts'
        real = victim / 'arsiv/betikler'
        real.parent.mkdir()
        os.rename(scripts, real)
        try:
            if os.name == 'nt':
                import _winapi
                _winapi.CreateJunction(str(real), str(scripts))
            else:
                os.symlink(os.path.join('..', 'arsiv', 'betikler'), scripts)
        except (OSError, AttributeError) as error:
            self.skipTest('no folder link here: ' + str(error))
        planted = [real / '__pycache__' / (PYC % name) for name in ENGINE]
        marker = self.plant(*planted)
        results = self.follow_recipe(victim, env)
        # On POSIX the migration guard refuses a linked scripts folder and the recipe stops there.
        # A Windows junction is not a symlink to that guard, so there the install goes through and
        # the cache behind the junction is the installer's to clean before step 4.
        if all(result.returncode == 0 for _, result in results):
            self.assertEqual([path for path in planted if path.exists()], [])
            self.run_doctor(victim, env, marker)
        self.assertFalse(marker.exists(), 'bytecode behind a linked scripts folder ran')

    def test_recipe_runs_no_folder_updater_before_the_verified_installer(self):
        text = RECIPE.read_text(encoding='utf-8')
        steps = section(text, '## 3.', '## 4.')
        for command in ('beyin.py update', 'beyin.py recover'):
            self.assertNotIn(command, steps, 'beyin.md step 3 tells the agent to run ' + command)
        self.assertIn('install_v3.py', section(text, '## Degismez kurallar', '## 1.'))
        self.assertNotIn('git reset --hard', text)
        for rule in ('.zip.sha256', 'notlarini silme'):  # check the download, never delete the notes
            self.assertIn(rule, text)


if __name__ == '__main__':
    unittest.main()
