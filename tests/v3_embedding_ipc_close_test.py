"""extras/ruya EmbeddingIndex._stop(): wait for stdout reader before closing stdout; handle stdin close errors."""
import importlib.util
from pathlib import Path
import queue
import sys
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
EMBEDDING_PY = ROOT / "extras/ruya/research/embedding.py"


def load_embedding():
    spec = importlib.util.spec_from_file_location("ruya_embedding_ipc_close", EMBEDDING_PY)
    module = importlib.util.module_from_spec(spec)
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old
    return module


emb = load_embedding()


class _BlockingStdout:
    def __init__(self, release):
        self.release = release
        self.started = threading.Event()
        self.closed = False
        self.closed_while_reading = False

    def __iter__(self):
        self.started.set()
        self.release.wait(timeout=10)
        return iter(())

    def close(self):
        if not self.release.is_set():
            self.closed_while_reading = True
        self.closed = True


class _NormalStdout:
    def __init__(self):
        self.closed = False

    def __iter__(self):
        return iter(())

    def close(self):
        self.closed = True


class _FakeStdin:
    def __init__(self, close_error=None):
        self.close_error = close_error
        self.closed = False

    def write(self, data):
        pass

    def flush(self):
        pass

    def close(self):
        if self.close_error is not None:
            raise self.close_error
        self.closed = True


class _FakeProc:
    def __init__(self, stdin, stdout):
        self.stdin = stdin
        self.stdout = stdout
        self.waited = False
        self.killed = False

    def wait(self, timeout=None):
        self.waited = True
        return 0

    def kill(self):
        self.killed = True


class EmbeddingStopTest(unittest.TestCase):
    def _make_index(self, proc):
        idx = emb.EmbeddingIndex.__new__(emb.EmbeddingIndex)
        idx.python = Path(sys.executable)
        idx.cache_path = Path("cache.bin")
        idx.model = "e5-small"
        idx.model_dir = Path("models")
        idx._process = proc
        idx._lock = threading.Lock()
        idx._closed = False
        idx._responses = queue.Queue()
        idx._reader = None
        return idx

    def test_stdout_not_closed_while_reader_thread_is_alive(self):
        release = threading.Event()
        stdout = _BlockingStdout(release)
        stdin = _FakeStdin()
        proc = _FakeProc(stdin, stdout)
        idx = self._make_index(proc)

        real_thread = threading.Thread

        class _FastJoinThread(real_thread):
            def join(self, timeout=None):
                return super().join(timeout=0.05 if timeout else timeout)

        with patch.object(emb.subprocess, "Popen", return_value=proc), \
             patch.object(emb.threading, "Thread", _FastJoinThread):
            idx._start()
            self.assertTrue(stdout.started.wait(timeout=2))
            idx.close()

        try:
            self.assertTrue(stdin.closed)
            self.assertTrue(proc.waited)
            self.assertFalse(stdout.closed_while_reading,
                             "stdout.close() called while reader thread was still alive")
            self.assertFalse(stdout.closed)
        finally:
            release.set()

    def test_stdin_close_oserror_still_waits_and_closes_stdout(self):
        stdin = _FakeStdin(close_error=BrokenPipeError("broken pipe"))
        stdout = _NormalStdout()
        proc = _FakeProc(stdin, stdout)
        idx = self._make_index(proc)
        idx.close()
        self.assertTrue(proc.waited, "process.wait() skipped when stdin.close() raised OSError")
        self.assertTrue(stdout.closed)

    def test_normal_stop_closes_streams_after_reader_exits(self):
        stdin = _FakeStdin()
        stdout = _NormalStdout()
        proc = _FakeProc(stdin, stdout)
        idx = self._make_index(proc)

        with patch.object(emb.subprocess, "Popen", return_value=proc):
            idx._start()
            self.assertIsNone(idx._responses.get(timeout=2))
            idx.close()

        self.assertTrue(stdin.closed)
        self.assertTrue(proc.waited)
        self.assertTrue(stdout.closed)


if __name__ == "__main__":
    unittest.main()
