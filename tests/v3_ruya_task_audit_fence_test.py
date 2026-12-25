"""Liste dışına çıkan kod bloklarında açık iş sayımı."""

import importlib.util
from pathlib import Path
import unittest


class RuyaTaskAuditFenceTests(unittest.TestCase):
    def test_unindented_fence_starts_a_new_block_after_list(self):
        path = Path(__file__).resolve().parents[1] / "extras" / "ruya" / "task_audit.py"
        spec = importlib.util.spec_from_file_location("ruya_task_audit_fence", path)
        audit = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(audit)

        for fence in ("```", "~~~"):
            with self.subTest(fence=fence):
                note = (
                    f"- {fence}text\n"
                    "  Örnek metin\n"
                    f"{fence}\n"
                    "- [ ] Örnek görev\n"
                    f"{fence}\n"
                    "- [ ] Taslağı gözden geçir\n"
                    "Bekliyor: Yayın onayı"
                )
                items = audit.inventory({"n": note})
                self.assertEqual([item["line"] for item in items], [6, 7])
