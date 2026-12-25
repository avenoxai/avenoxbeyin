"""Regression tests for Windows NTFS junction escapes in beyin_v3_continuity."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3
import beyin_v3_continuity as continuity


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
class ContinuityJunctionEscapeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="avx-continuity-jct-")
        self.base = Path(self.tmp.name)
        self.vault = self.base / "vault"
        self.state = self.base / "state"
        self.outside = self.base / "outside"
        self.vault.mkdir()
        self.state.mkdir()
        self.outside.mkdir()

    def tearDown(self):
        _remove_junction(self.state / "topic-refs")
        self.tmp.cleanup()

    def test_remember_refuses_topic_refs_junction_and_preserves_external_json(self):
        for i in range(continuity.MAX_SESSIONS + 2):
            (self.outside / f"keep-{i:03d}.json").write_text('{"keep": true}', encoding="utf-8")
        _make_junction(self.state / "topic-refs", self.outside)

        note_text = "Deployment checklist notes for service release."
        note = self.vault / "notes" / "deploy.md"
        note.parent.mkdir(parents=True)
        note.write_text(note_text, encoding="utf-8")
        sha = hashlib.sha256(note_text.encode("utf-8")).hexdigest()
        record = {
            "id": "note-deploy",
            "source": "notes/deploy.md",
            "project": None,
            "revision": 1,
            "source_sha256": sha,
            "text": note_text,
        }
        store = beyin_v3.MemoryStore(self.state, self.vault)
        store.ingest(record)
        delivered = {"records": [record]}

        continuity.remember(store, "claude", "session-1", "deployment checklist", delivered)

        remaining = sorted(p.name for p in self.outside.glob("*.json"))
        self.assertEqual(
            len(remaining),
            continuity.MAX_SESSIONS + 2,
            "remember() must not write to or prune files through an NTFS junction",
        )
        self.assertIsNone(continuity._path(store, "claude", "session-1", create=False))


if __name__ == "__main__":
    unittest.main()
