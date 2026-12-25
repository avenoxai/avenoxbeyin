"""Tests that beyin_v3_hatirla._durable_replace() retries transient Windows sharing violations."""
import ctypes
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_hatirla  # noqa: E402


class _FakeKernel32:
    def __init__(self, failures, error_code):
        self.failures = failures
        self.error_code = error_code
        self.calls = 0

    def MoveFileExW(self, src, dst, flags):
        self.calls += 1
        if self.calls <= self.failures:
            ctypes.set_last_error(self.error_code)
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

            with mock.patch.object(beyin_v3_hatirla.time, "sleep"):
                beyin_v3_hatirla._durable_replace(src, dst, kernel32=kernel32)

            self.assertEqual(kernel32.calls, 3)
            self.assertEqual(dst.read_text(encoding="utf-8"), "new\n")


if __name__ == "__main__":
    unittest.main()
