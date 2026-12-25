"""Duplicate/conflicting .beyin-projects.json bindings must match beyin_v3_projects.

When cross-platform edits or a merge leave two spellings of the same normalized
folder key in .beyin-projects.json (case, slash direction, trailing slash, or an
invalid entry sharing a key with a valid one), beyin_v3_projects blocks that
folder key for every project. The workspace registry must agree:

- read paths omit conflicted/blocked bindings (and legacy workspaces that only
  existed through them) instead of reporting conflicting owners as active;
- write paths refuse while a duplicate conflict exists, name the entries and
  change nothing (never silently removing one spelling and handing the folder
  to the other workspace);
- two spellings naming the exact same project stay accepted, matching
  beyin_v3_projects._classify_scope_entries.
"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_projects as projects  # noqa: E402
import beyin_v3_workspaces as workspaces  # noqa: E402


class WorkspaceDuplicateScopeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="workspace-dup-scope-")
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.vault = base / "vault"
        for folder in (
            self.vault / "notes" / "alpha",
            self.vault / "notes" / "beta",
            self.vault / "notes" / "gamma",
            self.vault / "notes" / "keep",
        ):
            folder.mkdir(parents=True, exist_ok=True)
        self.scopes = self.vault / projects.PROJECT_SCOPES_FILE

    def write_scopes(self, folders, shared_unscoped=False):
        self.scopes.write_text(
            json.dumps({"folders": folders, "shared_unscoped": shared_unscoped}, indent=2) + "\n",
            encoding="utf-8",
        )

    def test_read_paths_omit_conflicting_duplicate_bindings_and_match_projects(self):
        cases = (
            ("case", {"notes/alpha": "alpha", "notes/Alpha": "beta", "notes/keep": "keep"}),
            ("slash", {"notes/alpha": "alpha", "notes\\alpha": "beta", "notes/keep": "keep"}),
            ("trailing_slash", {"notes/alpha": "alpha", "notes/alpha/": "beta", "notes/keep": "keep"}),
        )
        for label, folders in cases:
            with self.subTest(case=label):
                self.write_scopes(folders)
                report = projects.check_project_scopes(self.vault)
                self.assertEqual(report["status"], "error")
                self.assertEqual(list(report["folders"]), ["notes/keep"])
                self.assertIn("notes/alpha", report["blocked_folders"])

                views = workspaces.read_workspaces(self.vault)
                self.assertEqual(sorted(views), ["keep"])
                self.assertEqual(views["keep"]["sources"], ["notes/keep"])
                self.assertEqual(workspaces.matching_workspace_ids(self.vault, "alpha and beta"), [])
                self.assertEqual(workspaces.matching_workspace_ids(self.vault, "keep notes"), ["keep"])
                self.assertEqual([w["id"] for w in workspaces.list_workspaces(self.vault)], ["keep"])
                with self.assertRaises(ValueError):
                    workspaces.inspect_workspace(self.vault, "alpha")
                with self.assertRaises(ValueError):
                    workspaces.inspect_workspace(self.vault, "beta")

    def test_registered_workspace_hides_blocked_duplicate_source(self):
        workspaces.create_workspace(self.vault, "alpha", sources=["notes/alpha"])
        workspaces.create_workspace(self.vault, "beta", sources=["notes/beta"])
        self.write_scopes(
            {"notes/alpha": "alpha", "notes/Alpha": "beta", "notes/beta": "beta"}
        )

        detail_a = workspaces.inspect_workspace(self.vault, "alpha")
        detail_b = workspaces.inspect_workspace(self.vault, "beta")
        self.assertEqual(detail_a["sources"], [])
        self.assertEqual(detail_a["sources_detail"], [])
        self.assertEqual(detail_b["sources"], ["notes/beta"])

    def test_write_paths_refuse_conflicting_duplicate_and_do_not_hand_folder_over(self):
        workspaces.create_workspace(self.vault, "alpha", sources=["notes/alpha"])
        workspaces.create_workspace(self.vault, "beta", sources=["notes/beta"])
        self.write_scopes(
            {"notes/alpha": "alpha", "notes/Alpha": "beta", "notes/beta": "beta"}
        )
        before_scopes = self.scopes.read_bytes()
        registry_path = self.vault / workspaces.WORKSPACES_FILE
        before_registry = registry_path.read_bytes()

        attempts = (
            lambda: workspaces.create_workspace(self.vault, "gamma", sources=["notes/gamma"]),
            lambda: workspaces.create_workspace(self.vault, "delta"),
            lambda: workspaces.connect_source(self.vault, "alpha", "notes/gamma"),
            lambda: workspaces.disconnect_source(self.vault, "alpha", "notes/alpha"),
            lambda: workspaces.disconnect_source(self.vault, "beta", "notes/alpha"),
            lambda: workspaces.provision_workspace(self.vault, "omega"),
        )
        for attempt in attempts:
            with self.assertRaises(ValueError) as caught:
                attempt()
            message = str(caught.exception)
            self.assertIn(projects.PROJECT_SCOPES_FILE, message)
            self.assertIn("notes/alpha", message)
            self.assertIn("notes/Alpha", message)
            self.assertEqual(self.scopes.read_bytes(), before_scopes)
            self.assertEqual(registry_path.read_bytes(), before_registry)
        self.assertFalse((self.vault / "projects" / "omega").exists())

    def test_invalid_entry_blocks_same_normalized_key_in_workspace_reads(self):
        self.write_scopes({"notes/alpha": "", "notes/Alpha": "beta", "notes/keep": "keep"})
        report = projects.check_project_scopes(self.vault)
        self.assertEqual(list(report["folders"]), ["notes/keep"])
        self.assertIn("notes/alpha", report["blocked_folders"])

        views = workspaces.read_workspaces(self.vault)
        self.assertEqual(sorted(views), ["keep"])

    def test_duplicate_spelling_for_same_project_stays_allowed(self):
        self.write_scopes({"notes/alpha": "alpha", "notes/Alpha": "alpha"})
        report = projects.check_project_scopes(self.vault)
        self.assertEqual(report["status"], "ok")

        views = workspaces.read_workspaces(self.vault)
        self.assertEqual(sorted(views), ["alpha"])
        # Connecting an unrelated folder must still succeed.
        updated = workspaces.connect_source(self.vault, "alpha", "notes/gamma")
        self.assertIn("notes/gamma", updated["sources"])


if __name__ == "__main__":
    unittest.main()
