"""drop_delivered and render_context must keep PackedContext metadata aligned with kept records."""
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as v3
import beyin_v3_dedupe as dedupe


def _record(rid, text, sha="a" * 64):
    return {
        "id": rid,
        "source": f"notes/{rid}.md",
        "source_sha256": sha,
        "revision": 1,
        "kind": "note",
        "visibility": "internal",
        "status": "active",
        "facts": {},
        "text": text,
    }


class DedupePackAttrsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name) / "state"
        self.state.mkdir(parents=True)
        (self.state / dedupe.SETTINGS_FILE).write_text('{"enabled": true}', encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_drop_delivered_preserves_query_project_share_and_filtered_scores(self):
        seen = _record("seen", "Previously delivered note about alpha.")
        fresh = _record("fresh", "New note about quartz migration steps.")
        extra = _record("extra", "Another note about quartz rollback plan.")
        context = v3.pack_context(
            [seen, fresh, extra],
            limit=3,
            budget_chars=5000,
            query="quartz migration",
            project="proj-a",
            share="balanced",
            scores=(9.0, 5.0, 4.0),
        )
        dedupe.record_delivered(self.state, "claude", "sess-1", [seen], now=100)

        kept, duplicates = dedupe.drop_delivered(self.state, "claude", "sess-1", context, now=101)
        self.assertEqual([r["id"] for r in duplicates], ["seen"])
        self.assertEqual(kept.query, "quartz migration")
        self.assertEqual(kept.project, "proj-a")
        self.assertEqual(kept.share, "balanced")
        self.assertEqual(kept.scores, (5.0, 4.0))

    def test_drop_delivered_filters_dict_query_and_local_feedback_by_kept_ids(self):
        seen = _record("seen", "Previously delivered content.")
        fresh = _record("fresh", "Fresh content with warning.")
        context = v3.pack_context(
            [seen, fresh],
            limit=2,
            budget_chars=5000,
            query={"seen": "old query", "fresh": "new query"},
            scores=(7.0, 3.0),
        )
        context.local_feedback = {"seen": "wrong", "fresh": "stale"}
        dedupe.record_delivered(self.state, "claude", "sess-2", [seen], now=100)

        kept, _ = dedupe.drop_delivered(self.state, "claude", "sess-2", context, now=101)
        self.assertEqual(kept.query, {"fresh": "new query"})
        self.assertEqual(kept.scores, (3.0,))
        self.assertEqual(kept.local_feedback, {"fresh": "stale"})

        rendered, delivered = v3.render_context(kept, 5000)
        self.assertIn('"local_feedback": "stale"', rendered)
        self.assertEqual(delivered.local_feedback, {"fresh": "stale"})

    def test_drop_delivered_keeps_query_centered_clipping_in_render_context(self):
        seen = _record("seen", "Previously delivered short note.")
        prefix = "# Overview\n\n" + ("Intro filler sentence. " * 40)
        target = "\n\n## Answer\n\nUNIQUEANCHORTOKEN marks the exact answer section for this prompt."
        suffix = "\n\n## Notes\n\n" + ("Trailing filler sentence. " * 40)
        fresh = _record("fresh", prefix + target + suffix)
        context = v3.pack_context(
            [seen, fresh],
            limit=2,
            budget_chars=8000,
            query="UNIQUEANCHORTOKEN answer",
            scores=(8.0, 6.0),
        )
        dedupe.record_delivered(self.state, "claude", "sess-3", [seen], now=100)

        kept, _ = dedupe.drop_delivered(self.state, "claude", "sess-3", context, now=101)
        rendered, _ = v3.render_context(kept, 900)
        self.assertIn("UNIQUEANCHORTOKEN", rendered)

    def test_render_context_preserves_local_feedback_across_rerender(self):
        fresh = _record("fresh", "Note carrying local feedback.")
        context = v3.pack_context([fresh], limit=1, budget_chars=4000, query="feedback")
        context.local_feedback = {"fresh": "wrong"}

        first_text, delivered = v3.render_context(context, 4000)
        self.assertIn('"local_feedback": "wrong"', first_text)
        self.assertEqual(delivered.local_feedback, {"fresh": "wrong"})

        second_text, _ = v3.render_context(delivered, 4000)
        self.assertIn('"local_feedback": "wrong"', second_text)


if __name__ == "__main__":
    unittest.main()
