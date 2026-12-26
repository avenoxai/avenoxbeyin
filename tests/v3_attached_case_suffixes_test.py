#!/usr/bin/env python3
"""Apostrophe-attached Turkish locative-ki, possessive-case and copula suffixes.

Synthetic local vaults only, no network.
"""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3 as v3
import beyin_v3_passage as passage


class AttachedCaseSuffixTest(unittest.TestCase):
    def test_drop_name_endings_removes_extended_turkish_suffixes(self):
        cases = (
            ("Ankara'daki toplantı", "anki", "daki"),
            ("İstanbul'dakiler bütçe", "dakiler", "dak"),
            ("Mutfak'takini al", "takini", "tak"),
            ("Kasa'dakinden rapor", "dakinden", "dak"),
            ("Bursa'dandır haber", "dandir", "dand"),
            ("Kedi'sinin maması", "sinin", "sin"),
            ("Proje'sinde hata", "sind", "sinde"),
            ("Sunucu'sundan koptu", "sundan", "sund"),
            ("Fatura'sını ödedi", "sini", "sin"),
            ("Araba'sıyla geldi", "siyl", "siyla"),
        )
        for query, stem_leak, raw_leak in cases:
            with self.subTest(query=query):
                dropped = v3.drop_name_endings(v3._fold(query))
                self.assertNotIn(raw_leak, dropped)
                explicit_tokens = v3._explicit_query_tokens(query)
                self.assertNotIn(stem_leak, explicit_tokens)
                passage_tokens = passage._particle_stripped_tokens(query)
                self.assertNotIn(stem_leak, passage_tokens)

    def test_english_contractions_and_short_roots_stay_untouched(self):
        for query in ("don't fail", "it's ready", "A'dan Z'ye rehber", "D-68'i kontrol"):
            with self.subTest(query=query):
                folded = v3._fold(query)
                self.assertEqual(v3.drop_name_endings(folded), folded)

    def test_strict_passage_search_does_not_match_unrelated_city_via_daki(self):
        with tempfile.TemporaryDirectory(prefix="v3-attached-case-") as tmp:
            root = Path(tmp)
            vault = root / "vault"
            vault.mkdir()
            note_a = vault / "knowledge/izmir.md"
            note_a.parent.mkdir(parents=True, exist_ok=True)
            note_a.write_text("İzmir'deki bütçe planı onaylandı.", encoding="utf-8")
            note_b = vault / "knowledge/istanbul.md"
            note_b.write_text("İstanbul'daki sunucu ayarları güncellendi.", encoding="utf-8")

            store = v3.MemoryStore(root / "runtime", vault)
            try:
                store.ingest({
                    "id": "izmir", "kind": "note", "status": "active",
                    "visibility": "internal", "text": note_a.read_text(encoding="utf-8"),
                    "facts": {}, "source": "knowledge/izmir.md",
                    "updated_at": "2026-12-01T10:00:00Z",
                })
                store.ingest({
                    "id": "istanbul", "kind": "note", "status": "active",
                    "visibility": "internal", "text": note_b.read_text(encoding="utf-8"),
                    "facts": {}, "source": "knowledge/istanbul.md",
                    "updated_at": "2026-12-01T10:00:00Z",
                })
                # Asking about Ankara's budget must not match Izmir's budget via shared "daki".
                hits = store.context_for("claude", "Ankara'daki bütçe", strict=True)["records"]
                self.assertEqual([r["id"] for r in hits], [])
                # Asking about Istanbul's budget must not match Istanbul's server note via shared "daki".
                hits2 = store.context_for("claude", "İstanbul'daki bütçe", strict=True)["records"]
                self.assertEqual([r["id"] for r in hits2], [])
                # Asking directly for Izmir's budget must still find it.
                hits3 = store.context_for("claude", "İzmir'deki bütçe", strict=True)["records"]
                self.assertEqual([r["id"] for r in hits3], ["izmir"])
            finally:
                store.close()

    def test_query_term_coverage_ignores_attached_suffix_token(self):
        terms, unmatched = v3.query_term_coverage(
            "Ankara'daki bütçe",
            [{"text": "Ankara bütçe taslağı.", "title": "", "facts": {}, "aliases": [], "source": "knowledge/ankara.md"}],
        )
        self.assertNotIn("daki", terms)
        self.assertEqual(unmatched, [])


if __name__ == "__main__":
    unittest.main()
