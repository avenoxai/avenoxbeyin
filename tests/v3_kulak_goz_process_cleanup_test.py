import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def _load_kulak_goz():
    root = Path(__file__).resolve().parent.parent
    path = root / "extras" / "kulak-goz" / "kulak_goz.py"
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("kulak_goz_cleanup_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = previous


class _FakeProcess:
    def __init__(self, stdout=None, wait_results=(), poll_result=None):
        self.pid = 4242
        self.stdin = io.BytesIO()
        self.stdout = stdout
        self._wait_results = list(wait_results)
        self._poll_result = poll_result
        self.wait_timeouts = []
        self.terminated = 0
        self.killed = 0

    def poll(self):
        return self._poll_result

    def terminate(self):
        self.terminated += 1

    def kill(self):
        self.killed += 1

    def wait(self, timeout=None):
        self.wait_timeouts.append(timeout)
        if self._wait_results:
            outcome = self._wait_results.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            self._poll_result = outcome
            return outcome
        self._poll_result = 0
        return 0


class KulakGozProcessCleanupTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_kulak_goz()

    def test_sureci_bitir_bounds_taskkill_and_wait_on_windows(self):
        proc = _FakeProcess(wait_results=[subprocess.TimeoutExpired("proc", 5), subprocess.TimeoutExpired("proc", 5)])
        run_calls = []

        def fake_run(cmd, **kwargs):
            run_calls.append((cmd, kwargs))
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

        with mock.patch.object(os, "name", "nt"), mock.patch.object(subprocess, "run", side_effect=fake_run):
            self.mod.sureci_bitir(proc)

        self.assertEqual(len(run_calls), 1)
        self.assertIsNotNone(run_calls[0][1].get("timeout"))
        self.assertEqual(proc.killed, 1)
        self.assertTrue(all(t is not None for t in proc.wait_timeouts))

    def test_sureci_bitir_skips_kill_after_clean_exit(self):
        proc = _FakeProcess(wait_results=[0])
        with mock.patch.object(os, "name", "posix"):
            self.mod.sureci_bitir(proc)

        self.assertEqual(proc.terminated, 1)
        self.assertEqual(proc.killed, 0)
        self.assertEqual(proc.wait_timeouts, [5, 5])

    def test_ffmpeg_boru_kills_and_bounds_wait_on_timeout(self):
        proc = _FakeProcess(wait_results=[subprocess.TimeoutExpired("ffmpeg", 0.05), 0])
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "ffmpeg.log"
            with mock.patch.object(subprocess, "Popen", return_value=proc), \
                    mock.patch.object(os, "name", "posix"):
                code = self.mod.ffmpeg_boru(["ffmpeg"], iter(()), log, zaman_asimi=0.05)

        self.assertIsNone(code)
        self.assertEqual(proc.terminated, 1)
        self.assertEqual(proc.killed, 0)
        self.assertTrue(all(t is not None for t in proc.wait_timeouts))

    def test_ffmpeg_boru_kills_process_on_base_exception(self):
        proc = _FakeProcess(wait_results=[KeyboardInterrupt(), 0])
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "ffmpeg.log"
            with mock.patch.object(subprocess, "Popen", return_value=proc), \
                    mock.patch.object(os, "name", "posix"):
                with self.assertRaises(KeyboardInterrupt):
                    self.mod.ffmpeg_boru(["ffmpeg"], iter(()), log, zaman_asimi=1)

        self.assertEqual(proc.terminated, 1)
        self.assertTrue(all(t is not None for t in proc.wait_timeouts[1:]))

    def test_kaynakta_paket_var_kills_on_error_and_bounds_wait(self):
        class _FailingStdout:
            def __iter__(self):
                raise RuntimeError("boom")

            def close(self):
                pass

        proc = _FakeProcess(stdout=_FailingStdout(), wait_results=[subprocess.TimeoutExpired("ffprobe", 5)])
        with mock.patch.object(subprocess, "Popen", return_value=proc):
            with self.assertRaises(RuntimeError):
                self.mod._kaynakta_paket_var("ffprobe", "sample.mp4", "mp4", "v:0", 10.0, zaman_asimi=5)

        self.assertEqual(proc.killed, 1)
        self.assertEqual(len(proc.wait_timeouts), 1)
        self.assertIsNotNone(proc.wait_timeouts[0])


if __name__ == "__main__":
    unittest.main()
