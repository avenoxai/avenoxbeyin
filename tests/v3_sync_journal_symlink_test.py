"""Regression tests for symlink refusal in beyin_v3_sync.SyncEngine._recover()."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3_sync import SyncEngine


class SyncJournalSymlinkTest(unittest.TestCase):
    def test_recover_refuses_symlinked_journal_entry_without_reading_or_renaming(self):
        with tempfile.TemporaryDirectory(prefix="avx-sync-journal-") as tmp:
            vault = Path(tmp) / "kasa-a"
            state = Path(tmp) / "state-user"
            vault.mkdir()
            state.mkdir()
            outside = Path(tmp) / "outside.json"
            outside.write_text(
                json.dumps(
                    {
                        "source": "note.md",
                        "old_hash": None,
                        "content": "should not be replayed\n",
                        "kind": "note",
                    }
                ),
                encoding="utf-8",
            )
            engine = SyncEngine(vault, state)
            entry = engine.journal / "abcd.json"

            used_real_symlink = False
            try:
                entry.symlink_to(outside)
                used_real_symlink = True
            except OSError:
                entry.write_text(outside.read_text(encoding="utf-8"), encoding="utf-8")

            if used_real_symlink:
                with engine.store._connect() as db:
                    completed, conflicts = engine._recover(db)
            else:
                original_is_symlink = Path.is_symlink

                def fake_is_symlink(path_obj):
                    if path_obj == entry:
                        return True
                    return original_is_symlink(path_obj)

                with patch.object(Path, "is_symlink", autospec=True, side_effect=fake_is_symlink):
                    with engine.store._connect() as db:
                        completed, conflicts = engine._recover(db)

            self.assertEqual(completed, [])
            self.assertEqual(len(conflicts), 1)
            self.assertEqual(conflicts[0]["journal"], "abcd.json")
            self.assertIn("symlink", conflicts[0]["reason"])
            self.assertFalse((vault / "note.md").exists())
            self.assertTrue(outside.exists())


if __name__ == "__main__":
    unittest.main()
