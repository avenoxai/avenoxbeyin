from concurrent.futures import ThreadPoolExecutor
import errno
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as v3
import beyin_v3_projections as projections
import beyin_v3_record_meta as rmeta
import beyin_v3_sync as sync_mod


class FastSyncAndRecordMetaTest(unittest.TestCase):
    def test_triggers_and_record_meta_preserve_begin_immediate_transaction(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            (vault / "a.md").write_text("---\ntitle: A\nvisibility: internal\n---\nHello A\n", encoding="utf-8")
            eng = sync_mod.SyncEngine(vault, state)
            eng.sync()
            with eng.store._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                self.assertTrue(db.in_transaction)
                rmeta.ensure_records_triggers(db)
                self.assertTrue(db.in_transaction, "ensure_records_triggers must never implicitly COMMIT")
                # Force rebuild of record_meta inside the active transaction
                db.execute("DELETE FROM metadata WHERE key='record_meta_gen'")
                rmeta.ensure_record_meta(db)
                self.assertTrue(db.in_transaction, "ensure_record_meta must never implicitly COMMIT")
                db.rollback()

    def test_non_surrogate_cloud_reparse_tag_not_treated_as_symlink(self):
        # OneDrive Files-On-Demand cloud placeholder tag (0x9000101A -> bit 29 = 0, not a name surrogate)
        cloud_dir = SimpleNamespace(
            st_mode=stat.S_IFDIR | 0o755,
            st_reparse_tag=0x9000101A,
            st_file_attributes=0x400,
        )
        self.assertFalse(rmeta.is_name_surrogate_stat(cloud_dir))
        self.assertTrue(rmeta.has_any_reparse_attr(cloud_dir))

        # Windows symlink / junction (bit 29 = 1 -> name surrogate)
        win_symlink = SimpleNamespace(
            st_mode=stat.S_IFDIR | 0o755,
            st_reparse_tag=0xA000000C,
            st_file_attributes=0x400,
        )
        win_junction = SimpleNamespace(
            st_mode=stat.S_IFDIR | 0o755,
            st_reparse_tag=0xA0000003,
            st_file_attributes=0x400,
        )
        self.assertTrue(rmeta.is_name_surrogate_stat(win_symlink))
        self.assertTrue(rmeta.is_name_surrogate_stat(win_junction))

    def test_random_records_gen_bound_to_index_id(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            (vault / "a.md").write_text("---\ntitle: A\nvisibility: internal\n---\nBody 1\n", encoding="utf-8")
            eng = sync_mod.SyncEngine(vault, state)
            eng.sync()
            with eng.store._connect() as db:
                ig1 = rmeta.get_index_gen(db)
                g1 = rmeta.get_records_gen(db)
            self.assertIn(":", ig1)
            self.assertEqual(len(g1), 16)  # 8-byte random hex token

            (vault / "b.md").write_text("---\ntitle: B\nvisibility: internal\n---\nBody 2\n", encoding="utf-8")
            eng.sync()
            with eng.store._connect() as db:
                ig2 = rmeta.get_index_gen(db)
            self.assertNotEqual(ig1, ig2)

    def test_hidden_ref_sources_distinguishes_rejected_from_untrusted(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            (vault / "rejected_inf.md").write_text(
                "---\ntitle: Rejected Inf\nkind: inference\nvalidity: rejected\nrejected_reason: outdated\nrejected_at: 2026-12-06\nvisibility: internal\n---\nNope\n",
                encoding="utf-8",
            )
            (vault / "private_note.md").write_text(
                "---\ntitle: Private\nvisibility: private\n---\nSecret\n",
                encoding="utf-8",
            )
            eng = sync_mod.SyncEngine(vault, state)
            eng.sync()
            with eng.store._connect() as db:
                self.assertTrue(rmeta.record_meta_ready(db))
                hidden = projections._hidden_ref_sources(db, ["rejected_inf.md", "private_note.md"], vault)
            self.assertNotIn("rejected_inf.md", hidden)
            self.assertIn("private_note.md", hidden)

    def test_fast_unchanged_scan_and_inplace_edit_rename_delete(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            note = vault / "alpha.md"
            note.write_text("---\ntitle: Alpha\nvisibility: internal\n---\nUnique alphaone token.\n", encoding="utf-8")
            eng = sync_mod.SyncEngine(vault, state)
            r1 = eng.sync()
            self.assertEqual(r1["indexed"], 1)
            time.sleep(2.15)
            r2 = eng.sync()
            self.assertEqual(r2["indexed"], 1)

            # Fast unchanged scan should now activate
            with eng.store._connect() as db:
                cur_igen = rmeta.get_index_gen(db)
                self.assertEqual(eng._fast_unchanged_scan(db, cur_igen, set()), 1)

            # In-place r+ edit preserves parent directory mtime!
            dm_before = vault.stat().st_mtime_ns
            with open(note, "r+", encoding="utf-8") as fh:
                fh.seek(0)
                fh.write("---\ntitle: Alpha\nvisibility: internal\n---\nUnique alphatwo token.\n")
                fh.truncate()
            dm_after = vault.stat().st_mtime_ns
            self.assertEqual(dm_before, dm_after)

            # Read-only store must report stale_count=1 BEFORE sync
            ro = v3.MemoryStore(state, vault, read_only=True)
            ctx_stale = ro.context_for("claude", "alphaone", explicit=True)
            self.assertGreaterEqual(ctx_stale["stale_count"], 1)
            self.assertEqual(ctx_stale["records"], [])

            # Sync detects in-place edit immediately
            r3 = eng.sync()
            self.assertEqual(r3["status"], "succeeded")
            ctx_new = ro.context_for("claude", "alphatwo", explicit=True)
            self.assertEqual([r["source"] for r in ctx_new["records"]], ["alpha.md"])

            # Rename
            renamed = vault / "beta.md"
            note.rename(renamed)
            eng.sync()
            ctx_ren = ro.context_for("claude", "alphatwo", explicit=True)
            self.assertEqual([r["source"] for r in ctx_ren["records"]], ["beta.md"])

            # Delete
            renamed.unlink()
            r_del = eng.sync()
            self.assertEqual(r_del["deleted"], 1)
            ctx_del = ro.context_for("claude", "alphatwo", explicit=True)
            self.assertEqual(ctx_del["records"], [])

    def test_nested_git_directory_skipped_in_fast_scan(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            (vault / "ok.md").write_text("---\ntitle: OK\nvisibility: internal\n---\nGood note.\n", encoding="utf-8")
            nested = vault / "subrepo"
            (nested / ".git").mkdir(parents=True)
            (nested / "ignored.md").write_text("---\ntitle: Ignored\nvisibility: internal\n---\nNested repo.\n", encoding="utf-8")
            eng = sync_mod.SyncEngine(vault, state)
            self.assertEqual(eng.sync()["indexed"], 1)
            time.sleep(2.15)
            self.assertEqual(eng.sync()["indexed"], 1)
            with eng.store._connect() as db:
                self.assertEqual(eng._fast_unchanged_scan(db, rmeta.get_index_gen(db), set()), 1)

    def test_concurrent_syncs_do_not_corrupt_or_lock_fail(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            for i in range(10):
                (vault / f"n{i}.md").write_text(f"---\ntitle: N{i}\nvisibility: internal\n---\nText {i}\n", encoding="utf-8")
            sync_mod.SyncEngine(vault, state).sync()

            def worker(idx):
                (vault / f"c{idx}.md").write_text(f"---\ntitle: C{idx}\nvisibility: internal\n---\nConc {idx}\n", encoding="utf-8")
                res = sync_mod.SyncEngine(vault, state).sync()
                return res["status"]

            with ThreadPoolExecutor(max_workers=4) as pool:
                statuses = list(pool.map(worker, range(8)))
            self.assertTrue(all(s == "succeeded" for s in statuses), statuses)
            final = sync_mod.SyncEngine(vault, state).sync()
            self.assertEqual(final["indexed"], 18)

    def test_fast_freshness_rejects_nested_git_added_after_sync(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            (vault / "proj").mkdir(parents=True)
            state.mkdir()
            for i in range(24):
                (vault / f"note_{i:02d}.md").write_text(
                    f"---\ntitle: Note {i}\nvisibility: internal\n---\nRegular note {i}\n",
                    encoding="utf-8",
                )
            (vault / "proj" / "secret.md").write_text(
                "---\ntitle: Proj Secret\nvisibility: internal\n---\nNested checkout canary.\n",
                encoding="utf-8",
            )
            eng = sync_mod.SyncEngine(vault, state)
            eng.sync()
            time.sleep(2.15)
            eng.sync()

            # Add .git inside proj/ WITHOUT running sync; file stat itself is unchanged.
            (vault / "proj" / ".git").mkdir()
            ro = v3.MemoryStore(state, vault, read_only=True)
            eligible, stale_count = ro._eligible("internal", None)
            sources = {r["source"] for r in eligible}
            self.assertNotIn("proj/secret.md", sources)
            self.assertEqual(stale_count, 1)

    def test_fast_freshness_drops_stale_record_when_note_becomes_private(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            for i in range(24):
                (vault / f"n_{i:02d}.md").write_text(
                    f"---\ntitle: N {i}\nvisibility: internal\n---\nBody {i}\n",
                    encoding="utf-8",
                )
            flip = vault / "flip.md"
            flip.write_text(
                "---\ntitle: Flip\nvisibility: internal\n---\nflamingo zebra publicstate\n",
                encoding="utf-8",
            )
            eng = sync_mod.SyncEngine(vault, state)
            eng.sync()
            time.sleep(2.15)
            eng.sync()

            # Reader loads records snapshot BEFORE flip.md becomes private and sync commits.
            ro = v3.MemoryStore(state, vault, read_only=True)
            old_records = ro._records()
            flip.write_text(
                "---\ntitle: Flip\nvisibility: private\n---\nflamingo zebra privatestate\n",
                encoding="utf-8",
            )
            eng.sync()
            time.sleep(2.15)
            eng.sync()

            # Passing the stale record snapshot to _eligible must detect the SHA mismatch and drop flip.md.
            eligible, stale_count = ro._eligible("internal", None, records=old_records)
            sources = {r["source"] for r in eligible}
            self.assertNotIn("flip.md", sources)
            self.assertEqual(stale_count, 1)

    @unittest.skipIf(os.name == "nt", "POSIX directory symlink test")
    def test_md_named_directory_symlink_produces_no_warning(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            (vault / "real").mkdir(parents=True)
            state.mkdir()
            (vault / "note.md").write_text("---\ntitle: Note\nvisibility: internal\n---\nHello\n", encoding="utf-8")
            (vault / "linkdir.md").symlink_to(vault / "real")
            eng = sync_mod.SyncEngine(vault, state)
            res = eng.sync()
            self.assertEqual(res["status"], "succeeded")
            self.assertEqual(res["warnings"], [])
            time.sleep(2.15)
            res2 = eng.sync()
            self.assertEqual(res2["status"], "succeeded")
            self.assertEqual(res2["warnings"], [])

    def test_fast_unchanged_scan_unreadable_dir_not_treated_as_deleted(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            vault = root / "vault"
            state = root / "state"
            (vault / "genel").mkdir(parents=True)
            (vault / "notlar").mkdir(parents=True)
            state.mkdir()
            (vault / "genel" / "genel.md").write_text(
                "---\ntitle: Genel\nvisibility: internal\n---\nGeneral note.\n", encoding="utf-8"
            )
            (vault / "notlar" / "gizli.md").write_text(
                "---\ntitle: Gizli\nvisibility: private\n---\nPrivate note.\n", encoding="utf-8"
            )
            eng = sync_mod.SyncEngine(vault, state)
            self.assertEqual(eng.sync()["indexed"], 2)
            time.sleep(2.15)
            self.assertEqual(eng.sync()["indexed"], 2)

            with eng.store._connect() as db:
                cur_igen = rmeta.get_index_gen(db)
                self.assertEqual(eng._fast_unchanged_scan(db, cur_igen, set()), 2)

            closed = vault / "notlar"
            real_scandir = os.scandir

            def refusing_scandir(path="."):
                if Path(path).resolve() == closed:
                    raise PermissionError(errno.EACCES, "Permission denied", str(closed))
                return real_scandir(path)

            with mock.patch.object(sync_mod.os, "scandir", refusing_scandir):
                with eng.store._connect() as db:
                    self.assertIsNone(eng._fast_unchanged_scan(db, rmeta.get_index_gen(db), set()))
                for attempt in ("first", "second"):
                    res = eng.sync()
                    self.assertEqual(res["status"], "degraded", attempt)
                    warns = [w for w in res["warnings"] if w.get("source") == "notlar"]
                    self.assertEqual(len(warns), 1, (attempt, res["warnings"]))
                    self.assertIn("directory could not be read (PermissionError)", warns[0]["reason"], attempt)
                    with eng.store._connect() as db:
                        row = db.execute("SELECT value FROM metadata WHERE key='index_unreadable_sources'").fetchone()
                    self.assertEqual(json.loads(row[0]) if row else [], ["notlar/gizli.md"], attempt)

            recovered = eng.sync()
            self.assertEqual(recovered["status"], "succeeded")
            self.assertEqual(recovered["indexed"], 2)
            with eng.store._connect() as db:
                row = db.execute("SELECT value FROM metadata WHERE key='index_unreadable_sources'").fetchone()
            self.assertIsNone(row)

            # On POSIX (non-root), verify the real chmod(0) path after fast-path settlement too.
            time.sleep(2.15)
            self.assertEqual(eng.sync()["indexed"], 2)
            closed.chmod(0)
            try:
                os.listdir(closed)
                can_close = False
            except PermissionError:
                can_close = True
            finally:
                closed.chmod(0o700)
            if can_close:
                closed.chmod(0)
                try:
                    res = eng.sync()
                finally:
                    closed.chmod(0o700)
                self.assertEqual(res["status"], "degraded")
                self.assertTrue(any(w.get("source") == "notlar" for w in res["warnings"]))
                with eng.store._connect() as db:
                    row = db.execute("SELECT value FROM metadata WHERE key='index_unreadable_sources'").fetchone()
                self.assertEqual(json.loads(row[0]) if row else [], ["notlar/gizli.md"])
                self.assertEqual(eng.sync()["status"], "succeeded")


class SignatureSchemaSharedTest(unittest.TestCase):
    def test_record_meta_epoch_matches_the_sync_engine(self):
        # beyin_v3_record_meta spells SIGNATURE_SCHEMA itself to avoid importing the sync engine;
        # if the two drift, the fast freshness path silently and permanently stops engaging.
        self.assertEqual(rmeta._signature_epoch_no_import(), sync_mod._signature_epoch())
        self.assertTrue(rmeta._signature_epoch_no_import().startswith(sync_mod.SIGNATURE_SCHEMA + "|"))


if __name__ == "__main__":
    unittest.main()
