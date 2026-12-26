"""Explicit `context` / `retrieve(explicit=True)` must apply Turkish `_case_roots` and `_s_roots`.

Strict passage search (`beyin_v3_passage.search`) already uses `second_stems()` for
possessive+case endings (`sunucusunu` -> `sunucu`, `faturasını` -> `fatura`),
four-letter vowel-root genitives (`kiranın` -> `kira`), and vowel+s/ş stems
(`adresi` -> `adres`, `siparişini` -> `sipariş`). Explicit `context` searches
did not, returning empty results for everyday Turkish inflections that the
automatic hook already finds.
"""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template/.claude/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as v3  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402


class ExplicitCaseRootsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name).resolve()
        self.vault = root / "vault"
        self.state = root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self.store = v3.MemoryStore(self.state, self.vault)

    def tearDown(self):
        self._tmp.cleanup()

    def _add(self, name, text, *, title=None, aliases=None, kind="note", **extra):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        record = {"id": name.replace("/", "-").removesuffix(".md"), "source": name, "text": text, "kind": kind}
        if title is not None:
            record["title"] = title
        if aliases is not None:
            record["aliases"] = aliases
        record.update(extra)
        self.store.ingest(record)

    def test_case_after_possessive_finds_base_notes_in_explicit_context(self):
        notes = {
            "sunucu.md": "# Sunucu\nSunucu adresi prod-01.\n",
            "fatura.md": "# Fatura\nFatura tarihleri her ayın biri.\n",
            "belge.md": "# Belge\nBelge onay süreci tamamlandı.\n",
            "proje.md": "# Proje\nProje takvimi güncellendi.\n",
            "dosya.md": "# Dosya\nDosya konumu arşiv klasöründe.\n",
            "kullanici.md": "# Kullanıcı\nKullanıcı yetkileri tanımlandı.\n",
            "sayfa.md": "# Sayfa\nSayfa tasarımı yenilendi.\n",
        }
        for name, body in notes.items():
            self._add(name, body, title=name.removesuffix(".md").capitalize())

        queries = [
            ("sunucusunu", "sunucu.md"),
            ("faturasını", "fatura.md"),
            ("belgesini", "belge.md"),
            ("projesini", "proje.md"),
            ("dosyasını", "dosya.md"),
            ("kullanıcısını", "kullanici.md"),
            ("sayfasını", "sayfa.md"),
        ]
        for query, expected in queries:
            with self.subTest(query=query):
                result = self.store.retrieve(query, explicit=True)
                sources = [r["source"] for r in result["records"]]
                self.assertIn(expected, sources, f"explicit context missed {expected} for {query!r}: {sources}")
                self.assertNotIn("corrected_terms", result)
                strict = passage.context_for(self.store, "claude", query, strict=True)
                self.assertIn(expected, [r["source"] for r in strict["records"]])

    def test_s_roots_and_order_match_base_and_possessive(self):
        self._add("adres.md", "# Adres\nAdres bilgisi ofiste kayıtlı.\n", title="Adres")
        self._add("sunucu.md", "# Sunucu\nSunucu adresi prod-01.\n", title="Sunucu")
        self._add("siparis.md", "# Sipariş\nSiparişi verildi ve kargoya çıktı.\n", title="Sipariş")

        adresi = self.store.retrieve("adresi", explicit=True)
        self.assertIn("adres.md", [r["source"] for r in adresi["records"]])
        self.assertIn("sunucu.md", [r["source"] for r in adresi["records"]])

        siparisini = self.store.retrieve("siparişini", explicit=True)
        self.assertEqual([r["source"] for r in siparisini["records"]], ["siparis.md"])

    def test_genitive_on_four_letter_vowel_root_respects_frequency_and_n_roots(self):
        self._add("kira.md", "# Kira\nKira bedeli aylık ödenir.\n", title="Kira")
        self._add("alti.md", "# Altı\nAltı madde incelendi.\n", title="Altı")
        self._add("altin.md", "# Altın\nAltın fiyatı yükseldi.\n", title="Altın")

        kiranin = self.store.retrieve("kiranın", explicit=True)
        self.assertEqual([r["source"] for r in kiranin["records"]], ["kira.md"])

        altinin = self.store.retrieve("altının", explicit=True)
        self.assertNotIn("alti.md", [r["source"] for r in altinin["records"]])

    def test_everyday_root_konu_requires_possessive_spelling(self):
        self._add("konular.md", "# Liste\nToplantıda üç konu konuşuldu.\n", title="Liste")
        self._add("tez.md", "# Tez\nTez konusu: veri yapıları.\n", title="Tez")

        found = [r["source"] for r in self.store.retrieve("tezimin konusunu", explicit=True)["records"]]
        self.assertIn("tez.md", found)

    def test_aliases_match_case_roots(self):
        self._add("panel.md", "# Panel\nİç yönetim ekranı.\n", title="Panel", aliases=["Fatura merkezi"])
        found = [r["source"] for r in self.store.retrieve("faturasını", explicit=True)["records"]]
        self.assertEqual(found, ["panel.md"])

    def test_case_roots_do_not_change_non_explicit_retrieve(self):
        self._add("sunucu.md", "# Sunucu\nSunucu adresi prod-01.\n", title="Sunucu")
        self.assertEqual(self.store.retrieve("sunucusunu", explicit=False)["records"], [])

    def test_case_roots_do_not_override_not_roots_in_s(self):
        self._add("kuru.md", "# Kuru\nKuru üzüm stokta var.\n", title="Kuru")
        self._add("elma.md", "# Elma\nElma ağacı bahçede.\n", title="Elma")
        self.assertEqual(v3._s_roots("elması"), {})
        self.assertEqual(v3._s_roots("kendisi"), {})
        found = [r["source"] for r in self.store.retrieve("elması", explicit=True)["records"]]
        self.assertEqual(found, ["elma.md"])
        self._add("olmasin.md", "# Yasak\nBu olmasın.\n", title="Yasak")
        self.assertEqual(v3._s_roots("olması"), {})

    def test_case_roots_preserve_task_field_only_no_due_boost(self):
        self._add(
            "tasks/overdue.md",
            "Genel not.\n",
            title="Görev",
            kind="task",
            status="active",
            due_at="2020-01-01",
            summary="Sunucu bakımı",
        )
        self._add("sunucu.md", "# Sunucu\nSunucu adresi prod-01.\n", title="Sunucu", updated_at="2026-01-01")
        result = self.store.retrieve("sunucusunu", explicit=True, today="2026-12-26")
        self.assertEqual(result["records"][0]["source"], "sunucu.md")

    def test_case_roots_do_not_bypass_blank_person_form(self):
        self._add(
            v3.MemoryStore.PERSON_TEMPLATE,
            "<!-- sunucu -->\n## Sunucu\n",
        )
        result = self.store.retrieve("sunucusunu", explicit=True)
        self.assertEqual(result["records"], [])

    def test_turkish_uppercase_i_and_sitesini_without_typo_correction(self):
        self._add("site.md", "# Site\nSite yayına alındı.\n", title="Site")
        result = self.store.retrieve("SİTESİNİ", explicit=True)
        self.assertEqual([r["source"] for r in result["records"]], ["site.md"])
        self.assertNotIn("corrected_terms", result)


if __name__ == "__main__":
    unittest.main()
