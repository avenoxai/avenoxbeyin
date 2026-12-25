"""Tests for atomic Corpus index initialization and WAL cold-start safety."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

RUYA_RESEARCH = Path(__file__).resolve().parents[1] / "extras" / "ruya" / "research"
ENGINE = Path(os.environ.get("BEYIN_ENGINE_ROOT", Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"))


def _import_corpus():
    if str(RUYA_RESEARCH) not in sys.path:
        sys.path.insert(0, str(RUYA_RESEARCH))
    import corpus as corpus_mod
    return corpus_mod


class _RecordingConnection:
    """Proxy sqlite3.Connection that records executed SQL statements."""

    def __init__(self, inner, log, fail_on=None):
        self._inner = inner
        self._log = log
        self._fail_on = fail_on

    def execute(self, sql, *args, **kwargs):
        norm = " ".join(sql.strip().upper().split())
        self._log.append(norm)
        if self._fail_on and norm.startswith(self._fail_on):
            raise RuntimeError("simulated mid-init failure")
        return self._inner.execute(sql, *args, **kwargs)

    def executescript(self, sql):
        self._log.append("EXECUTESCRIPT:" + " ".join(sql.strip().upper().split())[:40])
        return self._inner.executescript(sql)

    def __enter__(self):
        return self._inner.__enter__()

    def __exit__(self, *args):
        return self._inner.__exit__(*args)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class TestCorpusInitTxnRace(unittest.TestCase):
    def setUp(self):
        self.corpus_mod = _import_corpus()
        self.temp = tempfile.TemporaryDirectory(prefix="ruya-corpus-init-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.vault = self.base / "Vault"
        self.state = self.base / "State"
        self.vault.mkdir()
        self.state.mkdir()
        self.memory = self.state / "memory.sqlite3"
        with closing(sqlite3.connect(self.memory)) as db, db:
            for table in ("records", "receipts"):
                db.execute(f"create table {table}(id text primary key, payload text)")

    def test_initialize_wraps_ddl_and_seed_in_single_begin_immediate(self):
        index_path = self.base / "corpus.sqlite3"
        real_connect = sqlite3.connect
        log = []

        def tracked_connect(target, *args, **kwargs):
            conn = real_connect(target, *args, **kwargs)
            if str(target) == str(index_path):
                return _RecordingConnection(conn, log)
            return conn

        with patch.object(self.corpus_mod.sqlite3, "connect", side_effect=tracked_connect):
            inst = self.corpus_mod.Corpus(self.vault, self.state, index_path, engine_root=ENGINE)
            inst.close()

        self.assertFalse(
            any(stmt.startswith("EXECUTESCRIPT:") for stmt in log),
            f"Corpus._initialize() must not use executescript() implicit commits: {log}",
        )
        begin_idx = next((i for i, s in enumerate(log) if s == "BEGIN IMMEDIATE"), None)
        create_idx = next((i for i, s in enumerate(log) if s.startswith("CREATE TABLE")), None)
        seed_idx = next((i for i, s in enumerate(log) if s.startswith("INSERT OR IGNORE INTO SETTINGS")), None)
        self.assertIsNotNone(begin_idx, f"Expected BEGIN IMMEDIATE before DDL/seed: {log}")
        self.assertLess(begin_idx, create_idx, f"BEGIN IMMEDIATE must precede CREATE TABLE: {log}")
        self.assertLess(begin_idx, seed_idx, f"BEGIN IMMEDIATE must precede settings seed: {log}")

    def test_initialize_failure_before_settings_seed_leaves_no_partial_tables(self):
        index_path = self.base / "partial.sqlite3"
        real_connect = sqlite3.connect
        log = []

        def failing_connect(target, *args, **kwargs):
            conn = real_connect(target, *args, **kwargs)
            if str(target) == str(index_path):
                return _RecordingConnection(conn, log, fail_on="INSERT OR IGNORE INTO SETTINGS")
            return conn

        with patch.object(self.corpus_mod.sqlite3, "connect", side_effect=failing_connect):
            with self.assertRaises(RuntimeError):
                self.corpus_mod.Corpus(self.vault, self.state, index_path, engine_root=ENGINE)

        with closing(real_connect(index_path)) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(
            tables,
            set(),
            f"Mid-init failure must roll back all tables instead of leaving partial schema: {tables}",
        )

    def test_concurrent_cold_start_shares_single_key_and_schema(self):
        index_path = self.base / "concurrent.sqlite3"
        barrier = threading.Barrier(4)

        def open_corpus(_idx):
            barrier.wait(timeout=5)
            inst = self.corpus_mod.Corpus(self.vault, self.state, index_path, engine_root=ENGINE)
            try:
                return inst.key.hex()
            finally:
                inst.close()

        with ThreadPoolExecutor(max_workers=4) as pool:
            keys = list(pool.map(open_corpus, range(4)))

        self.assertEqual(len(set(keys)), 1, f"All concurrent openers must agree on one key: {keys}")
        with closing(sqlite3.connect(index_path)) as db:
            mode = db.execute("PRAGMA journal_mode").fetchone()[0]
            self.assertEqual(str(mode).lower(), "wal")
            schema = db.execute("SELECT value FROM settings WHERE name='schema'").fetchone()
            self.assertEqual(schema[0], str(self.corpus_mod.SCHEMA))


if __name__ == "__main__":
    unittest.main()
