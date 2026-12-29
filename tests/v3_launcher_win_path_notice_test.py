"""Regression tests for Windows PATH normalization in user launcher post-install notice."""
import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_user_launcher as launcher  # noqa: E402


class LauncherWindowsPathNoticeTest(unittest.TestCase):
    def _run_install(self, path_entries):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / 'vault'
            vault.mkdir()
            (vault / 'beyin.py').write_text('print("ok")\n', encoding='utf-8')
            bindir = root / 'AppData/Local/Beyin/bin'
            cfg = root / 'AppData/Local/Beyin/beyin-launcher.json'
            buf = io.StringIO()
            with patch.object(launcher, 'directories', return_value=(bindir, cfg)), \
                 patch.object(launcher, 'native', return_value=Path('C:/fake/claude.exe')), \
                 patch.object(launcher, 'wrapper', return_value=b'stub'), \
                 patch.object(os, 'get_exec_path', return_value=path_entries(bindir)), \
                 contextlib.redirect_stdout(buf):
                rc = launcher.manage(vault, ['install', '--default', 'claude'])
            return rc, buf.getvalue()

    def test_windows_path_already_present_with_different_case_quotes_or_slash_suppresses_hint(self):
        variants = (
            lambda d: [str(d).lower()],
            lambda d: [str(d) + '\\'],
            lambda d: ['"' + str(d).upper() + '\\"'],
        )
        with patch.object(launcher.os, 'name', 'nt'):
            for idx, entries in enumerate(variants):
                with self.subTest(variant=idx):
                    rc, out = self._run_install(entries)
                    self.assertEqual(rc, 0)
                    self.assertNotIn('PATH değişkenine bu klasörü ekleyin', out)

    def test_negative_control_missing_path_still_prints_hint(self):
        with patch.object(launcher.os, 'name', 'nt'):
            rc, out = self._run_install(lambda _d: [r'C:\Windows\System32'])
            self.assertEqual(rc, 0)
            self.assertIn('PATH değişkenine bu klasörü ekleyin', out)


if __name__ == '__main__':
    unittest.main()
