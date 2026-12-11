"""What a reader delivers must not rest on a stat signature that cannot prove the bytes.

On POSIX st_ctime is the inode change time; on Windows it is the creation time, so a file
rewritten in place with the same size and its mtime set back keeps (size, mtime_ns,
ctime_ns, file id) and only SHA-256 notices.
"""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as v3
import beyin_v3_record_meta as rmeta
import beyin_v3_sync as sync_mod


class SameSizeRewriteTest(unittest.TestCase):
    """A same-size rewrite whose mtime is set back must never be served from the old index."""

    def test_same_size_rewrite_with_restored_mtime_is_stale_before_sync(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / "vault", root / "state"
            vault.mkdir()
            state.mkdir()
            for i in range(24):
                (vault / f"n_{i:02d}.md").write_bytes(f"---\ntitle: N {i}\nvisibility: internal\n---\nBody {i}\n".encode())
            note = vault / "flip.md"
            note.write_bytes("---\ntitle: Flip\nvisibility: internal\n---\nflamingo oldstate\n".encode())
            eng = sync_mod.SyncEngine(vault, state)
            eng.sync()
            time.sleep(2.15)
            eng.sync()
            before = os.stat(note)
            new_text = "---\ntitle: Flip\nvisibility: private \n---\nflamingo newstate\n"
            self.assertEqual(len(new_text.encode()), before.st_size)
            with open(note, "r+", encoding="utf-8", newline="") as handle:
                handle.write(new_text)
            os.utime(note, ns=(before.st_atime_ns, before.st_mtime_ns))
            self.assertEqual(os.stat(note).st_size, before.st_size)
            self.assertEqual(os.stat(note).st_mtime_ns, before.st_mtime_ns)

            ro = v3.MemoryStore(state, vault, read_only=True)
            eligible, stale_count = ro._eligible("internal", None)
            self.assertNotIn("flip.md", {r["source"] for r in eligible})
            self.assertEqual(stale_count, 1)
            ctx = ro.context_for("claude", "flamingo oldstate", explicit=True)
            self.assertNotIn("flip.md", [r["source"] for r in ctx["records"]])

    def test_signatures_do_not_stand_in_for_sha_where_they_cannot_prove_content(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / "vault", root / "state"
            vault.mkdir()
            state.mkdir()
            for i in range(24):
                (vault / f"n_{i:02d}.md").write_bytes(f"---\ntitle: N {i}\nvisibility: internal\n---\nBody {i}\n".encode())
            eng = sync_mod.SyncEngine(vault, state)
            eng.sync()
            time.sleep(2.15)
            eng.sync()
            ro = v3.MemoryStore(state, vault, read_only=True)
            with mock.patch.object(rmeta, "SIGNATURE_PROVES_CONTENT", False), \
                    mock.patch.object(rmeta, "stat_signature", wraps=rmeta.stat_signature) as checks, \
                    mock.patch.object(rmeta, "verify_records_freshness", wraps=rmeta.verify_records_freshness) as fast:
                eligible, stale_count = ro._eligible("internal", None)
            self.assertEqual((len(eligible), stale_count), (24, 0))
            self.assertEqual(checks.call_count, 0)
            self.assertEqual(fast.call_count, 0)


if __name__ == "__main__":
    unittest.main()
