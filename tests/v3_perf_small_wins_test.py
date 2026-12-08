from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as v3
import beyin_v3_homepages as homepages
import beyin_v3_projections as projections
import beyin_v3_skills as skills
import beyin_v3_sync as sync_mod


class SmallWinsPerfTest(unittest.TestCase):
    def test_fold_matches_nfkd_reference_across_full_bmp(self):
        for cp in range(0x10000):
            if 0xD800 <= cp <= 0xDFFF:
                continue
            ch = chr(cp)
            ref = "".join(
                c for c in unicodedata.normalize("NFKD", ch.casefold())
                if not unicodedata.combining(c)
            ).replace("ı", "i")
            self.assertEqual(v3._fold(ch), ref, f"Mismatch at U+{cp:04X}")

        samples = [
            "İstanbul IĞDIR ılık ŞİŞLİ Öğrenci Üzüm",
            "Sunucu yeniden başlatma — K-42",
            "café naïve résumé ÂÎÛâîû",
        ]
        for text in samples:
            ref = "".join(
                c for c in unicodedata.normalize("NFKD", text.casefold())
                if not unicodedata.combining(c)
            ).replace("ı", "i")
            self.assertEqual(v3._fold(text), ref)

    def test_refresh_gaps_skips_unchanged_rewrite(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            (vault / "note.md").write_text("---\ntitle: A\nvisibility: internal\n---\nBody\n", encoding="utf-8")
            eng = sync_mod.SyncEngine(vault, state)
            eng.sync()
            with eng.store._connect() as db:
                projections.refresh_gaps(eng, db)
            gaps_path = state / "receipt-gaps.json"
            self.assertTrue(gaps_path.is_file())
            st1 = gaps_path.stat()
            with eng.store._connect() as db:
                projections.refresh_gaps(eng, db)
            st2 = gaps_path.stat()
            self.assertEqual((st1.st_ino, st1.st_mtime_ns), (st2.st_ino, st2.st_mtime_ns))

    def test_skills_manifest_cache_and_inode_invalidation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            skill_dir = vault / ".agents" / "skills" / "demo"
            skill_dir.mkdir(parents=True)
            skill_md = skill_dir / "SKILL.md"
            skill_md.write_text("# Demo\nhello\n", encoding="utf-8")
            r1 = skills.sync_skills(vault, state, mode="copy")
            self.assertEqual(r1["synced"], ["demo"])
            # Wait past 2s settle window so POSIX ctime_ns settles cleanly
            time.sleep(2.15)
            r2 = skills.sync_skills(vault, state, mode="copy")
            self.assertEqual(r2["synced"], ["demo"])

            # Verify cached manifest exists
            with closing(sqlite3.connect(state / "skills.sqlite3")) as db:
                row = db.execute("SELECT value FROM skills_meta WHERE key='manifest'").fetchone()
                self.assertIsNotNone(row)
                m1 = row[0]

            # Replace file atomically with same size and same mtime (inode changes)
            orig_st = skill_md.stat()
            tmp_file = skill_dir / ".tmp_skill"
            tmp_file.write_text("# Demo\nworld\n", encoding="utf-8")
            os.utime(tmp_file, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
            tmp_file.replace(skill_md)
            time.sleep(2.15)

            r3 = skills.sync_skills(vault, state, mode="copy")
            self.assertEqual(r3["synced"], ["demo"])
            self.assertIn("world", (vault / ".claude" / "skills" / "demo" / "SKILL.md").read_text(encoding="utf-8"))
            time.sleep(2.15)
            skills.sync_skills(vault, state, mode="copy")
            with closing(sqlite3.connect(state / "skills.sqlite3")) as db:
                m2 = db.execute("SELECT value FROM skills_meta WHERE key='manifest'").fetchone()[0]
            self.assertNotEqual(m1, m2)

            # Warm manifest cache must not short-circuit import_skill
            ext = root / "ext_skill"
            ext.mkdir()
            (ext / "SKILL.md").write_text("# Imported\nnew\n", encoding="utf-8")
            r4 = skills.import_skill(vault, state, ext, name="imported", mode="copy")
            self.assertIn("imported", r4["synced"])
            self.assertTrue((vault / ".claude" / "skills" / "imported" / "SKILL.md").is_file())

    @unittest.skipIf(os.name == "nt", "POSIX symlink mode test")
    def test_skills_manifest_cache_works_in_default_symlink_mode(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            skill_dir = vault / ".agents" / "skills" / "demo"
            skill_dir.mkdir(parents=True)
            skill_md = skill_dir / "SKILL.md"
            skill_md.write_text("# Demo\nhello\n", encoding="utf-8")

            r1 = skills.sync_skills(vault, state, mode="symlink")
            self.assertEqual(r1["synced"], ["demo"])
            self.assertTrue((vault / ".claude" / "skills" / "demo").is_symlink())
            time.sleep(2.15)

            r2 = skills.sync_skills(vault, state, mode="symlink")
            self.assertEqual(r2["synced"], ["demo"])
            with closing(sqlite3.connect(state / "skills.sqlite3")) as db:
                row = db.execute("SELECT value FROM skills_meta WHERE key='manifest'").fetchone()
                self.assertIsNotNone(row, "symlink mode must populate skills_meta manifest")
                manifest_1 = row[0]

            # Warm cache hit must not even call _tree
            orig_tree = skills._tree
            called = []
            try:
                skills._tree = lambda *a, **kw: (called.append(a), orig_tree(*a, **kw))[1]
                r3 = skills.sync_skills(vault, state, mode="symlink")
            finally:
                skills._tree = orig_tree
            self.assertEqual(r3["synced"], ["demo"])
            self.assertEqual(called, [], "warm symlink-mode sync should hit manifest cache")

            # Editing the target skill file invalidates the cached manifest
            skill_md.write_text("# Demo\nchanged body\n", encoding="utf-8")
            time.sleep(2.15)
            r4 = skills.sync_skills(vault, state, mode="symlink")
            self.assertEqual(r4["synced"], ["demo"])
            time.sleep(2.15)
            skills.sync_skills(vault, state, mode="symlink")
            with closing(sqlite3.connect(state / "skills.sqlite3")) as db:
                manifest_2 = db.execute("SELECT value FROM skills_meta WHERE key='manifest'").fetchone()[0]
            self.assertNotEqual(manifest_1, manifest_2)

            # A nested symlink inside a skill must bypass the manifest cache and raise a conflict
            (skill_dir / "nested_link").symlink_to(skill_md)
            time.sleep(2.15)
            r5 = skills.sync_skills(vault, state, mode="symlink")
            self.assertIn("demo", r5["conflicts"])

    def test_receipt_file_sigs_detects_divergence_and_respects_full(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            (vault / "note.md").write_text("---\ntitle: Note\nvisibility: internal\n---\nHello\n", encoding="utf-8")
            eng = sync_mod.SyncEngine(vault, state)
            eng.sync()
            eng.receipt("evt-small-wins-1", "Initial summary", ["note.md"], "claude")
            rfile = next((vault / "receipts").glob("*.md"))
            old_t = time.time() - 10
            os.utime(rfile, (old_t, old_t))
            os.utime(vault / "receipts", (old_t, old_t))

            # Clear dir signature so per-file cache populates, then settles
            with eng.store._connect() as db:
                db.execute("DELETE FROM metadata WHERE key='receipt_scan_signature'")
            eng.sync()
            with eng.store._connect() as db:
                db.execute("UPDATE receipt_file_sigs SET seen_ns = seen_ns - 5000000000, settled = 1")
                db.execute("DELETE FROM metadata WHERE key='receipt_scan_signature'")
            # Warm rescan uses settled per-file cache without error
            res_ok = eng.sync()
            self.assertEqual(res_ok["conflicts"], [])

            # Tamper with receipt source (same length, atomic replace -> new inode)
            orig = rfile.read_text(encoding="utf-8")
            tampered = orig.replace("Initial summary", "Changed summary")
            tmp = rfile.with_suffix(".tmp")
            tmp.write_text(tampered, encoding="utf-8")
            os.utime(tmp, (old_t, old_t))
            tmp.replace(rfile)
            os.utime(rfile, (old_t, old_t))
            with eng.store._connect() as db:
                db.execute("DELETE FROM metadata WHERE key='receipt_scan_signature'")
            res_div = eng.sync()
            self.assertTrue(any(c.get("kind") == "receipt_divergence" for c in res_div["conflicts"]))

    def test_homepages_reconcile_prefilter_noop(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            (vault / "plain.md").write_text("---\ntitle: Plain\nvisibility: internal\n---\nNo homepage.\n", encoding="utf-8")
            eng = sync_mod.SyncEngine(vault, state)
            eng.sync()
            out = homepages.reconcile(eng)
            self.assertEqual(out, {"updated": 0, "conflicts": [], "warnings": []})


if __name__ == "__main__":
    unittest.main()
