from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from v3_package_helpers import INSTALLER, clean_environ, run_python
from v3_install_legacy_test import InstallCase

class ElevatedShellTest(InstallCase):
    # #1367: Windows CI itself may be elevated.
    def run_main(self, elevated, *args):
        out, err = io.StringIO(), io.StringIO()
        previous = os.umask(0o077)
        os.umask(previous)
        argv = ['install_v3.py', '--vault', str(self.vault), '--state', str(self.state), *args]
        try:
            with patch.object(self.installer, 'elevated_windows', return_value=elevated), \
                    clean_environ(HOME=str(self.home), USERPROFILE=str(self.home), BEYIN_V3_NO_SPAWN='1',
                                  BEYIN_UPDATES_OFF='1'), \
                    patch.object(sys, 'argv', argv), redirect_stdout(out), redirect_stderr(err):
                code = self.installer.main()
        finally:
            os.umask(previous)
        self.assertEqual((code, err.getvalue()), (0, ''))
        return json.loads(out.getvalue())

    def test_only_an_elevated_install_warns_and_it_still_installs(self):
        self.assertIn('yönetici', self.run_main(True, '--plan')['elevated_shell_warning'])
        self.assertNotIn('elevated_shell_warning', self.run_main(False, '--plan'))
        self.assertFalse(self.state.exists())
        result = self.run_main(True)
        self.assertEqual(result['status'], 'installed')
        self.assertIn('WinError 5', result['elevated_shell_warning'])
        self.assertTrue((self.state / 'v3-install.json').is_file())
        self.assertNotIn('elevated_shell_warning', self.run_main(False))
        self.assertNotIn('elevated_shell_warning', self.run_main(True, '--uninstall'))

    def test_detection_never_stops_the_installer(self):
        detect = self.installer.elevated_windows
        self.assertIsInstance(detect(), bool)

        for platform, answer, expected in (('posix', 1, False), ('nt', 1, True), ('nt', 0, False),
                                           ('nt', OSError(), False), ('nt', ValueError(), False), ('nt', None, False)):
            fake = Mock() if answer is not None else object()
            if answer is not None:
                fake.windll.shell32.IsUserAnAdmin.side_effect = [answer]
            with self.subTest(platform=platform, answer=answer), patch.dict(sys.modules, ctypes=fake), \
                    patch.object(self.installer.os, 'name', platform):
                self.assertIs(detect(), expected)

class InstallPathsTest(InstallCase):
    def command(self, vault, state, *options):
        args = ['--vault', vault, '--state', state, *options]
        done = run_python(INSTALLER, args, self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_reconcile_hooks_survives_cp1252_pipe_with_turkish_vault_path(self):
        self.env.update(PYTHONUTF8='0', PYTHONIOENCODING='cp1252')
        vault, state, pinned = (self.base / (name + '-Şule') for name in ('kasa', 'state', 'ozel'))
        vault.mkdir()
        pinned.mkdir()
        self.command(vault, state)
        runtime = vault / '.beyin-runtime.json'
        data = json.loads(runtime.read_text(encoding='utf-8-sig'))
        runtime.write_text(json.dumps(dict(data, state=str(pinned)), ensure_ascii=False), encoding='utf-8')
        result = self.command(vault, state, '--reconcile-hooks')
        self.assertIn('status', result)
        self.assertIn('Şule', json.dumps(result, ensure_ascii=False))

    def test_quoted_tilde_vault_and_state_open_in_the_home_folder(self):
        vault = self.home / 'kasa-Şule'
        vault.mkdir()
        self.env['PYTHONUTF8'] = '1'
        self.command('~/kasa-Şule', '~/durum')
        pin = json.loads((vault / '.beyin-runtime.json').read_text(encoding='utf-8'))
        self.assertEqual(Path(pin['state']), self.home / 'durum')
        self.assertEqual(list(self.vault.iterdir()), [])
        for name in ('.omp/hooks/pre/beyin-v3.ts', '.pi/extensions/beyin-v3.ts'):
            self.assertIn(json.dumps(str(vault)), (vault / name).read_text(encoding='utf-8'), name)

if __name__ == '__main__':
    unittest.main()
