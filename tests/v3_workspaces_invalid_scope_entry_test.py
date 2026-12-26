"""One invalid .beyin-projects.json entry must not break the workspace registry (#419 follow-up).

The scope reader skips an entry it cannot use (an absolute or escaping folder, a folder spelled
with `./`, a project that is not a non-empty string) and keeps every other project working. The
workspace registry and the implicit workspace scoping of `beyin.py context` must agree: read paths
skip the same entries, and write paths refuse with a message that names the entry and change
nothing. A malformed registry file as a whole still fails closed, with its own message.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_projects as projects
import beyin_v3_workspaces as workspaces
if str(ROOT / "scripts") not in sys.path:
    sys.path.append(str(ROOT / "scripts"))
from beyin_entry import human_result  # noqa: E402
from v3_package_helpers import inherited_env

BAD_ENTRIES = (
    ("absolute", "/Users/someone/elsewhere", "beta"),
    ("dot_prefix", "./notes/beta", "beta"),
    ("escaping", "notes/../beta", "beta"),
    ("list_project", "notes/beta", ["beta"]),
    ("object_project", "notes/beta", {"id": "beta"}),
    ("empty_project", "notes/beta", ""),
)
# Past the JSON decoder's nesting limit on every supported Python (3.15 on macOS decodes about 130,000 levels).
DEEP = 400000


class WorkspaceRegistryInvalidScopeEntryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="workspace-invalid-entry-")
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.vault, self.state = base / "vault", base / "state"
        for folder in (self.vault / "notes" / "alpha", self.vault / "notes" / "beta",
                       self.vault / "notes" / "gamma", self.state):
            folder.mkdir(parents=True, exist_ok=True)
        (self.vault / "notes" / "alpha" / "plan.md").write_text(
            "# Plan\n\nlaunch checklist for alpha\n", encoding="utf-8")
        self.scopes = self.vault / projects.PROJECT_SCOPES_FILE

    def write_scopes(self, folder, project):
        self.scopes.write_text(json.dumps({"folders": {"notes/alpha": "alpha", folder: project},
                                           "shared_unscoped": False}), encoding="utf-8")

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts/beyin_v3.py"), "--vault", str(self.vault),
             "--state", str(self.state), *args],
            env=inherited_env(), capture_output=True, text=True, encoding="utf-8",
            stdin=subprocess.DEVNULL, timeout=600)

    def test_context_and_workspace_list_survive_one_invalid_entry(self):
        for label, folder, project in BAD_ENTRIES[:2] + BAD_ENTRIES[3:4]:
            with self.subTest(entry=label):
                self.write_scopes(folder, project)
                done = self.run_cli("context", "launch checklist")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                result = json.loads(done.stdout)
                self.assertIsNone(result["project"])
                self.assertIn("notes/alpha/plan.md", done.stdout)

                named = self.run_cli("context", "alpha launch checklist", "--no-sync")
                self.assertEqual(named.returncode, 0, named.stdout + named.stderr)
                self.assertEqual(json.loads(named.stdout)["project"], "alpha")

                listed = self.run_cli("workspace", "list")
                self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
                views = {item["id"]: item for item in json.loads(listed.stdout)["workspaces"]}
                self.assertEqual(sorted(views), ["alpha"])
                self.assertEqual(views["alpha"]["sources"], ["notes/alpha"])

    def test_read_paths_skip_the_entries_the_scope_reader_skips(self):
        for label, folder, project in BAD_ENTRIES:
            with self.subTest(entry=label):
                self.write_scopes(folder, project)
                views = workspaces.read_workspaces(self.vault)
                self.assertEqual(sorted(views), ["alpha"])
                self.assertEqual(views["alpha"]["sources"], ["notes/alpha"])
                self.assertEqual(workspaces.matching_workspace_ids(self.vault, "alpha plan"), ["alpha"])
                self.assertEqual(workspaces.inspect_workspace(self.vault, "alpha")["sources_detail"],
                                 [{"folder": "notes/alpha", "exists": True}])
                self.assertEqual(workspaces.manage(self.vault, "list")["count"], 1)

    def test_write_paths_refuse_with_the_entry_named_and_change_nothing(self):
        for label, folder, project in BAD_ENTRIES:
            with self.subTest(entry=label):
                self.write_scopes(folder, project)
                registry = self.vault / workspaces.WORKSPACES_FILE
                registry.unlink(missing_ok=True)
                original = self.scopes.read_bytes()
                attempts = (
                    lambda: workspaces.create_workspace(self.vault, "gamma", sources=["notes/gamma"]),
                    lambda: workspaces.create_workspace(self.vault, "delta"),
                    lambda: workspaces.connect_source(self.vault, "alpha", "notes/gamma"),
                    lambda: workspaces.disconnect_source(self.vault, "alpha", "notes/alpha"),
                    lambda: workspaces.provision_workspace(self.vault, "omega"),
                )
                for attempt in attempts:
                    with self.assertRaises(ValueError) as caught:
                        attempt()
                    self.assertIn(projects.PROJECT_SCOPES_FILE, str(caught.exception))
                    self.assertEqual(self.scopes.read_bytes(), original)
                    self.assertFalse(registry.exists())
                self.assertFalse((self.vault / "projects" / "omega").exists())

    def test_the_prune_the_refusal_names_removes_the_entry_and_keeps_the_rest(self):
        # The write paths say "fix it or run project-scope prune"; prune refused an empty or
        # non-string project with the same error, so only a hand edit got the user out.
        for label, folder, project in BAD_ENTRIES:
            with self.subTest(entry=label):
                self.scopes.write_text(
                    '{\n  "folders": {\n    "notes/alpha": "alpha",\n    "notes/Gamma/": " Gamma proje ",\n'
                    '    ' + json.dumps(folder) + ': ' + json.dumps(project) + '\n  },\n'
                    '  "shared_unscoped": true\n}\n', encoding="utf-8")
                kept = {"notes/alpha": "alpha", "notes/Gamma/": " Gamma proje "}
                with self.assertRaisesRegex(ValueError, "project-scope prune"):
                    workspaces.connect_source(self.vault, "alpha", "notes/gamma")
                done = self.run_cli("project-scope", "prune")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                result = json.loads(done.stdout)
                self.assertEqual(result["pruned"], [folder])
                self.assertEqual(len(result["pruned_invalid"]), 1)
                self.assertIn(repr(folder), result["pruned_invalid"][0])
                saved = json.loads(self.scopes.read_text(encoding="utf-8"))
                # Valid entries stay exactly as written: spelling, padding, order and the other key.
                self.assertEqual(list(saved["folders"].items()), list(kept.items()))
                self.assertIs(saved["shared_unscoped"], True)
                human = human_result(result, "project-scope")
                self.assertIn(repr(folder)[:20], human)
                self.assertIn("geçersiz", human)
                workspaces.connect_source(self.vault, "alpha", "notes/beta")
                self.assertEqual(json.loads(self.scopes.read_text(encoding="utf-8"))["folders"]["notes/beta"], "alpha")
        # A file the reader rejects as a whole is still never rewritten by prune.
        self.scopes.write_text('{"folders": [], "shared_unscoped": false}', encoding="utf-8")
        original = self.scopes.read_bytes()
        done = self.run_cli("project-scope", "prune")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.scopes.read_bytes(), original)

    def test_deeply_nested_registry_fails_closed_as_an_invalid_registry(self):
        self.write_scopes("notes/gamma", "gamma")
        (self.vault / workspaces.WORKSPACES_FILE).write_text("[" * DEEP + "]" * DEEP, encoding="utf-8")
        named = r"invalid workspace registry \.beyin-workspaces\.json; expected JSON"
        with self.assertRaisesRegex(ValueError, named):
            workspaces.read_workspaces(self.vault)
        with self.assertRaisesRegex(ValueError, named):
            workspaces.create_workspace(self.vault, "delta")
        done = self.run_cli("context", "alpha launch checklist")
        self.assertNotEqual(done.returncode, 0)
        self.assertRegex(done.stdout + done.stderr, named)
        self.assertNotIn("RecursionError", done.stdout + done.stderr)

    def test_scope_file_nested_past_the_decoder_is_invalid_as_a_whole_not_one_skipped_entry(self):
        deep = "[" * DEEP + "]" * DEEP
        for label, raw in (("whole_file", deep),
                           ("project_value", '{"folders": {"notes/alpha": "alpha", "notes/beta": ' + deep + "}}")):
            with self.subTest(file=label):
                self.scopes.write_text(raw, encoding="utf-8")
                original = self.scopes.read_bytes()
                for attempt in (lambda: workspaces.read_workspaces(self.vault),
                                lambda: workspaces.connect_source(self.vault, "alpha", "notes/gamma")):
                    with self.assertRaisesRegex(ValueError, "invalid project scopes file; expected JSON"):
                        attempt()
                self.assertEqual(self.scopes.read_bytes(), original)
                self.assertFalse((self.vault / workspaces.WORKSPACES_FILE).exists())


if __name__ == "__main__":
    unittest.main()
