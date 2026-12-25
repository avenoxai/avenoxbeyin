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

import beyin_v3_writelog as writelog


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


class WritelogJunctionEscapeTest(unittest.TestCase):
    def test_inside_rejects_junction_pointing_inside_vault_private_dir(self):
        with tempfile.TemporaryDirectory(prefix="avx-wl-junc-") as tmp:
            vault = Path(tmp) / "vault"
            private_dir = vault / "private"
            private_dir.mkdir(parents=True)
            secret_file = private_dir / "secret.md"
            secret_file.write_text("top secret\n", encoding="utf-8")

            junction = vault / "public_alias"
            if not _make_junction(junction, private_dir):
                self.skipTest("Could not create junction/symlink")
            try:
                result = writelog.inside(vault, "public_alias/secret.md")
            finally:
                _remove_junction(junction)

            self.assertIsNone(result)

    def test_inside_accepts_regular_file(self):
        with tempfile.TemporaryDirectory(prefix="avx-wl-ok-") as tmp:
            vault = Path(tmp) / "vault"
            (vault / "notes").mkdir(parents=True)
            note = vault / "notes" / "ok.md"
            note.write_text("hello\n", encoding="utf-8")

            result = writelog.inside(vault, "notes/ok.md")
            self.assertEqual(result, note.resolve())

    def test_connect_bound_database_rejects_junction_parent(self):
        with tempfile.TemporaryDirectory(prefix="avx-wl-db-") as tmp:
            base = Path(tmp)
            vault = base / "vault"
            real_state = base / "outside_state"
            vault.mkdir()
            real_state.mkdir()
            junction_state = base / "state_junction"
            if not _make_junction(junction_state, real_state):
                self.skipTest("Could not create junction/symlink")
            store = SimpleNamespace(
                vault_root=vault.resolve(),
                index_id="a" * 32,
                vault_binding=str(vault.resolve()),
            )
            try:
                with self.assertRaises(ValueError):
                    with writelog.connect_bound_database(
                        store, junction_state / "writes.sqlite3", write=True
                    ):
                        pass
            finally:
                _remove_junction(junction_state)


if __name__ == "__main__":
    unittest.main()
