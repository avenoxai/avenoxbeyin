"""What doctor says about git: machine-local files in the index (#539) and receipt line endings (#205).

Both are read-only advisories: they change neither the vault nor the status of doctor.
"""
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest
from unittest.mock import patch

from v3_in_process import as_text, install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, isolated_env, run_python, snapshot


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CLI = load('tracked_machine_cli', ROOT / 'scripts/beyin_v3.py')
ENTRY = load('tracked_machine_entry', ROOT / 'scripts/beyin_entry.py')


@unittest.skipUnless(shutil.which('git'), 'Git optional; executable unavailable')
class TrackedMachineFilesTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-tracked-machine-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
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

    def ignored(self, path):
        """Whether the patterns of the vault leave this path out of git."""
        found = subprocess.run(['git', '-C', str(self.vault), 'check-ignore', '--no-index', '-q', '--', str(path)],
                               env=self.env, capture_output=True, timeout=10)
        self.assertIn(found.returncode, (0, 1), found.stderr)
        return not found.returncode

    def install(self):
        result = install_here(self.vault, self.root / 'state', self.env, '--version', '3.0.0', repeated=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def add(self, relative, text='synthetic'):
        target = self.vault / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')
        self.git('add', '--', str(target))

    def test_nested_unicode_vault_only_reports_fixed_names_without_writes(self):
        self.add('.beyin-runtime.json', '{}')
        self.add('.claude/settings.local.json', '{}')
        self.add('.claude/scripts/compile.py')
        self.add('Beyni Guncelle.cmd')
        self.add('Beyni Güncelle.command')
        self.add('Beyni Güncelle.sh')
        self.add('Beyni Güncelle.desktop')
        self.add('.claude/scripts/my-sync.py')
        self.add('notes/ordinary.md')
        # Indexed but deleted from the worktree: checking source existence would miss it.
        (self.vault / '.claude/scripts/compile.py').unlink()
        parent_pin = self.repo / '.beyin-runtime.json'
        parent_pin.write_text('{}')
        self.git('add', '--', str(parent_pin))
        before = snapshot(self.repo)
        report = CLI.tracked_machine_files(self.vault)
        self.assertEqual(report['status'], 'warning')
        self.assertEqual(report['tracked'], sorted([
            '.beyin-runtime.json',
            '.claude/scripts/compile.py',
            '.claude/settings.local.json',
            'Beyni Guncelle.cmd',
            'Beyni Güncelle.command',
            'Beyni Güncelle.desktop',
            'Beyni Güncelle.sh',
        ]))
        self.assertEqual(snapshot(self.repo), before)

    def test_template_gitignore_covers_machine_files_and_preserves_notes_and_nested_launcher_names(self):
        (self.vault / '.gitignore').write_bytes((ROOT / 'template/.gitignore').read_bytes())
        launchers = ('Beyni Güncelle.command', 'Beyni Güncelle.sh', 'Beyni Güncelle.desktop')
        machine = {*CLI.MACHINE_LOCAL_FILES, 'Beyni Guncelle.cmd', *launchers}
        self.assertEqual([path for path in sorted(machine) if not self.ignored(path)], [])
        paths = [Path('Beyni Güncelle.md')]
        for name in launchers:
            paths.extend((Path(name, 'Plan.md'), Path('notes', name), Path('projects', name, 'Plan.md')))
        for path in paths:
            with self.subTest(path=path):
                target = self.vault / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text('synthetic', encoding='utf-8')
                self.assertFalse(self.ignored(path.as_posix()))

    def test_same_name_indexed_directory_does_not_expand_findings(self):
        for number in range(30):
            self.add('.beyin-runtime.json/sub/f%d' % number)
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
        self.git('-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@example.invalid', 'commit', '-m', 'fixture')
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
        # Only user-owned/seeded notes, router files and .gitignore itself may remain untracked.
        allowed_prefixes = ('.gitignore', 'AGENTS.md', 'CLAUDE.md', '📋 Templates/', '🔮 850-Companion/')
        untracked = [line[3:].strip().strip('"') for line in status.stdout.splitlines() if line.startswith('?? ')]
        self.assertTrue(untracked)
        unexpected = [path for path in untracked if not path.startswith(allowed_prefixes)]
        self.assertEqual(unexpected, [], f'Unexpected untracked install files: {unexpected}')
        for skill_root in ('.agents', '.claude', '.kiro'):
            self.assertTrue(self.ignored(f'{skill_root}/skills/beyin-yakala/SKILL.md'), skill_root)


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


# No user or system git config: the tests set core.autocrlf themselves.
GIT_ENV = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_SYSTEM': os.devnull}


@unittest.skipUnless(shutil.which('git'), 'git is not installed')
class ReceiptLineEndingsTest(unittest.TestCase):
    """With core.autocrlf=true, Git can check out a receipt as CRLF unless the vault pins receipts/ with `-text`
    or `eol=lf`. Current identity tolerates that, but pinning avoids byte churn and collisions in older clients."""

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-receipt-eol-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        patcher = patch.dict(os.environ, GIT_ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.vault = self.repository(self.base / 'vault')

    def git(self, *args, cwd):
        done = subprocess.run(('git',) + args, cwd=str(cwd), capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)

    def repository(self, folder):
        folder.mkdir()
        self.git('init', '-q', cwd=folder)
        self.git('config', 'user.email', 't@example.com', cwd=folder)
        self.git('config', 'user.name', 't', cwd=folder)
        return folder

    def test_only_a_conversion_that_reaches_receipts_warns(self):
        attributes = self.vault / '.gitattributes'
        for autocrlf, pattern, status in (
                (None, None, 'ok'), ('false', None, 'ok'), ('input', None, 'ok'), ('true', None, 'warning'),
                ('true', '**/Journal.md merge=union\n', 'warning'), ('true', 'receipts/** text=auto\n', 'warning'),
                ('true', 'receipts/** -text\n', 'ok'), ('true', 'receipts/** eol=lf\n', 'ok')):
            with self.subTest(autocrlf=autocrlf, attributes=pattern):
                if autocrlf:
                    self.git('config', 'core.autocrlf', autocrlf, cwd=self.vault)
                if pattern:
                    attributes.write_text(pattern, encoding='utf-8', newline='\n')
                report = CLI.receipt_line_endings(self.vault)
                self.assertEqual(report['status'], status)
                if status == 'warning':
                    self.assertIn('receipts/** -text', report['warning'])
                    self.assertIn('https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MULTI-MACHINE.md',
                                  report['warning'])

    def test_a_vault_outside_git_or_a_missing_git_never_raises(self):
        plain = self.base / 'plain'
        plain.mkdir()
        with patch.dict(os.environ, {'GIT_CEILING_DIRECTORIES': str(self.base)}):
            self.assertEqual(CLI.receipt_line_endings(plain)['status'], 'not_applicable')
        with patch.object(CLI.subprocess, 'run', side_effect=FileNotFoundError('git')):
            report = CLI.receipt_line_endings(self.vault)
        self.assertEqual(report, {'status': 'unavailable', 'error': 'FileNotFoundError'})

    def test_git_rewrites_receipts_without_the_attribute_and_keeps_bytes_with_it(self):
        # The behaviour the warning is about, and the two ways the docs say to stop it.
        for index, attribute in enumerate((None, 'receipts/** -text\n', 'receipts/** eol=lf\n')):
            with self.subTest(attribute=attribute):
                source = self.repository(self.base / f'source {index}')
                receipt = Path('receipts', 'a' * 64 + '.md')
                (source / 'receipts').mkdir()
                (source / receipt).write_bytes(b'---\nkind: receipt\n---\nsummary\n')
                if attribute:
                    (source / '.gitattributes').write_text(attribute, encoding='utf-8', newline='\n')
                self.git('add', '-A', cwd=source)
                self.git('commit', '-q', '-m', 'receipt', cwd=source)
                clone = self.base / f'clone {index}'
                self.git('clone', '-q', '-c', 'core.autocrlf=true', str(source), str(clone), cwd=self.base)
                self.assertEqual(b'\r\n' in (clone / receipt).read_bytes(), attribute is None)

    def test_doctor_carries_the_warning_and_keeps_its_status(self):
        env = dict(isolated_env(self.base / 'home'), **GIT_ENV)
        # isolated_env's PATH is the interpreter folder, Windows system folders and os.defpath; git lives
        # elsewhere (C:/Program Files/Git/cmd) and doctor would report `unavailable`.
        env['PATH'] = str(Path(shutil.which('git')).parent) + os.pathsep + env['PATH']
        state = self.base / 'state'
        state.mkdir()

        def doctor():
            done = run_here(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', state, 'doctor'],
                            self.base, env)
            self.assertEqual(done.returncode, 0, done.stderr)
            return json.loads(done.stdout)
        quiet = doctor()
        self.assertEqual(quiet['receipt_line_endings']['status'], 'ok')
        self.git('config', 'core.autocrlf', 'true', cwd=self.vault)
        warned = doctor()
        self.assertEqual(warned['receipt_line_endings']['status'], 'warning')
        self.assertEqual(warned['status'], quiet['status'])

    def test_human_doctor_names_the_warning_only_when_it_applies(self):
        warning = {'status': 'warning', 'warning': 'line_endings: x'}
        text = ENTRY.human_result({'status': 'never_seen', 'receipt_line_endings': warning}, 'doctor', '3.7.1')
        line, = [line for line in text.splitlines() if line.startswith('Oturum kaydı satır sonu (bilgi): ')]
        # The ASCII fallback folds every letter of the line: a legacy console never sees '?'.
        ascii_stream = io.TextIOWrapper(io.BytesIO(), encoding='ascii', errors='strict')
        self.assertEqual(ENTRY.safe_stream_text(line, ascii_stream), ENTRY.turkish_to_ascii(line))
        self.assertTrue(ENTRY.turkish_to_ascii(line).isascii())
        self.assertIn('receipts/** -text', line)
        fine = {'status': 'never_seen', 'receipt_line_endings': {'status': 'ok'}}
        quiet = ENTRY.human_result(fine, 'doctor', '3.7.1')
        self.assertNotIn('Oturum kaydı satır sonu', quiet)


if __name__ == '__main__':
    unittest.main()
