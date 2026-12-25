"""Real NTFS junction escape regression tests for beyin_v3_hygiene."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_hygiene as hygiene


def _make_junction(link: Path, target: Path) -> None:
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"mklink /J failed ({proc.returncode}): {proc.stderr or proc.stdout}")


def _remove_junction(link: Path) -> None:
    if os.path.lexists(link):
        os.rmdir(link)


@unittest.skipUnless(os.name == "nt", "NTFS junctions require Windows")
class HygieneJunctionEscapeTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="beyin-hygiene-junc-"))
        self.vault = self.base / "vault"
        self.state = self.base / "state"
        self.outside = self.base / "outside"
        self.vault.mkdir()
        self.state.mkdir()
        self.outside.mkdir()
        (self.vault / ".obsidian").mkdir()
        self._junctions = []

    def tearDown(self):
        for link in reversed(self._junctions):
            _remove_junction(link)
        shutil.rmtree(self.base, ignore_errors=True)

    def _junction(self, link: Path, target: Path) -> Path:
        link.parent.mkdir(parents=True, exist_ok=True)
        _make_junction(link, target)
        self._junctions.append(link)
        return link

    def test_cap_scan_skips_junction_dir(self):
        secret_dir = self.outside / "notes"
        secret_dir.mkdir()
        (secret_dir / "huge.md").write_text(" ".join(["kelime"] * 600), encoding="utf-8")
        self._junction(self.vault / "LinkedNotes", secret_dir)
        (self.vault / "normal.md").write_text("kisa not", encoding="utf-8")

        report = hygiene.cap_scan(self.vault, cap=100, state=self.state)
        files = [entry["file"] for entry in report["over"]]
        self.assertEqual(files, [])
        self.assertEqual(report["checked"], 1)

    def test_inbox_report_skips_junction_top_and_nested(self):
        ext_inbox = self.outside / "ext_inbox"
        ext_inbox.mkdir()
        (ext_inbox / "leak.md").write_text("disaridan gelen not", encoding="utf-8")
        self._junction(self.vault / "Inbox", ext_inbox)

        real_inbox = self.vault / "Gelen Kutusu"
        real_inbox.mkdir()
        (real_inbox / "local.md").write_text("yerel not", encoding="utf-8")
        ext_nested = self.outside / "ext_nested"
        ext_nested.mkdir()
        (ext_nested / "nested-leak.md").write_text("icice disari not", encoding="utf-8")
        self._junction(real_inbox / "Sub", ext_nested)

        report = hygiene.inbox_report(self.vault, state=self.state, max_items=1, max_days=0)
        by_folder = {row["folder"]: row for row in report["folders"]}
        self.assertNotIn("Inbox", by_folder)
        self.assertEqual(by_folder["Gelen Kutusu"]["notes"], 1)

    def test_closed_tasks_skips_junction_tasks_and_nested(self):
        ext_tasks = self.outside / "ext_tasks"
        ext_tasks.mkdir()
        old_time = time.time() - 60 * 86400
        ext_task = ext_tasks / "ext-done.md"
        ext_task.write_text('---\n{"status": "done", "kind": "task"}\n---\nbiten\n', encoding="utf-8")
        os.utime(ext_task, (old_time, old_time))

        self._junction(self.vault / "tasks", ext_tasks)
        report = hygiene.closed_tasks(self.vault, days=30)
        self.assertEqual(report["closed_count"], 0)
        _remove_junction(self.vault / "tasks")
        self._junctions.pop()

        tasks = self.vault / "tasks"
        tasks.mkdir()
        self._junction(tasks / "linked", ext_tasks)
        report = hygiene.closed_tasks(self.vault, days=30)
        self.assertEqual(report["closed_count"], 0)

    def test_boundary_skips_junction_dirs(self):
        ext_repo = self.outside / "ext_repo"
        (ext_repo / ".git").mkdir(parents=True)
        (ext_repo / "node_modules").mkdir()
        self._junction(self.vault / "LinkedRepo", ext_repo)

        report = hygiene.boundary(self.vault)
        self.assertEqual(report["nested_repositories"], [])
        self.assertEqual(report["code_dirs"], [])

    def test_folder_questions_and_promotion_skip_junction_dirs(self):
        ext_quiet = self.outside / "ext_quiet"
        ext_quiet.mkdir()
        old_time = time.time() - 40 * 86400
        os.utime(ext_quiet, (old_time, old_time))
        self._junction(self.vault / "LinkedQuiet", ext_quiet)

        questions = hygiene.folder_questions(self.vault, self.state, cooldown_days=14)
        self.assertEqual(questions, [])
        self.assertFalse((self.state / "soruldu" / "LinkedQuiet.stamp").exists())

        promo = hygiene.promotion(self.vault, self.state, days=30)
        self.assertEqual([item["folder"] for item in promo["cold"]], [])

    def test_file_over_cap_skips_file_under_junction_ancestor(self):
        ext_notes = self.outside / "ext_notes"
        ext_notes.mkdir()
        huge = ext_notes / "huge.md"
        huge.write_text(" ".join(["kelime"] * 600), encoding="utf-8")
        link = self._junction(self.vault / "LinkedArea", ext_notes)

        self.assertIsNone(hygiene.file_over_cap(self.vault, link / "huge.md", cap=100, state=self.state))


if __name__ == "__main__":
    unittest.main()
