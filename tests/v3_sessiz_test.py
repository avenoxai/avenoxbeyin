"""Quiet runner: one status line, full log in the machine-local per-project state, at most 20 masked error lines."""
import contextlib
import io
from contextlib import redirect_stdout, redirect_stderr
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env, install, isolated_env
from v3_transaction_root_test import link_directory

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_sessiz as sessiz
import beyin_v3_source_paths as source_paths

FAKE_TOKEN = 'sk-' + 'a1B2c3D4' * 4  # shaped like a provider key; not a real credential


def py(code):
    return [sys.executable, '-c', code]


@contextlib.contextmanager
def working_in(folder):
    old = os.getcwd()
    os.chdir(folder)
    try:
        yield
    finally:
        os.chdir(old)


class SessizTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.project = self.root / 'project'
        for folder in (self.vault, self.state, self.project):
            folder.mkdir()
        chdir = working_in(self.project)
        chdir.__enter__()
        self.addCleanup(chdir.__exit__, None, None, None)

    def log(self, name):
        return sessiz.log_folder(self.state) / (name + '.log')

    def run_sessiz(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = sessiz.main(argv, self.vault, state=self.state)
        return code, out.getvalue().splitlines(), err.getvalue()

    def test_success_prints_one_line_and_keeps_full_log(self):
        code, lines, _ = self.run_sessiz(['build', '--'] + py('import sys; print("out"); print("err", file=sys.stderr)'))
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0].split('  ')[:2], ['OK', 'build'])
        self.assertTrue(lines[0].endswith('(' + str(self.log('build')) + ')'), lines[0])
        self.assertEqual(sorted(self.log('build').read_text(encoding='utf-8').split()), ['err', 'out'])

    def test_log_is_overwritten(self):
        self.run_sessiz(['a', '--'] + py('print("first")'))
        self.run_sessiz(['a', '--'] + py('print("second")'))
        self.assertEqual(self.log('a').read_text(encoding='utf-8').strip(), 'second')
        self.assertEqual([p.name for p in self.log('a').parent.iterdir()], ['a.log'])  # no temp file left

    def test_failure_keeps_exit_code_and_caps_error_lines(self):
        code, lines, _ = self.run_sessiz(['t', '--'] + py(
            'import sys\nprint("fine")\nfor i in range(30): print("ERROR %d " % i + "x" * 400)\nsys.exit(3)'))
        self.assertEqual(code, 3)
        self.assertRegex(lines[0], r'^FAIL t rc=3  \d+s  \(')
        self.assertEqual(len(lines), 21)
        self.assertTrue(all(len(line) <= 240 for line in lines[1:]))
        self.assertNotIn('fine', lines)

    def test_traceback_lines_are_matched(self):
        code, lines, _ = self.run_sessiz(['t', '--'] + py('raise ValueError("boom")'))
        self.assertEqual(code, 1)
        self.assertTrue(any('Traceback' in line for line in lines))
        self.assertTrue(any('ValueError: boom' in line for line in lines))

    def test_missing_command_is_a_failure(self):
        code, lines, _ = self.run_sessiz(['m', '--', 'no-such-command-beyin-sessiz'])
        self.assertEqual(code, 127)
        self.assertTrue(lines[0].startswith('FAIL m rc=127'))

    def test_bad_usage_exits_2(self):
        for argv in ([], ['x'], ['x', '--'], ['../x', '--', 'true'], ['x', 'true']):
            self.assertEqual(self.run_sessiz(argv)[0], 2, argv)
        self.assertFalse((self.state / 'sessiz').exists())

    def test_windows_device_log_names_are_rejected(self):
        for name in ('nUl', 'AUX.build', 'com1', 'LPT9.test'):
            with self.subTest(name=name):
                self.assertEqual(self.run_sessiz([name, '--'] + py('print("never run")'))[0], 2)
        self.assertFalse((self.state / 'sessiz').exists())

    def test_logs_folder_is_never_scanned(self):
        self.assertTrue(source_paths.scan_skips_dir('.logs', lambda name: False))

    def test_log_lives_in_machine_local_state_not_in_the_vault(self):
        self.run_sessiz(['a', '--'] + py('print("x")'))
        self.assertTrue(self.log('a').is_file())
        self.assertEqual(self.log('a').parent.parent, self.state / 'sessiz')
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_projects_get_separate_logs(self):
        other = self.root / 'other'
        other.mkdir()
        self.run_sessiz(['a', '--'] + py('print("one")'))
        first = self.log('a')
        with working_in(other):
            self.run_sessiz(['a', '--'] + py('print("two")'))
            second = self.log('a')
        self.assertNotEqual(first.parent, second.parent)
        self.assertEqual(first.read_text(encoding='utf-8').strip(), 'one')
        self.assertEqual(second.read_text(encoding='utf-8').strip(), 'two')

    def test_subfolder_shares_the_project_log(self):
        (self.project / '.git').mkdir()
        (self.project / 'sub').mkdir()
        first = self.log('a')
        with working_in(self.project / 'sub'):
            self.assertEqual(self.log('a'), first)

    def test_hardlinked_log_name_is_replaced_not_truncated(self):
        outside = self.root / 'outside.txt'
        outside.write_text('precious', encoding='utf-8')
        folder = self.log('a').parent
        folder.mkdir(parents=True)
        os.link(outside, self.log('a'))
        self.assertEqual(self.run_sessiz(['a', '--'] + py('print("fresh")'))[0], 0)
        self.assertEqual(outside.read_text(encoding='utf-8'), 'precious')
        self.assertEqual(self.log('a').read_text(encoding='utf-8').strip(), 'fresh')

    def test_symlinked_log_name_is_replaced_not_followed(self):
        outside = self.root / 'outside.txt'
        outside.write_text('precious', encoding='utf-8')
        self.log('a').parent.mkdir(parents=True)
        try:
            os.symlink(outside, self.log('a'))
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.assertEqual(self.run_sessiz(['a', '--'] + py('print("fresh")'))[0], 0)
        self.assertEqual(outside.read_text(encoding='utf-8'), 'precious')
        self.assertFalse(self.log('a').is_symlink())
        self.assertEqual(self.log('a').read_text(encoding='utf-8').strip(), 'fresh')

    def test_linked_log_folder_is_refused(self):
        outside = self.root / 'elsewhere'
        outside.mkdir()
        folder = self.log('a').parent
        folder.parent.mkdir(parents=True)
        if link_directory(outside, folder) is None:
            self.skipTest('directory links unavailable')
        code, lines, err = self.run_sessiz(['a', '--'] + py('print("never")'))
        self.assertEqual(code, 126)
        self.assertEqual(lines, [])
        self.assertIn('guvenli degil', err)
        self.assertEqual(list(outside.iterdir()), [])

    def test_secret_in_error_preview_is_masked_but_log_stays_complete(self):
        code, lines, _ = self.run_sessiz(['s', '--'] + py(f'import sys; print("ERROR bad key {FAKE_TOKEN}"); sys.exit(1)'))
        self.assertEqual(code, 1)
        self.assertNotIn(FAKE_TOKEN[3:], '\n'.join(lines))
        self.assertIn('[REDACTED]', lines[1])
        self.assertIn(FAKE_TOKEN, self.log('s').read_text(encoding='utf-8'))

    def test_preview_is_withheld_when_the_secret_filter_cannot_run(self):
        (self.state / 'secret-patterns.txt').write_text('ab\n', encoding='utf-8')  # invalid: shorter than 4 characters
        code, lines, _ = self.run_sessiz(['s', '--'] + py(f'import sys; print("ERROR {FAKE_TOKEN}"); sys.exit(1)'))
        self.assertEqual(code, 1)
        self.assertEqual(lines[1:], [sessiz.WITHHELD])

    def test_preview_scans_only_the_tail_of_a_large_log(self):
        child = ('import sys\nprint("ERROR early")\n' + 'for i in range(2000): print("ok " + "x" * 200)\n'
                 'print("ERROR late")\nsys.exit(1)')
        with patch.object(sessiz, 'MAX_SCAN', 64 * 1024):
            code, lines, _ = self.run_sessiz(['big', '--'] + py(child))
        self.assertEqual(code, 1)
        self.assertEqual(lines[1:], ['ERROR late'])
        self.assertIn('ERROR early', self.log('big').read_text(encoding='utf-8'))

    def test_huge_lines_are_bounded(self):
        started = time.monotonic()
        child = ('import sys\n'
                 'sys.stdout.write("error " + "y" * 20_000_000 + "\\n")\n'
                 'sys.stdout.write("error " + "z" * 100_000 + "\\n")\n'
                 'print("ERROR tail")\nsys.exit(1)')
        code, lines, _ = self.run_sessiz(['h', '--'] + py(child))
        self.assertEqual(code, 1)
        self.assertEqual([line[:7] for line in lines[1:]], ['error z', 'ERROR t'])
        self.assertTrue(all(len(line) <= 240 for line in lines[1:]))
        self.assertLess(time.monotonic() - started, 30)

    def test_secret_cut_by_the_line_limit_is_not_shown(self):
        # Review of #1356: the line was cut before masking, so the head of a token crossing the cut was shown.
        padded = f'import sys; print(" " * {sessiz.MAX_LINE - 24} + "ERROR key {FAKE_TOKEN}"); sys.exit(1)'
        shrunk = ('import sys; print("ERROR password=" + "P" * %d + " key %s"); sys.exit(1)'
                  % (sessiz.MAX_LINE - 33, FAKE_TOKEN))  # masking shortens the head, the cut token moves into view
        for name, child in (('padded', padded), ('shrunk', shrunk)):
            with self.subTest(name=name):
                code, lines, _ = self.run_sessiz([name, '--'] + py(child))
                self.assertEqual(code, 1)
                self.assertEqual(len(lines), 2)
                self.assertNotIn(FAKE_TOKEN[3:11], lines[1])
                self.assertIn('[REDACTED]', lines[1])
                self.assertIn(FAKE_TOKEN, self.log(name).read_text(encoding='utf-8'))  # the log stays complete

    def test_ctrl_c_stops_the_command_and_keeps_the_partial_log(self):
        # Review of #1356: Ctrl+C was a traceback and the output so far was thrown away.
        wait, calls = subprocess.Popen.wait, []

        def interrupted(process, timeout=None):
            if not calls:
                calls.append(process)
                raise KeyboardInterrupt
            return wait(process, timeout)

        child = 'import time; print("ERROR partial", flush=True); time.sleep(120)'
        started = time.monotonic()
        with patch.object(subprocess.Popen, 'wait', interrupted):
            code, lines, _ = self.run_sessiz(['c', '--'] + py(child))
        self.assertEqual(code, 128 + signal.SIGINT)
        self.assertRegex(lines[0], r'^FAIL c rc=130  ')
        self.assertIsNotNone(calls[0].returncode)  # the command was stopped and reaped
        self.assertLess(time.monotonic() - started, 60)
        self.assertEqual([p.name for p in self.log('c').parent.iterdir()], ['c.log'])  # no temp log left


