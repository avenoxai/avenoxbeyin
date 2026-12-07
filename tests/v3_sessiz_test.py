"""Quiet runner: one status line, full log in .logs/, at most 20 error lines, the command's exit code."""
import io
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_sessiz as sessiz
import beyin_v3_source_paths as source_paths


def py(code):
    return [sys.executable, '-c', code]


class SessizTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name)

    def run_sessiz(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = sessiz.main(argv, self.vault)
        return code, out.getvalue().splitlines(), err.getvalue()

    def test_success_prints_one_line_and_keeps_full_log(self):
        code, lines, _ = self.run_sessiz(['build', '--'] + py('import sys; print("out"); print("err", file=sys.stderr)'))
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r'^OK  build  \d+s  \(\.logs/build\.log\)$')
        self.assertEqual(sorted((self.vault / '.logs/build.log').read_text(encoding='utf-8').split()), ['err', 'out'])

    def test_log_is_overwritten(self):
        self.run_sessiz(['a', '--'] + py('print("first")'))
        self.run_sessiz(['a', '--'] + py('print("second")'))
        self.assertEqual((self.vault / '.logs/a.log').read_text(encoding='utf-8').strip(), 'second')

    def test_failure_keeps_exit_code_and_caps_error_lines(self):
        code, lines, _ = self.run_sessiz(['t', '--'] + py(
            'import sys\nprint("fine")\nfor i in range(30): print("ERROR %d " % i + "x" * 400)\nsys.exit(3)'))
        self.assertEqual(code, 3)
        self.assertRegex(lines[0], r'^FAIL t rc=3  \d+s  \(\.logs/t\.log\)$')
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
        self.assertFalse((self.vault / '.logs').exists())

    def test_windows_device_log_names_are_rejected(self):
        for name in ('nUl', 'AUX.build', 'com1', 'LPT9.test'):
            with self.subTest(name=name):
                self.assertEqual(self.run_sessiz([name, '--'] + py('print("never run")'))[0], 2)
        self.assertFalse((self.vault / '.logs').exists())

    def test_logs_folder_is_never_scanned(self):
        self.assertTrue(source_paths.scan_skips_dir('.logs', lambda name: False))

    def copy_entry(self):
        scripts = self.vault / '.claude/scripts'
        scripts.mkdir(parents=True)
        shutil.copy(SCRIPTS / 'beyin_v3_sessiz.py', scripts)
        entry = self.vault / 'beyin.py'
        shutil.copy(ROOT / 'scripts/beyin_entry.py', entry)
        return entry

    def test_wrapped_command_keeps_its_own_flags(self):
        # beyin.py must not strip --json/--human from the wrapped command: run the real entry file.
        entry = self.copy_entry()
        result = subprocess.run([sys.executable, str(entry), 'sessiz', 'j', '--'] + py('import sys; print(sys.argv[1:])')
                                + ['--json', '--human'], capture_output=True, encoding='utf-8', env=inherited_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r'^OK  j  \d+s  \(\.logs/j\.log\)$')
        self.assertIn("['--json', '--human']", (self.vault / '.logs/j.log').read_text(encoding='utf-8'))

    def test_failure_preview_preserves_exit_code_on_legacy_stdout(self):
        entry = self.copy_entry()
        line = 'ERROR\tŞifre İptal'
        child = f'import sys; sys.stdout.buffer.write({line.encode("utf-8")!r}); sys.exit(7)'
        result = subprocess.run(
            [sys.executable, str(entry), 'sessiz', 'legacy', '--'] + py(child),
            capture_output=True, encoding='cp1252', env=inherited_env(PYTHONIOENCODING='cp1252'))
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(result.stdout.splitlines()[1:], ['ERROR Sifre Iptal'])
        self.assertEqual((self.vault / '.logs/legacy.log').read_bytes(), line.encode('utf-8'))

    def test_failure_preview_keeps_text_supported_by_legacy_stdout(self):
        entry = self.copy_entry()
        line = 'ERROR Günlük ölçüm'
        child = f'import sys; sys.stdout.buffer.write({line.encode("utf-8")!r}); sys.exit(7)'
        result = subprocess.run(
            [sys.executable, str(entry), 'sessiz', 'legacy', '--'] + py(child),
            capture_output=True, encoding='cp1252', env=inherited_env(PYTHONIOENCODING='cp1252'))
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(result.stdout.splitlines()[1:], [line])


if __name__ == '__main__':
    unittest.main()
