#!/usr/bin/env python3
"""Turkish 3sg possessive + buffer-n accusative/dative suffix folding and passage cache probe invalidation."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3  # noqa: E402
import beyin_v3_passage as bp  # noqa: E402


N_FINAL_GROUPS = (
    ("veritabanı", "veritabanını", "veritabanına", "veritabanında", "veritabanından", "veritabanının"),
    ("kurban", "kurbanı", "kurbanını", "kurbanına", "kurbanında", "kurbanından"),
    ("kalkan", "kalkanı", "kalkanını", "kalkanına", "kalkanında", "kalkanından"),
    ("dükkan", "dükkanı", "dükkanını", "dükkanına", "dükkanında", "dükkanından"),
    ("cüzdan", "cüzdanı", "cüzdanını", "cüzdanına", "cüzdanında", "cüzdanından"),
    ("hayvan", "hayvanı", "hayvanını", "hayvanına", "hayvanında", "hayvanından"),
)

VOWEL_LOSS_GROUPS = (
    ("devir", "devri", "devrini", "devrine", "devrinde"),
    ("burun", "burnu", "burnunu", "burnuna", "burnundan"),
    ("karın", "karnı", "karnını", "karnına", "karnından"),
)

NEGATIVE_GUARDS = (
    ("açık", "açıklamasını"),
    ("devri", "devrim"),
    ("karnı", "karne"),
    ("emri", "Emre"),
    ("kalkanını", "kalk"),
    ("not", "nota"),
    ("makine", "maki"),
    ("hastane", "hasta"),
    ("sipariş", "sipari"),
    ("giriş", "giri"),
    ("satış", "sati"),
    ("arkadaş", "arka"),
)


class TurkishPossessiveCaseStemTest(unittest.TestCase):
    def stem(self, word):
        tokens = beyin_v3._tokens(word)
        self.assertEqual(len(tokens), 1, word)
        return next(iter(tokens))

    def test_n_final_nouns_do_not_lose_root_n_to_genitive_rule(self):
        for group in N_FINAL_GROUPS:
            with self.subTest(base=group[0]):
                stems = {word: self.stem(word) for word in group}
                self.assertEqual(len(set(stems.values())), 1, stems)

    def test_veritabani_does_not_corrupt_to_veritap(self):
        base = self.stem("veritabanı")
        self.assertEqual(base, "veritaban")
        self.assertEqual(self.stem("veritabanını"), base)
        self.assertEqual(self.stem("veritabanına"), base)

    def test_vowel_loss_after_keeps_possessive_accusative_and_dative(self):
        for group in VOWEL_LOSS_GROUPS:
            with self.subTest(base=group[0]):
                stems = {word: self.stem(word) for word in group}
                self.assertEqual(len(set(stems.values())), 1, stems)

    def test_s_final_nouns_keep_their_root_s(self):
        for base, inflected in (
            ("sipariş", "siparişini"),
            ("giriş", "girişine"),
            ("satış", "satışını"),
            ("arkadaş", "arkadaşını"),
            ("polis", "polisini"),
            ("adres", "adresini"),
        ):
            with self.subTest(base=base):
                self.assertEqual(self.stem(base), self.stem(inflected))

    def test_negative_guards_stay_apart(self):
        for left, right in NEGATIVE_GUARDS:
            with self.subTest(pair=(left, right)):
                self.assertNotEqual(self.stem(left), self.stem(right))

    def test_strict_passage_retrieval_matches_veritabani_and_dükkan(self):
        with tempfile.TemporaryDirectory(prefix="v3-tr-poss-") as tmp:
            root = Path(tmp)
            vault = root / "vault"
            vault.mkdir()
            store = beyin_v3.MemoryStore(root / "state", vault)
            try:
                notes = [
                    ("n-db", "notes/db.md", "# Veritabanı\n\nYedekleme planı veritabanı bakım saatinde çalışır."),
                    ("n-shop", "notes/shop.md", "# Dükkan\n\nYeni dükkan açılışı salı günü yapılacak."),
                    ("n-shield", "notes/shield.md", "# Kalkan\n\nGüvenlik kalkanı ağ geçidinde aktif tutulur."),
                    ("n-misc1", "notes/misc1.md", "# Not 1\n\nGünlük rutin yemek tarifi ve alışveriş listesi."),
                    ("n-misc2", "notes/misc2.md", "# Not 2\n\nHafta sonu yürüyüş rotası ve hava durumu."),
                ]
                for rid, source, text in notes:
                    path = vault / source
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text, encoding="utf-8")
                    store.ingest({
                        "id": rid,
                        "kind": "note",
                        "status": "active",
                        "visibility": "internal",
                        "text": text,
                        "facts": {},
                        "source": source,
                        "updated_at": "2026-12-01T10:00:00Z",
                    })
                for query, expected in (
                    ("veritabanını yedekleme", "n-db"),
                    ("veritabanına bakım", "n-db"),
                    ("dükkanını açılışı", "n-shop"),
                    ("kalkanını güvenlik", "n-shield"),
                ):
                    with self.subTest(query=query):
                        result = bp.context_for(store, "claude", query, strict=True)
                        ids = [r["id"] for r in result["records"]]
                        self.assertIn(expected, ids, f"{query} -> {ids}")
            finally:
                store.close()

    def test_passage_cache_invalidates_stale_stem_probe(self):
        old_probe = (
            "Kütüphanesindeki notlarımızı güncellediler, kutudakini; running tests quickly "
            "İstanbul ŞEHİR 2026 kurulmalı metni claude çalışıyor devri claude-mem "
            "məktəb GÖREV-42 2026-12-01-ADR-42"
        )
        old_hash = hashlib.sha256(
            " ".join(sorted(bp._passage_tokens(old_probe + " D-68"))).encode()
        ).hexdigest()[:16]
        self.assertNotEqual(
            bp._PARAMS[2],
            old_hash,
            "beyin_v3_passage._PROBE must include words affected by the new suffix rule",
        )
        old_format = json.dumps(
            [bp.index_store.VERSION, sys.byteorder, bp.CACHE_VERSION,
             [bp.BLOCK_TARGET, bp.BLOCK_OVERLAP, old_hash], bp.unicodedata.unidata_version],
            separators=(",", ":"),
        )
        self.assertNotEqual(bp._FORMAT, old_format)


if __name__ == "__main__":
    unittest.main()