class SessizInstalledTest(unittest.TestCase):
    """The real installed `beyin.py sessiz`, not the module alone."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        cls.vault, cls.state, cls.project = cls.root / 'vault', cls.root / 'state', cls.root / 'project'
        cls.vault.mkdir()
        cls.project.mkdir()
        cls.env = inherited_env(**isolated_env(cls.root / 'home'))
        result = install(cls.vault, cls.state, cls.env)
        if result.returncode:
            raise AssertionError(result.stderr.decode('utf-8', 'replace'))

    def sessiz(self, name, *command, encoding='utf-8', **env):
        return subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'sessiz', name, '--', *command],
                              capture_output=True, encoding=encoding, cwd=self.project, env={**self.env, **env}, timeout=120)

    def log(self, name):
        with working_in(self.project):
            return sessiz.log_folder(self.state) / (name + '.log')

    def test_wrapped_command_keeps_its_own_flags_and_log_stays_out_of_the_vault(self):
        # beyin.py must not strip --json/--human from the wrapped command.
        result = self.sessiz('j', *py('import sys; print(sys.argv[1:])'), '--json', '--human')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r'^OK  j  \d+s  \(')
        self.assertIn(str(self.state / 'sessiz'), result.stdout)
        self.assertIn("['--json', '--human']", self.log('j').read_text(encoding='utf-8'))
        self.assertFalse((self.vault / '.logs').exists())

    def test_failure_preview_masks_secrets(self):
        result = self.sessiz('m', *py(f'import sys; print("ERROR key {FAKE_TOKEN}"); sys.exit(4)'))
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertNotIn(FAKE_TOKEN[3:], result.stdout)
        self.assertIn('[REDACTED]', result.stdout)

    def test_failure_preview_preserves_exit_code_on_legacy_stdout(self):
        line = 'ERROR\tŞifre İptal'
        child = f'import sys; sys.stdout.buffer.write({line.encode("utf-8")!r}); sys.exit(7)'
        result = self.sessiz('legacy', *py(child), encoding='cp1252', PYTHONIOENCODING='cp1252')
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(result.stdout.splitlines()[1:], ['ERROR Sifre Iptal'])
        self.assertEqual(self.log('legacy').read_bytes(), line.encode('utf-8'))

    def test_failure_preview_keeps_text_supported_by_legacy_stdout(self):
        line = 'ERROR Günlük ölçüm'
        child = f'import sys; sys.stdout.buffer.write({line.encode("utf-8")!r}); sys.exit(7)'
        result = self.sessiz('legacy2', *py(child), encoding='cp1252', PYTHONIOENCODING='cp1252')
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(result.stdout.splitlines()[1:], [line])

    @unittest.skipUnless(hasattr(signal, 'SIGKILL'), 'POSIX signals')
    def test_command_ended_by_a_signal_exits_128_plus_signal(self):
        # Review of #1356: the negative return code leaked out as rc=-9 and exit status 247.
        result = self.sessiz('killed', *py('import os, signal; print("ERROR x", flush=True); '
                                           'os.kill(os.getpid(), signal.SIGKILL)'))
        self.assertEqual(result.returncode, 128 + signal.SIGKILL, result.stderr)
        self.assertRegex(result.stdout, r'^FAIL killed rc=137  ')
        self.assertEqual(result.stdout.splitlines()[1:], ['ERROR x'])

    @unittest.skipUnless(hasattr(signal, 'SIGKILL'), 'POSIX signals')
    def test_sigterm_stops_the_command_and_keeps_the_partial_log(self):
        # Review of #1356: SIGTERM to the runner (a client timeout) left the command running,
        # the previous log in place and the raw output in a temp file.
        marker = self.root / 'child.pid'
        child = ('import os, time; print("ERROR partial", flush=True); '
                 f'open({str(marker)!r}, "w").write(str(os.getpid())); time.sleep(120)')
        runner = subprocess.Popen([sys.executable, str(self.vault / 'beyin.py'), 'sessiz', 'stopped', '--', *py(child)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.project, env=self.env)
        self.addCleanup(runner.kill)
        deadline = time.monotonic() + 60
        while not (marker.is_file() and marker.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        pid = int(marker.read_text())

        def stop_child():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

        self.addCleanup(stop_child)
        runner.send_signal(signal.SIGTERM)
        out, err = runner.communicate(timeout=60)
        self.assertEqual(runner.returncode, 128 + signal.SIGTERM, err)
        self.assertRegex(out.decode('utf-8'), r'^FAIL stopped rc=143  ')
        self.assertEqual(out.decode('utf-8').splitlines()[1:], ['ERROR partial'])
        self.assertEqual(self.log('stopped').read_text(encoding='utf-8').strip(), 'ERROR partial')
        self.assertEqual([p.name for p in self.log('stopped').parent.glob('.*')], [])  # no temp log left
        with self.assertRaises(ProcessLookupError):  # the command was stopped and reaped, not orphaned
            os.kill(pid, 0)


if __name__ == '__main__':
    unittest.main()
