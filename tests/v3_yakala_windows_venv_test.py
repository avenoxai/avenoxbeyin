"""Windows capture window from a virtual environment: the started process is the popup itself.

A Windows venv's python.exe and pythonw.exe are a redirector that starts the base interpreter as
its own child. The broker accepts READY only from the process it started, so every Python helper
must start the base interpreter directly, with __PYVENV_LAUNCHER__ naming the venv, as CPython's
multiprocessing does (bpo-35797).
"""
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env
from v3_yakala_windows_test import FakeSession, MODULE, SCRIPTS, WINDOWS, wait_until, yakala as y


class _Sys:
    """The module's view of `sys`: chosen values over the real module."""

    def __init__(self, **values):
        self.__dict__.update(values)

    def __getattr__(self, name):
        return getattr(sys, name)


class _Stop(OSError):
    pass


class WindowsVenvCommandTest(unittest.TestCase):
    """Cross-platform: the real listener and reader build the child command and environment."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='yakala-venv-test-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.venv, self.base = root / 'venv/Scripts', root / 'base'
        self.venv.mkdir(parents=True)
        self.base.mkdir()
        (root / 'venv/pyvenv.cfg').write_text('home = %s\n' % self.base, encoding='utf-8')
        for folder in (self.venv, self.base):
            for name in ('python.exe', 'pythonw.exe'):
                (folder / name).write_bytes(b'')
        self.spawned = []

    def capture(self, command, **options):
        self.spawned.append((list(command), dict(options.get('env') or {})))
        raise _Stop('captured')

    def use_sys(self, platform='win32', executable=None, base=None, in_venv=True):
        fake = _Sys(platform=platform, executable=str(executable or self.venv / 'pythonw.exe'),
                    _base_executable=str(base or self.base / 'pythonw.exe'),
                    prefix=str(self.venv.parent if in_venv else self.base), base_prefix=str(self.base))
        patcher = patch.object(y, 'sys', fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def listener_spawn(self):
        """Run the real listener until its first warm popup is started; return (command, env)."""
        session = FakeSession()
        for patcher in (
                patch.object(y, '_WIN32', (session, session)),
                patch.object(ctypes, 'get_last_error', session.get_error, create=True),
                patch.object(ctypes, 'set_last_error', session.set_error, create=True),
                patch.object(y, '_clipboard_sequence', return_value=10),
                patch.object(y, '_OwnedProcess', side_effect=self.capture)):
            patcher.start()
            self.addCleanup(patcher.stop)
        result = {}

        def listen():
            try:
                result['code'] = y.listen_windows(self.vault, MODULE, spec='ctrl+alt+b', state=self.state)
            except SystemExit as exc:
                result['code'] = exc.code
        thread = threading.Thread(target=listen, daemon=True)
        thread.start()
        try:
            self.assertTrue(wait_until(lambda: bool(self.spawned), 10))
        finally:
            if thread.is_alive():
                y._windows_stop_listener(self.vault, timeout=5)
            thread.join(10)
        self.assertFalse(thread.is_alive())
        command, env = self.spawned[0]
        self.assertEqual(command[2:5], ['pencere', '--vault', str(self.vault.resolve())])
        self.assertIn('--hazir', command)
        return command, env

    def test_listener_starts_the_base_interpreter_with_the_venv_named(self):
        self.use_sys()
        command, env = self.listener_spawn()
        self.assertEqual(command[0], str(self.base / 'python.exe'))
        self.assertEqual(env.get('__PYVENV_LAUNCHER__'), str(self.venv / 'python.exe'))
        # The broker's own variables survive next to the venv marker.
        self.assertEqual(env.get('PYTHONIOENCODING'), 'utf-8')
        self.assertTrue(env.get('TMP'))

    def test_reader_starts_the_base_interpreter_with_the_venv_named(self):
        self.use_sys()
        with patch.object(y, '_OwnedProcess', side_effect=self.capture):
            self.assertEqual(y._windows_read('clipboard', {}, 1.0), {'error': 'reader-failed'})
        command, env = self.spawned[0]
        self.assertEqual(command[0], str(self.base / 'python.exe'))
        self.assertEqual(command[2:], ['_win-read', 'clipboard'])
        self.assertEqual(env.get('__PYVENV_LAUNCHER__'), str(self.venv / 'python.exe'))
        self.assertEqual(env.get('PYTHONIOENCODING'), 'utf-8')

    def test_plain_install_keeps_its_own_interpreter(self):
        self.use_sys(executable=self.base / 'pythonw.exe', base=self.base / 'pythonw.exe', in_venv=False)
        command, env = self.listener_spawn()
        self.assertEqual(command[0], str(self.base / 'python.exe'))
        self.assertEqual(env.get('__PYVENV_LAUNCHER__'), os.environ.get('__PYVENV_LAUNCHER__'))

    def test_outside_a_venv_a_different_base_path_is_not_followed(self):
        # A packaged install can report another _base_executable without being a venv.
        self.use_sys(in_venv=False)
        self.assertEqual(y._windows_python(), str(self.venv / 'python.exe'))

    def test_missing_base_interpreter_falls_back_to_the_venv(self):
        for name in ('python.exe', 'pythonw.exe'):
            (self.base / name).unlink()
        self.use_sys()
        command, env = self.listener_spawn()
        self.assertEqual(command[0], str(self.venv / 'python.exe'))
        self.assertEqual(env.get('__PYVENV_LAUNCHER__'), os.environ.get('__PYVENV_LAUNCHER__'))

    def test_other_platforms_are_unchanged(self):
        # A POSIX venv interpreter is a link, not a redirector: nothing to bypass.
        self.use_sys(platform='linux', executable=self.venv / 'python.exe', base=self.base / 'python.exe')
        self.assertEqual(y._windows_python(), str(self.venv / 'python.exe'))
        with patch.object(y, '_OwnedProcess', side_effect=self.capture):
            y._windows_read('clipboard', {}, 1.0)
        self.assertEqual(self.spawned[0][1].get('__PYVENV_LAUNCHER__'), os.environ.get('__PYVENV_LAUNCHER__'))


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

DRIVER = '''
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as y
popup = sys.argv[2]
events, logs = {'ready': False, 'failure': False}, []
broker = y._WindowsPopupBroker(lambda *extra: [y._windows_python(), popup, *extra], grant=lambda pid: True,
                               log=logs.append, validate_window=lambda hwnd, pid: True,
                               on_ready=lambda: events.__setitem__('ready', True),
                               on_failure=lambda: events.__setitem__('failure', True))
end = time.monotonic() + 60
while time.monotonic() < end and not (events['ready'] or events['failure'] or broker.error):
    time.sleep(0.05)
started = broker.owned.process.pid if broker.owned else None
error = broker.error
broker.close()
print(json.dumps({'events': events, 'error': error, 'logs': logs, 'started': started,
                  'prefix': sys.prefix}))
'''


@unittest.skipUnless(WINDOWS, 'the venv redirector exists only on Windows')
class RealWindowsVenvTest(unittest.TestCase):
    """End to end on Windows: a real venv, its real redirector, the real broker."""

    def test_popup_from_a_venv_is_accepted_and_keeps_the_venv(self):
        import venv
        with tempfile.TemporaryDirectory(prefix='yakala-venv-real-') as tmp:
            root = Path(tmp)
            venv.EnvBuilder(with_pip=False, symlinks=False).create(root / 'env')
            python = root / 'env/Scripts/python.exe'
            self.assertTrue(python.is_file())
            popup, driver, out = root / 'popup.py', root / 'driver.py', root / 'popup.json'
            popup.write_text(POPUP % (y.WIN_CAPTURE_SCHEMA, y.WIN_CAPTURE_VERSION), encoding='utf-8')
            driver.write_text(DRIVER, encoding='utf-8')
            env = inherited_env()
            env.update(YAKALA_VENV_TEST_OUT=str(out), PYTHONDONTWRITEBYTECODE='1')
            env.pop('__PYVENV_LAUNCHER__', None)
            done = subprocess.run([str(python), str(driver), str(SCRIPTS), str(popup)], env=env,
                                  capture_output=True, text=True, timeout=180)
            self.assertEqual(done.returncode, 0, done.stderr)
            result = json.loads(done.stdout.strip().splitlines()[-1])
            self.assertTrue(result['events']['ready'], result)
            self.assertIsNone(result['error'], result)
            child = json.loads(out.read_text(encoding='utf-8'))
            # The popup runs inside the venv, and it is the process the broker started.
            self.assertEqual(os.path.normcase(child['prefix']), os.path.normcase(result['prefix']))
            self.assertEqual(child['pid'], result['started'])


if __name__ == '__main__':
    unittest.main()
