#!/usr/bin/env python3
"""Turkish vowel-ending future verb stems (-yacak/-yecek) fold to past tense stem.

Synthetic local vaults only, no network.
"""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3 as v3


FUTURE_PAST_PAIRS = (
    ("başladı", "başlayacak"),
    ("başladı", "başlayacağı"),
    ("hazırladı", "hazırlayacak"),
    ("uyguladı", "uygulayacak"),
    ("planladı", "planlayacak"),
    ("tamamladı", "tamamlayacak"),
    ("onayladı", "onaylayacak"),
    ("doğruladı", "doğrulayacak"),
    ("düzenledi", "düzenleyecek"),
    ("güncelledi", "güncelleyecek"),
    ("yedekledi", "yedekleyecek"),
    ("belirledi", "belirleyecek"),
    ("temizledi", "temizleyecek"),
    ("bekledi", "bekleyecek"),
    ("söyledi", "söyleyecek"),
    ("yayınladı", "yayınlayacak"),
    ("ekledi", "ekleyecek"),
    ("dinledi", "dinleyecek"),
    ("inceledi", "inceleyecek"),
    ("topladı", "toplayacak"),
    ("anladı", "anlayacak"),
    ("istedi", "isteyecek"),
)

NEGATIVE_PAIRS = (
    ("çalışmadı", "çalışmayacak"),
    ("başlamadı", "başlamayacak"),
    ("güncellemedi", "güncellemeyecek"),
    ("yedeklemedi", "yedeklemeyecek"),
    ("onaylamadı", "onaylamayacak"),
)


class TurkishFutureBufferYTest(unittest.TestCase):
    def stem(self, word):
        tokens = v3._tokens(word)
        self.assertEqual(len(tokens), 1, word)
        return next(iter(tokens))

    def test_vowel_stem_future_matches_past_stem(self):
        for past, future in FUTURE_PAST_PAIRS:
            with self.subTest(past=past, future=future):
                self.assertEqual(self.stem(past), self.stem(future))

    def test_negative_future_matches_negative_past_and_stays_apart_from_positive(self):
        for neg_past, neg_future in NEGATIVE_PAIRS:
            with self.subTest(neg_past=neg_past, neg_future=neg_future):
                self.assertEqual(self.stem(neg_past), self.stem(neg_future))
        self.assertNotEqual(self.stem("başladı"), self.stem("başlamayacak"))
        self.assertNotEqual(self.stem("güncelledi"), self.stem("güncellemeyecek"))
        self.assertNotEqual(self.stem("çalıştı"), self.stem("çalışmayacak"))

    def test_short_nouns_and_consonant_verbs_unchanged(self):
        self.assertEqual(self.stem("yiyecek"), "yiyecek")
        self.assertEqual(self.stem("çalışacak"), self.stem("çalıştı"))
        self.assertEqual(self.stem("gönderecek"), self.stem("gönderdi"))
        self.assertEqual(self.stem("kurulacak"), self.stem("kuruldu"))

    def test_retrieval_finds_past_tense_note_from_future_query(self):
        with tempfile.TemporaryDirectory(prefix="v3-future-buffer-y-") as tmp:
            root = Path(tmp)
            vault = root / "vault"
            vault.mkdir()
            note = vault / "knowledge/sunucu.md"
            note.parent.mkdir(parents=True, exist_ok=True)
            text = "Sunucu yapılandırması dün gece yedekledi ve doğruladı."
            note.write_text(text, encoding="utf-8")

            store = v3.MemoryStore(root / "runtime", vault)
            try:
                store.ingest({
                    "id": "sunucu", "kind": "note", "status": "active",
                    "visibility": "internal", "text": text,
                    "facts": {}, "source": "knowledge/sunucu.md",
                    "updated_at": "2026-12-01T10:00:00Z",
                })
                hits = store.retrieve("sunucu yedekleyecek", explicit=True)["records"]
                self.assertEqual([r["id"] for r in hits], ["sunucu"])
                strict_hits = store.context_for("claude", "sunucu doğrulayacak", strict=True)["records"]
                self.assertEqual([r["id"] for r in strict_hits], ["sunucu"])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
