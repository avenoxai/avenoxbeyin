#!/usr/bin/env python3
"""#304: bounded hook acknowledgements, durable dedupe and doctor migration."""
import hashlib
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_hook as hook  # noqa: E402
import beyin_v3_hook_done as ledger  # noqa: E402
from v3_package_helpers import inherited_env  # noqa: E402


class HookDoneLedgerTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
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

    def test_legacy_marker_migrates_once_and_doctor_still_counts_it(self):
        key, old = self.marker("legacy", event="SessionStart")
        self.assertFalse(ledger.acknowledged(self.state, key))
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertFalse(old.exists())
        self.assertTrue(ledger.acknowledged(self.state, key))
        self.marker("recent-codex", harness="codex", event="Stop", old=False)
        report = self.doctor()
        self.assertEqual(report['acknowledged_events'], 2)
        self.assertEqual(report['lifecycle']['claude'], {'status': 'observed_metadata', 'events': ['SessionStart']})
        self.assertEqual(report['lifecycle']['hermes']['status'], 'never_seen')
        self.assertEqual(report['lifecycle']['codex']['events'], ['Stop'])
        with closing(sqlite3.connect(self.store.database)) as db:
            row = db.execute("SELECT key,harness,event FROM hook_done_ledger").fetchone()
            with self.assertRaises(sqlite3.OperationalError):  # no second copy of every key in a rowid index
                db.execute("SELECT rowid FROM hook_done_ledger")
        self.assertEqual(row, (key, "claude", "SessionStart"))
        self.assertNotIn("private-session", str(row))

    def test_old_rowid_ledger_still_works(self):
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute("CREATE TABLE hook_done_ledger (key TEXT PRIMARY KEY, harness TEXT NOT NULL, event TEXT NOT NULL)")
            db.execute("INSERT INTO hook_done_ledger VALUES(?,'claude','Stop')", ("a" * 64,))
        second, _ = self.marker('second')
        self.assertEqual(ledger.prune(self.store), 1)
        for key in ('a' * 64, second):
            self.assertTrue(ledger.acknowledged(self.state, key))

    def test_lock_allows_new_events_but_defers_archiving(self):
        _, marker = self.marker('locked')
        self.store.busy_timeout = 0.05
        with closing(sqlite3.connect(self.store.database, timeout=0, isolation_level=None)) as db:
            db.execute("BEGIN EXCLUSIVE")  # a long sync holds the index like this
            key = hook.enqueue_event(self.vault, self.state, {"hook_event_name": "Stop", "session_id": "s"}, "claude")
            self.assertTrue((self.state / "hook-queue" / (key + ".json")).is_file())
            self.assertEqual(ledger.prune(self.store), 0)
            self.assertTrue(marker.exists())

    def test_recent_files_remain_and_empty_scan_is_throttled(self):
        key, recent = self.marker("recent", old=False)
        self.assertEqual(ledger.prune(self.store), 0)
        self.assertTrue(recent.exists())
        with patch.object(Path, "glob", side_effect=AssertionError("repeated scan")):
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
        with patch.object(Path, "unlink", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            ledger.prune(self.store)
        self.assertTrue(old.exists())
        self.assertTrue(ledger.acknowledged(self.state, key))
        for read in (Path.read_text, Mock(side_effect=FileNotFoundError)):
            with patch.object(Path, "read_text", read):
                report = ledger.summary(self.state, ("claude",))
                self.assertEqual(report["acknowledged_events"], 1)
                self.assertEqual(report["lifecycle"]["claude"]["events"], ["SessionEnd"])
        self.assertEqual(ledger.prune(self.store), 1)
        self.assertFalse(old.exists())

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

    def test_junction_archive_directory_is_not_pruned_or_summarized(self):
        from types import SimpleNamespace
        key, old = self.marker('junction-history')
        before = old.read_bytes()
        real_lstat = Path.lstat

        def dir_junction(path, *args, **kwargs):
            info = real_lstat(path, *args, **kwargs)
            if path == self.done:
                return SimpleNamespace(st_mode=info.st_mode, st_reparse_tag=0xA0000003)
            return info

        with patch.object(Path, "lstat", dir_junction):
            self.assertEqual(ledger.prune(self.store), 0)
            self.assertEqual(ledger.summary(self.state, ("claude",))["acknowledged_events"], 0)
        self.assertTrue(old.exists())
        self.assertEqual(old.read_bytes(), before)
        self.assertFalse(ledger.acknowledged(self.state, key))

        def file_reparse(path, *args, **kwargs):
            info = real_lstat(path, *args, **kwargs)
            if path == old:
                return SimpleNamespace(st_mode=info.st_mode, st_size=info.st_size,
                                       st_mtime=info.st_mtime, st_reparse_tag=0xA000000C)
            return info

        with patch.object(Path, "lstat", file_reparse):
            self.assertEqual(ledger.prune(self.store), 0)
        self.assertTrue(old.exists())
        self.assertEqual(old.read_bytes(), before)
        self.assertFalse(ledger.acknowledged(self.state, key))

    def test_actual_queue_drain_and_late_replay(self):
        (self.vault / 'task.md').write_text('# Task\nSynthetic task body.\n', encoding='utf-8')
        payload = {"event_id": "e2e-replay", "session_id": "synthetic",
                   "hook_event_name": "SessionEnd"}
        key = hook.enqueue_event(self.vault, self.state, payload, "claude")
        self.assertEqual(len(list((self.state / "hook-queue").glob("*.json"))), 1)
        result = hook.drain_queue(self.vault, self.state)
        self.assertEqual(result["processed"], 1)
        self.assertEqual(result["failed"], 0)
        done_file = self.done / (key + ".json")
        self.assertTrue(done_file.exists())
        future = time.time() + ledger.RETENTION_SECONDS + 60
        self.assertEqual(ledger.prune(self.store, now=future), 1)
        self.assertFalse(done_file.exists())
        self.assertEqual(hook.enqueue_event(self.vault, self.state, payload, "claude"), key)
        self.assertEqual(list((self.state / "hook-queue").glob("*.json")), [])

    def doctor(self):
        from v3_in_process import run_here
        args = ['--vault', self.vault, '--state', self.state, 'doctor']
        result = run_here(ROOT / 'scripts/beyin_v3.py', args, self.vault, inherited_env())
        result.check_returncode()
        return json.loads(result.stdout)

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

    def test_prune_survives_permission_error_on_unlink(self):
        _, held = self.marker('held')
        _, other = self.marker('other')
        unlink = Path.unlink

        def deny_one(path, *args, **kwargs):
            if path == held:
                raise PermissionError('held')
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", deny_one):
            self.assertEqual(ledger.prune(self.store), 1)
        self.assertTrue(held.exists())
        self.assertFalse(other.exists())

    def set_scan(self, value):
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('hook_done_last_scan', ?)", (str(value),))

    def last_scan(self):
        with closing(sqlite3.connect(self.store.database)) as db:
            return float(db.execute("SELECT value FROM metadata WHERE key='hook_done_last_scan'").fetchone()[0])

    def test_damaged_or_future_scan_time_does_not_stop_retention(self):
        now = time.time()
        for stamp in ("corrupt", "inf", "-inf", "nan", now + 7 * 86400):
            with self.subTest(stamp=stamp):
                key, old = self.marker(str(stamp))
                self.set_scan(stamp)
                self.assertEqual(ledger.prune(self.store, now=now), 1)
                self.assertFalse(old.exists())
                self.assertTrue(ledger.acknowledged(self.state, key))
                self.assertEqual(self.last_scan(), now)
                with patch.object(Path, "glob", side_effect=AssertionError("unthrottled")):
                    self.assertEqual(ledger.prune(self.store, now=now + 1), 0)
        self.set_scan(now + 7 * 86400)
        self.assertEqual(ledger.prune(self.store, now=now + 5), 0)
        self.assertEqual(self.last_scan(), now + 5)

    def test_cleanup_keeps_a_concurrent_scan_time(self):
        now, unlink = time.time(), Path.unlink

        def bump(path):
            unlink(path)
            self.set_scan(now + 100)

        for prior in (now - ledger.CHECK_INTERVAL_SECONDS - 60, now + 7 * 86400):
            self.marker(str(prior))
            self.set_scan(prior)
            with patch.object(Path, "unlink", bump):
                self.assertEqual(ledger.prune(self.store, now=now), 1)
            self.assertEqual(self.last_scan(), now + 100)


if __name__ == "__main__":
    unittest.main()
