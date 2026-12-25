import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import graf_kontrol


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


class GrafJunctionEscapeTest(unittest.TestCase):
    def test_junction_outside_vault_is_not_scanned_or_leaked(self):
        with tempfile.TemporaryDirectory(prefix="avx-graf-junc-") as tmp:
            base = Path(tmp)
            vault = base / "vault"
            outside = base / "outside"
            vault.mkdir()
            outside.mkdir()

            (vault / "safe.md").write_text("See [[other]].\n", encoding="utf-8")
            (vault / "other.md").write_text("Normal note.\n", encoding="utf-8")
            (outside / "secret.md").write_text(
                "Leak [[outside-broken-target]].\n", encoding="utf-8"
            )

            junction = vault / "linked_outside"
            if not _make_junction(junction, outside):
                self.skipTest("Could not create junction/symlink")
            try:
                total, broken, orphans = graf_kontrol.tara(vault)
            finally:
                _remove_junction(junction)

            self.assertEqual(total, 2)
            self.assertEqual(broken, [])
            orphan_names = {p.as_posix() for p in orphans}
            self.assertNotIn("linked_outside/secret.md", orphan_names)

    def test_junction_to_skipped_dir_is_not_scanned(self):
        with tempfile.TemporaryDirectory(prefix="avx-graf-skip-") as tmp:
            base = Path(tmp)
            vault = base / "vault"
            skipped = vault / ".claude" / "notes"
            skipped.mkdir(parents=True)

            (vault / "safe.md").write_text("Hello.\n", encoding="utf-8")
            (skipped / "internal.md").write_text(
                "Hidden [[internal-missing]].\n", encoding="utf-8"
            )

            junction = vault / "alias_claude"
            if not _make_junction(junction, skipped):
                self.skipTest("Could not create junction/symlink")
            try:
                total, broken, orphans = graf_kontrol.tara(vault)
            finally:
                _remove_junction(junction)

            self.assertEqual(total, 1)
            self.assertEqual(broken, [])
            self.assertEqual([p.as_posix() for p in orphans], ["safe.md"])


if __name__ == "__main__":
    unittest.main()
