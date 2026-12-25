"""Regression tests for UTF-8 BOM handling in beyin_v3_update.current_version()."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"))
import beyin_v3_update


class UpdateVersionBomTests(unittest.TestCase):
    def test_current_version_accepts_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            vault.mkdir()
            (vault / ".beyin-version").write_bytes(b"\xef\xbb\xbf3.34.0\n")
            self.assertEqual(beyin_v3_update.current_version(vault), "3.34.0")

    def test_current_version_accepts_utf8_bom_with_crlf(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            vault.mkdir()
            (vault / ".beyin-version").write_bytes(b"\xef\xbb\xbf3.34.0\r\n")
            self.assertEqual(beyin_v3_update.current_version(vault), "3.34.0")

    def test_current_version_still_rejects_invalid_bom_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            vault.mkdir()
            (vault / ".beyin-version").write_bytes(b"\xef\xbb\xbfnot-a-version\n")
            with self.assertRaisesRegex(ValueError, r"\.beyin-version is damaged"):
                beyin_v3_update.current_version(vault)


if __name__ == "__main__":
    unittest.main()
