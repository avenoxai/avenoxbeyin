"""Doctor reports tracked machine files without writing to the repository (#539)."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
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


RUNNER = Path(__file__).resolve().parents[1] / 'scripts' / 'run_v3_tests.py'

class TestRunnerCli(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='v3 runner ')))
        self.runner = self.root / 'scripts' / RUNNER.name
        self.runner.parent.mkdir()
        shutil.copyfile(RUNNER, self.runner)
        (self.root / 'template' / '.claude' / 'scripts').mkdir(parents=True)
        (self.root / 'tests').mkdir()
        self.home = self.root / 'home'
        self.home.mkdir()

    def make_test(self, name, source='pass'):
        (self.root / 'tests' / name).write_text('import unittest\n\nclass Sample(unittest.TestCase):\n'
            '    def test_sample(self):\n' + ''.join(f'        {line}\n' for line in source.splitlines()),
            encoding='utf-8', newline='\n',)

    def child_env(self, **extra):
        env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                            PYTHONPATH='', PYTHONSAFEPATH='', PYTHONWARNINGS='', PYTHONIOENCODING='utf-8')
        env.update(extra)
        return env

    def invoke(self, *args, output_encoding='utf-8', **env):
        errors = io.StringIO()
        with io.TextIOWrapper(io.BytesIO(), encoding=output_encoding) as output:
            with (patch.object(sys, 'argv', [str(self.runner), '--jobs', '1', *args]),
                  patch.dict(os.environ, self.child_env(**env), clear=True),
                  redirect_stdout(output), redirect_stderr(errors), self.assertRaises(SystemExit) as exited):
                runpy.run_path(str(self.runner), run_name='__main__')
            output.seek(0)
            return exited.exception.code, output.buffer.read().decode('utf-8') + errors.getvalue()

    def test_shards_are_disjoint_and_cover_all_basenames(self):
        for name, padding in (('v3_c_test.py', 20), ('v3_a_test.py', 10), ('v3_b_test.py', 30)):
            self.make_test(name, 'pass  # ' + 'x' * padding)
        for index, expected in ((1, {'[v3_a_test.py]', '[v3_c_test.py]'}), (2, {'[v3_b_test.py]'})):
            code, output = self.invoke('--shard', str(index), '2')
            self.assertEqual(code, 0, output)
            self.assertEqual({line for line in output.splitlines() if line.startswith('[')}, expected)
        code, output = self.invoke('--shard', '3', '2')
        self.assertEqual(code, 2, output)
        self.assertIn('1 <= INDEX <= COUNT', output)

    def git(self, *args):
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com', '-c', 'commit.gpgsign=false',
                        '-c', 'core.autocrlf=false', *args], cwd=self.root, env=self.child_env(), check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_changed_runs_the_edited_test_and_those_of_the_changed_file_only(self):
        product = self.root / 'scripts' / 'fatura.py'
        product.write_text('def tutar():\n    return 1\n', encoding='utf-8', newline='\n')
        self.make_test('v3_a_test.py', '"fatura.py"')
        self.make_test('v3_b_test.py', '"another"')
        self.make_test('v3_c_test.py', '"third"')
        seconds = {'v3_a_test.py': 10, 'v3_b_test.py': 9999, 'v3_c_test.py': 9999}
        record = self.root / 'scripts' / 'v3_test_seconds.json'
        record.write_text(json.dumps({'posix': seconds, 'windows': seconds}), encoding='utf-8')
        (self.root / '.gitignore').write_text('__pycache__/\nhome/\n', encoding='utf-8')
        self.git('init', '-q')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'start')
        for args in ((), ('missing-branch',), ('',)):
            self.assertEqual(self.invoke('--changed', *args)[0], 2, args)
        product.write_text('def tutar():\n    return 2\n', encoding='utf-8', newline='\n')
        code, output = self.invoke('--changed', '--record')
        self.assertEqual(code, 0, output)
        self.assertIn('[v3_a_test.py]', output)
        self.assertEqual([part.keys() for part in json.loads(record.read_bytes()).values()], [seconds.keys()] * 2)
        # What others did on the base after this branch started is not a change of this branch.
        self.git('checkout', '-q', '-b', 'dal')
        self.git('commit', '-qam', 'ours')
        self.git('checkout', '-q', '-b', 'taban', 'HEAD~1')
        self.make_test('v3_b_test.py', '"others"')
        self.git('commit', '-qam', 'theirs')
        self.git('checkout', '-q', 'dal')
        code, output = self.invoke('--changed', 'taban')
        self.assertEqual(code, 0, output)
        self.assertNotIn('[v3_b_test.py]', output)
        self.make_test('v3_c_test.py', '"third"  # edited')
        self.make_test('v3_yeni_test.py', '"new"')
        code, output = self.invoke('--changed', 'taban')
        self.assertEqual(code, 0, output)
        for name in ('v3_a_test.py', 'v3_c_test.py', 'v3_yeni_test.py'):  # an edited or new module always runs
            self.assertIn(f'[{name}]', output)
        self.assertNotIn('[v3_b_test.py]', output)

    def test_changed_prefers_the_test_that_shares_the_rare_words(self):
        related = runpy.run_path(str(RUNNER))['related']
        tests = {f'v3_{i}_test.py': 'import beyin_v3_sync\nself.assertEqual(note, source)\n' for i in range(9)}
        tests['v3_x_test.py'] = 'import beyin_v3_sync\nbozuk_baslik_onar(note, source)\n'
        tests['v3_a_test.py'] = 'bozuk_baslik_onar(note)'  # same rare word, no reference to the changed file
        files = ['template/.claude/scripts/beyin_v3_sync.py']
        self.assertEqual(related(tests, files, 'def bozuk_baslik_onar(note):', {}, budget=5), {'v3_x_test.py'})

    def test_timings_report_cases_and_preserve_a_test_failure(self):
        self.make_test('v3_sample_test.py', "self.fail('synthetic failure')")
        code, output = self.invoke('--timings')
        self.assertEqual(code, 1, output)
        self.assertIn('synthetic failure', output)
        for label, end in [('module', 'v3_sample_test.py'), ('test', 'v3_sample_test.Sample.test_sample')]:
            self.assertTrue(any(line.startswith(label + ' ') and line.endswith(end) for line in output.splitlines()))
        self.assertIn('Failed: v3_sample_test.py', output)

    def test_warning_and_import_path_survive_profiling(self):
        support = self.root / 'Şifre'
        support.mkdir()
        (support / 'runner_dependency.py').write_text('VALUE = 42\n', encoding='utf-8')
        self.make_test('v3_sample_test.py', 'import warnings, runner_dependency\n'
                       "warnings.warn('sample warning', DeprecationWarning)\nself.assertEqual(runner_dependency.VALUE, 42)")
        for args in ((), ('--timings',)):
            temp = (patch.object(tempfile, 'gettempdir', return_value=str(support)) if args else
                    patch.object(tempfile, 'TemporaryDirectory', side_effect=OSError('no timing storage')))
            with temp:
                code, output = self.invoke(*args, output_encoding='ascii', PYTHONSAFEPATH='1', PYTHONPATH=str(support))
            self.assertEqual(code, 0, output)
            self.assertIn('DeprecationWarning: sample warning', output)
            if args:
                self.assertIn(r'\u015eifre', output)

    def test_profile_worker_does_not_overwrite_existing_report(self):
        self.make_test('v3_sample_test.py')
        report = self.root / 'existing.json'
        report.write_bytes(b'keep this data')
        result = subprocess.run([sys.executable, str(self.runner), '--profile-module', 'v3_sample_test.py', str(report)],
            cwd=self.root, env=self.child_env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(report.read_bytes(), b'keep this data')

    def test_bad_timing_reports_preserve_test_output_and_failure_summary(self):
        reports = ('', 'null', '{}', '[[0.1, "ok"], ["slow", "bad"]]', '[[NaN, "bad"]]', '[' * 1500 + ']' * 1500)
        for problem in (*reports, OSError('report read failed')):
            with self.subTest(problem=str(problem)[:60]):
                self.make_test('v3_sample_test.py', "self.fail('synthetic failure')" if isinstance(problem, OSError) else 'pass')
                effect = {'side_effect': problem} if isinstance(problem, OSError) else {'return_value': problem}
                with patch.object(Path, 'read_text', **effect):
                    code, output = self.invoke('--timings')
                self.assertEqual(code, 1, output)
                for line in ('Ran 1 test', 'Could not read timings for v3_sample_test.py', 'Failed: v3_sample_test.py'):
                    self.assertIn(line, output)
                self.assertFalse(any(line.startswith('test ') for line in output.splitlines()), output)

    def test_timings_escape_test_ids_unencodable_on_stdout(self):
        self.make_test('v3_ılık_test.py', "self.id = lambda: 'İ ı Ş KALDIK ILIK \\ud800'")
        code, output = self.invoke('--timings', output_encoding='ascii')
        self.assertEqual(code, 0, output)
        self.assertIn(r'[v3_\u0131l\u0131k_test.py]', output)
        self.assertTrue(any(line.startswith('test ') and line.endswith(
            r'\u0130 \u0131 \u015e KALDIK ILIK \ud800') for line in output.splitlines()), output)

if __name__ == '__main__':
    unittest.main()
