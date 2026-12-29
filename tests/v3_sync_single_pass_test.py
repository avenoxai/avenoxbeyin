"""A sync looks once per scan whether a folder is a link, and looks again before it reads a file."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from v3_package_helpers import temp_has_change_time

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_projections as projections
import beyin_v3_sync as sync_mod


class SyncFolderChecksTest(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.outside, self.moved = base / "vault", base / "outside", base / "moved"
        for sub in ("a", "a/b", "a/b/c", "a/b/d", "a/e/f", "a/e/g"):
            for root, body in ((self.vault, "inside"), (self.outside, "outside")):
                (root / sub).mkdir(parents=True)
                for name in ("note-1.md", "note-2.md", "note-3.md"):
                    (root / sub / name).write_text(f"---\ntitle: T\n---\n{body}\n", encoding="utf-8")
        (self.vault / "receipts").mkdir()
        for day in range(10, 19):
            event = {"event_id": f"evt-{day}", "harness": "claude", "summary": "Done", "refs": ["a/note-1.md"],
                     "created_at": f"2026-12-{day}T10:00:00+00:00"}
            name = hashlib.sha256(event["event_id"].encode()).hexdigest() + ".md"
            (self.vault / "receipts" / name).write_text(projections.render_receipt(event), encoding="utf-8")
        os.utime(self.vault / "receipts", (1_790_000_000, 1_790_000_000))  # no receipt either
        state = base / "state"
        state.mkdir()
        self.engine = sync_mod.SyncEngine(self.vault, state)
        self.enterContext(mock.patch.object(sync_mod, "RACY_WINDOW_NS", 0))  # no note counts as just written
        for _ in range(3):
            self.engine.sync()

    @unittest.skipUnless(temp_has_change_time(), "no change time: every sync reads every note")
    def test_a_warm_sync_looks_at_each_folder_once(self):
        self.assertEqual(len(list((self.vault / "daily" / "v3").glob("*.md"))), 9)
        seen = []
        original = sync_mod._path_redirected

        def spy(path):
            seen.append(os.fspath(path))
            return original(path)

        with mock.patch.object(sync_mod, "_path_redirected", side_effect=spy):
            self.engine.sync()
        self.assertIn(str(self.vault / "a" / "b"), seen)
        self.assertEqual(len(seen), len(set(map(os.path.normcase, seen))), seen)

    def test_a_folder_that_becomes_a_link_during_the_scan_is_not_read(self):
        original, read = sync_mod.SyncEngine._read_source, []

        def swap_after_the_first(path, st):
            read.append(os.path.realpath(path))
            result = original(path, st)
            if len(read) == 1:
                os.rename(self.vault / "a", self.moved)
                try:
                    os.symlink(self.outside / "a", self.vault / "a", target_is_directory=True)
                except OSError as exc:
                    self.skipTest(f"no links here: {exc}")
            return result

        with mock.patch.object(sync_mod.SyncEngine, "_read_source", staticmethod(swap_after_the_first)):
            result = self.engine.sync(full=True)
        self.assertEqual(read[0], str(self.vault / "a" / "note-1.md"))
        self.assertEqual([path for path in read if path.startswith(str(self.outside))], [])
        self.assertIn("a/b/c/note-1.md", {warning["source"] for warning in result["warnings"]})


if __name__ == "__main__":
    unittest.main()
