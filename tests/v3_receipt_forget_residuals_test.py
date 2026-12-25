"""Tests that receipt-forget removes residual rows across SQLite tables and write-log."""
import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3 import _json
from beyin_v3_receipt_forget import apply as forget_apply
from beyin_v3_retention import EVENT_RETENTION_DAYS, _write_log_retention
from beyin_v3_sync import SyncEngine
from beyin_v3_writelog import connect_log, log_path, remember_receipt


class ReceiptForgetResidualsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="avx-rf-residuals-")
        self.base = Path(self._tmp.name)
        self.vault = self.base / "vault"
        self.state = self.base / "state"
        self.fake_home = self.base / "home"
        for folder in (self.vault / "notes", self.state, self.fake_home):
            folder.mkdir(parents=True, exist_ok=True)
        self._env = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.fake_home),
                "USERPROFILE": str(self.fake_home),
                "APPDATA": str(self.fake_home / "AppData" / "Roaming"),
            },
            clear=False,
        )
        self._env.start()
        self.engine = SyncEngine(self.vault, self.state)
        (self.vault / "notes" / "work.md").write_text(
            "---\nid: note-work\nkind: note\ntitle: Work\nvisibility: private\n---\nSecret work.\n",
            encoding="utf-8",
        )
        self.engine.sync()

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def _record_receipt(self, event_id: str) -> tuple[dict, str, str]:
        self.engine.receipt(
            event_id,
            "Worked on private note.",
            ["notes/work.md"],
            "claude",
            session="a" * 24,
        )
        digest = hashlib.sha256(event_id.encode("utf-8")).hexdigest()
        with self.engine.store._connect() as db:
            row = db.execute("SELECT payload FROM receipts WHERE id=?", (event_id,)).fetchone()
            stored = json.loads(row[0])
        fingerprint = hashlib.sha256(_json(stored).encode("utf-8")).hexdigest()
        remember_receipt(self.engine.store, stored, "a" * 24, time.time())
        return stored, digest, fingerprint

    def test_apply_scrubs_write_log_context_and_evidence_snapshot(self) -> None:
        event_id = "evt-forget-writelog-1"
        _stored, digest, fingerprint = self._record_receipt(event_id)
        with connect_log(self.engine.store) as log:
            self.assertIsNotNone(log)
            ctx_before = log.execute(
                "SELECT 1 FROM receipt_write_context WHERE fingerprint=?", (fingerprint,)
            ).fetchone()
        self.assertIsNotNone(ctx_before)
        with connect_log(self.engine.store, write=True) as log:
            log.execute(
                "CREATE TABLE IF NOT EXISTS receipt_evidence_snapshot "
                "(fingerprint TEXT PRIMARY KEY, status TEXT NOT NULL, cutoff REAL NOT NULL)"
            )
            log.execute(
                "INSERT OR REPLACE INTO receipt_evidence_snapshot VALUES (?, ?, ?)",
                (fingerprint, "verified", time.time()),
            )

        result = forget_apply(self.engine, event_id, digest)
        self.assertEqual(result["status"], "forgotten")

        with connect_log(self.engine.store) as log:
            ctx_after = log.execute(
                "SELECT 1 FROM receipt_write_context WHERE fingerprint=?", (fingerprint,)
            ).fetchone()
            snap_after = log.execute(
                "SELECT 1 FROM receipt_evidence_snapshot WHERE fingerprint=?", (fingerprint,)
            ).fetchone()
        self.assertIsNone(ctx_after)
        self.assertIsNone(snap_after)

    def test_apply_clears_private_refs_and_origins_even_if_sync_fails(self) -> None:
        event_id = "evt-forget-origins-1"
        _stored, digest, _fingerprint = self._record_receipt(event_id)
        with self.engine.store._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS receipt_private_refs(digest TEXT, position INTEGER, proof TEXT NOT NULL, PRIMARY KEY(digest,position))")
            db.execute("CREATE TABLE IF NOT EXISTS receipt_ref_origins(digest TEXT PRIMARY KEY, proofs TEXT NOT NULL)")
            db.execute("INSERT OR REPLACE INTO receipt_private_refs VALUES (?, ?, ?)", (digest, 0, "proof-hash"))
            db.execute("INSERT OR REPLACE INTO receipt_ref_origins VALUES (?, ?)", (digest, '["proof-hash"]'))
            db.commit()

        with mock.patch.object(self.engine, "sync", return_value={"status": "degraded"}):
            result = forget_apply(self.engine, event_id, digest)
        self.assertEqual(result["status"], "review_required")

        with self.engine.store._connect() as db:
            priv_row = db.execute(
                "SELECT 1 FROM receipt_private_refs WHERE digest=?", (digest,)
            ).fetchone()
            orig_row = db.execute(
                "SELECT 1 FROM receipt_ref_origins WHERE digest=?", (digest,)
            ).fetchone()
        self.assertIsNone(priv_row)
        self.assertIsNone(orig_row)

    def test_sync_purges_receipt_ref_origins_without_private_refs_table(self) -> None:
        event_id = "evt-sync-orphan-origins-1"
        digest = hashlib.sha256(event_id.encode("utf-8")).hexdigest()
        marker = self.vault / "receipts" / (digest + ".forgotten")
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_bytes(b"")
        with self.engine.store._connect() as db:
            db.execute("DROP TABLE IF EXISTS receipt_private_refs")
            db.execute("CREATE TABLE IF NOT EXISTS receipt_ref_origins(digest TEXT PRIMARY KEY, proofs TEXT NOT NULL)")
            db.execute("INSERT OR REPLACE INTO receipt_ref_origins VALUES (?, ?)", (digest, '["proof-hash"]'))
            db.commit()

        self.engine.sync()

        with self.engine.store._connect() as db:
            orig_row = db.execute(
                "SELECT 1 FROM receipt_ref_origins WHERE digest=?", (digest,)
            ).fetchone()
        self.assertIsNone(orig_row)

    def test_retention_prunes_and_counts_expired_evidence_snapshots(self) -> None:
        now = time.time()
        old = now - (EVENT_RETENTION_DAYS + 5) * 86400
        fp = "f" * 64
        with connect_log(self.engine.store, write=True) as log:
            log.execute(
                "CREATE TABLE IF NOT EXISTS receipt_evidence_snapshot "
                "(fingerprint TEXT PRIMARY KEY, status TEXT NOT NULL, cutoff REAL NOT NULL)"
            )
            log.execute(
                "INSERT OR REPLACE INTO receipt_evidence_snapshot VALUES (?, ?, ?)",
                (fp, "verified", old),
            )
        self.assertTrue(log_path(self.engine.state, self.engine.store.write_log_generation).exists())
        count = _write_log_retention(self.engine.store, now, dry_run=True)
        self.assertGreaterEqual(count, 1)
        removed = _write_log_retention(self.engine.store, now, dry_run=False)
        self.assertGreaterEqual(removed, 1)
        with connect_log(self.engine.store) as log:
            row = log.execute(
                "SELECT 1 FROM receipt_evidence_snapshot WHERE fingerprint=?", (fp,)
            ).fetchone()
        self.assertIsNone(row)


if __name__ == "__main__":
    unittest.main()
