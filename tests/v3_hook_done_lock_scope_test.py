"""Regression tests verifying hook_done.prune() does not hold SQLite write lock during I/O."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3 import MemoryStore  # noqa: E402
import beyin_v3_hook_done as hook_done  # noqa: E402


def _write_marker(done_dir: Path, name_seed: str, age_seconds: float, harness="claude", event="Stop") -> Path:
    done_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(name_seed.encode("utf-8")).hexdigest()
    path = done_dir / f"{digest}.json"
    path.write_text(json.dumps({"harness": harness, "event": event}), encoding="utf-8")
    stamp = time.time() - age_seconds
    os.utime(path, (stamp, stamp))
    return path


class HookDoneLockScopeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.vault = base / "vault"
        self.state = base / "state"
        self.vault.mkdir(parents=True)
        self.state.mkdir(parents=True)
        self.store = MemoryStore(self.state, self.vault)
        self.done_dir = self.state / "hook-done"

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_prune_does_not_hold_sqlite_write_lock_during_filesystem_scan(self):
        marker = _write_marker(self.done_dir, "expired-event-1", hook_done.RETENTION_SECONDS + 60)
        original_read_text = Path.read_text
        observed = {"checked": False, "locked": False}

        def spy_read_text(path_self, *args, **kwargs):
            if path_self == marker:
                observed["checked"] = True
                probe = sqlite3.connect(self.store.database, timeout=0)
                try:
                    probe.execute("BEGIN IMMEDIATE")
                    probe.execute("ROLLBACK")
                except sqlite3.OperationalError as exc:
                    if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                        observed["locked"] = True
                    else:
                        raise
                finally:
                    probe.close()
            return original_read_text(path_self, *args, **kwargs)

        with mock.patch.object(Path, "read_text", spy_read_text):
            removed = hook_done.prune(self.store)

        self.assertTrue(observed["checked"], "Expected prune() to read the expired marker")
        self.assertFalse(
            observed["locked"],
            "prune() held SQLite BEGIN IMMEDIATE write lock while reading hook-done/*.json",
        )
        self.assertEqual(removed, 1)
        self.assertFalse(marker.exists())
        self.assertTrue(hook_done.acknowledged(self.state, marker.stem))

    def test_prune_respects_daily_throttle_without_scanning_files(self):
        now = time.time()
        self.done_dir.mkdir(parents=True, exist_ok=True)
        self.assertEqual(hook_done.prune(self.store, now=now), 0)
        marker = _write_marker(self.done_dir, "expired-after-scan", hook_done.RETENTION_SECONDS + 60)

        with mock.patch.object(Path, "glob", side_effect=AssertionError("should not scan during throttle")):
            removed = hook_done.prune(self.store, now=now + 60)

        self.assertEqual(removed, 0)
        self.assertTrue(marker.exists())

    def test_prune_rechecks_throttle_under_write_lock(self):
        now = time.time()
        marker = _write_marker(self.done_dir, "expired-concurrent", hook_done.RETENTION_SECONDS + 60)
        original_read_text = Path.read_text

        def racing_read_text(path_self, *args, **kwargs):
            content = original_read_text(path_self, *args, **kwargs)
            if path_self == marker:
                with self.store._connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute(
                        "INSERT OR REPLACE INTO metadata(key,value) VALUES('hook_done_last_scan',?)",
                        (str(now),),
                    )
            return content

        with mock.patch.object(Path, "read_text", racing_read_text):
            removed = hook_done.prune(self.store, now=now + 1)

        self.assertEqual(removed, 0)
        self.assertTrue(marker.exists())
        self.assertFalse(hook_done.acknowledged(self.state, marker.stem))


if __name__ == "__main__":
    unittest.main()
