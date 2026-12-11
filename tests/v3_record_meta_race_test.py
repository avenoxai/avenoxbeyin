"""Two processes rebuilding record_meta at once must never expose a ready but empty table.

record_meta_ready() trusts the metadata generation row and the table's existence. A rebuild
that drops and recreates the table outside one transaction leaves a window in which another
reader sees "ready" while the table is still empty, and _hidden_ref_sources() then stops
withholding a private note path. The rebuild has to happen in one write transaction that
re-checks readiness after it holds the lock.
"""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_projections as projections
import beyin_v3_record_meta as rmeta
import beyin_v3_sync as sync_mod

PRIVATE = "plans/ozel-plan.md"
PUBLIC = "plans/acik-plan.md"

# The second builder. It reports when its first readiness check is done and pauses at the
# first row it would insert, so the parent can look at the database in exactly that window.
CHILD = textwrap.dedent(
    """
    import sqlite3, sys, time
    from pathlib import Path
    scripts, database, signals = sys.argv[1:4]
    sys.path.insert(0, scripts)
    import beyin_v3_record_meta as rmeta
    signals = Path(signals)
    original_ready = rmeta.record_meta_ready
    checks = []

    def ready(db):
        answer = original_ready(db)
        checks.append(answer)
        if len(checks) == 1:
            (signals / 'checked').write_text(str(answer))
        return answer

    original_row = rmeta._meta_row_from_record
    paused = []

    def row(record, payload=None):
        if not paused:
            paused.append(True)
            (signals / 'filling').write_text('1')
            deadline = time.monotonic() + 30
            while not (signals / 'observed').exists() and time.monotonic() < deadline:
                time.sleep(0.01)
        return original_row(record, payload=payload)

    rmeta.record_meta_ready = ready
    rmeta._meta_row_from_record = row
    db = sqlite3.connect(database, timeout=30)
    try:
        with db:
            rebuilt = rmeta.ensure_record_meta(db)
    finally:
        db.close()
    (signals / 'done').write_text('rebuilt' if rebuilt else 'skipped')
    """
)


def _wait_for(path, seconds, process=None):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists():
            return True
        if process is not None and process.poll() is not None and not path.exists():
            return path.exists()
        time.sleep(0.01)
    return path.exists()


class RecordMetaConcurrentRebuildTest(unittest.TestCase):
    def _vault(self, root):
        vault = root / "vault"
        state = root / "state"
        (vault / "plans").mkdir(parents=True)
        state.mkdir()
        (vault / PRIVATE).write_text("---\ntitle: Ozel\nvisibility: private\n---\nGizli plan\n", encoding="utf-8")
        (vault / PUBLIC).write_text("---\ntitle: Acik\nvisibility: internal\n---\nAcik plan\n", encoding="utf-8")
        for number in range(40):
            (vault / f"not-{number:02d}.md").write_text(
                f"---\ntitle: Not {number}\nvisibility: internal\n---\nGovde {number}\n", encoding="utf-8")
        engine = sync_mod.SyncEngine(vault, state)
        self.assertEqual(engine.sync()["status"], "succeeded")
        return vault, engine.store.database

    def _observe(self, database, vault):
        db = sqlite3.connect(database, timeout=30)
        try:
            ready = rmeta.record_meta_ready(db)
            meta_rows = db.execute("SELECT COUNT(*) FROM record_meta").fetchone()[0] if ready else None
            records = db.execute("SELECT COUNT(*) FROM records").fetchone()[0]
            hidden = projections._hidden_ref_sources(db, [PRIVATE, PUBLIC], vault)
        finally:
            db.close()
        return ready, meta_rows, records, hidden

    def test_concurrent_rebuild_never_exposes_ready_empty_table(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, database = self._vault(root)
            signals = root / "signals"
            signals.mkdir()
            first = sqlite3.connect(database, timeout=30)
            child = None
            try:
                first.execute("DELETE FROM metadata WHERE key='record_meta_gen'")
                first.commit()
                # The first builder holds the write lock and rebuilds inside its own transaction.
                first.execute("BEGIN IMMEDIATE")
                self.assertTrue(rmeta.ensure_record_meta(first))
                child = subprocess.Popen(
                    [sys.executable, "-c", CHILD, str(SCRIPTS), str(database), str(signals)],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                )
                self.assertTrue(_wait_for(signals / "checked", 60, child), "second builder never checked readiness")
                self.assertEqual((signals / "checked").read_text(), "False")
                # Let the second builder reach its write, then publish the first rebuild.
                time.sleep(0.3)
                first.commit()
            finally:
                first.close()
            observed = []
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if (signals / "filling").exists():
                    observed.append(self._observe(database, vault))
                    (signals / "observed").write_text("1")
                    break
                if (signals / "done").exists():
                    break
                time.sleep(0.01)
            output, _ = child.communicate(timeout=60)
            self.assertEqual(child.returncode, 0, output.decode("utf-8", "replace"))
            observed.append(self._observe(database, vault))
            for ready, meta_rows, records, hidden in observed:
                self.assertIn(PRIVATE, hidden, "private note path leaked while record_meta was rebuilt")
                self.assertNotIn(PUBLIC, hidden)
                if ready:
                    self.assertEqual(meta_rows, records, "record_meta reported ready while incomplete")
            # Under the lock the second builder sees the first one's finished table and stops.
            self.assertEqual((signals / "done").read_text(), "skipped")

    def test_rebuild_inside_caller_transaction_does_not_commit(self):
        with tempfile.TemporaryDirectory() as td:
            vault, database = self._vault(Path(td))
            db = sqlite3.connect(database, timeout=30)
            try:
                db.execute("DELETE FROM metadata WHERE key='record_meta_gen'")
                db.commit()
                db.execute("BEGIN IMMEDIATE")
                self.assertTrue(rmeta.ensure_record_meta(db))
                self.assertTrue(db.in_transaction, "ensure_record_meta must not commit the caller's transaction")
                db.rollback()
                self.assertFalse(rmeta.record_meta_ready(db))
            finally:
                db.close()

    def test_failed_rebuild_rolls_back_its_own_transaction(self):
        with tempfile.TemporaryDirectory() as td:
            vault, database = self._vault(Path(td))
            db = sqlite3.connect(database, timeout=30)
            try:
                before = db.execute("SELECT COUNT(*) FROM record_meta").fetchone()[0]
                db.execute("DELETE FROM metadata WHERE key='record_meta_gen'")
                db.commit()
                original = rmeta._meta_row_from_record

                def broken(record, payload=None):
                    raise RuntimeError("boom")

                rmeta._meta_row_from_record = broken
                try:
                    with self.assertRaises(RuntimeError):
                        rmeta.ensure_record_meta(db)
                finally:
                    rmeta._meta_row_from_record = original
                self.assertFalse(db.in_transaction)
                # The old table survives untouched; nothing half-built was committed.
                self.assertEqual(db.execute("SELECT COUNT(*) FROM record_meta").fetchone()[0], before)
                self.assertFalse(rmeta.record_meta_ready(db))
                self.assertIn(PRIVATE, projections._hidden_ref_sources(db, [PRIVATE], vault))
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
