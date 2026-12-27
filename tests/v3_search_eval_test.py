import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from bench import search_eval

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "template/.claude/scripts"))
from beyin_v3_sync import SyncEngine  # noqa: E402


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

    def test_a_changed_decision_brings_its_later_note_and_an_older_valid_one_stays(self):
        with tempfile.TemporaryDirectory(prefix="v3-outdated-") as tmp:
            vault = Path(tmp) / "vault"
            for note in search_eval.lines("outdated_notes.jsonl"):
                path = vault / note["folder"] / note["file"]
                path.parent.mkdir(parents=True, exist_ok=True)
                head = "".join(f"{key}: {json.dumps(note[key], ensure_ascii=False)}\n" for key in search_eval.HEADER if note.get(key))
                path.write_text(f"---\n{head}---\n{note['body']}\n", encoding="utf-8")
            engine = SyncEngine(vault, Path(tmp) / "state")
            self.addCleanup(engine.store.close)
            engine.sync(index_only=True)
            rows = [search_eval.score(q, engine.store.context_for("claude", q["prompt"], strict=True, budget_chars=5000)["records"], set())
                    for q in search_eval.lines("outdated_questions.jsonl")]
            engine.store.close()
        # 3.40.0 gave 27 and 52. Of the 60 later notes 12 stand in daily/, which an automatic turn never reads.
        self.assertLessEqual(sum(r["stale"] for r in rows), 15)
        self.assertGreaterEqual(sum(r["gold_three"] for r in rows if not r["changed"]), 53)
