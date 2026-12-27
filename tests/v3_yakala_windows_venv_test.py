"""A Windows venv must preserve the environment and report the actual popup PID."""
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env
from v3_yakala_helpers import YakalaCase
from v3_yakala_window_helpers import listen, seen
from v3_yakala_windows_test import FakeSession, MODULE, SCRIPTS, WINDOWS, yakala as y

class WindowsVenvCommandTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.venv, self.base = self.root / 'env/Scripts', self.root / 'base'
        for folder in (self.venv, self.base):
            folder.mkdir(parents=True)
            for name in ('python.exe', 'pythonw.exe'):
                (folder / name).touch()
        self.simulate()
        self.launch = self.enterContext(patch.object(y, '_OwnedProcess', side_effect=OSError))

    def simulate(self, platform='win32', venv=True, folder=None):
        fake = seen(sys, platform=platform, executable=str((folder or self.venv) / 'pythonw.exe'),
                    _base_executable=str(self.base / 'pythonw.exe'), base_prefix=str(self.base),
                    prefix=str(self.venv.parent if venv else self.base))
        self.start(patch.object(y, 'sys', fake))

    def check_launch(self, folder, redirect=False):
        args, kwargs = self.launch.call_args
        env = kwargs['env']
        self.assertEqual(args[0][0], str(folder / 'python.exe'))
        expected = str(self.venv / 'python.exe') if redirect else os.environ.get('__PYVENV_LAUNCHER__')
        self.assertEqual(env.get('__PYVENV_LAUNCHER__'), expected)
        self.assertEqual(env.get('PYTHONIOENCODING'), 'utf-8')
        return args[0], env

    def test_listener_starts_the_base_interpreter_with_the_venv_named(self):
        FakeSession().install(self)
        with patch.object(y, '_clipboard_sequence', return_value=10):
            thread, result = listen(self.vault, MODULE, 'ctrl+alt+b', self.state)
            try:
                thread.join(10)  # A failed popup must wake the listener without another key press.
                self.assertEqual(result, {'code': 'OSError'})
            finally:
                if thread.is_alive():
                    y._windows_stop_listener(self.vault, timeout=5)
                thread.join(10)
        self.assertFalse(thread.is_alive())
        command, env = self.check_launch(self.base, True)
        self.assertEqual(command[2:5], ['pencere', '--vault', str(self.vault.resolve())])
        self.assertIn('--hazir', command)
        self.assertTrue(env.get('TMP'))

    def test_only_a_windows_venv_with_a_usable_base_needs_a_redirect(self):
        for case, config, folder in [('venv', {}, self.base), ('plain', dict(venv=False, folder=self.base), self.base),
                                     ('packaged', dict(venv=False), self.venv), ('posix', dict(platform='linux'), self.venv),
                                     ('missing', {}, self.venv)]:
            with self.subTest(case=case):
                if case == 'missing':
                    for exe in self.base.glob('*.exe'):
                        exe.unlink()
                self.simulate(**config)
                self.launch.reset_mock()
                self.assertEqual(y._windows_read('clipboard', {}, 1.0), {'error': 'reader-failed'})
                command, _ = self.check_launch(folder, case == 'venv')
                self.assertEqual(command[2:], ['_win-read', 'clipboard'])

POPUP = '''
import json, os, sys
instance = sys.argv[sys.argv.index('--instance') + 1]
with open(os.environ['YAKALA_VENV_TEST_OUT'], 'w', encoding='utf-8') as out:
    json.dump({'pid': os.getpid(), 'prefix': sys.prefix}, out)
message = dict(type='READY', instance=instance, schema=%d, version=%r, hwnd=4242, pid=os.getpid())
sys.stdout.buffer.write(json.dumps(message).encode() + b'\\n')
sys.stdout.buffer.flush()
sys.stdin.buffer.readline()
'''

DRIVER = """
import json, queue, sys
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as y
ready = queue.Queue()
broker = y._WindowsPopupBroker(lambda *extra: [y._windows_python(), sys.argv[2], *extra], grant=lambda pid: True,
                               log=lambda text: None, validate_window=lambda hwnd, pid: True,
                               on_ready=lambda: ready.put(True), on_failure=lambda: ready.put(False))
try:
    if not ready.get(timeout=60) or broker.error:
        raise RuntimeError(broker.error)
    print(json.dumps(dict(started=broker.owned.process.pid, prefix=sys.prefix)))
finally:
    broker.close()
"""

@unittest.skipUnless(WINDOWS, 'the venv redirector exists only on Windows')
class RealWindowsVenvTest(YakalaCase):
    def test_popup_from_a_venv_is_accepted_and_keeps_the_venv(self):
        import venv
        root = self.root
        venv.EnvBuilder(with_pip=False, symlinks=False).create(root / 'env')
        popup = self.file('popup.py', POPUP % (y.WIN_CAPTURE_SCHEMA, y.WIN_CAPTURE_VERSION))
        out = root / 'popup.json'
        env = inherited_env(YAKALA_VENV_TEST_OUT=str(out), PYTHONDONTWRITEBYTECODE='1')
        env.pop('__PYVENV_LAUNCHER__', None)
        done = subprocess.run([str(root / 'env/Scripts/python.exe'), '-c', DRIVER, str(SCRIPTS), str(popup)],
                              env=env, capture_output=True, text=True, timeout=180)
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        child = json.loads(out.read_text(encoding='utf-8'))
        self.assertEqual(os.path.normcase(child['prefix']), os.path.normcase(result['prefix']))
        self.assertEqual(child['pid'], result['started'])

if __name__ == '__main__':
    unittest.main()
