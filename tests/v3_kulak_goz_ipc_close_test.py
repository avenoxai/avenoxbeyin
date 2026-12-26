"""extras/kulak-goz codex_sunucu_sor(): never close stdout while the reader thread is alive."""
import importlib.util
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/kulak-goz"


def load_module():
    spec = importlib.util.spec_from_file_location("kulak_goz_ipc_close", PACK / "kulak_goz.py")
    module = importlib.util.module_from_spec(spec)
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old
    return module


kg = load_module()


class _BlockingStdout:
    """Blocks inside iteration like a pipe whose grandchild keeps the write end open."""

    def __init__(self, release, close_error=None):
        self.release = release
        self.close_error = close_error
        self.reading = threading.Event()
        self.closed = False
        self.closed_while_reading = False
        self._lock = threading.Lock()

    def __iter__(self):
        self.reading.set()
        self.release.wait(timeout=10)
        return iter(())

    def close(self):
        # Record if close() was invoked while the reader thread was still blocked in iteration.
        if not self.release.is_set():
            self.closed_while_reading = True
        if self.close_error is not None:
            raise self.close_error
        self.closed = True


class _NormalStdout:
    def __init__(self, lines):
        self._lines = list(lines)
        self.closed = False

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        self.closed = True


class _FakeStdin:
    def __init__(self, close_error=None):
        self.close_error = close_error
        self.written = bytearray()
        self.closed = False

    def write(self, data):
        self.written.extend(data)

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
        self.pid = 12345

    def poll(self):
        return 0

    def kill(self):
        pass

    def wait(self, timeout=None):
        return 0


class CodexServerCloseTest(unittest.TestCase):
    def test_stdout_not_closed_while_reader_thread_is_alive(self):
        release = threading.Event()
        stdout = _BlockingStdout(release)
        stdin = _FakeStdin()
        proc = _FakeProc(stdin, stdout)
        result = {}

        real_thread = threading.Thread

        class _FastJoinThread(real_thread):
            def join(self, timeout=None):
                # Cap the 5s production join so the test stays fast and deterministic.
                return super().join(timeout=0.05 if timeout else timeout)

        def run():
            with (patch.object(kg.subprocess, "Popen", return_value=proc),
                  patch.object(kg, "sureci_bitir"),
                  patch.object(kg.threading, "Thread", _FastJoinThread)):
                result["out"] = kg.codex_sunucu_sor("/fake/codex", ["model/list"], zaman_asimi=0.05)

        worker = real_thread(target=run, daemon=True)
        worker.start()
        worker.join(timeout=5)
        try:
            self.assertFalse(worker.is_alive(), "codex_sunucu_sor hung waiting on reader")
            self.assertTrue(stdin.closed)
            self.assertFalse(stdout.closed_while_reading,
                             "stdout.close() called while reader thread was still alive (pipe-close deadlock)")
            self.assertFalse(stdout.closed)
            self.assertEqual(result["out"], {})
        finally:
            release.set()
            worker.join(timeout=2)

    def test_stream_close_value_error_is_ignored(self):
        stdin = _FakeStdin(close_error=ValueError("I/O operation on closed file"))
        stdout = _NormalStdout([b'{"id":1,"result":{"models":[]}}\n'])
        stdout_orig_close = stdout.close

        def failing_stdout_close():
            stdout_orig_close()
            raise ValueError("I/O operation on closed file")

        stdout.close = failing_stdout_close
        proc = _FakeProc(stdin, stdout)

        with (patch.object(kg.subprocess, "Popen", return_value=proc),
              patch.object(kg, "sureci_bitir")):
            got = kg.codex_sunucu_sor("/fake/codex", ["model/list"], zaman_asimi=1)
        self.assertEqual(got, {"model/list": {"models": []}})
        self.assertTrue(stdout.closed)

    def test_normal_exit_returns_result_and_closes_streams(self):
        stdin = _FakeStdin()
        stdout = _NormalStdout([b'{"id":1,"result":{"ok":true}}\n'])
        proc = _FakeProc(stdin, stdout)

        with (patch.object(kg.subprocess, "Popen", return_value=proc),
              patch.object(kg, "sureci_bitir")):
            got = kg.codex_sunucu_sor("/fake/codex", ["account/read"], zaman_asimi=1)
        self.assertEqual(got, {"account/read": {"ok": True}})
        self.assertTrue(stdin.closed)
        self.assertTrue(stdout.closed)


if __name__ == "__main__":
    unittest.main()
