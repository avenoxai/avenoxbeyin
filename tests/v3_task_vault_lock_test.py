"""Regression tests for vault-wide write locking on task mutations and recovery."""

from pathlib import Path
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template" / ".claude" / "scripts"))

from beyin_v3_notes import NoteConflict, vault_locked  # noqa: E402
from beyin_v3_sync import SyncEngine, _hash, _json, atomic  # noqa: E402


class TaskVaultLockTests(unittest.TestCase):
    def _make_engine(self, root: Path):
        vault = root / "vault"
        state = root / "state"
        vault.mkdir(parents=True, exist_ok=True)
        state.mkdir(parents=True, exist_ok=True)
        engine = SyncEngine(vault, state)
        engine.sync()
        return vault, state, engine

    def _hold_vault_lock(self, vault: Path):
        entered = threading.Event()
        release = threading.Event()

        def holder():
            with vault_locked(vault, timeout=5):
                entered.set()
                release.wait(timeout=10)

        thread = threading.Thread(target=holder, daemon=True)
        thread.start()
        self.assertTrue(entered.wait(timeout=5), "holder failed to acquire vault_locked")
        return release, thread

    def test_update_task_waits_for_vault_lock(self):
        with tempfile.TemporaryDirectory() as td:
            vault, state, engine = self._make_engine(Path(td))
            engine.task_create("tasks/t1.md", "initial body", {
                "id": "task-1", "owner": "tester", "status": "inbox", "title": "T1",
            })

            release, holder = self._hold_vault_lock(vault)
            done = threading.Event()
            outcome = {}

            def worker():
                try:
                    other = SyncEngine(vault, state)
                    outcome["result"] = other.update_task("task-1", 1, {"status": "done"})
                except BaseException as exc:  # pragma: no cover - surfaced by assertion
                    outcome["error"] = exc
                finally:
                    done.set()

            worker_thread = threading.Thread(target=worker, daemon=True)
            worker_thread.start()
            try:
                # Must block while another writer holds vault_locked.
                self.assertFalse(done.wait(timeout=0.5), f"update_task bypassed vault_locked: {outcome}")
            finally:
                release.set()
                holder.join(timeout=5)
                worker_thread.join(timeout=20)

            self.assertNotIn("error", outcome)
            self.assertEqual(outcome["result"]["revision"], 2)
            self.assertEqual(outcome["result"]["status"], "done")

    def test_task_create_waits_for_vault_lock(self):
        with tempfile.TemporaryDirectory() as td:
            vault, state, _ = self._make_engine(Path(td))
            release, holder = self._hold_vault_lock(vault)
            done = threading.Event()
            outcome = {}

            def worker():
                try:
                    other = SyncEngine(vault, state)
                    outcome["result"] = other.task_create("tasks/t2.md", "new body", {
                        "id": "task-2", "owner": "tester", "status": "inbox", "title": "T2",
                    })
                except BaseException as exc:  # pragma: no cover - surfaced by assertion
                    outcome["error"] = exc
                finally:
                    done.set()

            worker_thread = threading.Thread(target=worker, daemon=True)
            worker_thread.start()
            try:
                self.assertFalse(done.wait(timeout=0.5), f"task_create bypassed vault_locked: {outcome}")
            finally:
                release.set()
                holder.join(timeout=5)
                worker_thread.join(timeout=20)

            self.assertNotIn("error", outcome)
            self.assertEqual(outcome["result"]["id"], "task-2")
            self.assertTrue((vault / "tasks" / "t2.md").is_file())

    def test_recover_defers_task_journal_while_vault_lock_is_held(self):
        with tempfile.TemporaryDirectory() as td:
            vault, state, engine = self._make_engine(Path(td))
            target = vault / "tasks" / "t3.md"
            intent_content = (
                '---\n{"id": "task-3", "kind": "task", "owner": "tester", '
                '"revision": 1, "status": "inbox"}\n---\nbody\n'
            )
            entry = engine.journal / (_hash("tasks/t3.md") + ".json")
            atomic(entry, _json({
                "source": "tasks/t3.md",
                "old_hash": None,
                "content": intent_content,
                "kind": "task",
            }))

            release, holder = self._hold_vault_lock(vault)
            try:
                SyncEngine(vault, state).sync()
                self.assertFalse(target.exists(), "task journal replayed while vault_locked was held")
                self.assertTrue(entry.exists(), "deferred task journal must remain pending")
            finally:
                release.set()
                holder.join(timeout=5)

            SyncEngine(vault, state).sync()
            self.assertTrue(target.is_file(), "task journal should replay once vault_locked is released")
            self.assertFalse(entry.exists(), "replayed task journal should be cleaned up")

    def test_task_create_and_update_succeed_when_lock_is_free(self):
        with tempfile.TemporaryDirectory() as td:
            vault, state, engine = self._make_engine(Path(td))
            created = engine.task_create("tasks/t4.md", "body", {
                "id": "task-4", "owner": "tester", "status": "inbox", "title": "T4",
            })
            updated = engine.update_task("task-4", created["revision"], {"status": "active"})
            self.assertEqual(updated["revision"], 2)
            self.assertEqual(updated["status"], "active")
            self.assertTrue((vault / "tasks" / "t4.md").is_file())


if __name__ == "__main__":
    unittest.main()
