from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest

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
