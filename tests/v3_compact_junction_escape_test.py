"""Real NTFS junction (mklink /J) escape tests for beyin_v3_compact."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_compact as compact


def _make_junction(link: Path, target: Path) -> None:
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        link.symlink_to(target, target_is_directory=True)


def _remove_junction(link: Path) -> None:
    if not link.exists() and not link.is_symlink():
        return
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "rmdir", str(link)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        link.unlink()


class CompactJunctionEscapeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="avx-compact-junction-")
        self.base = Path(self._tmp.name)
        self.vault = self.base / "vault"
        self.companion = self.vault / "companion"
        self.in_vault_target = self.vault / "other"
        self.outside_target = self.base / "outside"
        self.fake_home = self.base / "home"
        for folder in (
            self.companion,
            self.in_vault_target,
            self.outside_target,
            self.fake_home,
        ):
            folder.mkdir(parents=True, exist_ok=True)
        self._env = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.fake_home),
                "USERPROFILE": str(self.fake_home),
                "APPDATA": str(self.fake_home / "AppData" / "Roaming"),
            },
            clear=False,
        )
        self._env.start()
        (self.in_vault_target / "Threads.md").write_text("# Target\n", encoding="utf-8")
        (self.in_vault_target / "2026-12.md").write_text("# Archive\n", encoding="utf-8")
        (self.outside_target / "ext.md").write_text("# Outside\n", encoding="utf-8")
        self.j_in = self.companion / "Arşiv"
        self.j_out = self.companion / "OutLink"
        _make_junction(self.j_in, self.in_vault_target)
        _make_junction(self.j_out, self.outside_target)

    def tearDown(self) -> None:
        _remove_junction(self.j_in)
        _remove_junction(self.j_out)
        self._env.stop()
        self._tmp.cleanup()

    def test_inside_rejects_in_vault_and_outside_junctions(self) -> None:
        resolved_vault = self.vault.resolve()
        for candidate in (
            self.j_in / "2026-12.md",
            self.j_out / "ext.md",
        ):
            with self.subTest(path=str(candidate)):
                with self.assertRaises(ValueError):
                    compact._inside(candidate, resolved_vault)

    def test_archive_text_rejects_in_vault_junction(self) -> None:
        with self.assertRaises(ValueError):
            compact._archive_text(self.vault.resolve(), Path("companion/Arşiv/2026-12.md"))

    def test_threads_check_rejects_junction_parent(self) -> None:
        with self.assertRaises(ValueError):
            compact._threads_check(self.j_in, self.vault.resolve())

    def test_compact_lock_rejects_junction_lock_path(self) -> None:
        j_lock = self.in_vault_target / compact.LOCK_NAME
        j_lock.mkdir(parents=True, exist_ok=True)
        # Replace lock_path target check: point a junction at a dir named LOCK_NAME
        lock_parent = self.vault / "lockdir"
        lock_parent.mkdir(parents=True, exist_ok=True)
        lock_junc = lock_parent / compact.LOCK_NAME
        _make_junction(lock_junc, self.outside_target)
        try:
            with self.assertRaises(compact._LockError):
                with compact._compact_lock(lock_parent):
                    pass
        finally:
            _remove_junction(lock_junc)


if __name__ == "__main__":
    unittest.main()
