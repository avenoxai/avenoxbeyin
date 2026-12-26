"""One invalid .beyin-projects.json entry must not break the workspace registry (#419 follow-up).

Read paths and the implicit scoping of `beyin.py context` skip the entries the scope reader skips and keep every
other project working; write paths refuse with a message that names the entry and change nothing. A malformed
registry file as a whole still fails closed, with its own message.
"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

from v3_in_process import run_here
from v3_package_helpers import ROOT, inherited_env, run_python

sys.path[:0] = [str(ROOT / "template/.claude/scripts"), str(ROOT / "scripts")]
import beyin_v3_projects as projects  # noqa: E402
import beyin_v3_workspaces as workspaces  # noqa: E402
from beyin_entry import human_result  # noqa: E402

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

    def run_cli(self, *args, run=run_here):
        done = run(ROOT / "scripts/beyin_v3.py", ["--vault", self.vault, "--state", self.state, *args], ROOT,
                   inherited_env(PYTHONIOENCODING="utf-8"))
        return done.returncode, (done.stdout if not done.returncode else done.stdout + done.stderr).decode("utf-8")

    def answer(self, *args, **options):
        code, said = self.run_cli(*args, **options)
        self.assertEqual(code, 0, said)
        return json.loads(said)

    def test_context_and_workspace_list_survive_one_invalid_entry(self):
        for label, folder, project in BAD_ENTRIES[:2] + BAD_ENTRIES[3:4]:
            with self.subTest(entry=label):
                self.write_scopes(folder, project)
                result = self.answer("context", "launch checklist", run=run_python)
                self.assertIsNone(result["project"])
                self.assertIn("notes/alpha/plan.md", json.dumps(result))
                named = self.answer("context", "alpha launch checklist", "--no-sync")
                self.assertEqual(named["project"], "alpha")
                views = {item["id"]: item for item in self.answer("workspace", "list")["workspaces"]}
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
        for label, folder, project in BAD_ENTRIES:
            with self.subTest(entry=label):
                self.scopes.write_text(
                    '{\n  "folders": {\n    "notes/alpha": "alpha",\n    "notes/Gamma/": " Gamma proje ",\n'
                    '    ' + json.dumps(folder) + ': ' + json.dumps(project) + '\n  },\n'
                    '  "shared_unscoped": true\n}\n', encoding="utf-8")
                kept = {"notes/alpha": "alpha", "notes/Gamma/": " Gamma proje "}
                with self.assertRaisesRegex(ValueError, "project-scope prune"):
                    workspaces.connect_source(self.vault, "alpha", "notes/gamma")
                result = self.answer("project-scope", "prune")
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
        self.assertNotEqual(self.run_cli("project-scope", "prune")[0], 0)
        self.assertEqual(self.scopes.read_bytes(), original)

    def test_deeply_nested_registry_fails_closed_as_an_invalid_registry(self):
        self.write_scopes("notes/gamma", "gamma")
        (self.vault / workspaces.WORKSPACES_FILE).write_text("[" * DEEP + "]" * DEEP, encoding="utf-8")
        named = r"invalid workspace registry \.beyin-workspaces\.json; expected JSON"
        with self.assertRaisesRegex(ValueError, named):
            workspaces.read_workspaces(self.vault)
        with self.assertRaisesRegex(ValueError, named):
            workspaces.create_workspace(self.vault, "delta")
        code, said = self.run_cli("context", "alpha launch checklist", run=run_python)
        self.assertNotEqual(code, 0)
        self.assertRegex(said, named)
        self.assertNotIn("RecursionError", said)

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
