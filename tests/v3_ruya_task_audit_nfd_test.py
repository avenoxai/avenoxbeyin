"""Regression tests for NFD Turkish marker matching in extras/ruya/task_audit.py."""

import importlib.util
from pathlib import Path
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "extras" / "ruya" / "task_audit.py"


def _load_task_audit():
    spec = importlib.util.spec_from_file_location("ruya_task_audit_nfd", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RuyaTaskAuditNfdTests(unittest.TestCase):
    def test_inventory_detects_nfd_turkish_open_item_markers(self):
        mod = _load_task_audit()
        nfd_line = unicodedata.normalize("NFD", "açık iş: rapor taslağını güncelle")
        nfc_line = unicodedata.normalize("NFC", "açık iş: rapor taslağını güncelle")

        nfd_items = mod.inventory({"n1": nfd_line})
        nfc_items = mod.inventory({"n1": nfc_line})

        self.assertEqual(len(nfc_items), 1)
        self.assertEqual(len(nfd_items), 1)
        self.assertEqual(nfd_items[0]["source"], "n1")
        self.assertEqual(nfd_items[0]["line"], 1)

    def test_inventory_ignores_completed_nfd_marker(self):
        mod = _load_task_audit()
        nfd_done = unicodedata.normalize("NFD", "- [x] açık iş: tamamlandı")
        self.assertEqual(mod.inventory({"n1": nfd_done}), [])


if __name__ == "__main__":
    unittest.main()
