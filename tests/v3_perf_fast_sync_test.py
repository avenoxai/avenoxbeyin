from concurrent.futures import ThreadPoolExecutor
import contextlib
import errno
import hashlib
import json
import os
from pathlib import Path
import random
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


def signature_checks():
    """Count the settled signatures verify_records_freshness compares instead of hashing.

    stat_signature is only reached once a source has a settled signature row, the same id and
    the same record_meta hash, so a non-zero count means the fast freshness path answered.
    Where signatures cannot prove the bytes (Windows) the count must stay zero.
    """
    return mock.patch.object(rmeta, "stat_signature", wraps=rmeta.stat_signature)


class FastSyncAndRecordMetaTest(unittest.TestCase):
    def assertFreshnessPath(self, checks, unchanged):
        if rmeta.SIGNATURE_PROVES_CONTENT:
            self.assertGreaterEqual(checks.call_count, unchanged, "the fast freshness path did not answer")
        else:
            self.assertEqual(checks.call_count, 0, "signatures must not stand in for SHA-256 here")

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
            with signature_checks() as checks:
                eligible, stale_count = ro._eligible("internal", None)
            self.assertFreshnessPath(checks, 24)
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
            with signature_checks() as checks:
                eligible, stale_count = ro._eligible("internal", None, records=old_records)
            self.assertFreshnessPath(checks, 24)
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


