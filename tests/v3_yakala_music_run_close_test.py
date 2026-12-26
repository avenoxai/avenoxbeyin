"""_agent_music_run() never closes a stream that one of its I/O threads still holds."""
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_yakala as yakala


class BlockingStream:
    """Both directions of a pipe; a read or a write blocks until `release` is set."""

    def __init__(self, release):
        self.release, self.entered = release, threading.Event()
        self.closed = self.closed_while_blocked = False

    def block(self):
        self.entered.set()
        self.release.wait(timeout=5.0)

    def read1(self, _size):
        self.block()
        return b''

    def write(self, data):
        self.block()
        return len(data)

    def close(self):
        self.closed = True
        self.closed_while_blocked |= not self.release.is_set()


class TestAgentMusicRunStreamClose(unittest.TestCase):
    def run_tool(self, stdout, stdin=None, **options):
        process = types.SimpleNamespace(stdout=stdout, stdin=stdin, returncode=0, poll=lambda: 0,
                                        wait=lambda timeout=None: 0, kill=lambda: None)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(yakala.subprocess, 'Popen', return_value=process):
            yakala._agent_music_run(['fake-tool'], Path(tmp), timeout=1.0, limit=1024, **options)

    def blocked_stream(self):
        release = threading.Event()
        self.addCleanup(release.set)
        return BlockingStream(release)

    def test_stdout_not_closed_while_reader_thread_is_alive(self):
        stdout = self.blocked_stream()
        with self.assertRaises(ValueError):
            self.run_tool(stdout)
        self.assertTrue(stdout.entered.is_set())
        self.assertFalse(stdout.closed_while_blocked)

    def test_stdin_not_closed_while_feeder_thread_is_alive(self):
        finished = threading.Event()
        finished.set()
        stdout, stdin = BlockingStream(finished), self.blocked_stream()
        self.run_tool(stdout, stdin, input_bytes=b'abc')
        self.assertTrue(stdin.entered.is_set())
        self.assertFalse(stdin.closed_while_blocked)
        self.assertTrue(stdout.closed, 'finished reader stream should still be closed')


if __name__ == '__main__':
    unittest.main()
