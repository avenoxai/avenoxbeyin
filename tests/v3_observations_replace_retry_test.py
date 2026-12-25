"""Regression tests for Windows sharing-violation retry in observation ledger hardening."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_observations as observations


def _winerror(code: int, message: str = "sharing violation") -> PermissionError:
    err = PermissionError(13, message)
    err.winerror = code
    return err


def windows_os(replace):
    """A module's own view of os. Patching os.name itself breaks Path() on Linux and macOS."""
    return SimpleNamespace(**{**vars(os), "name": "nt", "replace": replace})


class ObservationsReplaceRetryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="avx-observations-retry-")
        self.state = Path(self.tmp.name) / "state"
        self.state.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_moved_to_private_retries_transient_windows_sharing_violation(self):
        ledger = self.state / observations.LEDGER
        ledger.write_text('{"id":"o1"}\n', encoding="utf-8")

        real_replace = os.replace
        calls = []

        def flaky_replace(src, dst):
            calls.append((src, dst))
            if len(calls) == 1:
                raise _winerror(32)
            return real_replace(src, dst)

        with (
            mock.patch("beyin_v3_files.os", windows_os(flaky_replace)),
            mock.patch("beyin_v3_files.time.sleep"),
        ):
            observations._moved_to_private(ledger)

        self.assertEqual(len(calls), 2)
        self.assertTrue(ledger.is_file())
        self.assertEqual(ledger.read_text(encoding="utf-8"), '{"id":"o1"}\n')
        leftovers = list(self.state.glob(f".{observations.LEDGER}.*.private"))
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
