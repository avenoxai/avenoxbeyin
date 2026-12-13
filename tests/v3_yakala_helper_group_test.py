"""A helper's descendants never outlive the helper run of `yakala isle`.

`_run` starts every optional helper (Defuddle through npx, yt-dlp and its ffmpeg, Whisper,
pdftotext). Its budget used to bound only the direct child: npx's node, yt-dlp's ffmpeg or a
Whisper worker kept running after a timeout, a stopped output flood or a normal exit, busy on
content the user captured. The whole helper tree now ends with the run, the engine's own end
(Ctrl-C, a killed process) still takes the helpers with it, and helpers stay in the caller's
session, so a closed terminal still reaches them.
"""
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_yakala as yakala  # noqa: E402
from v3_package_helpers import inherited_env, isolate_user_state  # noqa: E402

isolate_user_state(yakala)

POSIX = os.name != 'nt'

# The descendant: beats into a file until it is stopped (at most about a minute).
BEAT = textwrap.dedent('''\
    import sys, time
    for count in range(600):
        with open(sys.argv[1], 'w') as beat:
            beat.write(str(count))
        time.sleep(0.1)
''')

# The helper: starts the descendant the way npx starts node or yt-dlp starts ffmpeg, waits for its
# first beat, records its session, then hangs, floods its output or exits.
HELPER = textwrap.dedent('''\
    import os, subprocess, sys, time
    mode, beat, beater, session = sys.argv[1:5]
    subprocess.Popen([sys.executable, '-I', beater, beat], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(400):
        if os.path.exists(beat):
            break
        time.sleep(0.05)
    with open(session, 'w') as out:
        out.write(str(os.getsid(0)) if hasattr(os, 'getsid') else '')
    if mode == 'flood':
        sys.stdout.write('x' * 200000)
        sys.stdout.flush()
    if mode in ('hang', 'flood'):
        time.sleep(120)
''')

# The engine: `yakala isle` in the middle of a long helper run.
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


class HelperGroupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='yakala-grup-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.beat = self.root / 'beat'
        self.session = self.root / 'session'
        for name, code in (('beat.py', BEAT), ('helper.py', HELPER), ('engine.py', ENGINE)):
            (self.root / name).write_text(code, encoding='utf-8')

    def helper(self, mode):
        return [sys.executable, '-I', str(self.root / 'helper.py'), mode, str(self.beat),
                str(self.root / 'beat.py'), str(self.session)]

    def beating(self, window=1.5):
        before = self.beat.read_text() if self.beat.exists() else None
        time.sleep(window)
        return before != (self.beat.read_text() if self.beat.exists() else None)

    def assert_descendant_stopped(self):
        """The descendant beat before; within a generous budget it must stop for good."""
        self.assertTrue(self.beat.exists(), 'the helper never started its descendant')
        deadline = time.monotonic() + 20
        while self.beating():
            if time.monotonic() > deadline:
                self.fail('a helper descendant is still running after the helper run ended')

    def test_a_timeout_stops_the_whole_helper_tree(self):
        with yakala._HelperNetwork():
            with self.assertRaises(subprocess.TimeoutExpired):
                yakala._run(self.helper('hang'), timeout=4)
        self.assert_descendant_stopped()

    def test_an_output_flood_stops_the_whole_helper_tree(self):
        with self.assertRaises(yakala._HelperOutputLimit):
            yakala._run(self.helper('flood'), timeout=60, limit=1000)
        self.assert_descendant_stopped()

    def test_a_finished_helper_leaves_nothing_running(self):
        code, _out, _err = yakala._run(self.helper('exit'), timeout=60)
        self.assertEqual(code, 0)
        self.assert_descendant_stopped()

    @unittest.skipUnless(POSIX and hasattr(os, 'getsid'), 'sessions and process groups are POSIX')
    def test_helpers_stay_in_the_callers_session(self):
        """A new session would put helpers out of reach of a closed terminal."""
        yakala._run(self.helper('exit'), timeout=60)
        self.assertEqual(self.session.read_text(), str(os.getsid(0)))

    def engine(self):
        process = subprocess.Popen([sys.executable, '-I', str(self.root / 'engine.py'), str(SCRIPTS),
                                    *self.helper('hang')], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   env=inherited_env(PYTHONDONTWRITEBYTECODE='1'))
        self.addCleanup(lambda: process.poll() is None and process.kill())
        deadline = time.monotonic() + 60
        while not self.beat.exists():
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


if __name__ == '__main__':
    unittest.main()
