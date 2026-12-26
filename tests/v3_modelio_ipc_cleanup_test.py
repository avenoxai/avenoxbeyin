import importlib.util
import json
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
MODELIO = ROOT / "extras" / "ruya" / "research" / "modelio.py"


def load_modelio():
    fake_settings = types.ModuleType("ruya_settings")
    fake_settings.SETTINGS = {"model": "test-model", "cli_sha256": "0" * 64}
    fake_settings.VERSION = "0.0.0"
    fake_settings.path = lambda _name: Path(__file__).resolve()
    fake_settings.allowed = lambda _name: True
    fake_settings.permitted = lambda _name: True
    fake_settings.cleared = lambda _g, _p: None
    spec = importlib.util.spec_from_file_location("_test_hard5_modelio", MODELIO)
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"ruya_settings": fake_settings}):
        spec.loader.exec_module(mod)
    return mod


class _FakeStream:
    def __init__(self, lines=(), write_error=None, close_error=None):
        self._lines = list(lines)
        self.write_error = write_error
        self.close_error = close_error
        self.closed = False
        self.written = []

    def write(self, data):
        if self.write_error is not None:
            raise self.write_error
        self.written.append(data)
        return len(data)

    def flush(self):
        if self.write_error is not None:
            raise self.write_error

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class _FakeProc:
    def __init__(
        self,
        *,
        stdin=None,
        stdout=None,
        poll_value=None,
        kill_error=None,
        wait_errors=(),
        pid=4242,
    ):
        self.stdin = stdin if stdin is not None else _FakeStream()
        self.stdout = stdout if stdout is not None else _FakeStream()
        self.stderr = None
        self.pid = pid
        self._poll_value = poll_value
        self.kill_error = kill_error
        self.wait_errors = list(wait_errors)
        self.kill_calls = 0
        self.wait_timeouts = []
        self.exited_ctx = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.exited_ctx = True
        self.wait()

    def poll(self):
        return self._poll_value

    def kill(self):
        self.kill_calls += 1
        if self.kill_error is not None:
            raise self.kill_error
        self._poll_value = -9

    def wait(self, timeout=None):
        self.wait_timeouts.append(timeout)
        if self.wait_errors:
            err = self.wait_errors.pop(0)
            if err is not None:
                raise err
        return 0 if self._poll_value is None else self._poll_value


class ModelioIpcCleanupTest(unittest.TestCase):
    def test_limits_does_not_call_unbounded_wait_and_closes_streams(self):
        mod = load_modelio()
        reply = json.dumps({"id": 2, "result": {"ok": True}}) + "\n"
        proc = _FakeProc(stdout=_FakeStream(lines=[reply]))
        with mock.patch.object(mod, "_command", return_value=["fake-cli"]), \
             mock.patch.object(mod.subprocess, "Popen", return_value=proc):
            result = mod._limits()
        self.assertEqual(result, {"ok": True})
        self.assertTrue(proc.stdin.closed, "stdin must be closed")
        self.assertTrue(proc.stdout.closed, "stdout must be closed")
        self.assertTrue(proc.wait_timeouts, "wait() must be called")
        self.assertTrue(
            all(t is not None and t > 0 for t in proc.wait_timeouts),
            f"wait() must always be bounded, got {proc.wait_timeouts!r}",
        )

    def test_limits_handles_broken_pipe_and_kill_error_without_leaking(self):
        mod = load_modelio()
        proc = _FakeProc(
            stdin=_FakeStream(write_error=BrokenPipeError("pipe closed")),
            kill_error=OSError("already exited"),
        )
        with mock.patch.object(mod, "_command", return_value=["fake-cli"]), \
             mock.patch.object(mod.subprocess, "Popen", return_value=proc):
            with self.assertRaises(BrokenPipeError):
                mod._limits()
        self.assertTrue(proc.stdin.closed, "stdin must be closed on write error")
        self.assertTrue(proc.stdout.closed, "stdout must be closed on write error")
        self.assertTrue(proc.wait_timeouts, "wait() must still be called")
        self.assertTrue(all(t is not None and t > 0 for t in proc.wait_timeouts))

    def test_session_exit_closes_streams_even_when_wait_times_out(self):
        mod = load_modelio()
        sess = mod.Session("reader", None)
        proc = _FakeProc(
            wait_errors=[subprocess.TimeoutExpired("fake-cli", 10), subprocess.TimeoutExpired("fake-cli", 5)]
        )
        sess.p = proc
        cleaned = []
        sess.tmp = types.SimpleNamespace(cleanup=lambda: cleaned.append(True))
        sess.__exit__(None, None, None)
        self.assertTrue(proc.stdin.closed, "stdin must be closed after wait timeout")
        self.assertTrue(proc.stdout.closed, "stdout must be closed after wait timeout")
        self.assertEqual(cleaned, [True], "temp dir cleanup must always run")

    def test_session_exit_closes_stdout_even_when_stdin_close_and_kill_fail(self):
        mod = load_modelio()
        sess = mod.Session("reader", None)
        proc = _FakeProc(
            stdin=_FakeStream(close_error=OSError("broken")),
            kill_error=ProcessLookupError("gone"),
        )
        sess.p = proc
        cleaned = []
        sess.tmp = types.SimpleNamespace(cleanup=lambda: cleaned.append(True))
        sess.__exit__(None, None, None)
        self.assertTrue(proc.stdin.closed)
        self.assertTrue(proc.stdout.closed, "stdout must be closed even if stdin.close() fails")
        self.assertTrue(proc.wait_timeouts)
        self.assertTrue(all(t is not None and t > 0 for t in proc.wait_timeouts))
        self.assertEqual(cleaned, [True])


if __name__ == "__main__":
    unittest.main()
