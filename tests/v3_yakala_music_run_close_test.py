"""Regression tests for _agent_music_run() closing streams while I/O threads are still alive."""
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_yakala as yakala


class _BlockingReader:
    def __init__(self, release: threading.Event, entered: threading.Event):
        self._release = release
        self._entered = entered
        self.closed = False
        self.closed_while_blocked = False

    def read1(self, _size):
        self._entered.set()
        self._release.wait(timeout=5.0)
        return b''

    def close(self):
        if not self._release.is_set():
            self.closed_while_blocked = True
        self.closed = True


class _BlockingWriter:
    def __init__(self, release: threading.Event, entered: threading.Event):
        self._release = release
        self._entered = entered
        self.closed = False
        self.closed_while_blocked = False

    def write(self, _data):
        self._entered.set()
        self._release.wait(timeout=5.0)
        return len(_data)

    def close(self):
        if not self._release.is_set():
            self.closed_while_blocked = True
        self.closed = True


class _FakeProcess:
    def __init__(self, stdout, stdin=None):
        self.stdout = stdout
        self.stdin = stdin
        self.returncode = 0
        self.killed = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.killed = True


class TestAgentMusicRunStreamClose(unittest.TestCase):
    def test_stdout_not_closed_while_reader_thread_is_alive(self):
        release = threading.Event()
        entered = threading.Event()
        stdout = _BlockingReader(release, entered)
        proc = _FakeProcess(stdout=stdout, stdin=None)

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(yakala.subprocess, 'Popen', return_value=proc):
                with self.assertRaises(ValueError):
                    yakala._agent_music_run(['fake-tool'], Path(tmp), timeout=1.0, limit=1024)
            # Reader was still blocked inside read1() when _agent_music_run returned.
            self.assertTrue(entered.is_set())
            self.assertFalse(stdout.closed_while_blocked,
                             'process.stdout.close() was called while reader thread still held it')
            release.set()

    def test_stdin_not_closed_while_feeder_thread_is_alive(self):
        release = threading.Event()
        entered = threading.Event()
        stdin = _BlockingWriter(release, entered)

        class _ImmediateEOF:
            def __init__(self):
                self.closed = False

            def read1(self, _size):
                return b''

            def close(self):
                self.closed = True

        stdout = _ImmediateEOF()
        proc = _FakeProcess(stdout=stdout, stdin=stdin)

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(yakala.subprocess, 'Popen', return_value=proc):
                yakala._agent_music_run(['fake-tool'], Path(tmp), timeout=1.0, limit=1024, input_bytes=b'abc')
            self.assertTrue(entered.is_set())
            self.assertFalse(stdin.closed_while_blocked,
                             'process.stdin.close() was called while feeder thread still held it')
            self.assertTrue(stdout.closed, 'finished reader stream should still be closed')
            release.set()


if __name__ == '__main__':
    unittest.main()
