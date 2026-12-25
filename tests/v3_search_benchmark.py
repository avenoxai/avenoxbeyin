#!/usr/bin/env python3
"""Search benchmark runner and regression contracts (#94). Offline, no model.

Usage:
    python tests/v3_search_benchmark.py
    python -m unittest tests/v3_search_benchmark.py
"""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template/.claude/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))
from v3_package_helpers import inherited_env

spec = importlib.util.spec_from_file_location("evaluate_v3_search", ROOT / "scripts/evaluate_v3_search.py")
evaluator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluator)


class SearchBenchmarkTest(unittest.TestCase):
    def test_frozen_fixture_identity_and_integrity(self):
        """Ensure benchmark fixture matches frozen SHA-256 digest and structure."""
        fixture, digest = evaluator.read_fixture()
        self.assertEqual(digest, "cf175a93ffcc19e44c79c00187f504e6992797c9b92a16160adbc19cf8513627")
        self.assertGreaterEqual(len(fixture["records"]), 35)
        self.assertGreaterEqual(len(fixture["cases"]), 30)

        record_ids = {r["id"] for r in fixture["records"]}
        for case in fixture["cases"]:
            self.assertIn("target_id", case)
            self.assertIn(case["target_id"], record_ids, f"Target {case['target_id']} missing in records")
            self.assertIn("category", case)
            self.assertIn("query", case)

    def test_an_unknown_mode_is_a_usage_error_that_lists_the_modes(self):
        done = subprocess.run([sys.executable, str(ROOT / "scripts/evaluate_v3_search.py"), "--modes", "foo"],
                              capture_output=True, text=True, encoding="utf-8", env=inherited_env(), timeout=60)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        self.assertIn("non_strict_no_daily", done.stderr)

    def topic_fixture(self, name, expected):
        data, digest = evaluator.read_fixture(ROOT / "tests/fixtures/v3" / name)
        self.assertEqual(digest, expected)
        records = {r["id"]: r for r in data["records"]}
        self.assertEqual(len(records), len(data["records"]))
        self.assertEqual(len({q["id"] for q in data["cases"]}), len(data["cases"]))
        for case in data["cases"]:
            target = records[case["target_id"]]
            self.assertNotEqual(target.get("visibility"), "private")
            if "project" in case:
                self.assertEqual(target.get("project"), case["project"])
        return data

    def test_topic_corpus_and_explicit_task_fields(self):
        data = self.topic_fixture("context_relevance.json",
                                  "d465c8e16737816b03b9adbea989d23a09e69b341cc4e7eb7b5c486bbce7249a")
        self.topic_fixture("context_relevance_control.json",
                           "24a0916869def44895d78f07962ff8d9bd54bb76a5d845962af57293de65e710")
        self.topic_fixture("context_titles.json",
                           "170f709f8df1247086f6433f7f93b9c0369177e73b03711a0ae09db37cb247b1")
        # Keep the CLI-only fields out of automatic prompts. Run the entire corpus
        # with evaluate_v3_search.py for a release comparison, not in every CI job.
        with tempfile.TemporaryDirectory() as folder:
            runtime = evaluator.load_runtime()
            store, _ = evaluator.seed_store(runtime, Path(folder), data)
            self.addCleanup(store.close)
            cases = [q for q in data["cases"] if q["category"] == "task_metadata"]
            self.assertEqual(len(cases), 2)
            self.assertEqual(evaluator.evaluate_mode(store, cases, "explicit")["recall_at_1"], 1.0)
            self.assertEqual(evaluator.evaluate_mode(store, cases, "context")["recall_at_5"], 0.0)

    def test_benchmark_execution_and_baseline_contract(self):
        """Execute benchmark and assert operational performance boundaries."""
        report = evaluator.evaluate(modes=["non_strict", "strict"])
        self.assertLess(report["cold_index_ms"], 10000.0, "Cold index should complete under 10 seconds")

        # Non-strict search baseline boundaries
        non_strict = report["modes"]["non_strict"]
        self.assertGreaterEqual(non_strict["recall_at_1"], 0.65, "Baseline non-strict Recall@1 drop")
        self.assertGreaterEqual(non_strict["recall_at_5"], 0.95, "Baseline non-strict Recall@5 drop")
        self.assertLessEqual(non_strict["median_latency_ms"], 150.0, "Latency ceiling exceeded")

        # Strict search: only floors, never ceilings. Single-term queries are now
        # eligible under a separate weight floor; benchmark recall must not regress.
        strict = report["modes"]["strict"]
        self.assertGreaterEqual(strict["recall_at_1"], 0.75, "Baseline strict Recall@1 drop")

        # Baseline control queries must pass at 100%
        self.assertEqual(strict["categories"]["clean_baseline"]["recall_at_1"], 1.0)
        self.assertEqual(non_strict["categories"]["clean_baseline"]["recall_at_1"], 1.0)

    def test_reranked_search_improves_salience_and_recall(self):
        """Field-weighted reranking floors: Recall@1 >= 0.90 and MRR >= 0.90."""
        report = evaluator.evaluate(modes=["reranked"])
        reranked = report["modes"]["reranked"]
        self.assertGreaterEqual(reranked["recall_at_1"], 0.90, "Reranked Recall@1 drop below 90%")
        # Floors with slack, like the baseline asserts: 0.964 today, and a single case moving
        # from rank 1 to 2 costs 0.016, so a 0.95 floor would fail on any one-rank change.
        self.assertGreaterEqual(reranked["mrr"], 0.90, "Reranked MRR drop below 0.90")
        self.assertLessEqual(reranked["median_latency_ms"], 150.0, "Reranked latency ceiling exceeded")


def main():
    report = evaluator.evaluate()
    print(evaluator.format_markdown(report))
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--unittest":
        unittest.main(argv=[sys.argv[0]])
    elif len(sys.argv) > 1 and sys.argv[1] not in ("--report", "-r"):
        unittest.main()
    else:
        raise SystemExit(main())
