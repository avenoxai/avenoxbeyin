"""Tests for Turkish -etmek compound verb aorist (-eder) stemming in beyin_v3."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3  # noqa: E402


class TurkishAoristEdStemTest(unittest.TestCase):
    PAIRS = (
        ("kaydeder", "kaydetti", "kaydediyor", "kaydedecek", "kaydetmiş", "kaydetmeli"),
        ("bahseder", "bahsetti", "bahsediyor", "bahsedecek", "bahsetmiş", "bahsetmeli"),
        ("reddeder", "reddetti", "reddediyor", "reddedecek", "reddetmiş", "reddetmeli"),
        ("hisseder", "hissetti", "hissediyor", "hissedecek", "hissetmiş", "hissetmeli"),
        ("seyreder", "seyretti", "seyrediyor", "seyredecek", "seyretmiş", "seyretmeli"),
        ("affeder", "affetti", "affediyor", "affedecek", "affetmiş", "affetmeli"),
        ("kasteder", "kastetti", "kastediyor", "kastedecek", "kastetmiş", "kastetmeli"),
        ("zanneder", "zannetti", "zannediyor", "zannedecek", "zannetmiş", "zannetmeli"),
        ("devreder", "devretti", "devrediyor", "devredecek", "devretmiş", "devretmeli"),
        ("emreder", "emretti", "emrediyor", "emredecek", "emretmiş", "emretmeli"),
        ("sabreder", "sabretti", "sabrediyor", "sabredecek", "sabretmiş", "sabretmeli"),
        ("halleder", "halletti", "hallediyor", "halledecek", "halletmiş", "halletmeli"),
        ("hükmeder", "hükmetti", "hükmediyor", "hükmedecek", "hükmetmiş", "hükmetmeli"),
        ("farkeder", "farketti", "farkediyor", "farkedecek", "farketmiş", "farketmeli"),
        ("sözeder", "sözetti", "sözediyor", "sözedecek", "sözetmiş", "sözetmeli"),
        ("zikreder", "zikretti", "zikrediyor", "zikredecek", "zikretmiş", "zikretmeli"),
        ("şükreder", "şükretti", "şükrediyor", "şükredecek", "şükretmiş", "şükretmeli"),
    )

    def test_aorist_ed_matches_conjugated_forms(self) -> None:
        for aorist, past, present, future, evidential, necessitative in self.PAIRS:
            expected = beyin_v3._stem(beyin_v3._fold(past))
            with self.subTest(verb=aorist):
                self.assertEqual(beyin_v3._stem(beyin_v3._fold(aorist)), expected)
                self.assertEqual(beyin_v3._stem(beyin_v3._fold(present)), expected)
                self.assertEqual(beyin_v3._stem(beyin_v3._fold(future)), expected)
                self.assertEqual(beyin_v3._stem(beyin_v3._fold(evidential)), expected)
                self.assertEqual(beyin_v3._stem(beyin_v3._fold(necessitative)), expected)

    def test_nouns_and_short_words_preserved(self) -> None:
        for word, expected in (
            ("keder", "keder"),
            ("peder", "peder"),
            ("kader", "kader"),
            ("lider", "lider"),
            ("gider", "gider"),
            ("biber", "biber"),
            ("sefer", "sefer"),
            ("haber", "haber"),
            ("defter", "defter"),
            ("karakter", "karakter"),
            ("bilgisayar", "bilgisayar"),
            ("sinir", "sinir"),
            ("kenar", "kenar"),
        ):
            with self.subTest(word=word):
                self.assertEqual(beyin_v3._stem(beyin_v3._fold(word)), expected)

    def test_retrieve_matches_aorist_query_to_past_note(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            state = Path(tmp) / "state"
            (vault / "knowledge").mkdir(parents=True)
            note = vault / "knowledge" / "kayit.md"
            content = "Sistem her değişiklikte otomatik günlük kaydetti."
            note.write_text(content, encoding="utf-8")

            store = beyin_v3.MemoryStore(state, vault)
            store.ingest({
                "id": "kayit-notu",
                "source": "knowledge/kayit.md",
                "title": "Kayıt Notu",
                "text": content,
                "kind": "note",
                "updated_at": "2026-12-20",
            })

            result = store.retrieve("değişiklikleri kaydeder", explicit=True, limit=5)
            ids = [row["id"] for row in result["records"]]
            self.assertIn("kayit-notu", ids)

            strict_result = store.retrieve("değişiklikleri kaydeder", strict=True, limit=5)
            strict_ids = [row["id"] for row in strict_result["records"]]
            self.assertIn("kayit-notu", strict_ids)

    def test_retrieve_matches_past_query_to_aorist_note(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            state = Path(tmp) / "state"
            (vault / "knowledge").mkdir(parents=True)
            note = vault / "knowledge" / "politika.md"
            content = "Denetim katmanı geçersiz istekleri reddeder."
            note.write_text(content, encoding="utf-8")

            store = beyin_v3.MemoryStore(state, vault)
            store.ingest({
                "id": "politika-notu",
                "source": "knowledge/politika.md",
                "title": "Politika Notu",
                "text": content,
                "kind": "note",
                "updated_at": "2026-12-20",
            })

            result = store.retrieve("geçersiz istekleri reddetti", explicit=True, limit=5)
            ids = [row["id"] for row in result["records"]]
            self.assertIn("politika-notu", ids)


if __name__ == "__main__":
    unittest.main()
