"""Regression tests for beyin_v3_devices._sync_lock pre-lock sentinel write race.

On Windows, msvcrt.locking can lock byte 0 of an empty file beyond EOF. Writing
a sentinel byte b'0' before acquiring the lock fails with PermissionError/OSError
outside the busy-lock handler, crashing concurrent callers instead of raising
_BusyLockError and reporting status='busy'.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_devices as devices


class DevicesLockByte0RaceTest(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows msvcrt byte-0 beyond-EOF lock semantics")
    def test_empty_locked_file_raises_busy_not_permission_error(self):
        import msvcrt

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            lock_path = state / devices.SYNC_LOCK_FILE
            with lock_path.open("a+b") as holder:
                holder.seek(0)
                msvcrt.locking(holder.fileno(), msvcrt.LK_NBLCK, 1)
                try:
                    with self.assertRaises(devices._BusyLockError):
                        with devices._sync_lock(state):
                            self.fail("second caller acquired held byte-0 lock")
                finally:
                    holder.seek(0)
                    msvcrt.locking(holder.fileno(), msvcrt.LK_UNLCK, 1)

    @unittest.skipUnless(os.name == "nt", "Windows msvcrt byte-0 beyond-EOF lock semantics")
    def test_sync_once_reports_busy_when_empty_lock_held(self):
        import msvcrt

        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            state = Path(tmp) / "state"
            vault.mkdir()
            state.mkdir()
            (state / devices.SETTINGS_FILE).write_text(
                '{"schema": 1, "level": "computers", "phone_sync": null}\n',
                encoding="utf-8",
            )
            lock_path = state / devices.SYNC_LOCK_FILE
            with lock_path.open("a+b") as holder:
                holder.seek(0)
                msvcrt.locking(holder.fileno(), msvcrt.LK_NBLCK, 1)
                try:
                    result = devices.sync_once(vault, state)
                    self.assertEqual(result["status"], "busy")
                    self.assertFalse(result["pushed"])
                    self.assertFalse(result["rebased"])
                finally:
                    holder.seek(0)
                    msvcrt.locking(holder.fileno(), msvcrt.LK_UNLCK, 1)

    def test_lock_does_not_write_before_acquiring(self):
        """Acquire and release on a fresh empty lock file without pre-lock writes."""
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            with devices._sync_lock(state) as lock_path:
                self.assertTrue(lock_path.exists())
                # Nested acquisition must report busy.
                with self.assertRaises(devices._BusyLockError):
                    with devices._sync_lock(state):
                        self.fail("re-entrant _sync_lock must raise _BusyLockError")


if __name__ == "__main__":
    unittest.main()
