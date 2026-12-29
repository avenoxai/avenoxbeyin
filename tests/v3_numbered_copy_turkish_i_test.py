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

    def test_context_deduplicates_turkish_dotless_i_numbered_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            state = Path(tmp) / "state"
            (vault / "knowledge").mkdir(parents=True)
            state.mkdir()

            body = "Boğaziçi köprüsü ve Galata kulesi hakkında uzun not.\n"
            (vault / "knowledge" / "Işık.md").write_text(
                f"---\ntitle: Işık\n---\n{body}", encoding="utf-8"
            )
            (vault / "knowledge" / "ışık 2.md").write_text(
                f"---\ntitle: Işık\n---\n{body}", encoding="utf-8"
            )

            engine = beyin_v3_sync.SyncEngine(vault, state)
            result = engine.sync()
            candidates = result.get("sync_copy_candidates") or []
            self.assertEqual(
                [(c["source"], c["original"], c["same_content"]) for c in candidates],
                [("knowledge/ışık 2.md", "knowledge/Işık.md", True)],
            )

            beyin_v3_search.fill(engine.store)
            ctx = beyin_v3_search.context_for(
                engine.store, "claude", "Boğaziçi köprüsü Galata", strict=True
            )
            self.assertEqual(
                [r["source"] for r in ctx["records"]],
                ["knowledge/Işık.md"],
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

    def test_a_copy_belongs_to_the_note_spelled_like_it_before_its_dotless_twin(self):
        for private, open_note in (("kır", "kir"), ("kir", "kır"), ("ısı", "isi"), ("isi", "ısı")):
            with self.subTest(private=private), tempfile.TemporaryDirectory() as tmp:
                vault = Path(tmp) / "vault"
                (vault / "notes").mkdir(parents=True)
                for name, header in ((private, "---\nvisibility: private\n---\n"), (open_note, "")):
                    for suffix in ("", " 2", " (conflicted copy 2026-12-29)", ".sync-conflict-20261229-101010-ABCDEF1"):
                        (vault / "notes" / f"{name}{suffix}.md").write_text(
                            (header if not suffix else "") + "Zirkon.\n", encoding="utf-8")
                warnings = beyin_v3_sync.SyncEngine(vault, Path(tmp) / "state").sync()["warnings"]
                self.assertEqual(len(warnings), 6)
                self.assertEqual({w["source"][6:9] for w in warnings if w.get("hidden")}, {private})
                self.assertEqual({w["source"][6:9] for w in warnings if not w.get("hidden")}, {open_note})

    def test_a_copy_with_the_id_of_a_private_note_keeps_its_name_out_in_any_spelling(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            for source, header in (("notes/Işık.md", "visibility: private\n"), ("arka/ışık 1.md", ""), ("notes/renk.md", "")):
                (vault / source).parent.mkdir(parents=True, exist_ok=True)
                (vault / source).write_text(f"---\nid: ayni\n{header}---\nZirkon.\n", encoding="utf-8")
            warnings = beyin_v3_sync.SyncEngine(vault, Path(tmp) / "state").sync()["warnings"]
            shown = {w["source"]: w["sources"] for w in warnings if w.get("id") == "ayni" and not w.get("hidden")}
            self.assertEqual(shown, {"notes/renk.md": ["notes/renk.md"]})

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
