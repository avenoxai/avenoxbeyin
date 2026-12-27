"""Search evaluation stops when its context command fails or returns invalid output."""
from contextlib import contextmanager, redirect_stdout
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "search_eval", Path(__file__).resolve().parents[1] / "bench/search_eval.py"
)
search_eval = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(search_eval)


class SearchEvalCommandTest(unittest.TestCase):
    @contextmanager
    def evaluation(self, way, status, stdout, **question_fields):
        question = dict(id="case", kind="synthetic", prompt="Example?", **question_fields)
        data = {
            "notes.jsonl": [],
            "questions.jsonl": [question],
            "rewordings.jsonl": [dict(id="case", search=["first wording", "second wording"])],
        }
        output = io.StringIO()
        argv = ["search_eval.py", "run", "--work", "synthetic-work", "--way", way]
        result = subprocess.CompletedProcess([], status, stdout, b"")
        with (
            patch.object(sys, "argv", argv),
            patch.object(search_eval, "lines", side_effect=data.__getitem__),
            patch.object(search_eval, "closed", return_value=False),
            patch.object(search_eval.subprocess, "run", return_value=result) as run,
            redirect_stdout(output),
        ):
            yield output
        run.assert_called_once()

    def assert_unscored_exit(self, way, status, stdout):
        with (
            self.evaluation(way, status, stdout, gold=["match"]) as output,
            patch.object(search_eval, "score", wraps=search_eval.score) as score,
        ):
            with self.assertRaises(SystemExit) as raised:
                search_eval.main()
            self.assertTrue(raised.exception.code)
            score.assert_not_called()
            self.assertEqual(output.getvalue(), "")

    def test_failed_command_exits_before_scoring(self):
        stdout = b'{"records": [{"id": "match"}]}'
        for way in ("command", "reworded"):
            with self.subTest(way=way):
                self.assert_unscored_exit(way, 7, stdout)

    def test_successful_command_with_invalid_output_exits_before_scoring(self):
        for way in ("command", "reworded"):
            for label, stdout in (
                ("invalid JSON", b'{"records":'),
                ("empty stdout", b''),
                ("missing records", b'{}'),
                ("non-list records", b'{"records": {}}'),
                ("non-object payload", b'[]'),
                ("record without ID", b'{"records": [{"text": "blue"}]}'),
            ):
                with self.subTest(way=way, payload=label):
                    self.assert_unscored_exit(way, 0, stdout)

    def test_successful_empty_records_score_as_right_silence(self):
        for way in ("command", "reworded"):
            with self.subTest(way=way), self.evaluation(way, 0, b'{"records": []}') as output:
                search_eval.main()
                self.assertRegex(output.getvalue(), r"right silence\s+100\.0 %")

    def test_successful_hit_scores_first(self):
        stdout = b'{"records": [{"id": "match", "text": "blue"}]}'
        for way in ("command", "reworded"):
            with self.subTest(way=way), self.evaluation(way, 0, stdout, gold=["match"], answer=["blue"]) as output:
                search_eval.main()
                self.assertRegex(output.getvalue(), r"right note first\s+100\.0 %")
                self.assertRegex(output.getvalue(), r"answer in the text sent\s+100\.0 %")
