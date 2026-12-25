"""Regression tests for consistent UTC timestamp parsing in beyin_v3_projections."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_projections as projections


def _make_db(receipts):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE receipts(id TEXT PRIMARY KEY, payload TEXT)")
    db.execute(
        "CREATE TABLE receipt_checkpoints("
        "harness TEXT, session TEXT, at REAL, turn_at REAL DEFAULT 0, "
        "prompt_at REAL DEFAULT 0, edit_at REAL DEFAULT 0, "
        "project TEXT, project_id TEXT, PRIMARY KEY(harness, session))"
    )
    for event_id, payload in receipts:
        db.execute("INSERT INTO receipts VALUES (?, ?)", (event_id, json.dumps(payload)))
    return db


class ReceiptTimestampContractTest(unittest.TestCase):
    def test_latest_receipts_treats_naive_iso_as_utc(self):
        expected = datetime(2026, 6, 15, 10, 0, 0, tzinfo=timezone.utc).timestamp()
        db = _make_db([
            (
                "e-naive",
                {
                    "event_id": "e-naive",
                    "harness": "claude",
                    "session": "s-naive",
                    "created_at": "2026-06-15T10:00:00",
                    "summary": "naive utc stamp",
                    "refs": [],
                },
            ),
            (
                "e-zulu",
                {
                    "event_id": "e-zulu",
                    "harness": "codex",
                    "session": "s-zulu",
                    "created_at": "2026-06-15T10:00:00Z",
                    "summary": "zulu utc stamp",
                    "refs": [],
                },
            ),
        ])
        self.addCleanup(db.close)

        latest = projections._latest_receipts(db)
        self.assertEqual(latest[("claude", "s-naive")], expected)
        self.assertEqual(latest[("codex", "s-zulu")], expected)

    def test_receipt_coverage_matches_naive_utc_receipt_against_utc_checkpoint(self):
        stamp = datetime(2026, 6, 15, 10, 0, 0, tzinfo=timezone.utc).timestamp()
        db = _make_db([
            (
                "e1",
                {
                    "event_id": "e1",
                    "harness": "claude",
                    "session": "s1",
                    "created_at": "2026-06-15T10:00:00",
                    "summary": "done",
                    "refs": [],
                },
            )
        ])
        self.addCleanup(db.close)
        db.execute(
            "INSERT INTO receipt_checkpoints(harness, session, at, turn_at, prompt_at, edit_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("claude", "s1", stamp, stamp, stamp, stamp),
        )

        coverage = projections.receipt_coverage(db, now=stamp + 60, read_only=True)
        self.assertEqual(coverage["total"], 1)
        self.assertEqual(coverage["covered"], 1)
        self.assertEqual(coverage["missing"], 0)

    def test_knowledge_freshness_treats_naive_and_zulu_receipts_as_utc(self):
        distilled_ts = datetime(2026, 6, 15, 9, 30, 0, tzinfo=timezone.utc).timestamp()
        db = _make_db([
            (
                "e-naive",
                {
                    "event_id": "e-naive",
                    "harness": "claude",
                    "session": "s1",
                    "created_at": "2026-06-15T10:00:00",
                    "summary": "after distillation",
                    "refs": [],
                },
            ),
            (
                "e-zulu",
                {
                    "event_id": "e-zulu",
                    "harness": "claude",
                    "session": "s2",
                    "created_at": "2026-06-15T10:05:00Z",
                    "summary": "also after distillation",
                    "refs": [],
                },
            ),
            (
                "e-bad",
                {
                    "event_id": "e-bad",
                    "harness": "claude",
                    "session": "s3",
                    "created_at": "not-a-timestamp",
                    "summary": "ignored",
                    "refs": [],
                },
            ),
        ])
        self.addCleanup(db.close)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            knowledge = root / "knowledge"
            knowledge.mkdir()
            note = knowledge / "concept.md"
            note.write_text(
                "---\nupdated: 2026-06-15T09:30:00Z\n---\n# Concept\n",
                encoding="utf-8",
            )
            os.utime(note, (distilled_ts, distilled_ts))

            freshness = projections.knowledge_freshness(root, db, now=distilled_ts + 3600)

        self.assertEqual(freshness["total_receipts"], 2)
        self.assertEqual(freshness["receipts_since"], 2)


if __name__ == "__main__":
    unittest.main()
