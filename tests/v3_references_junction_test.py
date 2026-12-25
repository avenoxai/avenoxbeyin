"""Real Windows NTFS junction (`mklink /J`) containment tests for beyin_v3_references."""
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

import beyin_v3_references as references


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
class ReferencesJunctionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="avx-ref-junc-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.vault = self.base / "kasa-ornek"
        self.outside = self.base / "outside"
        (self.vault / ".agents" / "skills").mkdir(parents=True)
        self.outside.mkdir(parents=True)
        (self.outside / "secret.md").write_text(
            "# Outside\nSee [broken](missing-external-file.md)\n",
            encoding="utf-8",
        )
        self.vault_junc = self.vault / "linked-outside"
        self.skill_junc = self.vault / ".agents" / "skills" / "linked-skill"
        _make_junction(self.vault_junc, self.outside)
        self.addCleanup(_remove_junction, self.vault_junc)
        _make_junction(self.skill_junc, self.outside)
        self.addCleanup(_remove_junction, self.skill_junc)

    def test_walk_does_not_descend_into_junction(self) -> None:
        found = list(references._walk(self.vault / ".agents" / "skills"))
        self.assertFalse(
            any(path.name == "secret.md" for path in found),
            f"_walk descended into NTFS junction: {found}",
        )

    def test_instruction_files_does_not_read_through_junction(self) -> None:
        files = references.instruction_files(self.vault)
        self.assertFalse(
            any(path.name == "secret.md" for path in files),
            f"instruction_files escaped via NTFS junction: {files}",
        )

    def test_note_index_does_not_index_through_junction(self) -> None:
        keys = references._note_index(self.vault)
        self.assertNotIn("secret", keys)
        self.assertNotIn("secret.md", keys)
        self.assertNotIn("linked-outside/secret.md", keys)

    def test_check_ignores_markdown_inside_junction(self) -> None:
        report = references.check(self.vault)
        self.assertFalse(
            any("secret.md" in item["file"] for item in report["dead"]),
            f"check leaked external file via junction: {report}",
        )


if __name__ == "__main__":
    unittest.main()
