"""Exercise the concurrent runner with small, isolated test suites."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env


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
        (self.root / 'tests' / name).write_text(
            'import unittest\n\nclass Sample(unittest.TestCase):\n'
            '    def test_sample(self):\n'
            + ''.join(f'        {line}\n' for line in source.splitlines()),
            encoding='utf-8', newline='\n',
        )

    def child_env(self, **extra):
        env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                            PYTHONPATH='', PYTHONSAFEPATH='', PYTHONWARNINGS='',
                            PYTHONIOENCODING='utf-8')
        env.update(extra)
        return env

    def invoke(self, *args, output_encoding='utf-8', **env):
        errors = io.StringIO()
        with io.TextIOWrapper(io.BytesIO(), encoding=output_encoding) as output:
            with (patch.object(sys, 'argv', [str(self.runner), '--jobs', '1', *args]),
                  patch.dict(os.environ, self.child_env(**env), clear=True),
                  redirect_stdout(output), redirect_stderr(errors),
                  self.assertRaises(SystemExit) as exited):
                runpy.run_path(str(self.runner), run_name='__main__')
            output.seek(0)
            return exited.exception.code, output.read() + errors.getvalue()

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
        # Only a fits the time.
        seconds = {'v3_a_test.py': 10, 'v3_b_test.py': 9999, 'v3_c_test.py': 9999}
        record = self.root / 'scripts' / 'v3_test_seconds.json'
        record.write_text(json.dumps({'posix': seconds, 'windows': seconds}), encoding='utf-8')
        (self.root / '.gitignore').write_text('__pycache__/\nhome/\n', encoding='utf-8')
        self.git('init', '-q')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'start')
        code, output = self.invoke('--changed')
        self.assertEqual(code, 2)
        self.assertIn('nothing changed since HEAD', output)
        code, output = self.invoke('--changed', 'missing-branch')
        self.assertEqual(code, 2)
        self.assertIn('git cannot compare', output)

        product.write_text('def tutar():\n    return 2\n', encoding='utf-8', newline='\n')
        code, output = self.invoke('--changed', '--record')
        self.assertEqual(code, 0, output)
        self.assertIn('Running 1 test modules', output)
        self.assertIn('[v3_a_test.py]', output)
        self.assertEqual([part.keys() for part in json.loads(record.read_bytes()).values()], [seconds.keys()] * 2)  # the others keep their time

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
        self.assertEqual(self.invoke('--changed', '')[0], 2)  # an unset shell variable does not run everything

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
        self.assertTrue(any(line.startswith('module ') and line.endswith(' v3_sample_test.py')
                            for line in output.splitlines()), output)
        self.assertTrue(any(line.startswith('test ') and line.endswith(' v3_sample_test.Sample.test_sample')
                            for line in output.splitlines()), output)
        self.assertIn('Tests over 10s: 0', output)
        self.assertIn('Failed: v3_sample_test.py', output)

    def test_default_run_needs_no_timing_directory(self):
        self.make_test('v3_sample_test.py')
        with patch.object(tempfile, 'TemporaryDirectory', side_effect=OSError('no timing storage')):
            code, output = self.invoke()
        self.assertEqual(code, 0, output)
        self.assertEqual(output.splitlines()[0], 'Running 1 test modules with up to 1 workers')
        self.assertIn('Ran 1 test', output)

    def test_timings_preserve_unittest_default_warnings(self):
        self.make_test('v3_sample_test.py', 'import warnings\n'
                       "warnings.warn('sample warning', DeprecationWarning)")
        for args in ((), ('--timings',)):
            with self.subTest(args=args):
                code, output = self.invoke(*args)
                self.assertEqual(code, 0, output)
                self.assertIn('DeprecationWarning: sample warning', output)

    def test_timings_preserve_pythonpath_with_safe_path(self):
        support = self.root / 'support'
        support.mkdir()
        (support / 'runner_dependency.py').write_text('VALUE = 42\n', encoding='utf-8', newline='\n')
        self.make_test('v3_sample_test.py', 'from runner_dependency import VALUE\n'
                       'self.assertEqual(VALUE, 42)')
        for args in ((), ('--timings',)):
            with self.subTest(args=args):
                code, output = self.invoke(*args, PYTHONSAFEPATH='1', PYTHONPATH=str(support))
                self.assertEqual(code, 0, output)

    def test_timing_header_handles_non_ascii_temp_on_ascii_stream(self):
        temp = self.root / 'Şifre'
        temp.mkdir()
        self.make_test('v3_sample_test.py')
        with patch.object(tempfile, 'gettempdir', return_value=str(temp)):
            code, output = self.invoke('--timings', output_encoding='ascii')
        self.assertEqual(code, 0, output)
        self.assertIn(r'\u015eifre', output)

    def test_profile_worker_does_not_overwrite_existing_report(self):
        self.make_test('v3_sample_test.py')
        report = self.root / 'existing.json'
        report.write_bytes(b'keep this data')
        result = subprocess.run(
            [sys.executable, str(self.runner), '--profile-module', 'v3_sample_test.py', str(report)],
            cwd=self.root, env=self.child_env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(report.read_bytes(), b'keep this data')

    def test_unreadable_timings_keep_test_output_and_failure_summary(self):
        for source in ('pass', "self.fail('synthetic failure')"):
            with self.subTest(source=source):
                self.make_test('v3_sample_test.py', source)
                with patch.object(Path, 'read_text', side_effect=OSError('report read failed')):
                    code, output = self.invoke('--timings')
                self.assertEqual(code, 1, output)
                self.assertIn('Ran 1 test', output)
                self.assertIn('report read failed', output)
                self.assertIn('Failed: v3_sample_test.py', output)

    def test_malformed_timings_keep_test_output_and_failure_summary(self):
        reports = ('', 'null', '{}', '[[0.1, "ok"], ["slow", "bad"]]', '[[NaN, "bad"]]',
                   '[' * 1500 + ']' * 1500)
        for report in reports:
            with self.subTest(report=report[:60]):
                # Only the fixture process replaces the report writer.
                self.make_test('v3_sample_test.py', 'import json\n'
                               f'json.dump = lambda rows, stream: stream.write({report!r})')
                code, output = self.invoke('--timings')
                self.assertEqual(code, 1, output)
                self.assertIn('Ran 1 test', output)
                self.assertIn('Could not read timings for v3_sample_test.py', output)
                self.assertIn('Failed: v3_sample_test.py', output)
                self.assertFalse(any(line.startswith('test ') for line in output.splitlines()), output)

    def test_timings_escape_test_ids_unencodable_on_stdout(self):
        self.make_test('v3_ılık_test.py', "self.id = lambda: 'İ ı Ş KALDIK ILIK \\ud800'")
        code, output = self.invoke('--timings', output_encoding='ascii')
        self.assertEqual(code, 0, output)
        self.assertIn(r'[v3_\u0131l\u0131k_test.py]', output)
        self.assertTrue(any(line.startswith('test ') and line.endswith(
            r'\u0130 \u0131 \u015e KALDIK ILIK \ud800') for line in output.splitlines()), output)
