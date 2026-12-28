"""Background spawn contract, with native Windows descendant-window verification."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, ScratchDirectory, isolated_env
from v3_in_process import fresh_runtime, install_here


class BackgroundWindowTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.env = dict(isolated_env(self.root / 'home'), BEYIN_V3_NO_SPAWN='0')

    def capture(self, kind, platform):
        vault, state = self.root / (kind + platform), self.root / (kind + platform + '-state')
        vault.mkdir()
        if platform == 'nt':
            install = install_here(vault, state, self.env, '--version', '3.0.0', repeated=False)
            self.assertEqual(install.returncode, 0, install.stderr)
            folder = vault / '.claude/scripts'
        else:
            (vault / '.beyin-version').write_text('3.0.0', encoding='utf-8')
            folder = ROOT / 'template/.claude/scripts'
        with fresh_runtime(self.root, self.env, folder):
            import beyin_v3_hook as hook
            import beyin_v3_releases as releases
            module = hook if kind == 'hook' else releases
            flags = dict(CREATE_NEW_PROCESS_GROUP=0x200, DETACHED_PROCESS=8, CREATE_NO_WINDOW=0x08000000)
            with (patch.object(module, 'os', SimpleNamespace(**dict(vars(os), name=platform))),
                  patch.multiple(subprocess, create=True, **flags), patch.object(subprocess, 'Popen') as spawn,
                  contextlib.redirect_stdout(io.StringIO())):
                if kind == 'hook':
                    args = ['hook', '--vault', str(vault), '--state', str(state), '--harness', 'claude', '--metadata-only']
                    event = json.dumps(dict(hook_event_name='SessionEnd', session_id='window-test'))
                    with patch.object(sys, 'argv', args), patch.object(sys, 'stdin', io.StringIO(event)):
                        hook.main()
                else:
                    releases.session_start(vault, state)
            spawn.assert_called_once()
            self.assertIn('--worker', spawn.call_args.args[0])
            return spawn.call_args.kwargs

    def test_workers_detach_and_silence_standard_streams(self):
        for kind in ('hook', 'release'):
            with self.subTest(kind=kind):
                options = self.capture(kind, 'nt')
                self.assertEqual(options['creationflags'], 0x08000200)
                self.assertNotIn('start_new_session', options)
                self.assertTrue(options['close_fds'])
                for stream in ('stdin', 'stdout', 'stderr'):
                    self.assertEqual(options[stream], subprocess.DEVNULL)
                options = self.capture(kind, 'posix')
                self.assertTrue(options['start_new_session'])
                self.assertNotIn('creationflags', options)

    @unittest.skipUnless(os.name == 'nt', 'native Windows console API required')
    def test_windows_worker_and_descendant_have_no_visible_console(self):
        # Use production entry-point options, then run a synthetic worker and its
        # ordinary (no extra flags) child. No real vault or network operation.
        console_api = ('from ctypes import wintypes\n'
                       'ctypes.windll.kernel32.GetConsoleWindow.restype = wintypes.HWND\n'
                       'ctypes.windll.user32.IsWindowVisible.argtypes = [wintypes.HWND]\n'
                       'ctypes.windll.user32.IsWindowVisible.restype = wintypes.BOOL\n')
        probe = self.root / 'probe.py'
        probe.write_text('import ctypes, json, sys\n' + console_api +
                         'hwnd = ctypes.windll.kernel32.GetConsoleWindow()\n'
                         'visible = bool(hwnd and ctypes.windll.user32.IsWindowVisible(hwnd))\n'
                         'open(sys.argv[1], "w").write(json.dumps(visible))\n', encoding='utf-8')
        worker = self.root / 'worker.py'
        worker.write_text('import subprocess, sys, ctypes, json\n' + console_api +
                          'hwnd = ctypes.windll.kernel32.GetConsoleWindow()\n'
                          'open(sys.argv[2] + ".worker", "w").write(json.dumps(bool(hwnd and ctypes.windll.user32.IsWindowVisible(hwnd))))\n'
                          'subprocess.run([sys.executable, sys.argv[1], sys.argv[2]], check=True)\n', encoding='utf-8')
        for kind in ('hook', 'release'):
            with self.subTest(kind=kind):
                options = self.capture(kind, 'nt')
                output = self.root / (kind + '.json')
                process = subprocess.Popen([sys.executable, str(worker), str(probe), str(output)], env=self.env, **options)
                self.assertEqual(process.wait(timeout=20), 0)
                self.assertFalse(json.loads(output.read_text()))
                self.assertFalse(json.loads(Path(str(output) + '.worker').read_text()))


if __name__ == '__main__':
    unittest.main()