class SeededRandomParityTest(unittest.TestCase):
    """Fixed-seed random edits: the fast paths must give the answer of the exact paths.

    Each round applies random edits (same-size in-place edits, growing edits, atomic replace,
    rename, delete, add, internal <-> private flips of the same size, touch, a same-size rewrite
    with its mtime set back) and then compares, with the fast paths shown to be in use:
    - before sync, _eligible on the fast freshness path against the SHA-256 path and against
      the bytes on disk;
    - after sync, the index against a fresh index built from scratch, including context_for;
    - on an unchanged vault, that _fast_unchanged_scan answered and changed nothing.
    The settle window is shortened so the test stays quick; the logic it guards is the same.
    """

    SEED = 20261210
    ROUNDS = 10
    NOTES = 40
    WINDOW_NS = 300_000_000
    QUERIES = ("kestrel", "orchard granite", "ledger", "violet harbor")
    WORDS = ("kestrel orchard granite ledger violet harbor amber copper meadow quartz falcon "
             "lantern summit willow cobalt saffron").split()

    def _body(self, rng, visibility, title):
        words = " ".join(rng.choice(self.WORDS) for _ in range(rng.randint(4, 12)))
        return f"---\ntitle: {title}\nvisibility: {visibility}\n---\n{words}\n"

    @staticmethod
    def _same_size(text, rng):
        head, _, body = text.rpartition("---\n")
        chars = list(body)
        positions = [i for i, c in enumerate(chars) if c.isalpha()]
        for i in rng.sample(positions, min(3, len(positions))):
            chars[i] = rng.choice("abcdefghijklmnopqrstuvwxyz")
        return head + "---\n" + "".join(chars)

    def _mutate(self, rng, vault, live, counter):
        op = rng.choice(("same_size", "grow", "replace", "rename", "delete", "add",
                         "flip", "touch", "restore_mtime"))
        if op == "restore_mtime" and not rmeta.SIGNATURE_PROVES_CONTENT:
            # Sync's signature cache (unchanged from main) cannot see this edit on Windows
            # either; SameSizeRewriteTest covers what readers deliver there.
            op = "same_size"
        if op == "add" or not live:
            counter[0] += 1
            name = f"yeni/n{counter[0]:03d}.md" if rng.random() < 0.5 else f"n{counter[0]:03d}.md"
            path = vault / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(self._body(rng, rng.choice(("internal", "public", "private")), name).encode())
            live.add(name)
            return op
        name = rng.choice(sorted(live))
        path = vault / name
        text = path.read_text(encoding="utf-8")
        if op in ("same_size", "restore_mtime"):
            before = os.stat(path)
            new = self._same_size(text, rng)
            with open(path, "r+", encoding="utf-8", newline="") as handle:
                handle.write(new)
            if op == "restore_mtime":
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        elif op == "grow":
            path.write_bytes((text + rng.choice(self.WORDS) + "\n").encode())
        elif op == "replace":
            temp = path.with_name(path.name + ".tmp")
            temp.write_bytes((text + "replaced\n").encode())
            os.replace(temp, path)
        elif op == "rename":
            target = name[:-3] + "r.md"
            path.rename(vault / target)
            live.discard(name)
            live.add(target)
        elif op == "delete":
            path.unlink()
            live.discard(name)
        elif op == "flip":
            if "visibility: internal\n" in text:
                new = text.replace("visibility: internal\n", "visibility: private \n", 1)
            elif "visibility: private \n" in text:
                new = text.replace("visibility: private \n", "visibility: internal\n", 1)
            else:
                new = text
            with open(path, "r+", encoding="utf-8", newline="") as handle:
                handle.write(new)
        elif op == "touch":
            os.utime(path)
        return op

    @staticmethod
    def _view(store):
        return {r["source"]: (r["source_sha256"], v3.effective_visibility(r), r.get("title"))
                for r in store._records()}

    @staticmethod
    @contextlib.contextmanager
    def _scan_spy(eng):
        """Collect what each _fast_unchanged_scan call returned (None means the full scan ran)."""
        answers, real = [], eng._fast_unchanged_scan

        def spy(*args, **kwargs):
            answers.append(real(*args, **kwargs))
            return answers[-1]

        with mock.patch.object(eng, "_fast_unchanged_scan", spy):
            yield answers

    def _eligible_both(self, store):
        with signature_checks() as checks:
            fast, fast_stale = store._eligible("internal", None)
        with mock.patch.object(v3.MemoryStore, "FAST_FRESHNESS_MIN_RECORDS", 10 ** 9):
            exact, exact_stale = store._eligible("internal", None)
        return ({r["id"] for r in fast}, fast_stale), ({r["id"] for r in exact}, exact_stale), checks.call_count

    def test_seeded_random_edits_fast_and_exact_paths_agree(self):
        rng = random.Random(self.SEED)
        with tempfile.TemporaryDirectory() as td, mock.patch.object(sync_mod, "RACY_WINDOW_NS", self.WINDOW_NS):
            root = Path(td)
            vault, state = root / "vault", root / "state"
            vault.mkdir()
            state.mkdir()
            live, counter = set(), [0]
            for i in range(self.NOTES):
                name = f"n{i:03d}.md"
                vis = "private" if i % 7 == 0 else "public" if i % 5 == 0 else "internal"
                (vault / name).write_bytes(self._body(rng, vis, name).encode())
                live.add(name)
            counter[0] = self.NOTES
            eng = sync_mod.SyncEngine(vault, state)
            pause = self.WINDOW_NS / 1e9 + 0.1
            ops_seen, fast_checks = set(), 0
            eng.sync()
            time.sleep(pause)
            eng.sync()
            for round_no in range(self.ROUNDS):
                ops = [self._mutate(rng, vault, live, counter) for _ in range(rng.randint(1, 4))]
                ops_seen.update(ops)
                where = f"round {round_no}: {ops}"

                ro = v3.MemoryStore(state, vault, read_only=True)
                fast, exact, checks = self._eligible_both(ro)
                self.assertEqual(fast, exact, where)
                fast_checks += checks
                # Only records whose bytes on disk still hash to the indexed value are delivered.
                for record in ro._records():
                    path = vault / record["source"]
                    try:
                        same = hashlib.sha256(path.read_bytes()).hexdigest() == record["source_sha256"]
                    except OSError:
                        same = False
                    if record["id"] in fast[0]:
                        self.assertTrue(same, (where, record["source"]))

                # Something changed on disk: the unchanged-vault shortcut must not answer.
                with self._scan_spy(eng) as answers:
                    self.assertEqual(eng.sync()["status"], "succeeded", where)
                self.assertTrue(answers and all(a is None for a in answers), (where, answers))
                time.sleep(pause)
                settled = eng.sync()
                # Nothing changed since: the shortcut must answer and keep every record.
                with self._scan_spy(eng) as answers:
                    unchanged = eng.sync()
                self.assertEqual(answers, [settled["indexed"]], where)
                self.assertEqual((unchanged["indexed"], unchanged["deleted"]), (settled["indexed"], 0), where)

                fresh_state = root / f"fresh-{round_no}"
                fresh_state.mkdir()
                fresh = sync_mod.SyncEngine(vault, fresh_state)
                fresh.sync()
                self.assertEqual(self._view(eng.store), self._view(fresh.store), where)
                fresh_ro = v3.MemoryStore(fresh_state, vault, read_only=True)
                for query in self.QUERIES:
                    mine = ro.context_for("claude", query, explicit=True)
                    theirs = fresh_ro.context_for("claude", query, explicit=True)
                    self.assertEqual([r["source"] for r in mine["records"]],
                                     [r["source"] for r in theirs["records"]], (where, query))
            self.assertGreaterEqual(len(ops_seen), 7, ops_seen)
            if rmeta.SIGNATURE_PROVES_CONTENT:
                self.assertGreater(fast_checks, 0, "the fast freshness path never answered")
            else:
                self.assertEqual(fast_checks, 0)


class SignatureSchemaSharedTest(unittest.TestCase):
    def test_record_meta_epoch_matches_the_sync_engine(self):
        # beyin_v3_record_meta spells SIGNATURE_SCHEMA itself to avoid importing the sync engine;
        # if the two drift, the fast freshness path silently and permanently stops engaging.
        self.assertEqual(rmeta._signature_epoch_no_import(), sync_mod._signature_epoch())
        self.assertTrue(rmeta._signature_epoch_no_import().startswith(sync_mod.SIGNATURE_SCHEMA + "|"))


