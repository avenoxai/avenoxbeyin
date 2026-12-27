"""Search evaluation counts private results against the vault they came from."""
from contextlib import redirect_stdout
import importlib.util
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "search_eval", Path(__file__).resolve().parents[1] / "bench/search_eval.py"
)
search_eval = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(search_eval)


class SearchEvalPrivateTest(unittest.TestCase):
    def report_for(self, returned, fixtures, *args):
        def ask(vault, question, way, run):
            return [dict(id=note_id) for note_id in returned[vault.path.parent.name]], 0, 1

        data = {
            "notes.jsonl": [dict(id="benchmark-private", visibility="private")],
            "questions.jsonl": [dict(id="open-case", kind="synthetic", prompt="Example?")],
        }
        output = io.StringIO()
        argv = ["search_eval.py", "run", "--work", "synthetic-work", *args]
        with (
            patch.object(sys, "argv", argv),
            patch.object(search_eval, "REPO_SETS", tuple(fixtures)),
            patch.object(search_eval, "fixture", side_effect=fixtures.__getitem__),
            patch.object(search_eval, "lines", side_effect=data.__getitem__),
            patch.object(search_eval, "closed", return_value=False),
            patch.object(search_eval.Vault, "ask", autospec=True, side_effect=ask),
            redirect_stdout(output),
        ):
            search_eval.main()
        return output.getvalue()

    def test_repo_counts_private_results_from_each_fixture(self):
        fixtures = {
            "alpha": (
                [dict(id="a", visibility="private"), dict(id="b", visibility="public")],
                [dict(id="alpha:case", kind="alpha", prompt="Example?")],
            ),
            "beta": (
                [dict(id="a", visibility="public"), dict(id="b", visibility="private")],
                [dict(id="beta:case", kind="beta", prompt="Example?")],
            ),
        }
        for label, returned, leaks in (
            ("private in alpha", {"alpha": ["a"], "beta": []}, 1),
            ("private in beta", {"alpha": [], "beta": ["b"]}, 1),
            ("public collisions", {"alpha": ["b"], "beta": ["a"]}, 0),
            ("no results", {"alpha": [], "beta": []}, 0),
        ):
            with self.subTest(label=label):
                report = self.report_for(returned, fixtures, "--set", "repo")
                self.assertIn(f"private notes {leaks},", report)

    def test_default_open_uses_700_notes(self):
        report = self.report_for({"700": ["benchmark-private"]}, {})
        self.assertIn("open, hook:", report)
        self.assertIn("private notes 1,", report)
