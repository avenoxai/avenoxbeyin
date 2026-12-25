"""Tests that beyin_v3_hatirla._durable_replace() retries transient Windows sharing violations."""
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

import beyin_v3_hatirla  # noqa: E402
import beyin_v3_sync  # noqa: E402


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
    def test_durable_replace_retries_sharing_violation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "tmp.jsonl"
            dst = root / "kopyalar.jsonl"
            src.write_text("new\n", encoding="utf-8")
            dst.write_text("old\n", encoding="utf-8")
            kernel32 = _FakeKernel32(failures=2, error_code=32)

            def win_error(code):
                error = PermissionError(13, "sharing violation")
                error.winerror = code
                return error

            # Linux and macOS have neither ctypes.get_last_error nor ctypes.WinError.
            windows_os = SimpleNamespace(**{**vars(os), "name": "nt"})
            with mock.patch.object(ctypes, "get_last_error", return_value=32, create=True), \
                    mock.patch.object(ctypes, "WinError", win_error, create=True), \
                    mock.patch.object(beyin_v3_sync, "os", windows_os), \
                    mock.patch.object(beyin_v3_hatirla.time, "sleep"):
                beyin_v3_hatirla._durable_replace(src, dst, kernel32=kernel32)

            self.assertEqual(kernel32.calls, 3)
            self.assertEqual(dst.read_text(encoding="utf-8"), "new\n")

    def test_the_retry_is_the_shared_one(self):
        kernel32 = _FakeKernel32(failures=0, error_code=0)
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "tmp.jsonl", Path(tmp) / "kopyalar.jsonl"
            src.write_text("new\n", encoding="utf-8")
            with mock.patch.object(beyin_v3_sync, "_retry_sharing", wraps=beyin_v3_sync._retry_sharing) as shared:
                beyin_v3_hatirla._durable_replace(src, dst, kernel32=kernel32)
            shared.assert_called_once()
            self.assertEqual(dst.read_text(encoding="utf-8"), "new\n")


if __name__ == "__main__":
    unittest.main()
