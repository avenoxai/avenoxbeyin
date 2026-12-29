import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_search
import beyin_v3_sync


class NumberedCopyTurkishITest(unittest.TestCase):
    def test_sync_and_context_match_turkish_i_numbered_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            state = Path(tmp) / "state"
            (vault / "knowledge").mkdir(parents=True)
            state.mkdir()

            body = "Boğaziçi köprüsü ve Galata kulesi hakkında uzun not.\n"
            (vault / "knowledge" / "İstanbul.md").write_text(
                f"---\ntitle: İstanbul\n---\n{body}", encoding="utf-8"
            )
            (vault / "knowledge" / "istanbul 2.md").write_text(
                f"---\ntitle: İstanbul\n---\n{body}", encoding="utf-8"
            )

            engine = beyin_v3_sync.SyncEngine(vault, state)
            result = engine.sync()
            candidates = result.get("sync_copy_candidates") or []
            self.assertEqual(
                [(c["source"], c["original"], c["same_content"]) for c in candidates],
                [("knowledge/istanbul 2.md", "knowledge/İstanbul.md", True)],
            )

            beyin_v3_search.fill(engine.store)
            ctx = beyin_v3_search.context_for(
                engine.store, "claude", "Boğaziçi köprüsü Galata", strict=True
            )
            self.assertEqual(
                [r["source"] for r in ctx["records"]],
                ["knowledge/İstanbul.md"],
            )

    def test_private_turkish_i_original_hides_copy_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            state = Path(tmp) / "state"
            (vault / "knowledge").mkdir(parents=True)
            state.mkdir()

            (vault / "knowledge" / "İstanbul.md").write_text(
                "---\ntitle: İstanbul\nvisibility: private\n---\nGizli içerik.\n",
                encoding="utf-8",
            )
            (vault / "knowledge" / "istanbul 2.md").write_text(
                "---\ntitle: İstanbul\n---\nGizli içerik.\n",
                encoding="utf-8",
            )
            (vault / "knowledge" / "istanbul (conflicted copy 2026-12-29).md").write_text(
                "---\ntitle: İstanbul\n---\nGizli içerik.\n",
                encoding="utf-8",
            )

            engine = beyin_v3_sync.SyncEngine(vault, state)
            result = engine.sync()
            warnings = [
                w for w in result.get("warnings", [])
                if "istanbul" in w.get("source", "").casefold()
            ]
            self.assertEqual(len(warnings), 2)
            self.assertTrue(all(w.get("hidden") is True for w in warnings))

    def test_distinct_content_and_unrelated_numbered_note_stay_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            state = Path(tmp) / "state"
            (vault / "knowledge").mkdir(parents=True)
            state.mkdir()

            (vault / "knowledge" / "İstanbul.md").write_text(
                "---\ntitle: İstanbul\n---\nBoğaziçi köprüsü ve Galata kulesi hakkında uzun not.\n",
                encoding="utf-8",
            )
            (vault / "knowledge" / "istanbul 2.md").write_text(
                "---\ntitle: İstanbul 2\n---\nBoğaziçi köprüsü\nTamamen farklı ikinci bölüm.\nEkstra üçüncü satır.\n",
                encoding="utf-8",
            )
            (vault / "knowledge" / "izmir 2.md").write_text(
                "---\ntitle: İzmir 2\n---\nKordon boyu yürüyüş notu.\n",
                encoding="utf-8",
            )

            engine = beyin_v3_sync.SyncEngine(vault, state)
            result = engine.sync()
            candidates = [
                c["source"] for c in (result.get("sync_copy_candidates") or [])
            ]
            self.assertEqual(candidates, ["knowledge/istanbul 2.md"])

            beyin_v3_search.fill(engine.store)
            ctx = beyin_v3_search.context_for(
                engine.store, "claude", "Boğaziçi köprüsü", strict=True
            )
            self.assertEqual(
                sorted(r["source"] for r in ctx["records"]),
                ["knowledge/istanbul 2.md", "knowledge/İstanbul.md"],
            )


if __name__ == "__main__":
    unittest.main()
