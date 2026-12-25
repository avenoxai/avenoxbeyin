"""Tests for research._deduplicate_candidates() action/scope preservation and counter disjointness."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

RESEARCH = Path(__file__).resolve().parents[1] / "extras" / "ruya" / "research"
if str(RESEARCH) not in sys.path:
    sys.path.insert(0, str(RESEARCH))

import research


def _make_state(chunks):
    state = research._ArchiveState(log=lambda *a, **kw: None, stop=lambda: False, budgets=dict(research.DEFAULT_BUDGETS))
    for ch in chunks:
        state.register_chunk(ch, source="seed", shown_to=research.RESEARCHERS)
    return state


def _cand(cid, author, *, target="Target note", action="Do A", scope="Scope A",
          source_ids=("c1", "c2"), counter_ids=(), kind="finding", status="accepted"):
    c = {
        "candidate_id": cid,
        "author": author,
        "kind": kind,
        "source_ids": list(source_ids),
        "success_ids": [],
        "target_id": source_ids[0],
        "counter_ids": list(counter_ids),
        "target": target,
        "scope": scope,
        "reason": f"Reason for {cid}",
        "action": action,
        "important": False,
        "skill": research._empty_skill(),
        "reviewers": [author],
        "decision_reasons": [],
        "rejection_reasons": [],
        "status": status,
    }
    c["card"] = research._build_card_dict(c)
    return c


class MergeEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.state = _make_state([
            {"id": "c1", "doc_id": "d1", "start": 1, "end": 2, "text": "Evidence one text"},
            {"id": "c2", "doc_id": "d2", "start": 1, "end": 2, "text": "Evidence two text"},
            {"id": "c3", "doc_id": "d3", "start": 1, "end": 2, "text": "Evidence three text"},
        ])

    def test_distinct_action_or_scope_not_silently_merged(self):
        a = _cand("researcher_a:1", research.RESEARCHER_A, action="Update checklist", scope="Project A")
        b = _cand("researcher_b:1", research.RESEARCHER_B, action="Archive old doc", scope="Project A")
        c = _cand("researcher_b:2", research.RESEARCHER_B, action="Update checklist", scope="Project B")

        cands = [a, b, c]
        research._deduplicate_candidates(cands, self.state)

        self.assertEqual(a["status"], "accepted")
        self.assertEqual(b["status"], "accepted", "Distinct accepted action must not be dropped as merged_duplicate")
        self.assertEqual(c["status"], "accepted", "Distinct accepted scope must not be dropped as merged_duplicate")

    def test_conflicting_support_and_counter_ids_not_merged_into_same_card(self):
        a = _cand(
            "researcher_a:1",
            research.RESEARCHER_A,
            source_ids=("c1", "c2"),
            counter_ids=(),
        )
        b = _cand(
            "researcher_b:1",
            research.RESEARCHER_B,
            source_ids=("c1", "c2"),
            counter_ids=("c1",),
        )

        cands = [a, b]
        research._deduplicate_candidates(cands, self.state)

        self.assertEqual(a["status"], "accepted")
        self.assertEqual(b["status"], "accepted", "Cards disagreeing on support vs counter evidence must stay separate")
        self.assertFalse(set(a["card"]["source_ids"]) & set(a["card"]["counter_ids"]))

    def test_identical_accepted_candidates_still_merge(self):
        a = _cand("researcher_a:1", research.RESEARCHER_A, counter_ids=())
        b = _cand("researcher_b:1", research.RESEARCHER_B, counter_ids=("c3",))

        cands = [a, b]
        research._deduplicate_candidates(cands, self.state)

        self.assertEqual(a["status"], "accepted")
        self.assertEqual(b["status"], "merged_duplicate")
        self.assertEqual(a["card"]["counter_ids"], ["c3"])
        self.assertEqual(set(a["reviewers"]), {research.RESEARCHER_A, research.RESEARCHER_B})


if __name__ == "__main__":
    unittest.main()
