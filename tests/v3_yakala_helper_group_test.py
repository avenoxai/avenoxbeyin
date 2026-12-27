import os
import signal
import subprocess
import sys
import socket
import textwrap
import time
import unittest

from v3_package_helpers import inherited_env
from v3_yakala_helpers import SCRIPTS, YakalaCase, yakala

POSIX = os.name != 'nt'

# The grandchild owns the only client socket. Its exit gives EOF without
# guessing whether a pause in a heartbeat means the process has stopped.
CHILD = """
import socket, sys
client = socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=120)
print('ready', flush=True)
client.recv(1)
"""
HELPER = """
import os, subprocess, sys, time
mode, port, session, child = sys.argv[1:]
proc = subprocess.Popen([sys.executable, '-I', '-c', child, port], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
if not proc.stdout.readline():
    sys.exit(1)
with open(session, 'w') as out:
    out.write(str(os.getsid(0)) if hasattr(os, 'getsid') else '')
if mode == 'flood':
    sys.stdout.write('x' * 200000)
    sys.stdout.flush()
if mode != 'exit':
    time.sleep(120)
"""

ENGINE = textwrap.dedent('''\
    import signal, sys
    signal.signal(signal.SIGINT, signal.default_int_handler)
    sys.path.insert(0, sys.argv[1])
    import beyin_v3_yakala as yakala
    try:
        yakala._run(sys.argv[2:], timeout=120)
    except KeyboardInterrupt:
        sys.exit(130)
''')

class HelperGroupTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.session = self.root / 'session'
        self.listener = self.enterContext(socket.socket())
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen()
        self.listener.settimeout(20)
        self.file('engine.py', ENGINE)

    def helper(self, mode):
        port = self.listener.getsockname()[1]
        return [sys.executable, '-I', '-c', HELPER, mode, str(port), str(self.session), CHILD]

    def assert_descendant_stopped(self):
        client, _ = self.listener.accept()
        with client:
            client.settimeout(20)
            try:
                self.assertEqual(client.recv(1), b'')
            except ConnectionResetError:  # Windows can reset on job termination
                pass

    def test_a_timeout_stops_the_whole_helper_tree(self):
        for timeout in (1, 4, 12):  # allow slow interpreter startup on CI
            with yakala._HelperNetwork(), self.assertRaises(subprocess.TimeoutExpired):
                yakala._run(self.helper('hang'), timeout=timeout)
            if self.session.exists():
                break
        self.assertTrue(self.session.exists())
        self.assert_descendant_stopped()

    def test_an_output_flood_stops_the_whole_helper_tree(self):
        self.assertRaises(yakala._HelperOutputLimit, yakala._run, self.helper('flood'), timeout=60, limit=1000)
        self.assert_descendant_stopped()

    def test_a_finished_helper_leaves_nothing_running(self):
        code, _out, _err = yakala._run(self.helper('exit'), timeout=60)
        self.assertEqual(code, 0)
        self.assert_descendant_stopped()
        if hasattr(os, 'getsid'):
            self.assertEqual(self.session.read_text(), str(os.getsid(0)))

    def engine(self):
        process = subprocess.Popen([sys.executable, '-I', str(self.root / 'engine.py'), str(SCRIPTS),
                                    *self.helper('hang')], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   env=inherited_env(PYTHONDONTWRITEBYTECODE='1'))
        self.addCleanup(lambda: process.poll() is None and process.kill())
        deadline = time.monotonic() + 60
        while not self.session.exists():
            if time.monotonic() > deadline or process.poll() is not None:
                self.fail('the engine never started its helper')
            time.sleep(0.05)
        return process

    @unittest.skipUnless(POSIX, 'on Windows the kill job closes with the engine')
    def test_ctrl_c_on_the_engine_stops_the_whole_helper_tree(self):
        engine = self.engine()
        engine.send_signal(signal.SIGINT)
        self.assertEqual(engine.wait(timeout=60), 130)
        self.assert_descendant_stopped()

    @unittest.skipUnless(POSIX, 'on Windows the kill job closes with the engine')
    def test_a_killed_engine_takes_its_helpers_with_it(self):
        engine = self.engine()
        engine.kill()
        engine.wait(timeout=60)
        self.assert_descendant_stopped()
