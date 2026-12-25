"""Tests for ranking._local() candidate boundary, allowed_ids, and reverse-link indexing."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

RESEARCH = Path(__file__).resolve().parents[1] / "extras" / "ruya" / "research"
if str(RESEARCH) not in sys.path:
    sys.path.insert(0, str(RESEARCH))

import ranking


def _chunk(cid: str, doc_id: str, title: str, text: str, *, links=(), start=1):
    return SimpleNamespace(
        id=cid,
        doc_id=doc_id,
        path=f"notes/{doc_id}.md",
        title=title,
        section="S",
        start=start,
        end=start + 1,
        text=text,
        links=tuple(links),
    )


class _FakeCorpus:
    def __init__(self, chunks, eligible_ids):
        self._chunks = list(chunks)
        self._by_id = {c.id: c for c in self._chunks}
        self._eligible = set(eligible_ids)

    def chunks(self):
        return list(self._chunks)

    def candidate_ids(self):
        return set(self._eligible)

    def remote_session(self):
        return object()

    def get_chunk(self, ident, remote=False, *, session=None):
        return self._by_id.get(ident)

    def search(self, query, limit=12):
        return [c for c in self._chunks if c.id in self._eligible][:limit]


class _FakeEmbedding:
    def __init__(self, rows):
        self._rows = list(rows)
        self.calls = []

    def search_batch(self, queries, limit=10, allowed_ids=None):
        self.calls.append((list(queries), limit, allowed_ids))
        allowed = set(allowed_ids) if allowed_ids is not None else None
        out = []
        for _ in queries:
            filtered = [
                (ident, score)
                for ident, score in self._rows
                if allowed is None or ident in allowed
            ]
            out.append(filtered[:limit])
        return out


class RankingScopeTests(unittest.TestCase):
    def test_semantic_search_receives_allowed_ids_and_excludes_blocked_chunks(self):
        anchor = _chunk("a1", "doc_a", "Anchor", "anchor query text")
        blocked = _chunk("b1", "doc_blocked", "Blocked", "private secret text")
        eligible = _chunk("e1", "doc_e", "Eligible", "eligible match text")
        corpus = _FakeCorpus([anchor, blocked, eligible], eligible_ids={"a1", "e1"})
        embed = _FakeEmbedding([("b1", 0.99), ("a1", 0.95), ("e1", 0.80)])

        chunks, lanes, scores, err = ranking._local(corpus, embed, ["a1"], [])

        self.assertIsNone(err)
        self.assertEqual(len(embed.calls), 1)
        _, _, allowed = embed.calls[0]
        self.assertIsNotNone(allowed, "embedding.search_batch must receive allowed_ids")
        self.assertEqual(set(allowed), {"e1"})
        self.assertNotIn("b1", lanes["a1"]["semantic"])
        self.assertNotIn("b1", scores)
        self.assertIn("e1", lanes["a1"]["semantic"])

    def test_links_and_nearby_exclude_non_candidate_chunks(self):
        anchor = _chunk("a1", "doc_a", "Anchor", "anchor body", links=("doc_b", "doc_e"))
        anchor_blocked_sibling = _chunk("a2", "doc_a", "Anchor", "blocked sibling", start=5)
        anchor_ok_sibling = _chunk("a3", "doc_a", "Anchor", "eligible sibling", start=9)
        blocked_linked = _chunk("b1", "doc_b", "doc_b", "blocked linked")
        ok_linked = _chunk("e1", "doc_e", "doc_e", "eligible linked")
        corpus = _FakeCorpus(
            [anchor, anchor_blocked_sibling, anchor_ok_sibling, blocked_linked, ok_linked],
            eligible_ids={"a1", "a3", "e1"},
        )

        _, lanes, scores, _ = ranking._local(corpus, None, ["a1"], ["b1", "e1"])

        self.assertNotIn("b1", lanes["a1"]["links"])
        self.assertNotIn("a2", lanes["a1"]["nearby"])
        self.assertNotIn("b1", lanes["a1"]["retry"])
        self.assertNotIn("b1", scores)
        self.assertNotIn("a2", scores)
        self.assertIn("e1", lanes["a1"]["links"])
        self.assertIn("a3", lanes["a1"]["nearby"])

    def test_incoming_reverse_links_work_with_eligible_filter(self):
        anchor = _chunk("a1", "doc_a", "doc_a", "anchor body")
        ok_backlink = _chunk("e1", "doc_e", "Backlink", "points to anchor", links=("doc_a",))
        blocked_backlink = _chunk("b1", "doc_b", "BlockedBack", "blocked backlink", links=("doc_a",))
        corpus = _FakeCorpus(
            [anchor, ok_backlink, blocked_backlink],
            eligible_ids={"a1", "e1"},
        )

        _, lanes, scores, _ = ranking._local(corpus, None, ["a1"], [])

        self.assertEqual(lanes["a1"]["links"], ["e1"])
        self.assertNotIn("b1", scores)

    def test_legacy_two_arg_embedding_stub_still_filters_blocked_ids(self):
        anchor = _chunk("a1", "doc_a", "Anchor", "anchor query text")
        blocked = _chunk("b1", "doc_blocked", "Blocked", "private secret text")
        eligible = _chunk("e1", "doc_e", "Eligible", "eligible match text")
        corpus = _FakeCorpus([anchor, blocked, eligible], eligible_ids={"a1", "e1"})

        class _LegacyStub:
            def search_batch(self, queries, limit):
                return [[("b1", 0.99), ("e1", 0.80)][:limit] for _ in queries]

        _, lanes, scores, err = ranking._local(corpus, _LegacyStub(), ["a1"], [])

        self.assertIsNone(err)
        self.assertNotIn("b1", lanes["a1"]["semantic"])
        self.assertNotIn("b1", scores)
        self.assertIn("e1", lanes["a1"]["semantic"])


if __name__ == "__main__":
    unittest.main()
