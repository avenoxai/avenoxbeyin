"""Regression tests for Windows NTFS junction escapes in beyin_v3_lint."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_lint


def _make_dir_link(link: Path, target: Path) -> None:
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
        )
    else:
        link.symlink_to(target, target_is_directory=True)


def _remove_dir_link(link: Path) -> None:
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "rmdir", str(link)], check=False, capture_output=True)
    elif link.is_symlink():
        link.unlink()


class LintJunctionEscapeTest(unittest.TestCase):
    def test_build_vault_index_skips_junction_attachments_and_receipts(self):
        with tempfile.TemporaryDirectory(prefix="kasa-ornek-lint-") as tmp:
            base = Path(tmp)
            vault = base / "kasa-ornek"
            outside = base / "outside"
            outside_receipts = base / "outside-receipts"
            vault.mkdir()
            outside.mkdir()
            outside_receipts.mkdir()

            (vault / "local.pdf").write_bytes(b"LOCAL_PDF")
            (vault / "local.md").write_text(
                "---\nid: local-1\ntitle: Local Note\n---\nInside vault.\n",
                encoding="utf-8",
            )
            (outside / "secret.pdf").write_bytes(b"SECRET_PDF")
            (outside_receipts / "ext.md").write_text("OUTSIDE_RECEIPT", encoding="utf-8")

            junc = vault / "ext-junc"
            rec_junc = vault / "receipts"
            _make_dir_link(junc, outside)
            _make_dir_link(rec_junc, outside_receipts)
            try:
                index = beyin_v3_lint.build_vault_index(vault)
                receipts = beyin_v3_lint._receipt_targets(vault)
            finally:
                _remove_dir_link(junc)
                _remove_dir_link(rec_junc)

            self.assertIn("local.pdf", index["attachments"])
            self.assertNotIn("secret.pdf", index["attachments"])
            self.assertEqual(receipts, {})

    def test_generate_moc_skips_junction_directory(self):
        with tempfile.TemporaryDirectory(prefix="kasa-ornek-moc-") as tmp:
            base = Path(tmp)
            vault = base / "kasa-ornek"
            knowledge = vault / "knowledge"
            outside = base / "outside"
            knowledge.mkdir(parents=True)
            outside.mkdir()

            (knowledge / "local.md").write_text(
                "---\nid: local-1\ntitle: Local Note\n---\nInside.\n",
                encoding="utf-8",
            )
            (outside / "secret.md").write_text(
                "---\nid: secret-1\ntitle: Outside Secret\n---\nOutside.\n",
                encoding="utf-8",
            )

            junc = knowledge / "ext-junc"
            _make_dir_link(junc, outside)
            try:
                beyin_v3_lint._generate_moc(vault, target_folder="knowledge", moc_filename="MOC.md")
            finally:
                _remove_dir_link(junc)

            moc_text = (knowledge / "MOC.md").read_text(encoding="utf-8")
            self.assertIn("Local Note", moc_text)
            self.assertNotIn("Outside Secret", moc_text)


if __name__ == "__main__":
    unittest.main()
