#!/usr/bin/env python3
"""#304: bounded hook acknowledgements, durable dedupe and doctor migration."""
import hashlib
from contextlib import closing
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_hook as hook  # noqa: E402
import beyin_v3_hook_done as ledger  # noqa: E402
from v3_package_helpers import inherited_env  # noqa: E402


class HookDoneLedgerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="v3-hook-done-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.state = self.root / "state"
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.done = self.state / "hook-done"
        self.done.mkdir()
        self.addCleanup(self.store.close)

    def marker(self, name, harness="claude", event="SessionEnd", old=True):
        key = hashlib.sha256(name.encode()).hexdigest()
        path = self.done / (key + ".json")
        path.write_text(json.dumps({"harness": harness, "event": event,
                                    "session": "private-session", "at": 123}), encoding="utf-8")
        if old:
            stamp = time.time() - ledger.RETENTION_SECONDS - 60
            os.utime(path, (stamp, stamp))
        return key, path

    def test_lazy_migration_and_deduplication(self):
        key, old = self.marker("legacy", event="SessionStart")
        with closing(sqlite3.connect(self.store.database)) as db:
            self.assertFalse(db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hook_done_ledger'"
            ).fetchone())
        self.assertFalse(ledger.acknowledged(self.state, key))
        self.assertEqual(ledger.summary(self.state, ("claude",))["acknowledged_events"], 1)
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertFalse(old.exists())
        with patch.object(Path, "glob", side_effect=AssertionError("unexpected directory scan")):
            self.assertEqual(ledger.prune(self.store), 0)
        self.assertTrue(ledger.acknowledged(self.state, key))
        report = ledger.summary(self.state, ("claude", "codex"))
        self.assertEqual(report["acknowledged_events"], 1)
        self.assertEqual(report["lifecycle"]["claude"], {
            "status": "observed_metadata", "events": ["SessionStart"]})
        self.assertEqual(report["lifecycle"]["codex"]["status"], "never_seen")
        with closing(sqlite3.connect(self.store.database)) as db:
            row = db.execute("SELECT key,harness,event FROM hook_done_ledger").fetchone()
        self.assertEqual(row, (key, "claude", "SessionStart"))
        self.assertNotIn("private-session", str(row))

    def test_a_new_ledger_stores_the_key_once_and_an_old_one_keeps_working(self):
        key, _ = self.marker("first")
        self.assertEqual(ledger.prune(self.store), 1)
        with closing(sqlite3.connect(self.store.database)) as db:
            # The automatic index would hold every 64 character key a second time.
            self.assertEqual(db.execute("PRAGMA index_list(hook_done_ledger)").fetchall()[0][3], "pk")
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("SELECT rowid FROM hook_done_ledger")
        self.assertTrue(ledger.acknowledged(self.state, key))

        old = runtime.MemoryStore(self.root / "old-state", self.vault)
        self.addCleanup(old.close)
        with closing(sqlite3.connect(old.database)) as db, db:
            db.execute("CREATE TABLE hook_done_ledger (key TEXT PRIMARY KEY, harness TEXT NOT NULL, event TEXT NOT NULL)")
            db.execute("INSERT INTO hook_done_ledger VALUES(?,'claude','Stop')", ("a" * 64,))
        self.done = self.root / "old-state" / "hook-done"
        self.done.mkdir()
        second, _ = self.marker("second")
        self.assertEqual(ledger.prune(old), 1)
        self.assertTrue(ledger.acknowledged(self.root / "old-state", "a" * 64))
        self.assertTrue(ledger.acknowledged(self.root / "old-state", second))

    def test_a_new_event_never_waits_for_the_index_and_a_named_one_is_queued_once(self):
        with closing(sqlite3.connect(self.store.database, timeout=0, isolation_level=None)) as db:
            db.execute("BEGIN EXCLUSIVE")  # a long sync holds the index like this
            key = hook.enqueue_event(self.vault, self.state, {"hook_event_name": "Stop", "session_id": "s"}, "claude")
            self.assertTrue((self.state / "hook-queue" / (key + ".json")).is_file())
            db.execute("ROLLBACK")
        named = {"hook_event_name": "Stop", "session_id": "s", "event_id": "ayni"}
        key, path = self.marker("ayni")
        self.assertEqual(hook.enqueue_event(self.vault, self.state, named, "claude"), key)
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertFalse(path.exists())
        self.assertEqual(hook.enqueue_event(self.vault, self.state, named, "claude"), key)
        self.assertFalse((self.state / "hook-queue" / (key + ".json")).exists())

    def test_recent_files_remain_and_empty_scan_is_throttled(self):
        key, recent = self.marker("recent", old=False)
        self.assertEqual(ledger.prune(self.store), 0)
        self.assertTrue(recent.exists())
        with patch.object(Path, "glob", side_effect=AssertionError("unexpected directory scan")):
            self.assertEqual(ledger.prune(self.store), 0)
        self.assertFalse(ledger.acknowledged(self.state, key))

    def test_batch_limit_drains_backlog_without_forgetting(self):
        items = [self.marker(f"older-{i}") for i in range(ledger.BATCH_SIZE + 1)]
        self.assertEqual(ledger.prune(self.store), ledger.BATCH_SIZE)
        self.assertEqual(len(list(self.done.glob("*.json"))), 1)
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertEqual(list(self.done.glob("*.json")), [])
        self.assertEqual(ledger.summary(self.state, ("claude",))["acknowledged_events"], len(items))
        self.assertTrue(all(ledger.acknowledged(self.state, key) for key, _path in items))

    def test_sql_error_cannot_delete_unarchived_marker(self):
        key, old = self.marker("error")
        with patch.object(ledger, "_CREATE", "INVALID SQL"):
            with self.assertRaises(sqlite3.OperationalError):
                ledger.prune(self.store)
        self.assertTrue(old.exists())
        self.assertFalse(ledger.acknowledged(self.state, key))
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertTrue(ledger.acknowledged(self.state, key))

    def test_unlink_failure_after_commit_is_retryable_and_not_double_counted(self):
        key, old = self.marker("interrupted")
        original = Path.unlink
        def deny_done_unlink(path, *args, **kwargs):
            if path == old:
                raise OSError("simulated interruption after DB commit")
            return original(path, *args, **kwargs)
        with patch.object(Path, "unlink", deny_done_unlink):
            with self.assertRaises(OSError):
                ledger.prune(self.store)
        self.assertTrue(old.exists())
        self.assertTrue(ledger.acknowledged(self.state, key))
        report = ledger.summary(self.state, ("claude",))
        self.assertEqual(report["acknowledged_events"], 1)
        self.assertEqual(report["lifecycle"]["claude"]["events"], ["SessionEnd"])
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertFalse(old.exists())

    def test_prune_database_lock_fails_open_without_crashing(self):
        self.marker("locked", old=True)
        # Ensure table exists first
        with closing(sqlite3.connect(self.store.database)) as db:
            db.execute(ledger._CREATE)
        # This test holds the competing lock until prune returns.
        self.store.busy_timeout = 0.05
        with closing(sqlite3.connect(self.store.database)) as locker:
            locker.execute("BEGIN EXCLUSIVE")
            # In concurrent execution, an existing transaction locks SQLite.
            # Prune must fail-open (return 0) instead of crashing with sqlite3.OperationalError.
            removed = ledger.prune(self.store)
            self.assertEqual(removed, 0)

    def test_doctor_ignores_file_removed_during_concurrent_cleanup(self):
        key, old = self.marker("racy")
        original = Path.unlink
        def deny_done_unlink(path, *args, **kwargs):
            if path == old:
                raise OSError("keep both copies for race test")
            return original(path, *args, **kwargs)
        with patch.object(Path, "unlink", deny_done_unlink):
            with self.assertRaises(OSError):
                ledger.prune(self.store)
        self.assertTrue(ledger.acknowledged(self.state, key))
        real_read_text = Path.read_text
        def disappearing_marker(path, *args, **kwargs):
            if path == old:
                raise FileNotFoundError("marker removed after glob")
            return real_read_text(path, *args, **kwargs)
        with patch.object(Path, "read_text", disappearing_marker):
            report = ledger.summary(self.state, ("claude",))
        self.assertEqual(report["acknowledged_events"], 1)
        self.assertEqual(report["lifecycle"]["claude"]["events"], ["SessionEnd"])

    def test_invalid_or_symlinked_file_is_never_deleted(self):
        key, invalid = self.marker("invalid")
        invalid.write_text("{bad-json", encoding="utf-8")
        stamp = time.time() - ledger.RETENTION_SECONDS - 60
        os.utime(invalid, (stamp, stamp))
        external = self.root / "outside.json"
        external.write_text('{"harness":"claude","event":"Stop"}', encoding="utf-8")
        link = self.done / (hashlib.sha256(b"link").hexdigest() + ".json")
        try:
            link.symlink_to(external)
        except (OSError, NotImplementedError):
            link = None
        self.assertEqual(ledger.prune(self.store), 0)
        self.assertTrue(invalid.exists())
        self.assertFalse(ledger.acknowledged(self.state, key))
        self.assertTrue(external.exists())
        if link is not None:
            self.assertTrue(link.is_symlink())

    def test_symlinked_archive_directory_is_not_pruned(self):
        external = self.root / 'external-done'
        self.done.rename(external)
        try:
            self.done.symlink_to(external, target_is_directory=True)
        except (OSError, NotImplementedError):
            external.rename(self.done)
            self.skipTest('symlink unavailable')
        _key, old = self.marker('external-history')
        before = old.read_bytes()
        self.assertEqual(ledger.prune(self.store), 0)
        self.assertEqual(old.read_bytes(), before)

    def test_queue_ignores_archived_event_key(self):
        identity = "durable-ack-event"
        key, old = self.marker(identity)
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertFalse(old.exists())
        payload = {"event_id": identity, "hook_event_name": "SessionEnd",
                   "session_id": "synthetic", "prompt": ""}
        self.assertEqual(hook.enqueue_event(self.vault, self.state, payload, "claude"), key)
        self.assertEqual(list((self.state / "hook-queue").glob("*.json")), [])

    def test_actual_queue_drain_and_late_replay(self):
        from beyin_v3_sync import SyncEngine
        note = self.vault / "notes/task.md"
        note.parent.mkdir()
        note.write_text('---\n' + json.dumps({
            "id": "task", "kind": "task", "revision": 1,
            "status": "active", "visibility": "internal"
        }) + '\n---\nSynthetic task body.\n', encoding="utf-8")
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        payload = {"event_id": "e2e-replay", "session_id": "synthetic",
                   "hook_event_name": "SessionEnd"}
        key = hook.enqueue_event(self.vault, self.state, payload, "claude")
        self.assertEqual(len(list((self.state / "hook-queue").glob("*.json"))), 1)
        result = hook.drain_queue(self.vault, self.state)
        self.assertEqual(result["processed"], 1)
        self.assertEqual(result["failed"], 0)
        done_file = self.done / (key + ".json")
        self.assertTrue(done_file.exists())
        # The successful drain performed a fresh retention scan. Simulate the
        # next week rather than bypassing the daily scan marker.
        future = time.time() + ledger.RETENTION_SECONDS + 60
        self.assertEqual(ledger.prune(self.store, now=future), 1)
        self.assertFalse(done_file.exists())
        self.assertEqual(hook.enqueue_event(self.vault, self.state, payload, "claude"), key)
        self.assertEqual(list((self.state / "hook-queue").glob("*.json")), [])

    def test_doctor_cli_preserves_archived_lifecycle(self):
        self.marker("old-claude", harness="claude", event="SessionStart")
        self.marker("recent-codex", harness="codex", event="Stop", old=False)
        self.assertEqual(ledger.prune(self.store), 1)
        process = subprocess.run(
            [sys.executable, str(ROOT / "scripts/beyin_v3.py"), "--vault", str(self.vault),
             "--state", str(self.state), "doctor"],
            capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(process.returncode, 0, process.stderr)
        report = json.loads(process.stdout)
        self.assertEqual(report["acknowledged_events"], 2)
        self.assertEqual(report["lifecycle"]["claude"]["events"], ["SessionStart"])
        self.assertEqual(report["lifecycle"]["codex"]["events"], ["Stop"])

    def test_a_write_cut_halfway_does_not_stop_the_hook_and_doctor(self):
        # The child ends inside a transaction whose first pages are already in the database file.
        note = self.vault / "notes/kira.md"
        note.parent.mkdir()
        note.write_text("# Kira bedeli\n\nKira bedeli 900 avro.\n", encoding="utf-8")
        cut = ("import os, sqlite3, sys\n"
               "db = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
               "db.execute('PRAGMA cache_size=5')\n"
               "db.execute('BEGIN IMMEDIATE')\n"
               "db.execute('CREATE TABLE cut(x)')\n"
               "db.executemany('INSERT INTO cut VALUES (?)', [('y' * 3000,)] * 400)\n"
               "os._exit(9)\n")
        journal = self.state / "memory.sqlite3-journal"
        scripts = ROOT / "template/.claude/scripts"
        place = ["--vault", str(self.vault), "--state", str(self.state)]
        prompt = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "s", "cwd": str(self.vault),
                             "prompt": "Kira bedeli hakkında ne biliyoruz"})
        commands = ((ROOT / "scripts/beyin_v3.py", [*place, "doctor"], None),
                    (scripts / "beyin_v3_hook.py", [*place, "--harness", "claude"], prompt))
        for script, args, text in commands:
            with self.subTest(script=script.name):
                self.assertEqual(subprocess.run([sys.executable, "-c", cut, str(self.store.database)]).returncode, 9)
                self.assertGreater(journal.stat().st_size, 0)
                done = subprocess.run([sys.executable, "-B", str(script), *args], input=text, text=True,
                                      encoding="utf-8", capture_output=True, timeout=60, cwd=self.vault,
                                      env=inherited_env(BEYIN_V3_NO_SPAWN="1"))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn("failed or conflicted", done.stdout)
                self.assertFalse(journal.exists())
                with closing(sqlite3.connect(self.store.database)) as db:
                    self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='cut'").fetchone())

    def test_doctor_reports_legacy_recent_and_archived_history(self):
        _old_key, _old = self.marker("archive", harness="claude", event="SessionStart")
        _live_key, live = self.marker("recent", harness="codex", event="Stop", old=False)
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertTrue(live.exists())
        report = ledger.summary(self.state, ("claude", "codex"))
        self.assertEqual(report["acknowledged_events"], 2)
        self.assertEqual(report["lifecycle"]["claude"]["events"], ["SessionStart"])
        self.assertEqual(report["lifecycle"]["codex"]["events"], ["Stop"])



    def test_prune_survives_permission_error_on_unlink(self):
        """On Windows, a file held open raises PermissionError on unlink; prune continues removing others."""
        _key1, path1 = self.marker("file1", event="SessionStart")
        _key2, path2 = self.marker("file2", event="SessionEnd")

        real_unlink = Path.unlink
        def deny_one(path, *args, **kwargs):
            if path == path1:
                raise PermissionError(13, "Permission denied")
            return real_unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", deny_one):
            removed = ledger.prune(self.store)
            self.assertEqual(removed, 1)

        self.assertTrue(path1.exists())
        self.assertFalse(path2.exists())

    def test_prune_recovers_from_malformed_and_nonfinite_last_scan_metadata(self):
        for index, bad in enumerate(("corrupt", "inf", "-inf", "nan")):
            with self.subTest(bad=bad):
                key, old = self.marker(f"bad-meta-{index}")
                with closing(sqlite3.connect(self.store.database)) as db:
                    db.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('hook_done_last_scan', ?)", (bad,))
                    db.commit()
                now = time.time() + index * (ledger.CHECK_INTERVAL_SECONDS + 120)
                try:
                    self.assertEqual(ledger.prune(self.store, now=now), 1)
                    self.assertFalse(old.exists())
                    self.assertTrue(ledger.acknowledged(self.state, key))
                    with closing(sqlite3.connect(self.store.database)) as db:
                        row = db.execute("SELECT value FROM metadata WHERE key='hook_done_last_scan'").fetchone()
                    self.assertIsNotNone(row)
                    recorded = float(row[0])
                    self.assertTrue(math.isfinite(recorded))
                    self.assertEqual(recorded, now)
                    with patch.object(Path, "glob", side_effect=AssertionError("unexpected directory scan")):
                        self.assertEqual(ledger.prune(self.store, now=now + 1), 0)
                finally:
                    old.unlink(missing_ok=True)

    def test_prune_recovers_from_future_last_scan_after_clock_step_back(self):
        now = time.time()
        key, old = self.marker("future-meta")
        with closing(sqlite3.connect(self.store.database)) as db:
            db.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('hook_done_last_scan', ?)",
                       (str(now + 7 * 86400),))
            db.commit()
        self.assertEqual(ledger.prune(self.store, now=now), 1)
        self.assertFalse(old.exists())
        self.assertTrue(ledger.acknowledged(self.state, key))
        with closing(sqlite3.connect(self.store.database)) as db:
            row = db.execute("SELECT value FROM metadata WHERE key='hook_done_last_scan'").fetchone()
        self.assertEqual(float(row[0]), now)
        with patch.object(Path, "glob", side_effect=AssertionError("unexpected directory scan")):
            self.assertEqual(ledger.prune(self.store, now=now + 1), 0)

        # Empty hook-done directory with a future scan stamp also resets to `now`.
        with closing(sqlite3.connect(self.store.database)) as db:
            db.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('hook_done_last_scan', ?)",
                       (str(now + 7 * 86400),))
            db.commit()
        self.assertEqual(ledger.prune(self.store, now=now + 5), 0)
        with closing(sqlite3.connect(self.store.database)) as db:
            row = db.execute("SELECT value FROM metadata WHERE key='hook_done_last_scan'").fetchone()
        self.assertEqual(float(row[0]), now + 5)
        with patch.object(Path, "glob", side_effect=AssertionError("unexpected directory scan")):
            self.assertEqual(ledger.prune(self.store, now=now + 6), 0)

        # A newer concurrent stamp written during unlink is never regressed back to `now`.
        for label, prior in (("old", str(now - ledger.CHECK_INTERVAL_SECONDS - 60)),
                             ("future", str(now + 7 * 86400))):
            with self.subTest(concurrent=label):
                _, conc = self.marker(f"concurrent-{label}")
                with closing(sqlite3.connect(self.store.database)) as db:
                    db.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('hook_done_last_scan', ?)",
                               (prior,))
                    db.commit()
                real_unlink = Path.unlink
                def unlink_and_bump(path, *args, **kwargs):
                    res = real_unlink(path, *args, **kwargs)
                    if path == conc:
                        with closing(sqlite3.connect(self.store.database)) as db:
                            db.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('hook_done_last_scan', ?)",
                                       (str(now + 100),))
                            db.commit()
                    return res
                try:
                    with patch.object(Path, "unlink", unlink_and_bump):
                        self.assertEqual(ledger.prune(self.store, now=now), 1)
                    with closing(sqlite3.connect(self.store.database)) as db:
                        row = db.execute("SELECT value FROM metadata WHERE key='hook_done_last_scan'").fetchone()
                    self.assertEqual(float(row[0]), now + 100)
                finally:
                    conc.unlink(missing_ok=True)

if __name__ == "__main__":
    unittest.main()
