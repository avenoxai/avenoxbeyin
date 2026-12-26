import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock


def _load_uret():
    root = Path(__file__).resolve().parent.parent
    path = root / "extras" / "kapak-uretimi" / "uret.py"
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("kapak_uret_cleanup_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = previous


class _FakeProc:
    def __init__(self, comm_exc=None, wait_exc=None):
        self.pid = 5151
        self.returncode = None
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO()
        self._comm_exc = comm_exc
        self._wait_exc = wait_exc
        self.killed = 0
        self.wait_timeouts = []

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed += 1

    def communicate(self, input=None, timeout=None):
        if self._comm_exc is not None:
            raise self._comm_exc
        self.returncode = 0
        return b"{}", b""

    def wait(self, timeout=None):
        self.wait_timeouts.append(timeout)
        if self._wait_exc is not None:
            raise self._wait_exc
        self.returncode = -9
        return -9


class KapakProcessCleanupTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_uret()

    def test_surec_oldur_bounds_taskkill_and_falls_back_to_kill(self):
        proc = _FakeProc()
        run_calls = []

        def fake_run(cmd, **kwargs):
            run_calls.append((cmd, kwargs))
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

        with mock.patch.object(os, "name", "nt"), mock.patch.object(subprocess, "run", side_effect=fake_run):
            self.mod.surec_oldur(proc)

        self.assertEqual(len(run_calls), 1)
        self.assertIsNotNone(run_calls[0][1].get("timeout"))
        self.assertEqual(proc.killed, 1)

    def _job_args(self, out_dir, prompt_file):
        return types.SimpleNamespace(
            out=str(out_dir),
            prompts=[str(prompt_file)],
            temel=None,
            acilar=None,
            jobs=None,
            ortak=None,
            refs=None,
            model="test-model",
            boyut="1024x1024",
            kalite="high",
            paralel=1,
            yeniden=True,
            kuru=False,
            zaman_asimi=0.1,
            codex_bin="/fake/codex",
            agy_bin="/fake/agy",
            efor="low",
            sandbox="danger-full-access",
        )

    def test_cmd_codex_bounds_wait_on_timeout(self):
        proc = _FakeProc(
            comm_exc=subprocess.TimeoutExpired(["codex"], 0.1),
            wait_exc=subprocess.TimeoutExpired(["codex"], 5),
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            prompt = tmp_path / "shot.txt"
            prompt.write_text("Draw a calm sunset.", encoding="utf-8")
            out_dir = tmp_path / "out"
            args = self._job_args(out_dir, prompt)
            with mock.patch.object(self.mod, "codex_bul", return_value="/fake/codex"), \
                    mock.patch.object(self.mod, "surec_oldur") as mock_kill, \
                    mock.patch.object(subprocess, "Popen", return_value=proc):
                rc = self.mod.cmd_codex(args)

        self.assertEqual(rc, 1)
        mock_kill.assert_called_once_with(proc)
        self.assertEqual(len(proc.wait_timeouts), 1)
        self.assertIsNotNone(proc.wait_timeouts[0])

    def test_cmd_agy_bounds_wait_on_timeout(self):
        proc = _FakeProc(
            comm_exc=subprocess.TimeoutExpired(["agy"], 0.1),
            wait_exc=subprocess.TimeoutExpired(["agy"], 5),
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            prompt = tmp_path / "shot.txt"
            prompt.write_text("Draw a calm sunset.", encoding="utf-8")
            out_dir = tmp_path / "out"
            args = self._job_args(out_dir, prompt)
            with mock.patch.object(self.mod, "agy_bul", return_value="/fake/agy"), \
                    mock.patch.object(self.mod, "surec_oldur") as mock_kill, \
                    mock.patch.object(subprocess, "Popen", return_value=proc):
                rc = self.mod.cmd_agy(args)

        self.assertEqual(rc, 1)
        mock_kill.assert_called_once_with(proc)
        self.assertEqual(len(proc.wait_timeouts), 1)
        self.assertIsNotNone(proc.wait_timeouts[0])

    def test_cmd_codex_kills_process_on_base_exception(self):
        proc = _FakeProc(comm_exc=KeyboardInterrupt())
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            prompt = tmp_path / "shot.txt"
            prompt.write_text("Draw a calm sunset.", encoding="utf-8")
            out_dir = tmp_path / "out"
            (out_dir / "istek").mkdir(parents=True, exist_ok=True)
            args = self._job_args(out_dir, prompt)
            def fake_calistir(jobs, cikti, yol, paralel, force, worker, run_info):
                with self.assertRaises(KeyboardInterrupt):
                    worker(jobs[0])
                return 0

            with mock.patch.object(self.mod, "codex_bul", return_value="/fake/codex"), \
                    mock.patch.object(self.mod, "calistir", side_effect=fake_calistir), \
                    mock.patch.object(self.mod, "surec_oldur") as mock_kill, \
                    mock.patch.object(subprocess, "Popen", return_value=proc):
                rc = self.mod.cmd_codex(args)

        self.assertEqual(rc, 0)
        mock_kill.assert_called_once_with(proc)
        self.assertEqual(len(proc.wait_timeouts), 1)
        self.assertIsNotNone(proc.wait_timeouts[0])


if __name__ == "__main__":
    unittest.main()
