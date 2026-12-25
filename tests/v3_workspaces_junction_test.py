"""Real Windows NTFS junction (`mklink /J`) containment tests for beyin_v3_workspaces."""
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

import beyin_v3_workspaces as workspaces


def _make_junction(link: Path, target: Path) -> None:
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        check=True,
        capture_output=True,
        text=True,
    )


def _remove_junction(link: Path) -> None:
    if link.exists() or os.path.lexists(link):
        subprocess.run(
            ["cmd", "/c", "rmdir", str(link)],
            check=False,
            capture_output=True,
            text=True,
        )


@unittest.skipUnless(os.name == "nt", "Windows NTFS junction test")
class WorkspacesJunctionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="avx-ws-junc-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.vault = self.base / "kasa-ornek"
        self.outside = self.base / "outside"
        (self.vault / "Projects").mkdir(parents=True)
        self.outside.mkdir(parents=True)
        self.ws_junc = self.vault / "Projects" / "junc-ws"
        _make_junction(self.ws_junc, self.outside)
        self.addCleanup(_remove_junction, self.ws_junc)

    def test_workspace_path_rejects_junction_component(self) -> None:
        with self.assertRaises(ValueError):
            workspaces._workspace_path(self.vault, "Projects/junc-ws", {})

    def test_plan_rejects_junction_workspace_folder(self) -> None:
        with self.assertRaises(ValueError):
            workspaces._plan(self.vault, "junc-ws", project_parent="Projects")

    def test_plan_rejects_junction_source_folder(self) -> None:
        with self.assertRaises(ValueError):
            workspaces._plan(
                self.vault,
                "clean-ws",
                sources=["Projects/junc-ws"],
                project_parent="Projects",
            )

    def test_dry_run_provision_rejects_junction_folder(self) -> None:
        with self.assertRaises(ValueError):
            workspaces.provision_workspace(
                self.vault,
                "junc-ws",
                sources=["Projects/junc-ws"],
                dry_run=True,
            )


if __name__ == "__main__":
    unittest.main()
