import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_projections as projections


def _make_junction(link: Path, target: Path) -> bool:
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        return proc.returncode == 0
    try:
        link.symlink_to(target, target_is_directory=True)
        return True
    except OSError:
        return False


def _remove_junction(link: Path) -> None:
    if not os.path.lexists(link):
        return
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True)
    else:
        try:
            link.unlink()
        except OSError:
            pass


class ProjectionsJunctionEscapeTest(unittest.TestCase):
    def test_present_receipt_names_rejects_junction_receipts_dir(self):
        with tempfile.TemporaryDirectory(prefix="avx-proj-junc-") as tmp:
            base = Path(tmp)
            vault = base / "vault"
            outside = base / "outside_receipts"
            vault.mkdir()
            outside.mkdir()
            (outside / "leaked.md").write_text("secret\n", encoding="utf-8")

            receipts_link = vault / "receipts"
            if not _make_junction(receipts_link, outside):
                self.skipTest("Could not create junction/symlink")
            engine = SimpleNamespace(root=vault.resolve())
            try:
                names = projections._present_receipt_names(engine)
            finally:
                _remove_junction(receipts_link)

            self.assertEqual(names, set())

    def test_plain_vault_file_rejects_junction_inside_vault(self):
        with tempfile.TemporaryDirectory(prefix="avx-proj-plain-") as tmp:
            vault = Path(tmp) / "vault"
            private_dir = vault / "private"
            private_dir.mkdir(parents=True)
            (private_dir / "abc.md").write_text("secret\n", encoding="utf-8")

            receipts_link = vault / "receipts"
            if not _make_junction(receipts_link, private_dir):
                self.skipTest("Could not create junction/symlink")
            try:
                self.assertFalse(
                    projections._plain_vault_file(vault.resolve(), "receipts/abc.md")
                )
            finally:
                _remove_junction(receipts_link)


if __name__ == "__main__":
    unittest.main()
