"""Regression tests for MemoryStore.__init__ SQLite first-init transaction race.

Without BEGIN IMMEDIATE (and with executescript's implicit COMMIT), concurrent
MemoryStore initializers perform a deferred read -> write transaction upgrade
when binding vault_root/index_id, which makes SQLite return SQLITE_BUSY
immediately without waiting for busy_timeout.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3 import MemoryStore


class _RecordingConnection:
    """Thin proxy around sqlite3.Connection that records statements and fires a hook."""

    def __init__(self, real: sqlite3.Connection, on_statement):
        self._real = real
        self._on_statement = on_statement

    def execute(self, sql, parameters=()):
        self._on_statement(sql)
        return self._real.execute(sql, parameters)

    def executescript(self, sql):
        self._on_statement("EXECUTESCRIPT:" + sql)
        return self._real.executescript(sql)

    def __enter__(self):
        self._real.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        return self._real.__exit__(exc_type, exc, tb)

    def close(self):
        return self._real.close()

    def __getattr__(self, name):
        return getattr(self._real, name)


class StoreInitTxnRaceTest(unittest.TestCase):
    def test_init_uses_begin_immediate_without_executescript(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            state = Path(tmp) / "state"
            vault.mkdir()
            seen = []

            orig_connect = MemoryStore._connect

            from contextlib import contextmanager

            @contextmanager
            def wrapped_connect(self):
                with orig_connect(self) as real:
                    yield _RecordingConnection(real, seen.append)

            MemoryStore._connect = wrapped_connect
            try:
                MemoryStore(state, vault, busy_timeout=5)
            finally:
                MemoryStore._connect = orig_connect

            self.assertTrue(seen, "expected SQL statements during MemoryStore.__init__")
            self.assertEqual(
                seen[0].strip().upper(),
                "BEGIN IMMEDIATE",
                f"expected BEGIN IMMEDIATE as first statement, got: {seen[0]!r}",
            )
            self.assertFalse(
                any(s.startswith("EXECUTESCRIPT:") for s in seen),
                "executescript() issues an implicit COMMIT and drops the BEGIN IMMEDIATE write lock",
            )

    def test_deferred_upgrade_race_blocked_by_begin_immediate(self):
        """Simulate a peer committing vault_root after our binding SELECT.

        With a deferred transaction (no BEGIN IMMEDIATE), our subsequent
        INSERT OR IGNORE fails immediately with OperationalError('database is locked')
        even though busy_timeout=5. With BEGIN IMMEDIATE, the peer waits until
        our transaction commits and both observe the same index_id.
        """
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            state = Path(tmp) / "state"
            vault.mkdir()

            orig_connect = MemoryStore._connect
            from contextlib import contextmanager

            peer_done = threading.Event()
            peer_errors = []

            def run_peer(db_path: Path):
                try:
                    with closing(sqlite3.connect(db_path, timeout=5)) as db:
                        with db:
                            db.execute("BEGIN IMMEDIATE")
                            db.execute("CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                            db.execute("INSERT OR IGNORE INTO metadata VALUES ('vault_root', ?)", (str(vault.resolve()),))
                            db.execute("INSERT OR IGNORE INTO metadata VALUES ('index_id', 'peerindexid00000000000000000000')")
                except Exception as exc:  # pragma: no cover - captured for assertion
                    peer_errors.append(exc)
                finally:
                    peer_done.set()

            fired = False
            peer_thread = None

            @contextmanager
            def racing_connect(self):
                with orig_connect(self) as real:
                    def hook(sql):
                        nonlocal fired, peer_thread
                        if not fired and "SELECT value FROM metadata WHERE key='vault_root'" in sql:
                            fired = True
                            # If we do not hold BEGIN IMMEDIATE, the peer can sneak in and commit
                            # between our SELECT and INSERT, forcing a SQLITE_BUSY upgrade error.
                            peer_thread = threading.Thread(target=run_peer, args=(self.database,))
                            peer_thread.start()
                            # Give the peer a brief chance to acquire the write lock if unlocked.
                            peer_done.wait(timeout=0.3)

                    yield _RecordingConnection(real, hook)

            MemoryStore._connect = racing_connect
            try:
                store = MemoryStore(state, vault, busy_timeout=5)
            finally:
                MemoryStore._connect = orig_connect

            if peer_thread is not None:
                peer_thread.join(timeout=5)
            peer_done.wait(timeout=5)
            self.assertEqual(peer_errors, [], f"peer failed: {peer_errors}")
            with closing(sqlite3.connect(state / "memory.sqlite3")) as db:
                row = db.execute("SELECT value FROM metadata WHERE key='index_id'").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(store.index_id, row[0])
            self.assertNotEqual(
                store.index_id,
                "peerindexid00000000000000000000",
                "peer wrote vault_root/index_id in the middle of MemoryStore.__init__!",
            )

    def test_concurrent_first_open_threads_share_index_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            state = Path(tmp) / "state"
            vault.mkdir()
            n = 8
            barrier = threading.Barrier(n)
            results = []
            errors = []

            def worker():
                try:
                    barrier.wait()
                    results.append(MemoryStore(state, vault, busy_timeout=10).index_id)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(n)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=15)

            self.assertEqual(errors, [], f"concurrent init raised: {errors}")
            self.assertEqual(len(results), n)
            self.assertEqual(len(set(results)), 1, f"divergent index_ids: {results}")


if __name__ == "__main__":
    unittest.main()
