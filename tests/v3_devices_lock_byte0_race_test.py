import os, unittest
from v3_devices_test import Base, devices

class DevicesLockByte0RaceTest(Base):
    @unittest.skipUnless(os.name == "nt", "Windows byte zero lock beyond EOF")
    def test_sync_once_reports_busy_when_empty_lock_held(self):
        import msvcrt
        vault, state = self.machine()
        (state / devices.SETTINGS_FILE).write_text('{"schema":1,"level":"computers"}', encoding="utf-8")
        with (state / devices.SYNC_LOCK_FILE).open("a+b") as holder:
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
        _, state = self.machine()
        with devices._sync_lock(state) as path:
            with self.assertRaises(devices._BusyLockError), devices._sync_lock(state):
                self.fail("re-entrant lock")
        self.assertEqual(path.stat().st_size, 0)  # after close, including any buffered write
