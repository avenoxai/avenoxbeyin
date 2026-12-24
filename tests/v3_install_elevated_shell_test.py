"""The installer warns, and never refuses, in an elevated Windows shell (#1367).

GitHub's Windows runners are elevated, so nothing here assumes the real answer on Windows.
"""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from v3_package_helpers import INSTALLER, clean_environ


def load_installer():
    spec = importlib.util.spec_from_file_location('beyin_elevated_installer', INSTALLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ElevatedShellTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='beyin-elevated-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.vault = self.base / 'Kasa'
        self.vault.mkdir()
        self.state = self.base / 'state'
        self.installer = load_installer()
        home = self.base / 'home'
        home.mkdir()
        env = clean_environ(HOME=str(home), USERPROFILE=str(home), BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1')
        env.start()
        self.addCleanup(env.stop)

    def run_main(self, elevated, *args):
        out, err = io.StringIO(), io.StringIO()
        previous = os.umask(0o077)
        os.umask(previous)
        argv = ['install_v3.py', '--vault', str(self.vault), '--state', str(self.state), *args]
        try:
            with patch.object(self.installer, 'elevated_windows', return_value=elevated), \
                    patch.object(sys, 'argv', argv), redirect_stdout(out), redirect_stderr(err):
                code = self.installer.main()
        finally:
            os.umask(previous)
        self.assertEqual((code, err.getvalue()), (0, ''))
        return json.loads(out.getvalue())

    def test_elevated_install_warns_and_still_installs(self):
        plan = self.run_main(True, '--plan')
        self.assertIn('yönetici', plan['elevated_shell_warning'])
        self.assertFalse(self.state.exists())
        result = self.run_main(True)
        self.assertEqual(result['status'], 'installed')
        self.assertIn('WinError 5', result['elevated_shell_warning'])
        self.assertTrue((self.state / 'v3-install.json').is_file())
        self.assertNotIn('elevated_shell_warning', self.run_main(True, '--uninstall'))

    def test_ordinary_shell_gets_no_warning(self):
        self.assertNotIn('elevated_shell_warning', self.run_main(False, '--plan'))
        self.assertNotIn('elevated_shell_warning', self.run_main(False))

    def test_detection_never_stops_the_installer(self):
        detect = self.installer.elevated_windows
        self.assertIsInstance(detect(), bool)

        def shell(answer):
            return types.SimpleNamespace(windll=types.SimpleNamespace(
                shell32=types.SimpleNamespace(IsUserAnAdmin=answer)))

        def broken():
            raise OSError('refused')

        def unexpected():
            raise ValueError('Procedure called with not enough arguments')

        for name, fake, expected in (('posix', shell(lambda: 1), False), ('nt', shell(lambda: 1), True),
                                     ('nt', shell(lambda: 0), False), ('nt', shell(broken), False),
                                     ('nt', shell(unexpected), False),
                                     ('nt', types.SimpleNamespace(), False)):
            with self.subTest(name=name, expected=expected), \
                    patch.dict(sys.modules, ctypes=fake), patch.object(self.installer.os, 'name', name):
                found = detect()
            self.assertIs(found, expected)


if __name__ == '__main__':
    unittest.main()
