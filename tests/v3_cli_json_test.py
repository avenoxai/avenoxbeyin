"""Issue #417. Keep CLI usage errors machine readable, with the right exit code and stream."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import unittest

from v3_in_process import install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, isolated_env, snapshot

CLI = ROOT / 'scripts/beyin_v3.py'


class CliJsonModeTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.env = inherited_env(**isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')

    def check_usage(self, script, prefix, cases):
        before = snapshot(self.vault), snapshot(self.state)
        for args, message in cases:
            with self.subTest(script=script.name, args=args):
                result = run_here(script, [*prefix, *args], self.vault, self.env)
                if '--help' in args:
                    self.assertEqual((result.returncode, result.stderr), (0, b''))
                    self.assertIn(b'usage:', result.stdout)
                else:
                    self.assertEqual((result.returncode, result.stdout), (2, b''), result.stderr)
                    error = json.loads(result.stderr)
                    self.assertEqual(error['error'], 'SystemExit')
                    if message:
                        self.assertIn(message, error['message'])
                self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    common = [(('invalid-command',), 'invalid choice'), (('--help',), None)]

    def test_source_usage(self):
        self.check_usage(CLI, ['--json'], [(('sync',), None)])
        self.check_usage(CLI, ['--vault', self.vault, '--json'], self.common + [
            ((), 'command'), (('recap', '--days', 'abc'), None),
            (('sync', '--nonexistent-flag'), 'unrecognized arguments'),
            (('receipt', '--file', 'test.json', '--event-id', 'ev-1'), '--file cannot be combined with receipt flags'),
            (('bridge', '--harness', 'claude', '--install'), '--project-root is required')])

    def test_installed_usage_including_update_rollback_recover(self):
        done = install_here(self.vault, self.state, self.env, '--version', '3.0.0', repeated=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        entry = self.vault / 'beyin.py'
        self.check_usage(entry, ['--json'], self.common + [
            (('update', '--nonexistent-flag'), 'unrecognized arguments')])
        self.check_usage(entry, [], [((cmd, '--json', flag), None) for cmd, flag in (
            ('update', '--metadata-only'), ('rollback', '--check'), ('recover', '--nonexistent-flag'))])

    def test_human_error_and_note_json_use_different_streams(self):
        result = run_here(CLI, ['--vault', self.vault], self.vault, self.env)
        self.assertEqual((result.returncode, result.stdout), (2, b''))
        self.assertIn(b'arguments are required', result.stderr)
        result = run_here(CLI, ['--vault', self.vault, '--json', 'note-read'], self.vault, self.env)
        self.assertEqual((result.returncode, result.stderr), (64, b''))
        error = json.loads(result.stdout)
        self.assertEqual((error['status'], error['error']), ('usage_error', 'NoteUsageError'))

    def test_return_result_keeps_usage_exit_code_and_has_no_output(self):
        spec = importlib.util.spec_from_file_location('cli_json_return_test', CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result, code = cli.main(['--json'], return_result=True)
        self.assertEqual(code, 2)
        self.assertEqual(result['error'], 'SystemExit')
        self.assertEqual((stdout.getvalue(), stderr.getvalue()), ('', ''))


if __name__ == '__main__':
    unittest.main()
