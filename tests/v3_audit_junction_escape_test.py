"""Regression tests for Windows NTFS junction escapes in beyin_v3_audit."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_audit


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


class AuditJunctionEscapeTest(unittest.TestCase):
    def test_scan_audit_candidates_skips_junction_directory(self):
        with tempfile.TemporaryDirectory(prefix="kasa-ornek-audit-") as tmp:
            base = Path(tmp)
            vault = base / "kasa-ornek"
            outside = base / "outside"
            vault.mkdir()
            outside.mkdir()

            (vault / "local.md").write_text(
                "---\nid: local-1\ntitle: Local Note\nstatus: active\n---\nInside vault.\n",
                encoding="utf-8",
            )
            (outside / "secret.md").write_text(
                "---\nid: secret-1\ntitle: Outside Secret\nstatus: active\n---\nOutside vault.\n",
                encoding="utf-8",
            )

            link = vault / "ext-junc"
            _make_dir_link(link, outside)
            try:
                candidates = beyin_v3_audit.scan_audit_candidates(vault)
            finally:
                _remove_dir_link(link)

            ids = [c.get("id") for c in candidates]
            self.assertIn("local-1", ids)
            self.assertNotIn("secret-1", ids)


if __name__ == "__main__":
    unittest.main()
