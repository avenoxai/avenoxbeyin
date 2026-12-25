"""Regression tests for NTFS junction / reparse-point guards in knowledge_freshness."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import beyin_v3_projections as proj  # noqa: E402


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
    if os.name == "nt" and link.exists():
        subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True)
    elif link.is_symlink():
        link.unlink(missing_ok=True)


class ProjectionsFreshnessJunctionTests(unittest.TestCase):
    def test_knowledge_freshness_skips_subdir_junction_outside_vault(self) -> None:
        with tempfile.TemporaryDirectory(prefix="avx-kf-sub-") as tmp:
            root = Path(tmp)
            vault = root / "vault"
            outside = root / "outside"
            (vault / "knowledge").mkdir(parents=True)
            outside.mkdir(parents=True)
            (outside / "external.md").write_text(
                "---\nupdated: 2026-12-20\n---\n# External\n",
                encoding="utf-8",
            )
            link = vault / "knowledge" / "linked"
            if not _make_junction(link, outside):
                self.skipTest("junction or symlink creation unavailable")
            try:
                result = proj.knowledge_freshness(vault, None)
                self.assertIsNone(result["latest_source"])
                self.assertIsNone(result["last_distilled_at"])
            finally:
                _remove_junction(link)

    def test_knowledge_freshness_skips_root_junction_outside_vault(self) -> None:
        with tempfile.TemporaryDirectory(prefix="avx-kf-root-") as tmp:
            root = Path(tmp)
            vault = root / "vault"
            outside = root / "outside"
            vault.mkdir(parents=True)
            outside.mkdir(parents=True)
            (outside / "external.md").write_text(
                "---\nupdated: 2026-12-20\n---\n# External\n",
                encoding="utf-8",
            )
            link = vault / "knowledge"
            if not _make_junction(link, outside):
                self.skipTest("junction or symlink creation unavailable")
            try:
                result = proj.knowledge_freshness(vault, None)
                self.assertIsNone(result["latest_source"])
                self.assertIsNone(result["last_distilled_at"])
            finally:
                _remove_junction(link)

    def test_knowledge_freshness_keeps_regular_note_and_skips_junction(self) -> None:
        with tempfile.TemporaryDirectory(prefix="avx-kf-mix-") as tmp:
            root = Path(tmp)
            vault = root / "vault"
            outside = root / "outside"
            knowledge = vault / "knowledge"
            knowledge.mkdir(parents=True)
            outside.mkdir(parents=True)
            (knowledge / "local.md").write_text(
                "---\nupdated: 2026-12-01\n---\n# Local\n",
                encoding="utf-8",
            )
            (outside / "newer_external.md").write_text(
                "---\nupdated: 2026-12-24\n---\n# External\n",
                encoding="utf-8",
            )
            link = knowledge / "ext"
            if not _make_junction(link, outside):
                self.skipTest("junction or symlink creation unavailable")
            try:
                result = proj.knowledge_freshness(vault, None)
                self.assertEqual(result["latest_source"], "knowledge/local.md")
            finally:
                _remove_junction(link)

    def test_knowledge_freshness_skips_reparse_point_via_lstat(self) -> None:
        with tempfile.TemporaryDirectory(prefix="avx-kf-lstat-") as tmp:
            vault = Path(tmp) / "vault"
            sub = vault / "knowledge" / "sub"
            sub.mkdir(parents=True)
            note = sub / "note.md"
            note.write_text("---\nupdated: 2026-12-20\n---\n# Note\n", encoding="utf-8")

            real_lstat = os.lstat

            def fake_lstat(path, *args, **kwargs):
                st = real_lstat(path, *args, **kwargs)
                if Path(path).resolve() == sub.resolve():
                    return mock.Mock(st_mode=st.st_mode, st_reparse_tag=0xA0000003)
                return st

            with mock.patch.object(os, "lstat", side_effect=fake_lstat):
                result = proj.knowledge_freshness(vault, None)
                self.assertIsNone(result["latest_source"])


if __name__ == "__main__":
    unittest.main()
