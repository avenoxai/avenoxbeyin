from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_compact as cmp


class CompactKararlarEolTest(unittest.TestCase):
    def test_preserves_existing_crlf_when_source_is_lf(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp).resolve()
            target = vault / "companion"
            target.mkdir()
            ledger = target / "Kararlar.md"
            ledger.write_bytes(
                b'---\r\n{"kind": "note", "visibility": "internal", "remote_allowed": false}\r\n---\r\n# Kararlar\r\n'
            )
            added = cmp._record_decisions(
                target,
                vault,
                [("## 2026-12-25", "- **Karar:** CRLF korunmali")],
                "companion/Ar\u015fiv/Last-Session-2026-12.md",
                "\n",
                source_relative="companion/Last-Session.md",
            )
            self.assertEqual(added, 1)
            raw = ledger.read_bytes()
            self.assertGreater(raw.count(b"\r\n"), 4)
            self.assertEqual(raw.replace(b"\r\n", b"").count(b"\n"), 0)

    def test_preserves_existing_lf_when_source_is_crlf(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp).resolve()
            target = vault / "companion"
            target.mkdir()
            ledger = target / "Kararlar.md"
            ledger.write_bytes(
                b'---\n{"kind": "note", "visibility": "internal", "remote_allowed": false}\n---\n# Kararlar\n'
            )
            added = cmp._record_decisions(
                target,
                vault,
                [("## 2026-12-25", "- **Karar:** LF korunmali")],
                "companion/Ar\u015fiv/Last-Session-2026-12.md",
                "\r\n",
                source_relative="companion/Last-Session.md",
            )
            self.assertEqual(added, 1)
            raw = ledger.read_bytes()
            self.assertEqual(raw.count(b"\r\n"), 0)
            self.assertGreater(raw.count(b"\n"), 4)


if __name__ == "__main__":
    unittest.main()
