"""Doctor reports tracked machine files without writing to the repository (#539)."""
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest
from unittest.mock import patch

from v3_in_process import as_text, install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, run_python, snapshot


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CLI = load('tracked_machine_cli', ROOT / 'scripts/beyin_v3.py')


@unittest.skipUnless(shutil.which('git'), 'Git optional; executable unavailable')
class TrackedMachineFilesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory(prefix='v3-tracked-machine-'))).resolve()
        self.repo = self.root / 'parent repo'
        self.vault = self.repo / 'Ölçüm vault with spaces'
        self.vault.mkdir(parents=True)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                                 APPDATA=str(self.home / 'appdata'), LOCALAPPDATA=str(self.home / 'local'),
                                 PYTHONDONTWRITEBYTECODE='1')
        self.env = {k: v for k, v in self.env.items() if not k.startswith('GIT_')}
        self.git('init')

    def git(self, *args, status=0):
        result = subprocess.run(['git', '-C', str(self.repo), *args], env=self.env,
                                capture_output=True, text=True, encoding='utf-8', timeout=10)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result

    def ignored(self, *paths):
        result = subprocess.run(['git', '-C', str(self.vault), 'check-ignore', '-z', '--no-index', '--stdin'],
                                input=''.join(p + chr(0) for p in paths).encode(), env=self.env,
                                capture_output=True, timeout=10)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        return set(filter(None, result.stdout.decode().split(chr(0))))

    def install(self):
        result = install_here(self.vault, self.root / 'state', self.env, '--version', '3.0.0', repeated=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def add(self, relative, text='synthetic'):
        target = self.vault / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')
        self.git('add', '--', str(target))

    def test_nested_unicode_vault_only_reports_fixed_names_without_writes(self):
        expected = ['.beyin-runtime.json', '.claude/scripts/compile.py', '.claude/settings.local.json',
                    'Beyni Guncelle.cmd', 'Beyni Güncelle.command', 'Beyni Güncelle.desktop', 'Beyni Güncelle.sh']
        for name in expected + ['.claude/scripts/my-sync.py', 'notes/ordinary.md']:
            target = self.vault / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('{}', encoding='utf-8')
        (self.repo / '.beyin-runtime.json').write_text('{}', encoding='utf-8')
        self.git('add', '.')
        (self.vault / '.claude/scripts/compile.py').unlink()  # still in the index
        before = snapshot(self.repo)
        report = CLI.tracked_machine_files(self.vault)
        self.assertEqual(report['status'], 'warning')
        self.assertEqual(report['tracked'], sorted(expected))
        self.assertEqual(snapshot(self.repo), before)

    def test_template_gitignore_covers_machine_files_and_preserves_notes_and_nested_launcher_names(self):
        (self.vault / '.gitignore').write_bytes((ROOT / 'template/.gitignore').read_bytes())
        launchers = ('Beyni Güncelle.command', 'Beyni Güncelle.sh', 'Beyni Güncelle.desktop')
        machine = {*CLI.MACHINE_LOCAL_FILES, 'Beyni Guncelle.cmd', *launchers}
        self.assertEqual(self.ignored(*machine), machine)
        paths = [Path('Beyni Güncelle.md')]
        for name in launchers:
            paths.extend((Path(name, 'Plan.md'), Path('notes', name), Path('projects', name, 'Plan.md')))
        for path in paths:
            with self.subTest(path=path):
                target = self.vault / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text('synthetic', encoding='utf-8')
        self.assertFalse(self.ignored(*(path.as_posix() for path in paths)))

    def test_same_name_indexed_directory_does_not_expand_findings(self):
        folder = self.vault / '.beyin-runtime.json/sub'
        folder.mkdir(parents=True)
        for number in range(30):
            (folder / str(number)).write_text('synthetic', encoding='utf-8')
        self.git('add', '--', str(folder))
        before = snapshot(self.repo)
        report = CLI.tracked_machine_files(self.vault)
        self.assertEqual(report['status'], 'ok')
        self.assertEqual(report['tracked'], [])
        self.assertEqual(snapshot(self.repo), before)

    def test_git_environment_cannot_redirect_index_config_or_write_trace(self):
        self.add('.beyin-runtime.json', '{}')
        self.git('config', 'core.fsmonitor', str(self.root / 'must-not-execute'))
        trace = self.root / 'must-not-write-trace'
        poison = dict(GIT_DIR=str(self.root / 'wrong.git'), GIT_WORK_TREE=str(self.root),
                      GIT_INDEX_FILE=str(self.root / 'wrong-index'), GIT_TRACE=str(trace),
                      GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='core.fsmonitor',
                      GIT_CONFIG_VALUE_0=str(self.root / 'must-not-execute'),
                      GIT_LITERAL_PATHSPECS='1')
        before = snapshot(self.repo)
        with patch.dict(os.environ, poison):
            report = CLI.tracked_machine_files(self.vault)
        self.assertEqual(report['tracked'], ['.beyin-runtime.json'])
        self.assertFalse(trace.exists())
        self.assertFalse((self.root / 'wrong-index').exists())
        self.assertEqual(snapshot(self.repo), before)

    def test_real_sparse_index_is_unavailable_without_expansion_or_fetch(self):
        self.add('.beyin-runtime.json', '{}')
        keep = self.repo / 'keep' / 'note.md'
        keep.parent.mkdir()
        keep.write_text('# synthetic')
        self.git('add', '--', str(keep))
        self.git('-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@example.invalid', '-c',
                 'maintenance.auto=false', 'commit', '-m', 'fixture')
        sparse = subprocess.run(['git', '-C', str(self.repo), 'sparse-checkout', 'init', '--cone', '--sparse-index'],
                                env=self.env, capture_output=True, text=True, timeout=10)
        if sparse.returncode and ('unknown option' in sparse.stderr or 'not a git command' in sparse.stderr):
            self.skipTest('Git does not support the sparse-index fixture')
        self.assertEqual(sparse.returncode, 0, sparse.stderr)
        self.git('sparse-checkout', 'set', 'keep')
        self.vault.mkdir(exist_ok=True)
        before = snapshot(self.repo)
        report = CLI.tracked_machine_files(self.vault)
        self.assertEqual(report['status'], 'unavailable')
        self.assertEqual(report['reason'], 'sparse_checkout_or_index')
        self.assertEqual(snapshot(self.repo), before)

    def test_not_repo_is_explicitly_skipped(self):
        report = CLI.tracked_machine_files(self.home)
        self.assertEqual(report['status'], 'skipped')
        self.assertEqual(report['reason'], 'not_git_repository')

    def test_installed_doctor_advisory_does_not_change_health_or_sources(self):
        self.install()

        def doctor(*options, start=run_here):
            result = as_text(start(self.vault / 'beyin.py', ['doctor', *options], self.vault, self.env))
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout
        initial = json.loads(doctor())
        self.assertEqual(initial['tracked_machine_files']['status'], 'ok')
        plugin = '.pi/extensions/beyin-v3.ts'
        self.assertTrue((self.vault / plugin).is_file(), 'test the installed Pi extension')
        self.git('add', '--', str(self.vault / '.beyin-runtime.json'))
        self.git('add', '-f', '--', str(self.vault / plugin))
        self.add('.pi/extensions/user-extension.ts')
        before = snapshot(self.repo)
        report = json.loads(doctor(start=run_python))
        self.assertEqual(report['tracked_machine_files']['status'], 'warning')
        self.assertEqual(report['tracked_machine_files']['tracked'], ['.beyin-runtime.json', plugin])
        self.assertEqual(report['status'], initial['status'])
        human = doctor('--human')
        for part in ('Git', '.beyin-runtime.json', plugin):
            self.assertIn(part, human)
        self.assertEqual(snapshot(self.repo), before)

    def test_multimachine_doc_gitignore_covers_all_installed_and_yakala_machine_files(self):
        doc = (ROOT / 'docs/v3/MULTI-MACHINE.md').read_text(encoding='utf-8')
        match = re.search(r'## Önerilen `\.gitignore`\s+```gitignore\n(.*?)```', doc, re.S)
        self.assertIsNotNone(match)
        (self.vault / '.gitignore').write_text(match.group(1), encoding='utf-8')
        self.install()
        status = self.git('-C', str(self.vault), '-c', 'core.quotePath=false', 'status', '--short', '-uall', '.')
        allowed_prefixes = ('.gitignore', 'AGENTS.md', 'CLAUDE.md', '📋 Templates/', '🔮 850-Companion/')
        untracked = [line[3:].strip().strip('"') for line in status.stdout.splitlines() if line.startswith('?? ')]
        self.assertTrue(untracked)
        unexpected = [path for path in untracked if not path.startswith(allowed_prefixes)]
        self.assertEqual(unexpected, [], f'Unexpected untracked install files: {unexpected}')
        for skill_root in ('.agents', '.claude', '.kiro'):
            self.assertTrue(self.ignored(f'{skill_root}/skills/beyin-yakala/SKILL.md'), skill_root)
        # Obsidian rewrites its open tabs all day, so two machines would conflict on every sync.
        for name in ('.obsidian/workspace.json', '.obsidian/workspace-mobile.json', 'Projeler/.DS_Store'):
            self.assertTrue(self.ignored(name), name)
        self.assertFalse(self.ignored('.obsidian/app.json'))


class TrackedMachineFailureTest(unittest.TestCase):
    def test_missing_git_is_optional_and_timeouts_errors_unavailable(self):
        for error, status in ((FileNotFoundError(), 'skipped'),
                              (subprocess.TimeoutExpired('git', 2), 'unavailable'),
                              (OSError('sensitive path'), 'unavailable')):
            with patch.object(CLI.subprocess, 'run', side_effect=error):
                report = CLI.tracked_machine_files(Path.cwd())
            self.assertEqual(report['status'], status)
            self.assertNotIn('sensitive path', json.dumps(report))

    def test_advisory_does_not_change_scheduled_issue_policy(self):
        CLI._ensure_scripts_path()
        from beyin_v3_scheduled import issues
        self.assertEqual(issues({}, {}), issues({}, {'tracked_machine_files':
                         {'status': 'warning', 'tracked': ['.beyin-runtime.json']}}))

    def test_command_failure_does_not_look_healthy_or_expose_stderr(self):
        result = subprocess.CompletedProcess([], 128, stdout=b'', stderr=b'fatal: PRIVATE PATH\n')
        with patch.object(CLI.subprocess, 'run', return_value=result):
            report = CLI.tracked_machine_files(Path.cwd())
        self.assertEqual(report['status'], 'unavailable')
        self.assertNotIn('PRIVATE', json.dumps(report))


if __name__ == "__main__":
    unittest.main()
