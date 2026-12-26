"""extras/hivemind: deleting a ledger line must not be blocked by gizli_tara on the removed text."""
import re
import unittest

from tests.v3_extras_hivemind_test import HAS_GIT, Hives

SECRET_LINE = "siparis no 12345678901"
NORMAL_LINE = "normal olgu."


@unittest.skipUnless(HAS_GIT, "git is required")
class DefterSilGizliTaraTest(Hives, unittest.TestCase):
    def draft_id(self, output):
        return re.search(r"Taslak kimliği: ([0-9a-f]{8})\.", output).group(1)

    def test_defter_sil_removes_line_matching_secret_pattern(self):
        self.by_hand("defter/ayse.md", f"{SECRET_LINE}\n{NORMAL_LINE}\n")
        drafted = self.hive(self.a, "defter", "--sil", "1").stdout
        sent = self.hive(self.a, "gonder", "--taslak", self.draft_id(drafted))
        self.assertIn("Defter güncellendi", sent.stdout)
        self.assertEqual(self.raw("defter/ayse.md").decode("utf-8"), f"{NORMAL_LINE}\n")

    def test_defter_ekle_still_blocks_secret_pattern(self):
        refused = self.hive(self.a, "defter", "--ekle", SECRET_LINE, ok=False)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("kabul edilmedi", refused.stderr)


if __name__ == "__main__":
    unittest.main()
