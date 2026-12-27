import unittest

from bench import search_eval


class SearchScoreTest(unittest.TestCase):
    def check_score(self, question, ids, *true_flags):
        records = [{"id": key, "text": "blue" if key in ("gold", "old") else ""}
                   for key in ids]
        result = search_eval.score(question, records, set())
        for key in ("first", "three", "outdated", "answer", "gold_first",
                    "gold_three", "also_only", "outdated_before_gold"):
            with self.subTest(flag=key):
                self.assertIs(result.get(key), key in true_flags)

    def test_ranked_notes(self):
        question = dict(id="paint", kind="color", gold=["gold"], also=["helper"],
                        outdated=["old"], answer=["blue"])
        cases = [
            (["gold"], "first", "three", "answer", "gold_first", "gold_three"),
            (["wrong"],),
            ([],),
            (["helper"], "first", "three", "also_only"),
            (["helper", "old", "gold"], "first", "three", "answer", "gold_three",
             "outdated_before_gold"),
            (["gold", "old", "helper"], "first", "three", "answer", "gold_first", "gold_three"),
            (["old", "helper"], "three", "outdated", "also_only", "outdated_before_gold"),
            (["helper", "x", "y", "old"], "first", "three", "also_only", "outdated_before_gold"),
            (["x", "y", "gold"], "three", "answer", "gold_three"),
            (["x", "y", "z", "gold"], "answer"),
            (["helper", "x", "y", "gold"], "first", "three", "answer"),
        ]
        for ids, *true_flags in cases:
            with self.subTest(ids=ids):
                self.check_score(question, ids, *true_flags)

    def test_no_note_needed(self):
        self.check_score(dict(id="greeting", kind="chat"), [])
