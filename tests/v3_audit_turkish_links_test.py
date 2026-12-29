import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_audit as audit

SHARED_BODY = (
    "mimari veritabani yedekleme replikasyon performans izleme kuyruk "
    "yapilandirma bellek limiti dagitim sureci"
)


class AuditTurkishLinksTest(unittest.TestCase):
    def test_wikilink_lowercase_i_matches_turkish_dotted_capital_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "notes").mkdir()
            (vault / "notes" / "İstanbul-Notu.md").write_text(
                f"---\ntitle: İstanbul Notu\n---\n{SHARED_BODY}\n",
                encoding="utf-8",
            )
            (vault / "notes" / "Ozet.md").write_text(
                f"---\ntitle: Özet\n---\nDetay: [[istanbul-notu]]\n{SHARED_BODY}\n",
                encoding="utf-8",
            )
            report = audit.audit_memory(vault)
            self.assertEqual(report["linked_pairs_skipped"], 1)
            self.assertEqual(report["findings"], [])

    def test_wikilink_turkish_dotted_capital_matches_lowercase_i_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "notes").mkdir()
            (vault / "notes" / "istanbul-notu.md").write_text(
                f"---\ntitle: istanbul notu\n---\n{SHARED_BODY}\n",
                encoding="utf-8",
            )
            (vault / "notes" / "Ozet.md").write_text(
                f"---\ntitle: Özet\n---\nDetay: [[İstanbul-Notu]]\n{SHARED_BODY}\n",
                encoding="utf-8",
            )
            report = audit.audit_memory(vault)
            self.assertEqual(report["linked_pairs_skipped"], 1)
            self.assertEqual(report["findings"], [])

    def test_markdown_link_matches_turkish_dotted_capital_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "notes").mkdir()
            (vault / "notes" / "İzmir-Plan.md").write_text(
                f"---\ntitle: İzmir Plan\n---\n{SHARED_BODY}\n",
                encoding="utf-8",
            )
            (vault / "notes" / "Ozet.md").write_text(
                f"---\ntitle: Özet\n---\nDetay: [plan](izmir-plan.md)\n{SHARED_BODY}\n",
                encoding="utf-8",
            )
            report = audit.audit_memory(vault)
            self.assertEqual(report["linked_pairs_skipped"], 1)
            self.assertEqual(report["findings"], [])

    def test_unlinked_and_dotless_i_notes_are_not_falsely_linked(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "notes").mkdir()
            (vault / "notes" / "kır.md").write_text(
                f"---\ntitle: Kır\n---\n{SHARED_BODY}\n",
                encoding="utf-8",
            )
            (vault / "notes" / "Ozet.md").write_text(
                f"---\ntitle: Özet\n---\nAlakasiz: [[kir]]\n{SHARED_BODY}\n",
                encoding="utf-8",
            )
            report = audit.audit_memory(vault)
            self.assertEqual(report["linked_pairs_skipped"], 0)
            self.assertEqual(len(report["findings"]), 1)


if __name__ == "__main__":
    unittest.main()
