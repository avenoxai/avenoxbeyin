import importlib.util, re, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ev", ROOT / "bench/eval_i1106_hybrid.py")
ev = importlib.util.module_from_spec(spec); spec.loader.exec_module(ev)

class HybridEvalTest(unittest.TestCase):
    def test_deterministic_and_complete(self):
        a, b = ev.evaluate(), ev.evaluate()
        for rep in (a, b):
            for v in rep["systems"].values():
                v.pop("median_latency_ms")
        self.assertEqual(a, b)
        self.assertEqual(set(ev.SYSTEMS), set(a["systems"]))
        for v in a["systems"].values():
            self.assertEqual(set(v["dimensions"]), {"turkish_names", "paraphrase", "no_answer", "project_boundary"})

    def test_case_targets_exist_and_dimensions_covered(self):
        ids = {r["id"] for r in ev.RECORDS}
        for dim, proj, q, target in ev.CASES:
            self.assertTrue(target is None or target in ids)
        self.assertEqual({c[0] for c in ev.CASES}, {"turkish_names", "paraphrase", "no_answer", "project_boundary"})

    def test_fixture_has_no_pii_patterns(self):
        blob = " ".join(r["title"] + r["text"] for r in ev.RECORDS) + " ".join(c[2] for c in ev.CASES)
        self.assertIsNone(re.search(r"[\w.]+@[\w.]+\.\w+|https?://|\d{10,}|[A-Za-z]:\\", blob))

    def test_hybrid_abstain_floors(self):
        s = ev.evaluate()["systems"]["hybrid_rrf_abstain"]["dimensions"]
        self.assertEqual(s["no_answer"]["false_positive_rate"], 0.0)
        self.assertEqual(s["project_boundary"]["leak_rate"], 0.0)

if __name__ == "__main__":
    unittest.main()
