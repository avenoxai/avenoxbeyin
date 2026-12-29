"""Tests for single-pass receipt view planning and per-call redirect caching in sync."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_projections as projections
import beyin_v3_sync as sync_mod
from beyin_v3 import MemoryStore


def _make_vault(tmp):
    vault = Path(tmp) / "vault"
    state = Path(tmp) / "state"
    vault.mkdir()
    state.mkdir()
    (vault / "notes").mkdir()
    for i in range(6):
        (vault / "notes" / f"note-{i}.md").write_text(
            f"---\nid: note-{i}\ntitle: Note {i}\nvisibility: internal\n---\nBody {i}\n",
            encoding="utf-8",
        )
    receipts_dir = vault / "receipts"
    receipts_dir.mkdir()
    for i in range(12):
        event = {
            "event_id": f"evt-{i:03d}",
            "summary": f"Completed step {i}",
            "created_at": f"2026-12-{(i % 9) + 10:02d}T10:00:00+00:00",
            "refs": [f"notes/note-{i % 6}.md", "notes/missing-old.md"],
        }
        (receipts_dir / f"r-{i:03d}.md").write_text(
            "---\n" + "\n".join(f"{k}: {json.dumps(v)}" for k, v in event.items()) + "\n---\n",
            encoding="utf-8",
        )
    return vault, state


class SyncSinglePassReceiptViewsTest(unittest.TestCase):
    def test_sync_reads_receipts_once_for_plan_and_render(self):
        """A single _sync() must not re-parse all receipt payloads twice."""
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = _make_vault(tmp)
            engine = sync_mod.SyncEngine(vault, state)
            engine.sync(full=True)

            calls = []
            orig_plan = projections.receipt_view_plan
            orig_render = sync_mod._receipt_view_contents

            def wrap_plan(*args, **kwargs):
                calls.append(("plan", kwargs.get("events") is not None))
                return orig_plan(*args, **kwargs)

            def wrap_render(*args, **kwargs):
                calls.append(("render", kwargs.get("events") is not None))
                return orig_render(*args, **kwargs)

            with (
                mock.patch.object(projections, "receipt_view_plan", side_effect=wrap_plan),
                mock.patch.object(sync_mod, "_receipt_view_contents", side_effect=wrap_render),
            ):
                engine.sync(full=False)

            self.assertEqual(calls, [("plan", True), ("render", True)])

    def test_hidden_ref_sources_caches_path_redirected_per_call(self):
        """Repeated parent dirs and refs inside one _hidden_ref_sources call are lstat'd once."""
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = _make_vault(tmp)
            engine = sync_mod.SyncEngine(vault, state)
            engine.sync(full=True)

            seen_paths = []
            orig_redirected = projections._path_redirected

            def spy(path):
                seen_paths.append(os.path.normcase(os.fspath(path)))
                return orig_redirected(path)

            refs = [f"notes/note-{i % 6}.md" for i in range(6)] + ["notes/missing-a.md", "notes/missing-b.md"]
            with engine.store._connect() as db:
                with mock.patch.object(projections, "_path_redirected", side_effect=spy):
                    hidden = projections._hidden_ref_sources(db, refs, vault)

            self.assertIn("notes/missing-a.md", hidden)
            self.assertIn("notes/missing-b.md", hidden)
            self.assertEqual(len(seen_paths), len(set(seen_paths)), f"duplicate _path_redirected calls: {seen_paths}")

    def test_scan_caches_parent_redirect_checks_within_single_walk(self):
        """os.walk over nested directories checks each parent folder for redirection only once."""
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            state = Path(tmp) / "state"
            vault.mkdir()
            state.mkdir()
            for sub in ("a/b/c", "a/b/d", "a/e/f", "a/e/g"):
                folder = vault / sub
                folder.mkdir(parents=True)
                (folder / "note.md").write_text("---\ntitle: T\n---\nbody\n", encoding="utf-8")

            engine = sync_mod.SyncEngine(vault, state)
            engine.sync(full=True)

            seen_paths = []
            orig_redirected = sync_mod._path_redirected

            def spy(path):
                seen_paths.append(os.path.normcase(os.fspath(path)))
                return orig_redirected(path)

            with mock.patch.object(sync_mod, "_path_redirected", side_effect=spy):
                engine.sync(full=False)

            self.assertEqual(len(seen_paths), len(set(seen_paths)), f"duplicate _path_redirected calls: {seen_paths}")


if __name__ == "__main__":
    unittest.main()
