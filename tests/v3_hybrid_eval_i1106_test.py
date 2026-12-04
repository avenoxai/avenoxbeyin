import importlib.util, re, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ev", ROOT / "bench/eval_i1106_hybrid.py")
ev = importlib.util.module_from_spec(spec); spec.loader.exec_module(ev)


class HybridEvalTest(unittest.TestCase):
    def test_deterministic(self):
        a, b = ev.evaluate(), ev.evaluate()
        for rep in (a, b):
            for sv in rep["splits"].values():
                for v in sv["systems"].values():
                    v.pop("median_latency_ms")
        self.assertEqual(a, b)

    def test_splits_disjoint(self):
        dev_ids = {r["id"] for r in ev.DEV_RECORDS}
        test_ids = {r["id"] for r in ev.TEST_RECORDS}
        self.assertFalse(dev_ids & test_ids)
        self.assertFalse({r["title"] for r in ev.DEV_RECORDS} & {r["title"] for r in ev.TEST_RECORDS})
        self.assertFalse({c[2] for c in ev.DEV_CASES} & {c[2] for c in ev.TEST_CASES})
        dev_proj = {r["project"] for r in ev.DEV_RECORDS if r["project"]}
        test_proj = {r["project"] for r in ev.TEST_RECORDS if r["project"]}
        self.assertFalse(dev_proj & test_proj)

    def test_cases_valid_and_dimensions_covered(self):
        for recs, cases in ev.SPLITS.values():
            ids = {r["id"] for r in recs}
            for dim, proj, q, target in cases:
                self.assertTrue(target is None or target in ids)
            self.assertEqual({c[0] for c in cases}, set(ev.DIMS))

    def test_thresholds_frozen_from_dev_only(self):
        tuned = ev.tune_on_dev()
        self.assertEqual((tuned["cos"], tuned["bm25"]), (ev.ABSTAIN_COS, ev.ABSTAIN_BM25))

    def test_no_pii_patterns(self):
        blob = ""
        for recs, cases in ev.SPLITS.values():
            blob += " ".join(r["title"] + r["text"] for r in recs) + " ".join(c[2] for c in cases)
        self.assertIsNone(re.search(r"[\w.]+@[\w.]+\.\w+|https?://|\d{10,}|[A-Za-z]:\\", blob))

    def test_project_boundary_zero_leak_all_paths(self):
        rep = ev.evaluate()
        for sp, sv in rep["splits"].items():
            for path, b in sv["boundary"].items():
                self.assertGreater(b["queries"], 0)
                self.assertEqual(b["leaked_records"], 0, (sp, path))

    def test_heldout_report_not_gated_on_win(self):
        # Honest evaluation: held-out numbers are reported, not tuned. Only sanity-bound them.
        sysd = ev.evaluate()["splits"]["test"]["systems"]
        for system in sysd.values():
            for count in ("positive", "negative"):
                self.assertGreater(sum(d[count] for d in system["dimensions"].values()), 0)
            for metric in ev._pooled(system):
                self.assertGreaterEqual(metric, 0)
                self.assertLessEqual(metric, 1)


if __name__ == "__main__":
    unittest.main()
