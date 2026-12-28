"""An incomplete explicit audit must not report that memory is balanced (#587)."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ScratchDirectory, isolated_env
from v3_in_process import as_text, install_here, run_here

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
sys.path.append(str(ROOT / 'scripts'))
import beyin_v3_audit as audit


class AuditReadErrorsTest(unittest.TestCase):
    BODY = 'database deployment protocol testing configuration pipeline reliability\n'
    ERROR = {'error': 'OSError', 'message': 'audit source scan failed'}

    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.a = self.write('knowledge/a.md', self.BODY)
        self.b = self.write('knowledge/b.md', self.BODY)
        self.env = isolated_env(self.root / 'home')

    def write(self, relative, body):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding='utf-8')
        return path

    def block(self, path):
        if os.name == 'nt':
            self.skipTest('POSIX read permissions required; injected failures cover every platform')
        mode = path.stat().st_mode
        is_dir = path.is_dir()
        path.chmod(0)
        self.addCleanup(path.chmod, mode)
        try:
            list(path.iterdir()) if is_dir else path.read_bytes()
        except PermissionError:
            return mode
        self.skipTest('current user bypasses read permissions')

    def assert_scan_error(self, target=None):
        with self.assertRaises(OSError) as caught:
            audit.audit_memory(self.vault, target_file=target)
        self.assertIs(type(caught.exception), OSError)
        self.assertEqual(str(caught.exception), self.ERROR['message'])

    def check_installed_failure(self, path):
        installed = install_here(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8'))
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (self.a, self.b)}
        mode = self.block(path)
        for flag in ([], ['--json'], ['--human']):
            with self.subTest(flag=flag):
                result = as_text(run_here(self.vault / 'beyin.py', ['audit', *flag], self.vault, self.env))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(result.stdout, '')
                if flag == ['--human']:
                    self.assertIn('İşlem tamamlanamadı: audit source scan failed', result.stderr)
                    self.assertNotIn('hafiza durumu dengeli', result.stderr)
                else:
                    self.assertEqual(json.loads(result.stderr), self.ERROR)
                self.assertNotIn(str(path), result.stderr)
                self.assertNotIn('PermissionError', result.stderr)
        path.chmod(mode)
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (self.a, self.b)})
        self.assertEqual(len(audit.audit_memory(self.vault)['findings']), 1)

    def test_installed_unreadable_note_is_not_a_healthy_report(self):
        self.check_installed_failure(self.b)

    def test_installed_unreadable_directory_is_not_an_empty_report(self):
        self.check_installed_failure(self.b.parent)

    def test_late_read_or_enumeration_failure_discards_findings_and_sanitizes_errors(self):
        blocked = self.write('knowledge/c.md', self.BODY)
        target = self.write('archive/target.md', self.BODY)

        def denied(original, forbidden):
            def read(path, *args, **kwargs):
                if Path(path) == forbidden:
                    raise PermissionError('PRIVATE-DIRECTORY-AND-CONTENT-CANARY')
                return original(path, *args, **kwargs)
            return read

        walk = [(str(self.a.parent), [], ['a.md', 'b.md', 'c.md'])]
        with patch.object(Path, 'read_bytes', denied(Path.read_bytes, blocked)), patch.object(os, 'walk', return_value=walk):
            self.assert_scan_error()
        with patch.object(os, 'scandir', denied(os.scandir, self.a.parent)):
            self.assert_scan_error()
        with patch.object(Path, 'read_bytes', denied(Path.read_bytes, target)):
            self.assertEqual(len(audit.scan_audit_candidates(self.vault)), 3)
            self.assert_scan_error('archive/target.md')

    def test_excluded_directories_remain_unread_and_invalid_frontmatter_is_skipped(self):
        for name in ('.hidden', 'archive', 'receipts', 'daily', 'node_modules'):
            self.write(name + '/canary.md', 'PRIVATE-CANARY\n')
        self.write('knowledge/bad.md', '---\n{broken json}\n---\n' + self.BODY)
        original = os.scandir

        def guarded(path):
            if Path(path).name in ('.hidden', 'archive', 'receipts', 'daily', 'node_modules'):
                raise AssertionError('excluded directory must not be visited')
            return original(path)

        with patch.object(audit.os, 'scandir', guarded):
            report = audit.audit_memory(self.vault)
        self.assertEqual(report['notes_scanned'], 2)
        self.assertEqual(len(report['findings']), 1)
        self.assertNotIn('PRIVATE-CANARY', json.dumps(report))

    def test_every_note_unreadable_is_an_error_too(self):
        with patch.object(Path, 'read_bytes', side_effect=OSError('PRIVATE-CANARY')):
            self.assert_scan_error()

    def test_missing_target(self):
        with self.assertRaises(FileNotFoundError):
            audit.audit_memory(self.vault, target_file='knowledge/missing.md')


if __name__ == '__main__':
    unittest.main()
