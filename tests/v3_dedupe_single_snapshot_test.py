import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as v3
import beyin_v3_dedupe as dedupe


def _passage_context():
    first = {
        "id": "rec-1",
        "source": "notes/alpha.md",
        "source_sha256": "a" * 64,
        "text": "Section One\n\nFirst passage body " + ("alpha " * 35),
        "text_truncated": True,
    }
    second = {
        "id": "rec-1",
        "source": "notes/alpha.md",
        "source_sha256": "a" * 64,
        "text": "Section Two\n\nSecond passage body " + ("beta " * 35),
        "text_truncated": True,
    }
    joined = {
        "id": "rec-1",
        "source": "notes/alpha.md",
        "source_sha256": "a" * 64,
        "text": first["text"] + "\n\n[...]\n\n" + second["text"],
        "text_truncated": True,
    }
    ctx = v3.PackedContext(
        {
            "records": [dict(first)],
            "citations": [{"id": "rec-1", "source": "notes/alpha.md"}],
            "abstained": False,
            "truncated": True,
            "omitted_count": 0,
            "used_chars": len(first["text"]),
            "budget_chars": 4000,
            "stale_count": 0,
        }
    )
    ctx.sources = (first,)
    ctx.seconds = {"rec-1": second}
    ctx.wider = {"rec-1": joined}
    ctx.extensions = {}
    return ctx, first, second


class DedupeSingleSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        dedupe.save_settings(self.state, True)

    def tearDown(self):
        self.tmp.cleanup()

    def _seed_first(self, first, now=1000.0):
        dedupe.record_delivered(self.state, "claude", "sess-1", [first], now=now)

    def test_drop_delivered_reads_ledger_once_for_duplicate_passages(self):
        ctx, first, second = _passage_context()
        self._seed_first(first, now=1000.0)
        real_read = dedupe._read_ledger
        calls = []

        def spy(path, now=None):
            calls.append(path)
            return real_read(path, now=now)

        with mock.patch.object(dedupe, "_read_ledger", side_effect=spy):
            kept, dupes = dedupe.drop_delivered(self.state, "claude", "sess-1", ctx, now=1005.0)

        self.assertEqual(len(calls), 1, f"expected 1 ledger read, got {len(calls)}")
        self.assertEqual(dupes, [])
        self.assertEqual([r["text"] for r in kept["records"]], [second["text"]])

    def test_drop_delivered_fails_open_if_ledger_vanishes_between_reads(self):
        ctx, first, _second = _passage_context()
        self._seed_first(first, now=1000.0)
        real_read = dedupe._read_ledger
        state = {"count": 0}

        def vanishing(path, now=None):
            state["count"] += 1
            if state["count"] == 1:
                return real_read(path, now=now)
            # Simulate concurrent reset_session()/expiry/eviction removing the ledger entry.
            return {}, None, None, False

        with mock.patch.object(dedupe, "_read_ledger", side_effect=vanishing):
            kept, dupes = dedupe.drop_delivered(self.state, "claude", "sess-1", ctx, now=1005.0)

        self.assertEqual(len(kept["records"]), 1)
        self.assertEqual(dupes, [])

    def test_drop_delivered_does_not_mix_two_snapshots_on_concurrent_sha_change(self):
        ctx, first, _second = _passage_context()
        self._seed_first(first, now=1000.0)
        real_read = dedupe._read_ledger
        calls = {"count": 0}

        def mutated(path, now=None):
            calls["count"] += 1
            if calls["count"] == 1:
                return real_read(path, now=now)
            return (
                {"rec-1": {"sha": "b" * 64, "windows": [dedupe.WHOLE]}},
                None,
                None,
                False,
            )

        with mock.patch.object(dedupe, "_read_ledger", side_effect=mutated):
            kept, dupes = dedupe.drop_delivered(self.state, "claude", "sess-1", ctx, now=1005.0)

        self.assertEqual(calls["count"], 1)
        self.assertEqual([r["id"] for r in kept["records"]], ["rec-1"])
        self.assertEqual(dupes, [])

    def test_filter_novel_preserves_behavior_when_disabled_or_missing_session(self):
        ctx, first, _second = _passage_context()
        self._seed_first(first, now=1000.0)
        dedupe.save_settings(self.state, False)
        novel, dupes = dedupe.filter_novel(self.state, "claude", "sess-1", [first], now=1005.0)
        self.assertEqual(novel, [first])
        self.assertEqual(dupes, [])
        kept, dupes2 = dedupe.drop_delivered(self.state, "claude", "sess-1", ctx, now=1005.0)
        self.assertEqual(len(kept["records"]), 1)
        self.assertEqual(dupes2, [])


if __name__ == "__main__":
    unittest.main()
