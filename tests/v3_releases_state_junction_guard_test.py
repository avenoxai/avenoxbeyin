"""Regression tests for beyin_v3_releases.py NTFS junction/reparse state guards."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
RELEASES_SCRIPT = ROOT / "template" / ".claude" / "scripts" / "beyin_v3_releases.py"


def _load_releases():
    spec = importlib.util.spec_from_file_location("beyin_v3_releases_junc_test", RELEASES_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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
        link.unlink(missing_ok=True)


class ReleasesStateJunctionGuardTest(unittest.TestCase):
    def setUp(self):
        self.releases = _load_releases()

    def test_read_json_rejects_junction_state_dir(self):
        with tempfile.TemporaryDirectory(prefix="avx-rel-read-junc-") as tmp:
            root = Path(tmp)
            outside = root / "outside"
            outside.mkdir()
            (outside / "release-preferences.json").write_text(
                '{"schema": 1, "notifications": true}', encoding="utf-8"
            )
            state = root / "state"
            if not _make_junction(state, outside):
                self.skipTest("junction/symlink creation unavailable")
            try:
                with self.assertRaises(self.releases.ReleaseError):
                    self.releases.read_json(state / "release-preferences.json")
            finally:
                _remove_junction(state)

    def test_atomic_json_rejects_junction_state_dir(self):
        with tempfile.TemporaryDirectory(prefix="avx-rel-write-junc-") as tmp:
            root = Path(tmp)
            outside = root / "outside"
            outside.mkdir()
            state = root / "state"
            if not _make_junction(state, outside):
                self.skipTest("junction/symlink creation unavailable")
            try:
                with self.assertRaises(self.releases.ReleaseError):
                    self.releases.atomic_json(
                        state / "release-preferences.json",
                        {"schema": 1, "notifications": False},
                    )
                self.assertFalse((outside / "release-preferences.json").exists())
            finally:
                _remove_junction(state)

    def test_coordination_rejects_junction_state_dir(self):
        with tempfile.TemporaryDirectory(prefix="avx-rel-db-junc-") as tmp:
            root = Path(tmp)
            outside = root / "outside"
            outside.mkdir()
            state = root / "state"
            if not _make_junction(state, outside):
                self.skipTest("junction/symlink creation unavailable")
            try:
                with self.assertRaises(self.releases.ReleaseError):
                    with self.releases.coordination(state):
                        pass
                self.assertFalse((outside / "release-notices.sqlite3").exists())
            finally:
                _remove_junction(state)

    def test_session_start_does_not_spawn_for_junction_state_dir(self):
        with tempfile.TemporaryDirectory(prefix="avx-rel-spawn-junc-") as tmp:
            root = Path(tmp)
            vault = root / "vault"
            outside = root / "outside"
            vault.mkdir()
            outside.mkdir()
            state = root / "state"
            if not _make_junction(state, outside):
                self.skipTest("junction/symlink creation unavailable")
            try:
                with mock.patch.object(self.releases.subprocess, "Popen") as popen:
                    result = self.releases.session_start(vault, state)
                self.assertEqual(result, "")
                popen.assert_not_called()
            finally:
                _remove_junction(state)

    def test_regular_state_dir_roundtrip_works(self):
        with tempfile.TemporaryDirectory(prefix="avx-rel-ok-") as tmp:
            state = Path(tmp) / "state"
            self.releases.atomic_json(
                state / "release-preferences.json",
                {"schema": 1, "notifications": False},
            )
            loaded = self.releases.read_json(state / "release-preferences.json")
            self.assertEqual(loaded, {"schema": 1, "notifications": False})
            with self.releases.coordination(state) as db:
                db.execute("INSERT OR REPLACE INTO claims VALUES ('worker', 1.0)")


if __name__ == "__main__":
    unittest.main()
