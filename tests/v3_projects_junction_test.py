"""Real Windows NTFS junction boundary tests for beyin_v3_projects.py."""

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

import beyin_v3_projects as projects  # noqa: E402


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
class ProjectsJunctionTest(unittest.TestCase):
    def test_project_discovery_skips_junction_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vault = base / "kasa-ornek"
            outside = base / "ext-proj"
            (vault / "projects").mkdir(parents=True)
            (vault / "projects" / "real-proj").mkdir()
            outside.mkdir()
            parent_junc = vault / "evil-projects"
            child_junc = vault / "projects" / "ext-proj"
            _make_junction(parent_junc, outside)
            _make_junction(child_junc, outside)
            try:
                self.assertTrue(os.path.isjunction(parent_junc))
                self.assertTrue(os.path.isjunction(child_junc))
                self.assertNotIn("evil-projects", projects.candidate_project_folders(vault))
                self.assertIsNone(projects.resolve_project_from_query(vault, "work on ext-proj"))
                self.assertIsNone(projects.resolve_active_project(vault, outside))
                self.assertEqual(projects.resolve_project_from_query(vault, "work on real-proj"), "real-proj")
            finally:
                _remove_junction(child_junc)
                _remove_junction(parent_junc)


if __name__ == "__main__":
    unittest.main()
