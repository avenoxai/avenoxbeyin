import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_audit as audit

SHARED_BODY = (
    "mimari veritabani yedekleme replikasyon performans izleme kuyruk "
    "yapilandirma bellek limiti dagitim sureci"
)


class AuditNestedGitTest(unittest.TestCase):
    def test_scan_and_target_skip_nested_git_directory_and_git_file_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            # The vault itself may be a git repo; only nested checkouts are skipped.
            (vault / ".git").mkdir()
            (vault / "notes").mkdir()
            (vault / "notes" / "gercek.md").write_text(f"# Gercek\n{SHARED_BODY}\n", encoding="utf-8")

            (vault / "clone" / ".git").mkdir(parents=True)
            (vault / "clone" / "copy.md").write_text(f"# Clone\n{SHARED_BODY}\n", encoding="utf-8")

            (vault / "worktree").mkdir()
            (vault / "worktree" / ".git").write_text("gitdir: ../clone/.git/worktrees/wt\n", encoding="utf-8")
            (vault / "worktree" / "wt.md").write_text(f"# Worktree\n{SHARED_BODY}\n", encoding="utf-8")

            report = audit.audit_memory(vault)
            self.assertEqual(report["notes_scanned"], 1)
            self.assertEqual(report["findings"], [])

            for rel in ("clone/copy.md", "worktree/wt.md"):
                with self.subTest(target=rel):
                    with self.assertRaisesRegex(ValueError, "nested git"):
                        audit.audit_memory(vault, target_file=rel)

    def test_git_tracked_vault_still_audits_normal_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / ".git").mkdir()
            (vault / "notes").mkdir()
            (vault / "notes" / "ilk.md").write_text(f"# Ilk\n{SHARED_BODY}\n", encoding="utf-8")
            (vault / "notes" / "ikinci.md").write_text(f"# Ikinci\n{SHARED_BODY}\n", encoding="utf-8")

            report = audit.audit_memory(vault)
            self.assertEqual(report["notes_scanned"], 2)
            self.assertEqual(len(report["findings"]), 1)


if __name__ == "__main__":
    unittest.main()
