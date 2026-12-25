"""Regression tests for Windows NTFS junction escapes in beyin_v3_hook_done."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3
import beyin_v3_hook_done as hook_done


def _make_junction(link_path: Path, target_path: Path) -> None:
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"mklink /J failed: {proc.stdout} {proc.stderr}")


def _remove_junction(link_path: Path) -> None:
    if os.path.lexists(link_path):
        subprocess.run(["cmd", "/c", "rmdir", str(link_path)], capture_output=True, check=False)


@unittest.skipUnless(os.name == "nt", "Windows NTFS junction regression test")
class HookDoneJunctionEscapeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="avx-hook-done-jct-")
        self.base = Path(self.tmp.name)
        self.vault = self.base / "vault"
        self.state = self.base / "state"
        self.outside = self.base / "outside"
        self.vault.mkdir()
        self.state.mkdir()
        self.outside.mkdir()

    def tearDown(self):
        _remove_junction(self.state / "hook-done")
        self.tmp.cleanup()

    def _write_marker(self, directory: Path, seed: str, age_seconds: int = 10 * 86400) -> Path:
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
        marker = directory / f"{digest}.json"
        marker.write_text(json.dumps({"harness": "claude", "event": "SessionStart"}), encoding="utf-8")
        old_time = time.time() - age_seconds
        os.utime(marker, (old_time, old_time))
        return marker

    def test_prune_and_summary_ignore_hook_done_junction(self):
        external_marker = self._write_marker(self.outside, "external-event-1")
        _make_junction(self.state / "hook-done", self.outside)

        store = beyin_v3.MemoryStore(self.state, self.vault)
        removed = hook_done.prune(store)
        summary = hook_done.summary(self.state, ("claude",))

        self.assertEqual(removed, 0)
        self.assertTrue(external_marker.exists(), "prune() must not unlink files through an NTFS junction")
        self.assertEqual(summary["acknowledged_events"], 0)
        self.assertEqual(summary["lifecycle"]["claude"]["status"], "never_seen")
        with closing(sqlite3.connect(self.state / "memory.sqlite3")) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "hook_done_ledger" in tables:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM hook_done_ledger").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
