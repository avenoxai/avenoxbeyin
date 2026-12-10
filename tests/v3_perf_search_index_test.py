from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as v3
import beyin_v3_passage as passage_mod
import beyin_v3_search_index as sidx
import beyin_v3_sync as sync_mod


class PersistentSearchIndexTest(unittest.TestCase):
    def setUp(self):
        self._prev_env = os.environ.get("BEYIN_SEARCH_INDEX")
        os.environ["BEYIN_SEARCH_INDEX"] = "1"

    def tearDown(self):
        if self._prev_env is None:
            os.environ.pop("BEYIN_SEARCH_INDEX", None)
        else:
            os.environ["BEYIN_SEARCH_INDEX"] = self._prev_env

    def _sync(self, vault: Path, state: Path):
        """Sync, then let the background maintenance step build the search index (no hook pays for it)."""
        result = sync_mod.SyncEngine(vault, state).sync()
        sidx.build_search_index(v3.MemoryStore(state, vault))
        return result

    def _make_sample_vault(self, vault: Path):
        (vault / "knowledge" / "concepts").mkdir(parents=True)
        (vault / "tasks").mkdir(parents=True)
        (vault / "daily").mkdir(parents=True)
        notes = {
            "knowledge/concepts/bulut.md": (
                "---\ntitle: Bulut Sunucu Kurulumu\naliases: [bulut-vps, linux-sunucu]\nvisibility: internal\n---\n\n"
                "# Bulut Yeniden Baslatma\n\nBulut sunucusu yeniden baslatma sonrasi systemd servislerini kontrol et.\n\n"
                "## Disk Alani\n\nKok diskinde en az yirmi bes gigabayt bos alan birak.\n"
            ),
            "knowledge/concepts/turkish.md": (
                "---\ntitle: İstanbul Ağ Ayarları\nvisibility: internal\n---\n\n"
                "# Yönlendirici ve Ağ\n\nİstanbul yönlendiricisi üzerinden güvenli tünel kurulur.\n"
            ),
            "knowledge/concepts/hyphen.md": (
                "---\ntitle: K-42 Karar Kaydı\nvisibility: internal\n---\n\n"
                "# K-42\n\nBu karar K-42 numaralı mimari değişikliği belgeler.\n"
            ),
            "tasks/deploy.md": (
                "---\ntitle: Deploy Kontrol\nkind: task\nstatus: open\ndue_at: 2026-12-01\nvisibility: internal\n---\n\n"
                "Bulut servis dağıtımını doğrula ve raporu yaz.\n"
            ),
            "tasks/done_task.md": (
                "---\ntitle: Eski Bulut Görevi\nkind: task\nstatus: done\nvisibility: internal\n---\n\n"
                "Bulut eski görev tamamlandı.\n"
            ),
            "daily/2026-12-06.md": (
                "---\ntitle: Günlük\nvisibility: internal\n---\n\nBulut bugün yeniden başlatıldı.\n"
            ),
            "knowledge/concepts/secret_private.md": (
                "---\ntitle: Özel Kişisel Not\nvisibility: private\n---\n\n"
                "Çok gizli parola kanaryası: ozelkanaryasifresi8821.\n"
            ),
            "knowledge/concepts/untrusted_note.md": (
                "---\ntitle: Güvenilmez Kaynak\ntrusted: false\nvisibility: internal\n---\n\n"
                "Güvenilmez kanarya metni: guvenilmezkanarya7734.\n"
            ),
        }
        for rel, content in notes.items():
            (vault / rel).write_text(content, encoding="utf-8")

    def test_differential_parity_doc_passage_and_loose_ranking(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            self._make_sample_vault(vault)
            self._sync(vault, state)

            queries = [
                "bulut yeniden baslatma",
                "istanbul yonlendirici",
                "K-42 karar",
                "bulutt servis",  # typo
                "bulut",
                "olmayanxyzkelime",
            ]
            for q in queries:
                os.environ["BEYIN_SEARCH_INDEX"] = "0"
                try:
                    st_base = v3.MemoryStore(state, vault)
                    base_doc = st_base.context_for("claude", q, explicit=True)
                    base_list = st_base.context_for("claude", q, explicit=True, list_mode=True)
                    base_also = st_base.context_for("claude", q, explicit=True, also="sunucu")
                    base_strict = st_base.context_for("claude", q, strict=True, budget_chars=1500)
                    base_lr = passage_mod.loose_ranking(st_base, q, limit=16)
                finally:
                    os.environ["BEYIN_SEARCH_INDEX"] = "1"

                st_fast = v3.MemoryStore(state, vault)
                fast_doc = st_fast.context_for("claude", q, explicit=True)
                fast_list = st_fast.context_for("claude", q, explicit=True, list_mode=True)
                fast_also = st_fast.context_for("claude", q, explicit=True, also="sunucu")
                fast_strict = st_fast.context_for("claude", q, strict=True, budget_chars=1500)
                # The comparison must exercise the SQLite path, not the JSON fallback twice.
                self.assertEqual(st_fast._passage_index[1], "fast_sqlite", f"fast path unused for {q!r}")
                fast_lr = passage_mod.loose_ranking(st_fast, q, limit=16)

                self.assertEqual(fast_doc, base_doc, f"doc mismatch for {q!r}")
                self.assertEqual(fast_list, base_list, f"list mismatch for {q!r}")
                self.assertEqual(fast_also, base_also, f"also mismatch for {q!r}")
                self.assertEqual(dict(fast_strict), dict(base_strict), f"strict mismatch for {q!r}")
                self.assertEqual(fast_lr, base_lr, f"loose_ranking mismatch for {q!r}")

    def test_private_and_untrusted_text_excluded_and_purged_with_mode_0600(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            self._make_sample_vault(vault)
            # Also create an initially public note that will later flip to private.
            flip_note = vault / "knowledge" / "concepts" / "flip_private.md"
            flip_note.write_text(
                "---\ntitle: Initially Public\nvisibility: internal\n---\n\n"
                "Sonradan ozel olacak kanarya: donusenkanarya4419.\n",
                encoding="utf-8",
            )
            self._sync(vault, state)
            store = v3.MemoryStore(state, vault)
            store.context_for("claude", "donusenkanarya4419", explicit=True)
            store.context_for("claude", "donusenkanarya4419 kanarya", strict=True)

            sidx_path = state / sidx.SEARCH_INDEX_NAME
            self.assertTrue(sidx_path.is_file())
            if os.name != "nt":
                mode = stat.S_IMODE(sidx_path.stat().st_mode)
                self.assertEqual(mode, 0o600)

            for fname in (sidx.SEARCH_INDEX_NAME, sidx.SEARCH_INDEX_NAME + "-wal"):
                fp = state / fname
                if fp.is_file():
                    raw = fp.read_bytes()
                    self.assertNotIn(b"ozelkanaryasifresi8821", raw)
                    self.assertNotIn(b"guvenilmezkanarya7734", raw)

            # Flip the initially-public note to private and sync: query must drop it AND
            # raw index + WAL bytes must purge the canary token.
            flip_note.write_text(
                "---\ntitle: Initially Public\nvisibility: private\n---\n\n"
                "Sonradan ozel olacak kanarya: donusenkanarya4419.\n",
                encoding="utf-8",
            )
            self._sync(vault, state)
            res_after = v3.MemoryStore(state, vault).context_for("claude", "donusenkanarya4419", explicit=True)
            self.assertEqual(res_after["records"], [])
            res_strict = v3.MemoryStore(state, vault).context_for("claude", "donusenkanarya4419 kanarya", strict=True)
            self.assertEqual(res_strict["records"], [])
            for fname in (sidx.SEARCH_INDEX_NAME, sidx.SEARCH_INDEX_NAME + "-wal"):
                fp = state / fname
                if fp.is_file():
                    raw = fp.read_bytes()
                    self.assertNotIn(b"donusenkanarya4419", raw, f"canary lingered in {fname}")

    def test_concurrent_writers_and_intensive_batches_zero_df_drift(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            self._make_sample_vault(vault)
            self._sync(vault, state)
            store = v3.MemoryStore(state, vault)
            store.context_for("claude", "bulut", explicit=True)
            store.context_for("claude", "bulut yeniden baslatma", strict=True)

            # Add 65 notes in one batch (> old 64 cliff)
            for i in range(65):
                (vault / "knowledge" / "concepts" / f"batch_{i:03d}.md").write_text(
                    f"---\ntitle: Batch Note {i}\nvisibility: internal\n---\n\nBatch token batchtok{i} and ortakkelime.\n",
                    encoding="utf-8",
                )
            self._sync(vault, state)

            # Concurrent writers & readers
            def writer(worker_id):
                for step in range(4):
                    (vault / "knowledge" / "concepts" / f"conc_{worker_id}_{step}.md").write_text(
                        f"---\ntitle: Conc {worker_id}-{step}\nvisibility: internal\n---\n\n"
                        f"Concurrent token conctok{worker_id}x{step} ortakkelime.\n",
                        encoding="utf-8",
                    )
                    sync_mod.SyncEngine(vault, state).sync()
                    st = v3.MemoryStore(state, vault)
                    res = st.context_for("claude", f"conctok{worker_id}x{step}", explicit=True)
                    assert any(r["source"] == f"knowledge/concepts/conc_{worker_id}_{step}.md" for r in res["records"])

            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(writer, (1, 2)))

            # Sync both sub-indices and snapshot totals + DF tables
            self._sync(vault, state)
            st = v3.MemoryStore(state, vault)
            st.context_for("claude", "ortakkelime", explicit=True)
            st.context_for("claude", "ortakkelime batchtok64", strict=True)

            def snap():
                db = sqlite3.connect(state / sidx.SEARCH_INDEX_NAME)
                try:
                    meta = dict(db.execute(
                        "SELECT key, value FROM idx_meta WHERE key IN "
                        "('p_passages_total','p_sources_total','d_docs_total','d_sum_len')"
                    ).fetchall())
                    pdf = dict(db.execute("SELECT token, block_df || ':' || source_df FROM p_df").fetchall())
                    ddf = dict(db.execute("SELECT token, df FROM d_df").fetchall())
                    return meta, pdf, ddf
                finally:
                    db.close()

            inc_meta, inc_pdf, inc_ddf = snap()
            for fn in (sidx.SEARCH_INDEX_NAME, sidx.SEARCH_INDEX_NAME + "-wal", sidx.SEARCH_INDEX_NAME + "-shm"):
                fp = state / fn
                if fp.exists():
                    fp.unlink()
            # A from-scratch rebuild (the background step) must equal the incrementally kept index.
            self.assertTrue(sidx.build_search_index(st))
            reb_meta, reb_pdf, reb_ddf = snap()

            self.assertEqual(inc_meta, reb_meta)
            self.assertEqual(inc_pdf, reb_pdf)
            self.assertEqual(inc_ddf, reb_ddf)

    def test_small_vault_stays_on_json_cache_until_threshold(self):
        os.environ.pop("BEYIN_SEARCH_INDEX", None)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            self._make_sample_vault(vault)
            self._sync(vault, state)
            st = v3.MemoryStore(state, vault)
            st.context_for("claude", "bulut yeniden baslatma", strict=True)
            self.assertFalse((state / sidx.SEARCH_INDEX_NAME).exists())
            self.assertTrue((state / passage_mod.CACHE_NAME).is_file())

    def test_long_paste_hyphenated_identifier_parity(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            # 10 notes: 1 has joined adr0007 + rare companion, 1 has joined adr0007 alone,
            # 4 have common joined foo100 so foo100 exceeds LONG_SHARE, plus filler notes.
            (vault / "adr_joined_only.md").write_text(
                "---\ntitle: ADR Joined Only\nvisibility: internal\n---\n\nDiscussing adr0007 migration plan.\n",
                encoding="utf-8",
            )
            (vault / "adr_joined_pair.md").write_text(
                "---\ntitle: ADR Joined Pair\nvisibility: internal\n---\n\nReviewing adr0007 and zephyrtoken rollout.\n",
                encoding="utf-8",
            )
            for i in range(4):
                (vault / f"common_foo_{i}.md").write_text(
                    f"---\ntitle: Common {i}\nvisibility: internal\n---\n\nRepeated foo100 boilerplate note {i}.\n",
                    encoding="utf-8",
                )
            (vault / "exact_foo.md").write_text(
                "---\ntitle: Exact Foo\nvisibility: internal\n---\n\nSpecific foo-100 incident details.\n",
                encoding="utf-8",
            )
            for i in range(5):
                (vault / f"filler_{i}.md").write_text(
                    f"---\ntitle: Filler {i}\nvisibility: internal\n---\n\nUnrelated background topic {i}.\n",
                    encoding="utf-8",
                )
            self._sync(vault, state)
            long_pad = " ".join(f"padword{i}" for i in range(60))
            queries = [
                f"{long_pad} adr-0007 zephyrtoken",
                f"{long_pad} adr-0007",
                f"{long_pad} foo-100",
                "adr adr-0007",
            ]
            for q in queries:
                os.environ["BEYIN_SEARCH_INDEX"] = "0"
                ref = v3.MemoryStore(state, vault).context_for("claude", q, strict=True)
                os.environ["BEYIN_SEARCH_INDEX"] = "1"
                fast = v3.MemoryStore(state, vault).context_for("claude", q, strict=True)
                self.assertEqual(
                    [r["source"] for r in fast["records"]],
                    [r["source"] for r in ref["records"]],
                    f"Mismatch for query: {q}",
                )

    def test_intervening_writer_between_commit_and_index_update_not_lost(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            self._make_sample_vault(vault)
            self._sync(vault, state)
            st = v3.MemoryStore(state, vault)
            st.context_for("claude", "bulut", explicit=True)
            st.context_for("claude", "bulut yeniden baslatma", strict=True)

            # Writer A modifies bulut.md; right after A's memory.sqlite3 commit (before A updates
            # search-index.sqlite3), writer B adds yeni.md and commits to memory.sqlite3.
            (vault / "knowledge" / "concepts" / "bulut.md").write_text(
                "---\ntitle: Bulut Sunucu Kurulumu\nvisibility: internal\n---\n\nGuncel bulut metni.\n",
                encoding="utf-8",
            )
            orig_sync_idx = sidx.sync_existing_search_index
            injected = {"done": False}

            def intercepted_sync_idx(store, mem_db, **kwargs):
                if not injected["done"]:
                    injected["done"] = True
                    (vault / "knowledge" / "concepts" / "yeni.md").write_text(
                        "---\ntitle: Yeni Not\nvisibility: internal\n---\n\nKaplumbaga yepyeni not icerigi.\n",
                        encoding="utf-8",
                    )
                    # Writer B commits to memory.sqlite3 without touching search-index yet.
                    with mock.patch.object(sidx, "sync_existing_search_index", lambda *a, **kw: None):
                        sync_mod.SyncEngine(vault, state).sync()
                return orig_sync_idx(store, mem_db, **kwargs)

            with mock.patch.object(sidx, "sync_existing_search_index", intercepted_sync_idx):
                sync_mod.SyncEngine(vault, state).sync()

            # Fast path must detect the generation gap and reconcile yeni.md (never permanently missing).
            fast_doc = v3.MemoryStore(state, vault).context_for("claude", "kaplumbaga yepyeni", explicit=True)
            self.assertEqual([r["source"] for r in fast_doc["records"]], ["knowledge/concepts/yeni.md"])
            fast_strict = v3.MemoryStore(state, vault).context_for("claude", "kaplumbaga yepyeni", strict=True)
            self.assertEqual([r["source"] for r in fast_strict["records"]], ["knowledge/concepts/yeni.md"])

    def test_content_key_detects_payload_change_with_same_sha_and_revision(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            self._make_sample_vault(vault)
            self._sync(vault, state)
            st = v3.MemoryStore(state, vault)
            st.context_for("claude", "bulut", explicit=True)
            st.context_for("claude", "bulut yeniden baslatma", strict=True)

            # Simulate a payload change (e.g. parser/masking update) keeping same source_sha256 & revision.
            import beyin_v3_record_meta as rmeta
            with st._connect() as db:
                row = db.execute("SELECT id, payload FROM records WHERE payload LIKE '%K-42%'").fetchone()
                self.assertIsNotNone(row)
                rid, raw = row
                rec = json.loads(raw)
                rec["text"] = "# K-42\n\nTamamen yenitoken9912 icerigi.\n"
                new_payload = v3._json(rec)
                db.execute("UPDATE records SET payload=? WHERE id=?", (new_payload, rid))
                # Rebuild record_meta so payload_sha256 reflects the updated payload
                db.execute("DELETE FROM metadata WHERE key='record_meta_gen'")
                rmeta.ensure_record_meta(db)
                db.commit()

            # Force reconciliation and verify new token matches while old token no longer matches
            fast_new = v3.MemoryStore(state, vault).context_for("claude", "yenitoken9912", explicit=True)
            self.assertEqual([r["source"] for r in fast_new["records"]], ["knowledge/concepts/hyphen.md"])
            fast_old = v3.MemoryStore(state, vault).context_for("claude", "mimari degisikligi", explicit=True)
            self.assertNotIn("knowledge/concepts/hyphen.md", [r["source"] for r in fast_old["records"]])

    def test_mid_build_generation_advance_rolls_back_without_stamping(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            self._make_sample_vault(vault)
            sync_mod.SyncEngine(vault, state).sync()  # no index yet: the call below is a first build
            st = v3.MemoryStore(state, vault)

            # Advance records_gen while sync_passage_index is mid-build: it must roll back and return False.
            orig_get_gen = sidx.get_index_gen
            calls = {"n": 0}

            def shifting_gen(db):
                calls["n"] += 1
                val = orig_get_gen(db)
                return val if calls["n"] == 1 else val + "-mutated"

            with st._connect() as mem_db:
                with mock.patch.object(sidx, "get_index_gen", shifting_gen):
                    ok, sdb, _ = sidx.sync_passage_index(st, mem_db, allow_write=True)
            self.assertFalse(ok)
            self.assertIsNone(sdb)

            # Verify p_records_gen was NOT stamped in search-index.sqlite3
            if (state / sidx.SEARCH_INDEX_NAME).is_file():
                conn = sqlite3.connect(state / sidx.SEARCH_INDEX_NAME)
                try:
                    row = conn.execute("SELECT value FROM idx_meta WHERE key='p_records_gen'").fetchone()
                except sqlite3.OperationalError:
                    row = None
                finally:
                    conn.close()
                self.assertIsNone(row)

    def test_index_mode_config_invalidation_and_disposable_rebuild(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            self._make_sample_vault(vault)
            self._sync(vault, state)
            st = v3.MemoryStore(state, vault)
            r1 = st.context_for("claude", "bulut yeniden baslatma", strict=True)
            self.assertTrue(any(r["source"] == "knowledge/concepts/bulut.md" for r in r1["records"]))

            # Excluding knowledge/concepts/ via retrieval.json must invalidate the passage pool.
            (state / "retrieval.json").write_text(
                json.dumps({"strict_exclude": ["knowledge/concepts/"]}), encoding="utf-8"
            )
            r2 = v3.MemoryStore(state, vault).context_for("claude", "bulut yeniden baslatma", strict=True)
            self.assertFalse(any(r["source"] == "knowledge/concepts/bulut.md" for r in r2["records"]))

            # Deleting search-index.sqlite3: queries keep answering from passages.json without
            # rebuilding in the foreground; the background build restores the index.
            (state / "retrieval.json").unlink()
            for fn in (sidx.SEARCH_INDEX_NAME, sidx.SEARCH_INDEX_NAME + "-wal", sidx.SEARCH_INDEX_NAME + "-shm"):
                (state / fn).unlink(missing_ok=True)
            r3 = v3.MemoryStore(state, vault).context_for("claude", "bulut yeniden baslatma", strict=True)
            self.assertTrue(any(r["source"] == "knowledge/concepts/bulut.md" for r in r3["records"]))
            self.assertFalse((state / sidx.SEARCH_INDEX_NAME).exists())
            self.assertTrue(sidx.build_search_index(v3.MemoryStore(state, vault)))
            st4 = v3.MemoryStore(state, vault)
            r4 = st4.context_for("claude", "bulut yeniden baslatma", strict=True)
            self.assertEqual(st4._passage_index[1], "fast_sqlite")
            self.assertEqual(dict(r4), dict(r3))

    def test_only_the_maintenance_worker_builds_the_index(self):
        import beyin_v3_hook as hook
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            self._make_sample_vault(vault)
            hook.drain_queue(vault, state)  # the worker a prompt hook waits for
            self.assertFalse((state / sidx.SEARCH_INDEX_NAME).exists())
            hook.drain_queue(vault, state, maintenance=True)  # Stop / PostToolUse: nobody waits
            self.assertTrue(sidx.passage_index_ready(v3.MemoryStore(state, vault, read_only=True)))

    def test_first_build_never_runs_on_a_read_only_turn_and_answers_like_main(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            self._make_sample_vault(vault)
            sync_mod.SyncEngine(vault, state).sync()  # no maintenance step yet: no index
            q = "bulut yeniden baslatma"
            os.environ["BEYIN_SEARCH_INDEX"] = "0"
            try:
                ref = v3.MemoryStore(state, vault, read_only=True).context_for("claude", q, strict=True)
            finally:
                os.environ["BEYIN_SEARCH_INDEX"] = "1"
            turn = v3.MemoryStore(state, vault, read_only=True)
            first = turn.context_for("claude", q, strict=True)
            self.assertEqual(dict(first), dict(ref))
            self.assertFalse(sidx.passage_index_ready(turn))
            self.assertFalse((state / sidx.SEARCH_INDEX_NAME).exists())
            self.assertFalse(sidx.build_search_index(turn))  # a read-only store never builds
            self.assertTrue(sidx.build_search_index(v3.MemoryStore(state, vault)))
            after = v3.MemoryStore(state, vault, read_only=True)
            self.assertEqual(dict(after.context_for("claude", q, strict=True)), dict(ref))
            self.assertEqual(after._passage_index[1], "fast_sqlite")

    def test_upstream_search_benchmark_fixture_differential_parity(self):
        fixture_path = ROOT / "tests" / "fixtures" / "v3" / "search_benchmark.json"
        if not fixture_path.is_file():
            self.skipTest("search_benchmark.json fixture not present")
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            store = v3.MemoryStore(state, vault)
            for rec in fixture.get("records", []):
                p = vault / rec["source"]
                p.parent.mkdir(parents=True, exist_ok=True)
                raw = rec["text"].encode("utf-8")
                p.write_bytes(raw)
                store.ingest({
                    "id": rec["id"],
                    "title": rec.get("title", ""),
                    "aliases": rec.get("aliases", []),
                    "kind": rec.get("kind", "note"),
                    "visibility": rec.get("visibility", "internal"),
                    "text": rec["text"],
                    "facts": rec.get("facts", {}),
                    "source": rec["source"],
                    "source_sha256": hashlib.sha256(raw).hexdigest(),
                    "updated_at": rec.get("updated_at", "2026-09-01T00:00:00Z"),
                })

            queries = [q["query"] for q in fixture.get("cases", []) if isinstance(q, dict) and q.get("query")]
            self.assertGreater(len(queries), 10)
            for q in queries:
                os.environ["BEYIN_SEARCH_INDEX"] = "0"
                try:
                    st0 = v3.MemoryStore(state, vault)
                    doc0 = st0.context_for("claude", q, explicit=True)
                    str0 = st0.context_for("claude", q, strict=True)
                    lr0 = passage_mod.loose_ranking(st0, q, limit=16)
                finally:
                    os.environ["BEYIN_SEARCH_INDEX"] = "1"

                st1 = v3.MemoryStore(state, vault)
                doc1 = st1.context_for("claude", q, explicit=True)
                str1 = st1.context_for("claude", q, strict=True)
                lr1 = passage_mod.loose_ranking(st1, q, limit=16)

                self.assertEqual(doc1, doc0, f"fixture doc mismatch on {q!r}")
                self.assertEqual(dict(str1), dict(str0), f"fixture strict mismatch on {q!r}")
                self.assertEqual(lr1, lr0, f"fixture loose_ranking mismatch on {q!r}")

    def test_deep_compact_record_behind_oversized_metadata_matches_slow_path(self):
        """Regression: pack_context fills used_chars via spare expansion; fast path must still hydrate deeper compact matches."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            # 1 top long note + 40 notes with huge metadata (floor > remaining room) + 1 compact note ranked deeper
            (vault / "top.md").write_text(
                "---\ntitle: quartzbeacon\nvisibility: internal\n---\n"
                + ("quartzbeacon " * 25) + ("alpha beta gamma delta " * 120) + "\n",
                encoding="utf-8",
            )
            big_meta = "x" * 2400
            for i in range(40):
                (vault / f"fat_{i:02d}.md").write_text(
                    f"---\ntitle: Fat {i}\nvisibility: internal\nfacts:\n  blob: \"{big_meta}\"\n---\n"
                    + ("quartzbeacon " * 5) + f"note {i}.\n",
                    encoding="utf-8",
                )
            (vault / "deep_small.md").write_text(
                "---\ntitle: Small\nvisibility: internal\n---\n"
                + "quartzbeacon " + ("unrelated word " * 30) + "\n",
                encoding="utf-8",
            )
            self._sync(vault, state)
            os.environ["BEYIN_SEARCH_INDEX"] = "0"
            try:
                slow = v3.MemoryStore(state, vault).context_for("claude", "quartzbeacon", budget_chars=4000, strict=False)
            finally:
                os.environ["BEYIN_SEARCH_INDEX"] = "1"
            fast = v3.MemoryStore(state, vault).context_for("claude", "quartzbeacon", budget_chars=4000, strict=False)
            self.assertEqual([r["source"] for r in slow["records"]], ["top.md", "deep_small.md"])
            self.assertEqual(fast, slow)

    def test_explicit_task_field_search_and_secret_screening_parity(self):
        """Parity with #1382: explicit search indexes screened task fields without metadata-only due boost."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            (vault / "tasks").mkdir(parents=True)
            state.mkdir()
            (vault / "cal.md").write_text(
                "---\nid: calibration\ntitle: Calibration\nvisibility: internal\n---\n"
                "Espresso descaling instructions: descale the machine with a descaling solution.\n",
                encoding="utf-8",
            )
            token_suffix = "syntheticonly" * 3
            tasks = [
                {
                    "id": "renew-passport",
                    "title": "Passport renewal",
                    "status": "waiting",
                    "due_at": "2020-11-01",
                    "visibility": "internal",
                    "next_action": "Print the descaling form.",
                    "completion_criterion": "Confirm the hologram is legible.",
                },
                {
                    "id": "private-task",
                    "title": "Private errand",
                    "status": "active",
                    "visibility": "private",
                    "next_action": "xylophone",
                },
                {
                    "id": "public-task",
                    "title": "Public verification",
                    "status": "active",
                    "visibility": "internal",
                    "completion_criterion": "Proof includes sk-" + token_suffix,
                },
            ]
            for meta in tasks:
                (vault / "tasks" / f"{meta['id']}.md").write_text(
                    "---\n" + json.dumps(meta) + "\n---\nWaiting on the consulate.\n",
                    encoding="utf-8",
                )
            (vault / ".beyin-preferences.json").write_text(
                json.dumps({"secret_filter": True}), encoding="utf-8"
            )
            self._sync(vault, state)

            cases = [
                ("hologram", True, False),
                ("hologram", True, True),
                ("espresso descaling", True, False),
                ("passport renewal", True, False),
                ("xylophone", True, False),
                (token_suffix, True, False),
                ("proof", True, False),
                ("hologram", False, False),
            ]
            for query, explicit, list_mode in cases:
                with self.subTest(query=query, explicit=explicit, list_mode=list_mode):
                    os.environ["BEYIN_SEARCH_INDEX"] = "0"
                    try:
                        slow = v3.MemoryStore(state, vault).context_for(
                            "claude", query, explicit=explicit, list_mode=list_mode, today="2026-12-09"
                        )
                    finally:
                        os.environ["BEYIN_SEARCH_INDEX"] = "1"
                    fast = v3.MemoryStore(state, vault).context_for(
                        "claude", query, explicit=explicit, list_mode=list_mode, today="2026-12-09"
                    )
                    self.assertEqual(fast, slow)
                    if query == "proof":
                        self.assertEqual([r["id"] for r in fast["records"]], ["public-task"])
                        self.assertNotIn(token_suffix, json.dumps(fast))
                    elif query == "espresso descaling":
                        self.assertEqual([r["id"] for r in fast["records"]], ["calibration", "renew-passport"])
                    elif query == "hologram" and explicit:
                        self.assertEqual([r["id"] for r in fast["records"]], ["renew-passport"])
                    elif query == "hologram" and not explicit:
                        self.assertEqual(fast["records"], [])


if __name__ == "__main__":
    unittest.main()