class RecordMetaCodeEpochTest(unittest.TestCase):
    """Cached record_meta and supersedes judgments must invalidate when judging code changes."""

    def test_code_change_invalidates_record_meta_and_supersedes_before_sync(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / "vault", root / "state"
            vault.mkdir()
            state.mkdir()
            (vault / "kart.md").write_text(
                "---\ntitle: Kart\ntur: yakala\narac: web-clipper\n"
                "visibility: internal\nsupersedes: eski\n---\nUcuncu taraf metni\n",
                encoding="utf-8",
            )
            (vault / "eski.md").write_text(
                "---\ntitle: Eski\nvisibility: internal\n---\nEski not\n",
                encoding="utf-8",
            )
            for i in range(10):
                (vault / f"n{i:02d}.md").write_text(
                    f"---\ntitle: N{i}\nvisibility: internal\n---\nNot {i}\n",
                    encoding="utf-8",
                )

            real_stat = os.stat

            def old_code_stat(path, *args, **kwargs):
                st = real_stat(path, *args, **kwargs)
                if isinstance(path, (str, os.PathLike)) and os.fspath(path).endswith("beyin_v3.py"):
                    return SimpleNamespace(
                        st_mode=st.st_mode,
                        st_ino=st.st_ino,
                        st_dev=st.st_dev,
                        st_nlink=st.st_nlink,
                        st_uid=st.st_uid,
                        st_gid=st.st_gid,
                        st_size=st.st_size + 1,
                        st_atime=st.st_atime,
                        st_mtime=st.st_mtime - 1.0,
                        st_ctime=st.st_ctime,
                        st_atime_ns=st.st_atime_ns,
                        st_mtime_ns=st.st_mtime_ns - 1_000_000_000,
                        st_ctime_ns=st.st_ctime_ns,
                    )
                return st

            # Sync under simulated older code that did not classify Web Clipper cards as untrusted.
            with mock.patch.object(v3, "_web_clipper_card", return_value=False), \
                    mock.patch.object(os, "stat", side_effect=old_code_stat):
                eng = sync_mod.SyncEngine(vault, state)
                self.assertEqual(eng.sync()["status"], "succeeded")

            # New code reads the existing state before any sync runs.
            ro = v3.MemoryStore(state, vault, read_only=True)
            eski_id = next(r["id"] for r in ro._records() if r["source"] == "eski.md")
            with ro._connect() as db:
                payload = json.loads(
                    db.execute("SELECT payload FROM records WHERE payload LIKE '%kart.md%'").fetchone()[0]
                )
                self.assertNotIn("trust", payload)
                self.assertTrue(v3._untrusted(payload))
                self.assertEqual(
                    db.execute("SELECT untrusted FROM record_meta WHERE source='kart.md'").fetchone()[0],
                    0,
                )
                hidden = projections._hidden_ref_sources(db, ["kart.md", "eski.md"], vault)
                self.assertIn("kart.md", hidden)
                self.assertNotIn("eski.md", hidden)
                self.assertFalse(rmeta.record_meta_ready(db))
            self.assertNotIn(eski_id, ro._superseded_ids())

            # First sync under the new code rebuilds record_meta and refreshes the supersedes cache.
            self.assertEqual(sync_mod.SyncEngine(vault, state).sync()["status"], "succeeded")
            with ro._connect() as db:
                self.assertTrue(rmeta.record_meta_ready(db))
                self.assertEqual(
                    db.execute("SELECT untrusted FROM record_meta WHERE source='kart.md'").fetchone()[0],
                    1,
                )
                hidden = projections._hidden_ref_sources(db, ["kart.md", "eski.md"], vault)
                self.assertIn("kart.md", hidden)
                self.assertNotIn("eski.md", hidden)
            self.assertNotIn(eski_id, ro._superseded_ids())

    def test_legacy_unstamped_schema_is_not_trusted(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / "vault", root / "state"
            vault.mkdir()
            state.mkdir()
            (vault / "a.md").write_text("---\ntitle: A\nvisibility: internal\n---\nBody\n", encoding="utf-8")
            eng = sync_mod.SyncEngine(vault, state)
            self.assertEqual(eng.sync()["status"], "succeeded")
            with eng.store._connect() as db:
                db.execute("INSERT OR REPLACE INTO metadata VALUES ('record_meta_schema', 'record-meta/1')")
                db.execute("DELETE FROM metadata WHERE key='supersedes_cache_schema'")
                db.execute(
                    "INSERT OR REPLACE INTO metadata VALUES ('supersedes_cache_json', ?)",
                    (json.dumps({"retired": ["stale-id"], "dead": []}),),
                )
                db.commit()
                self.assertFalse(rmeta.record_meta_ready(db))
                retired, _ = rmeta.resolve_supersedes_cached(db, write=False)
                self.assertNotIn("stale-id", retired)


if __name__ == "__main__":
    unittest.main()
