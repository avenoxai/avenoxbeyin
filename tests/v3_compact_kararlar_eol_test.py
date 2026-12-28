from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_compact as cmp


class CompactKararlarEolTest(unittest.TestCase):
    def test_decision_append_uses_the_ledgers_own_line_endings(self):
        vault = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        target = vault / "companion"
        target.mkdir()
        ledger = target / "Kararlar.md"
        for eol, source in (("\r\n", "\n"), ("\n", "\r\n")):
            with self.subTest(eol=eol):
                head = '---\n{"kind":"note","visibility":"internal","remote_allowed":false}\n---\n# Kararlar\n'
                before = head.replace("\n", eol).encode()
                ledger.write_bytes(before)
                added = cmp._record_decisions(target, vault, [("## 2026-12-25", "- **Karar:** deneme")],
                                              "companion/Arşiv/Last-Session-2026-12.md", source,
                                              source_relative="companion/Last-Session.md")
                raw = ledger.read_bytes()
                self.assertEqual(added, 1)
                self.assertTrue(raw.startswith(before))
                self.assertIn(b"deneme", raw)
                self.assertGreater(raw.count(eol.encode()), 4)
                self.assertNotRegex(raw.replace(eol.encode(), b""), rb"[\r\n]")


if __name__ == "__main__":
    unittest.main()
