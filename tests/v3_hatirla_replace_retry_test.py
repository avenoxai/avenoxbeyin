"""Tests that the log of beyin_v3_hatirla retries transient Windows sharing violations."""
import ctypes
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_files  # noqa: E402
import beyin_v3_hatirla  # noqa: E402


class _FakeKernel32:
    def __init__(self, failures, error_code):
        self.failures = failures
        self.error_code = error_code
        self.calls = 0

    def MoveFileExW(self, src, dst, flags):
        self.calls += 1
        if self.calls <= self.failures:
            return 0
        Path(src).replace(dst)
        return 1


class HatirlaReplaceRetryTest(unittest.TestCase):
    def test_the_log_waits_for_a_sharing_violation_with_the_shared_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = beyin_v3_hatirla.log_path(Path(tmp))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("old\n", encoding="utf-8")
            kernel32 = _FakeKernel32(failures=2, error_code=32)

            def win_error(code):
                error = PermissionError(13, "sharing violation")
                error.winerror = code
                return error

            real = beyin_v3_hatirla._durable_replace
            waits = []
            # Linux and macOS have neither ctypes.get_last_error nor ctypes.WinError.
            windows_os = SimpleNamespace(**{**vars(os), "name": "nt"})
            with mock.patch.object(ctypes, "get_last_error", return_value=32, create=True), \
                    mock.patch.object(ctypes, "WinError", win_error, create=True), \
                    mock.patch.object(beyin_v3_files, "os", windows_os), \
                    mock.patch.object(beyin_v3_files.time, "sleep", waits.append), \
                    mock.patch.object(beyin_v3_hatirla, "_durable_replace",
                                      lambda src, dst: real(src, dst, kernel32=kernel32)):
                beyin_v3_hatirla._change_log(Path(tmp), lambda lines: lines + ["new"])

            self.assertEqual((kernel32.calls, waits), (3, list(beyin_v3_files.WAITS[:2])))
            self.assertEqual(path.read_text(encoding="utf-8"), "old\nnew\n")


if __name__ == "__main__":
    unittest.main()
