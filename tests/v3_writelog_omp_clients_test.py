"""undo_plan() and turn_write_count() must honor log_clients() for OMP sessions (#1736)."""
from pathlib import Path
import hashlib
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

from beyin_v3 import MemoryStore
from beyin_v3_sync import SyncEngine
import beyin_v3_writelog as writelog


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class WritelogOmpClientsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="beyin-wl-omp-")).resolve()
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self.addCleanup(shutil.rmtree, self.tmp, True)

        self.store = MemoryStore(self.state, self.vault)
        self.engine = SyncEngine(self.vault, self.state)

        self.note_rel = "notes/example.md"
        note_path = self.vault / self.note_rel
        note_path.parent.mkdir(parents=True, exist_ok=True)
        self.v1 = "---\nid: note-omp-1\ntitle: Example\nvisibility: internal\n---\nfirst body\n"
        self.v2 = "---\nid: note-omp-1\ntitle: Example\nvisibility: internal\n---\nsecond body\n"
        note_path.write_text(self.v1, encoding="utf-8", newline="\n")
        self.engine.sync()
        note_path.write_text(self.v2, encoding="utf-8", newline="\n")
        self.engine.sync()

        self.sha1 = _sha256(self.v1)
        self.sha2 = _sha256(self.v2)
        self.session_raw = "omp-session-001"
        self.session_key = writelog.session_key(self.session_raw)
        self.source_key = writelog.source_key(self.note_rel)

        # Ensure write_log schema exists with both pi (CLI) and omp (editor) rows.
        now = time.time()
        self.t0 = now - 30
        self.t1 = now - 10
        with writelog.connect_log(self.store, write=True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS write_log("
                "operation TEXT, ordinal INTEGER, session TEXT, harness TEXT, at REAL, kind TEXT, "
                "source TEXT, before_sha256 TEXT, after_sha256 TEXT, PRIMARY KEY(operation, ordinal))"
            )
            db.execute(
                "INSERT INTO write_log VALUES ('op1', 0, ?, 'pi', ?, 'cli', ?, ?, ?)",
                (self.session_key, self.t1, self.source_key, self.sha1, self.sha2),
            )

    def test_undo_plan_finds_pi_logged_cli_write_for_omp_client(self):
        plan = writelog.undo_plan(self.store, self.vault, self.session_key, client="omp")
        self.assertEqual(plan["log"], "present")
        sources = [row["source"] for row in plan["notes"]]
        self.assertEqual(sources, [self.note_rel])
        self.assertEqual(plan["notes"][0]["target_sha256"], self.sha1)

    def test_undo_plan_without_client_does_not_conflict_on_omp_and_pi_rows(self):
        with writelog.connect_log(self.store, write=True) as db:
            db.execute(
                "INSERT INTO write_log VALUES ('op0', 0, ?, 'omp', ?, 'editor', ?, ?, ?)",
                (self.session_key, self.t0, self.source_key, self.sha1, self.sha1),
            )
        plan = writelog.undo_plan(self.store, self.vault, self.session_key, client=None)
        self.assertEqual(plan["client"], "omp")
        self.assertEqual([row["source"] for row in plan["notes"]], [self.note_rel])
        self.assertEqual(plan["notes"][0]["target_sha256"], self.sha1)

    def test_turn_write_count_includes_pi_logged_cli_write_for_omp(self):
        payload = {"session_id": self.session_raw, "cwd": str(self.vault)}
        # Open turn before the logged CLI write.
        self.assertEqual(
            writelog.turn_write_count(self.vault, self.state, "omp", "UserPromptSubmit", payload, "d1", ()),
            0,
        )
        # Move the pi-logged CLI write timestamp into the open turn window.
        with writelog.connect_log(self.store, write=True) as db:
            db.execute("UPDATE write_log SET at=?", (time.time(),))
        count = writelog.turn_write_count(self.vault, self.state, "omp", "Stop", payload, "d2", ())
        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
