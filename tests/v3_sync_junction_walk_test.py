"""Real Windows NTFS junction boundary tests for SyncEngine walk and _path."""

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

from beyin_v3_sync import SyncEngine  # noqa: E402


def _make_junction(link_path: Path, target_path: Path) -> None:
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
        check=True,
        capture_output=True,
        text=True,
    )


def _remove_junction(link_path: Path) -> None:
    if link_path.exists() or os.path.lexists(link_path):
        subprocess.run(["cmd", "/c", "rmdir", str(link_path)], check=False, capture_output=True)


@unittest.skipUnless(os.name == "nt", "Windows NTFS junction test")
class SyncJunctionBoundaryTest(unittest.TestCase):
    def test_scan_does_not_descend_into_outside_junction(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vault = base / "kasa-ornek"
            outside = base / "outside"
            state = base / "state"
            vault.mkdir()
            outside.mkdir()
            (vault / "ok.md").write_text("---\nkind: knowledge\ntitle: Ok\n---\nhello\n", encoding="utf-8")
            (outside / "secret.md").write_text("---\nkind: knowledge\ntitle: Secret\n---\ntop secret\n", encoding="utf-8")
            (outside / "secret (1).md").write_text(
                "---\nkind: knowledge\ntitle: Secret Copy\n---\ntop secret copy\n",
                encoding="utf-8",
            )
            junction = vault / "junc-out"
            _make_junction(junction, outside)
            try:
                self.assertTrue(os.path.isjunction(junction))
                self.assertFalse(junction.is_symlink())
                engine = SyncEngine(vault, state)
                result = engine.sync()
                warnings = [w.get("source", "") for w in result.get("warnings", [])]
                candidates = [c.get("source", "") for c in result.get("sync_copy_candidates", [])]
                self.assertFalse(
                    any("junc-out" in s for s in warnings),
                    f"sync walked into outside junction and emitted warnings: {warnings}",
                )
                self.assertFalse(
                    any("junc-out" in s for s in candidates),
                    f"sync walked into outside junction and emitted copy candidates: {candidates}",
                )
            finally:
                _remove_junction(junction)

    def test_scan_and_path_reject_intravault_junction_to_hidden_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vault = base / "kasa-ornek"
            state = base / "state"
            hidden = vault / ".hidden-private"
            hidden.mkdir(parents=True)
            (vault / "ok.md").write_text("---\nkind: knowledge\ntitle: Ok\n---\nhello\n", encoding="utf-8")
            (hidden / "private.md").write_text(
                "---\nkind: knowledge\ntitle: Private\n---\nprivate note\n",
                encoding="utf-8",
            )
            junction = vault / "junc-in"
            _make_junction(junction, hidden)
            try:
                self.assertTrue(os.path.isjunction(junction))
                engine = SyncEngine(vault, state)
                result = engine.sync()
                self.assertEqual(
                    result.get("indexed"),
                    1,
                    f"sync must only index ok.md, not hidden note via junction: {result}",
                )
                with self.assertRaises(ValueError):
                    engine._path("junc-in/private.md", existing=True)
            finally:
                _remove_junction(junction)


if __name__ == "__main__":
    unittest.main()
