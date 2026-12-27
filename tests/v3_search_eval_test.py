import contextlib
import io
import subprocess
import sys
import unittest
from unittest import mock

from bench import search_eval


class SearchScoreTest(unittest.TestCase):
    def test_a_helping_note_is_not_the_answering_one(self):
        question = dict(id="paint", kind="color", gold=["gold"], also=["helper"], outdated=["old"])
        for ids, right in ((["gold"], "first three gold_first gold_three"), (["helper"], "first three"), ([], ""),
                           (["helper", "old", "gold"], "first three gold_three"), (["x", "y", "z", "gold"], ""),
                           (["old", "helper"], "three outdated")):
            result = search_eval.score(question, [{"id": key} for key in ids], set())
            with self.subTest(ids=ids):
                self.assertEqual({key for key in ("first", "three", "gold_first", "gold_three", "outdated") if result[key]}, set(right.split()))

    def run_repo(self, answer, status=0):
        """`run --set repo --way command` on two made-up sets whose notes share their ids."""
        sets = {name: ([dict(id="a", visibility=one), dict(id="b", visibility=other)], [dict(id=f"{name}:q", kind=name, prompt="?")])
                for name, one, other in (("ilk", "private", "public"), ("son", "public", "private"))}
        shown = io.StringIO()
        with mock.patch.object(sys, "argv", ["x", "run", "--work", "yok", "--set", "repo", "--way", "command"]), \
                mock.patch.multiple(search_eval, REPO_SETS=tuple(sets), fixture=sets.get), \
                mock.patch.object(search_eval.subprocess, "run", return_value=subprocess.CompletedProcess([], status, answer, b"")), \
                contextlib.redirect_stdout(shown):
            search_eval.main()
        return shown.getvalue()

    def test_a_private_note_counts_in_its_own_set_and_a_failed_command_is_no_silence(self):
        self.assertIn("private notes 1,", self.run_repo(b'{"records": [{"id": "a"}]}'))
        self.assertIn("right silence 100.0 %", self.run_repo(b'{"records": []}'))
        with self.assertRaises(SystemExit):
            self.run_repo(b'{"records": []}', status=1)
