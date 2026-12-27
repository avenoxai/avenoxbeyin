import unittest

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
