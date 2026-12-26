"""resolve_active_project must return None, not '', when cwd is a filesystem root."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_projects as projects  # noqa: E402


class ProjectRootCwdTest(unittest.TestCase):
    def test_filesystem_root_cwd_returns_none(self):
        for parent in ('Projeler', 'projects'):
            with self.subTest(parent=parent), tempfile.TemporaryDirectory() as tmp:
                vault = Path(tmp) / 'vault'
                (vault / parent / 'Alpha').mkdir(parents=True)
                self.assertIsNone(projects.resolve_active_project(vault, Path(vault.anchor)))

    def test_external_project_directory_still_resolves(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            (vault / 'Projeler' / 'Alpha').mkdir(parents=True)
            ext = Path(tmp) / 'Alpha'
            ext.mkdir()
            self.assertEqual(projects.resolve_active_project(vault, ext), 'Alpha')


if __name__ == '__main__':
    unittest.main()
