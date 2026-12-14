"""Exercise the concurrent runner with small, isolated test suites."""

from contextlib import redirect_stderr, redirect_stdout
import io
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
