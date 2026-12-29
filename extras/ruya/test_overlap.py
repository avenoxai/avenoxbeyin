"""Local lexical hints use fictional examples."""
import copy
import json
import unittest

if __package__:
    from .overlap import suggest
else:
    from overlap import suggest


class Overlap(unittest.TestCase):
    def setUp(self):
        self.card = dict(target="Sera fan ayarı", reason="Bitki sıcakta kuruyor",
                         action="Çatıdaki fan hızını yükselt")

    def test_stable_zero_based_indices_no_mutation_or_text(self):
        research = [self.card, dict(self.card, target="SERA FAN AYARI!")]
        weekly = [dict(topic="Sera fan ayarları", reason="Yapraklar sıcak",
                       action="Fan hızını düşür")]
        before = copy.deepcopy((research, weekly))
        result = suggest(research, weekly)
        self.assertEqual([(d["pair"], d["left"], d["right"]) for d in result],
                         [("research_research", 0, 1), ("research_weekly", 0, 0), ("research_weekly", 1, 0)])
        self.assertEqual(result[0]["reason"], "same_title")
        self.assertEqual(result[0]["containment_pct"], 100)
        self.assertEqual(before, (research, weekly))
        output = json.dumps(result, ensure_ascii=False).casefold()
        for term in ("sera", "fan", "yaprak", "bitki", "sıcak"):
            self.assertNotIn(term, output)

    def test_boilerplate_or_single_term_not_enough(self):
        generic = dict(target="Açık iş listesi", reason="Yeni proje kararı",
                       action="Yeni karar için öner")
        different = dict(topic="Sera için tohum", reason="Tohum seç", action="Teklif al")
        self.assertEqual(suggest([self.card, generic, generic], [different]), [])
        self.assertEqual(suggest([], [different, different]), [])

    def test_project_codes_in_titles_match_only_in_full(self):
        card = dict(target="PROJE1042", reason="Pompa arızası", action="Filtreyi değiştir")
        same = dict(topic="Proje1042", reason=card["reason"], action=card["action"])
        different = dict(same, topic="PROJE1043")
        rows = suggest([card], [different, same])
        self.assertEqual([(d["right"], d["reason"], d["shared_title"]) for d in rows],
                         [(1, "same_title", 1)])

    def test_project_code_counts_as_shared_context(self):
        card = dict(target="Pompa", reason="PROJE1042", action="Debiyi ölç")
        same = dict(topic="Pompa", reason="Proje1042", action="Contayı değiştir")
        different = dict(same, reason="PROJE1043")
        rows = suggest([card], [same, different])
        self.assertEqual([(d["right"], d["reason"], d["shared_terms"]) for d in rows],
                         [(0, "same_title", 2)])

    def test_context_including_contradiction_needs_human_review(self):
        same = dict(topic="Sera serinletme", reason="Bitki sıcakta kuruyor",
                    action="Fan hızını azalt")
        rows = suggest([self.card], [same])
        self.assertEqual(rows[0]["reason"], "shared_context")
        self.assertEqual(rows[0]["shared_title"], 1)
        self.assertGreaterEqual(rows[0]["shared_terms"], 4)

    def test_validation_no_echo(self):
        for bad in ([dict(target="sensitive")], [self.card] * 101, "sensitive"):
            with self.assertRaises(ValueError) as caught:
                suggest(bad, [])
            self.assertNotIn("sensitive", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
