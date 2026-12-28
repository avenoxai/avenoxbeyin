import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as v3
import beyin_v3_homepages as homepages
import beyin_v3_projections as projections
import beyin_v3_sync as sync_mod


class SmallWinsPerfTest(unittest.TestCase):
    def test_fold_matches_nfkd_reference_across_full_bmp(self):
        for cp in range(0x10000):
            if 0xD800 <= cp <= 0xDFFF:
                continue
            ch = chr(cp)
            ref = "".join(
                c for c in unicodedata.normalize("NFKD", ch).casefold()
                if not unicodedata.combining(c)
            ).replace("ı", "i").replace("ə", "e")
            self.assertEqual(v3._fold(ch), ref, f"Mismatch at U+{cp:04X}")

        samples = [
            "İstanbul IĞDIR ılık ŞİŞLİ Öğrenci Üzüm",
            "Sunucu yeniden başlatma — K-42",
            "café naïve résumé ÂÎÛâîû",
        ]
        for text in samples:
            ref = "".join(
                c for c in unicodedata.normalize("NFKD", text).casefold()
                if not unicodedata.combining(c)
            ).replace("ı", "i").replace("ə", "e")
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

    def test_the_gaps_file_and_its_counts_come_from_one_reading(self):
        with tempfile.TemporaryDirectory() as td:
            engine, path = self.synced(td)
            now = time.time()
            with engine.store._connect() as db:
                projections._checkpoint_schema(db, state=engine.state)
                for name, harness, edit, prompt in (("edited", "claude", now - 5, now - 9), ("read-only", "claude", 0, now - 9),
                                                    ("no-prompt", "claude", 0, 0)):
                    db.execute("INSERT INTO receipt_checkpoints(harness,session,at,turn_at,project,project_id,edit_at,prompt_at) "
                               "VALUES(?,?,?,?,'P','p1',?,?)", (harness, name, now, now - 9 if prompt else 0, edit, prompt))
                with patch.object(projections, "_latest_receipts", wraps=projections._latest_receipts) as scan:
                    projections.refresh_gaps(engine, db)
                self.assertEqual(scan.call_count, 1)
            found = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual({item["session"]: item.get("no_observed_edit", False) for item in found["checkpoints"]},
                             {"edited": False, "read-only": True})
            self.assertEqual((found["potential_missing_receipts"], found["no_observed_edit"]), (2, 1))
            self.assertEqual(found["checkpoints"][0], {
                "harness": "claude", "session": "edited", "checkpoint_at": now, "turn_at": now - 9,
                "scope": "turn", "project": "P", "project_id": "p1"})

    def synced(self, folder):
        vault, state = Path(folder) / "vault", Path(folder) / "state"
        vault.mkdir()
        state.mkdir()
        (vault / "note.md").write_text("---\ntitle: A\nvisibility: internal\n---\nBody\n", encoding="utf-8")
        engine = sync_mod.SyncEngine(vault, state)
        engine.sync()
        return engine, state / "receipt-gaps.json"

    def test_a_warm_sync_writes_no_gaps_file_but_a_change_does(self):
        with tempfile.TemporaryDirectory() as td:
            engine, gaps = self.synced(td)
            written = []
            real = sync_mod.atomic
            with patch.object(sync_mod, "atomic", lambda path, *a, **k: (written.append(Path(path).name), real(path, *a, **k))[1]):
                engine.sync()
                self.assertNotIn("receipt-gaps.json", written)
                gaps.write_text("{}", encoding="utf-8")
                engine.sync()
            self.assertIn("receipt-gaps.json", written)
            self.assertEqual(json.loads(gaps.read_text(encoding="utf-8"))["checkpoints"], [])

    def test_a_damaged_gaps_file_is_written_over(self):
        with tempfile.TemporaryDirectory() as td:
            engine, gaps = self.synced(td)
            intact = gaps.read_bytes()
            gaps.write_bytes(b"\xff\xfe{")
            engine.sync()
            self.assertEqual(gaps.read_bytes(), intact)

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_an_unchanged_gaps_file_others_can_read_is_made_private_again(self):
        with tempfile.TemporaryDirectory() as td:
            engine, gaps = self.synced(td)
            gaps.chmod(0o644)
            engine.sync()
            self.assertEqual(stat.S_IMODE(gaps.stat().st_mode), 0o600)

    def test_a_link_with_the_same_content_is_replaced_by_a_file(self):
        with tempfile.TemporaryDirectory() as td:
            engine, gaps = self.synced(td)
            elsewhere = Path(td) / "elsewhere.json"
            gaps.replace(elsewhere)
            try:
                gaps.symlink_to(elsewhere)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")
            if os.name != "nt" and os.chmod in os.supports_follow_symlinks:
                os.chmod(gaps, 0o600, follow_symlinks=False)  # macOS: the link itself can carry the private mode
            engine.sync()
            self.assertFalse(gaps.is_symlink())
            self.assertEqual(gaps.read_bytes(), elsewhere.read_bytes())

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
