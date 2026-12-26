import importlib.util
import subprocess
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HIVEMIND = ROOT / "extras" / "hivemind" / "hivemind.py"


def load_hivemind():
    spec = importlib.util.spec_from_file_location("_test_hard5_hivemind", HIVEMIND)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeStdout:
    def __init__(self, data, events, close_error=None):
        self._data = data
        self._events = events
        self.close_error = close_error
        self.closed = False

    def read(self, n):
        self._events.append("read")
        return self._data[:n]

    def close(self):
        self._events.append("stdout.close")
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class _FakeProc:
    def __init__(self, data, *, close_error=None, kill_error=None, wait_errors=(), poll_value=None):
        self.events = []
        self.stdout = _FakeStdout(data, self.events, close_error=close_error)
        self.kill_error = kill_error
        self.wait_errors = list(wait_errors)
        self._poll_value = poll_value
        self.wait_timeouts = []
        self.kill_calls = 0

    def poll(self):
        return self._poll_value

    def kill(self):
        self.events.append("kill")
        self.kill_calls += 1
        if self.kill_error is not None:
            raise self.kill_error
        self._poll_value = -9

    def wait(self, timeout=None):
        self.events.append("wait")
        self.wait_timeouts.append(timeout)
        if self.wait_errors:
            err = self.wait_errors.pop(0)
            if err is not None:
                raise err
        return 0 if self._poll_value is None else self._poll_value


class HivemindGitOkuCleanupTest(unittest.TestCase):
    def test_git_oku_kills_before_closing_stdout_and_bounds_wait(self):
        mod = load_hivemind()
        proc = _FakeProc(b"abcdef")
        with mock.patch.object(mod, "git_komutu", return_value=["git"]), \
             mock.patch.object(mod, "git_ortami", return_value={}), \
             mock.patch.object(mod.subprocess, "Popen", return_value=proc):
            data, truncated = mod.git_oku(Path("."), "cat-file", "blob", "x", sinir=4)
        self.assertEqual((data, truncated), (b"abcd", True))
        self.assertLess(
            proc.events.index("kill"),
            proc.events.index("stdout.close"),
            f"kill() must happen before stdout.close(), got {proc.events!r}",
        )
        self.assertTrue(proc.wait_timeouts)
        self.assertTrue(
            all(t is not None and t > 0 for t in proc.wait_timeouts),
            f"wait() must have a positive timeout, got {proc.wait_timeouts!r}",
        )

    def test_git_oku_reaps_process_when_stdout_close_raises(self):
        mod = load_hivemind()
        proc = _FakeProc(b"ok", close_error=OSError("close failed"))
        with mock.patch.object(mod, "git_komutu", return_value=["git"]), \
             mock.patch.object(mod, "git_ortami", return_value={}), \
             mock.patch.object(mod.subprocess, "Popen", return_value=proc):
            data, truncated = mod.git_oku(Path("."), "cat-file", "blob", "x", sinir=10)
        self.assertEqual((data, truncated), (b"ok", False))
        self.assertEqual(proc.kill_calls, 1)
        self.assertTrue(proc.wait_timeouts)
        self.assertTrue(all(t is not None and t > 0 for t in proc.wait_timeouts))
        self.assertTrue(proc.stdout.closed)

    def test_git_oku_closes_stdout_when_kill_raises_or_wait_times_out(self):
        mod = load_hivemind()
        proc = _FakeProc(
            b"ok",
            kill_error=OSError("already gone"),
            wait_errors=[subprocess.TimeoutExpired("git", 5)],
        )
        with mock.patch.object(mod, "git_komutu", return_value=["git"]), \
             mock.patch.object(mod, "git_ortami", return_value={}), \
             mock.patch.object(mod.subprocess, "Popen", return_value=proc):
            data, truncated = mod.git_oku(Path("."), "cat-file", "blob", "x", sinir=10)
        self.assertEqual((data, truncated), (b"ok", False))
        self.assertTrue(proc.wait_timeouts)
        self.assertTrue(all(t is not None and t > 0 for t in proc.wait_timeouts))
        self.assertTrue(proc.stdout.closed)


if __name__ == "__main__":
    unittest.main()
