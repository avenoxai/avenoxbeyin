import importlib.util
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
YAKALA = ROOT / "template" / ".claude" / "scripts" / "beyin_v3_yakala.py"


def load_yakala():
    spec = importlib.util.spec_from_file_location("_test_hard5_yakala", YAKALA)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeStream:
    def __init__(self, close_error=None):
        self.closed = False
        self.close_error = close_error

    def close(self):
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class _FakeChild:
    def __init__(self, *, wait_errors=(), kill_error=None, stdin=None, stdout=None, poll_value=None):
        self.wait_errors = list(wait_errors)
        self.kill_error = kill_error
        self.stdin = stdin if stdin is not None else _FakeStream()
        self.stdout = stdout if stdout is not None else _FakeStream()
        self._poll_value = poll_value
        self.kill_calls = 0
        self.wait_timeouts = []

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

    def communicate(self, input=None, timeout=None):
        raise subprocess.TimeoutExpired("fake", timeout)


class YakalaProcessCleanupTest(unittest.TestCase):
    def test_process_packet_closes_pipes_when_owned_close_wait_times_out(self):
        mod = load_yakala()
        child = _FakeChild(wait_errors=[subprocess.TimeoutExpired("fake", 2)])

        real_close = mod._OwnedProcess.close

        class _StubOwned:
            def __init__(self, _cmd, **_opts):
                self.process = child
                self.job = None

            def close(self):
                return real_close(self)

        with mock.patch.object(mod, "_OwnedProcess", _StubOwned):
            result = mod._process_packet(["fake"], {"a": 1}, timeout=0.05)
        self.assertIsInstance(result, dict)
        self.assertIn("error", result)
        self.assertTrue(child.stdin.closed, "stdin must be closed even if OwnedProcess.close() times out")
        self.assertTrue(child.stdout.closed, "stdout must be closed even if OwnedProcess.close() times out")

    def test_process_packet_closes_stdout_when_stdin_close_fails(self):
        mod = load_yakala()
        child = _FakeChild(stdin=_FakeStream(close_error=OSError("stdin failed")))

        real_close = mod._OwnedProcess.close

        class _StubOwned:
            def __init__(self, _cmd, **_opts):
                self.process = child
                self.job = None

            def close(self):
                return real_close(self)

        with mock.patch.object(mod, "_OwnedProcess", _StubOwned):
            result = mod._process_packet(["fake"], {"a": 1}, timeout=0.05)
        self.assertIn("error", result)
        self.assertTrue(child.stdin.closed)
        self.assertTrue(child.stdout.closed, "stdout must be closed even if stdin.close() fails")

    def test_linux_image_payload_bounds_wait_and_closes_stdout_on_error(self):
        mod = load_yakala()
        child = _FakeChild(
            kill_error=OSError("already dead"),
            wait_errors=[subprocess.TimeoutExpired("wl-paste", 2)],
        )
        with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}), \
             mock.patch.object(mod, "_which", return_value="/usr/bin/wl-paste"), \
             mock.patch.object(mod.subprocess, "Popen", return_value=child):
            # Force selector failure before read so we hit cleanup directly on all platforms.
            with mock.patch("selectors.DefaultSelector", side_effect=OSError("select failed")):
                result = mod._linux_image_payload()
        self.assertIsNone(result)
        self.assertTrue(child.wait_timeouts)
        self.assertTrue(
            all(t is not None and t > 0 for t in child.wait_timeouts),
            f"wait() must be bounded, got {child.wait_timeouts!r}",
        )
        self.assertTrue(child.stdout.closed, "stdout must be closed even if kill/wait fail")

    def test_helper_group_exit_bounds_second_wait(self):
        mod = load_yakala()
        group = mod._HelperGroup()
        leader = _FakeChild(wait_errors=[subprocess.TimeoutExpired("leader", 5)])
        leader.pid = 9999
        group.leader = leader
        with mock.patch("os.killpg", create=True), \
             mock.patch("signal.SIGKILL", 9, create=True):
            group.__exit__(None, None, None)
        self.assertEqual(leader.kill_calls, 1)
        self.assertEqual(len(leader.wait_timeouts), 2)
        self.assertTrue(
            all(t is not None and t > 0 for t in leader.wait_timeouts),
            f"second wait() must be bounded, got {leader.wait_timeouts!r}",
        )

    def test_agent_posix_process_close_kills_and_closes_result_fd_on_timeout(self):
        mod = load_yakala()
        guard = mod._AgentPosixProcess.__new__(mod._AgentPosixProcess)
        guard.control = 101
        guard.result = 202
        guard.process = _FakeChild(wait_errors=[subprocess.TimeoutExpired("guard", 3)])
        closed_fds = []
        with mock.patch("os.close", side_effect=closed_fds.append):
            guard.close()
        self.assertEqual(guard.process.kill_calls, 1, "timed-out guardian must be killed")
        self.assertTrue(all(t is not None and t > 0 for t in guard.process.wait_timeouts))
        self.assertEqual(closed_fds, [101, 202], "both control and result fds must be closed")


if __name__ == "__main__":
    unittest.main()
