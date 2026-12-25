"""restore_journals must reject a redirected .beyin-note-write parent directory (junction/symlink)."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_writelog as writelog


def _make_junction(link_path: Path, target_path: Path) -> bool:
    if os.name != "nt":
        return False
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
        capture_output=True,
        text=True,
    )
    return proc.returncode == 0


def _remove_junction(link_path: Path) -> None:
    if not link_path.exists() and not link_path.is_symlink():
        return
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "rmdir", str(link_path)], capture_output=True)
    else:
        link_path.unlink(missing_ok=True)


class WritelogJournalParentJunctionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="beyin-writelog-parent-junction-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.vault = self.tmp / "vault"
        self.outside = self.tmp / "outside"
        self.vault.mkdir()
        self.outside.mkdir()

    def test_restore_journals_rejects_redirected_note_write_parent(self):
        plan_id = "a" * 64
        journal_dir = self.outside / "session-undo" / plan_id
        journal_dir.mkdir(parents=True)
        outside_tx = {
            "status": "pending",
            "selection": {
                "vault": str(self.vault),
                "index": "0" * 32,
                "audience": "internal",
                "session": "1" * 24,
                "client": "claude",
                "selected_note": "notes/secret.md",
                "entries": [{"source": "notes/secret.md", "action": "restore", "before": "b" * 64, "target": "c" * 64}],
            },
        }
        (journal_dir / "transaction.json").write_text(json.dumps(outside_tx), encoding="utf-8")

        link_path = self.vault / ".beyin-note-write"
        if os.name == "nt":
            if not _make_junction(link_path, self.outside):
                self.skipTest("NTFS junction unavailable")
        else:
            try:
                link_path.symlink_to(self.outside, target_is_directory=True)
            except OSError:
                self.skipTest("symlink unavailable")
        self.addCleanup(_remove_junction, link_path)

        blocking, foreign = writelog.restore_journals(self.vault, {"notes/secret.md"})
        # Must fail closed without reading the external plan_id or its selection.
        self.assertEqual(blocking, [("session-undo", None)])
        self.assertEqual(foreign, [])
        self.assertNotIn(plan_id, [name for name, _ in blocking])


if __name__ == "__main__":
    unittest.main()
