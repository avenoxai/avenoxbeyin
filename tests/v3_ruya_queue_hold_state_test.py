"""Tests for queue_store.publish() hold state preservation on stale cards."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

RESEARCH = Path(__file__).resolve().parents[1] / "extras" / "ruya" / "research"
if str(RESEARCH) not in sys.path:
    sys.path.insert(0, str(RESEARCH))

import queue_store as qs


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _AllowGuard:
    def __call__(self, item, snap):
        return True

    def inspect(self, key, item, snap):
        return {"reason": "fresh"}


class _SupersedeOldSnapGuard:
    def __init__(self, old_snap: str):
        self._old_snap = old_snap

    def __call__(self, item, snap):
        return snap != self._old_snap

    def inspect(self, key, item, snap):
        return {"reason": "fresh"}


class QueueHoldStateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ruya-hold-")
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.vault = base / "vault"
        self.state = base / "state"
        self.home = base / "trial"
        for d in (self.vault, self.state, self.home):
            d.mkdir()
        (self.vault / "t.md").write_text("Target evidence line.\n", encoding="utf-8")
        (self.vault / "s.md").write_text("Support evidence line.\n", encoding="utf-8")
        self.db_path = self.home / "trial.db"
        self.c = sqlite3.connect(self.db_path)
        self.addCleanup(self.c.close)
        self.c.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        qs.init(self.c)
        now = time.time()
        meta = {
            "version": "0.3.0",
            "mode": "live",
            "start": now - 60,
            "end": now + 86400,
            "bind": [str(self.vault), str(self.state)],
            "synthetic_fixture": True,
        }
        for k, v in meta.items():
            self.c.execute("INSERT INTO meta VALUES(?,?)", (k, json.dumps(v)))
        self.c.commit()

        t_raw = (self.vault / "t.md").read_bytes()
        s_raw = (self.vault / "s.md").read_bytes()
        self.refs = {
            "t": {"path": "t.md", "start": 1, "end": 1, "source_hash": _sha(t_raw), "text": "Target evidence line."},
            "s": {"path": "s.md", "start": 1, "end": 1, "source_hash": _sha(s_raw), "text": "Support evidence line."},
        }
        self.proposal = {
            "kind": "finding",
            "target_id": "t",
            "source_ids": ["s"],
            "counter_ids": [],
            "target": "Hold preservation check",
            "reason": "Testing stale hold transition",
            "action": "Keep the user hold until due time",
            "important": True,
        }

    def test_stale_card_with_future_due_stays_held_when_superseded(self):
        with patch.object(qs, "_ruya3_guard", return_value=_AllowGuard()), \
             patch.object(qs, "_ruya3_policy", return_value=[None, None, None]):
            first = qs.publish(self.c, self.vault, self.home, "run1", [self.proposal], self.refs, defer_display=True)
            self.assertEqual(first["published"], 1)
            old_id = first["ids"][0]
            future_due = time.time() + 7200
            self.c.execute("UPDATE cards SET state='stale', shown=NULL, due=? WHERE id=?", (future_due, old_id))
            self.c.commit()
            old_snap = self.c.execute("SELECT snapshot FROM cards WHERE id=?", (old_id,)).fetchone()[0]

        # Add an unrelated note so run2 captures a distinct snapshot; old_snap fails check().
        (self.vault / "other.md").write_text("Unrelated update.\n", encoding="utf-8")
        # Bypass repeat_review duplicate suppression so we exercise publish()'s supersede branch directly.
        with patch.object(qs, "_ruya3_guard", return_value=_SupersedeOldSnapGuard(old_snap)), \
             patch.object(qs, "_ruya3_policy", return_value=[None, None, None]), \
             patch("repeat_review.relation", return_value=(None, None)):
            second = qs.publish(self.c, self.vault, self.home, "run2", [self.proposal], self.refs, defer_display=True)

        self.assertEqual(second["published"], 1)
        new_id = second["ids"][0]
        old_state = self.c.execute("SELECT state FROM cards WHERE id=?", (old_id,)).fetchone()[0]
        state, due = self.c.execute("SELECT state, due FROM cards WHERE id=?", (new_id,)).fetchone()
        self.assertEqual(old_state, "superseded")
        self.assertEqual(
            state,
            "hold",
            "A stale card with an active due timestamp must stay in hold when superseded",
        )
        self.assertEqual(due, future_due)

    def test_active_hold_card_keeps_hold_when_superseded(self):
        with patch.object(qs, "_ruya3_guard", return_value=_AllowGuard()), \
             patch.object(qs, "_ruya3_policy", return_value=[None, None, None]):
            first = qs.publish(self.c, self.vault, self.home, "run1", [self.proposal], self.refs, defer_display=True)
            old_id = first["ids"][0]
            future_due = time.time() + 3600
            self.c.execute("UPDATE cards SET state='hold', shown=NULL, due=? WHERE id=?", (future_due, old_id))
            self.c.commit()
            old_snap = self.c.execute("SELECT snapshot FROM cards WHERE id=?", (old_id,)).fetchone()[0]

        (self.vault / "other.md").write_text("Unrelated update.\n", encoding="utf-8")
        with patch.object(qs, "_ruya3_guard", return_value=_SupersedeOldSnapGuard(old_snap)), \
             patch.object(qs, "_ruya3_policy", return_value=[None, None, None]), \
             patch("repeat_review.relation", return_value=(None, None)):
            second = qs.publish(self.c, self.vault, self.home, "run2", [self.proposal], self.refs, defer_display=True)

        new_id = second["ids"][0]
        state, due = self.c.execute("SELECT state, due FROM cards WHERE id=?", (new_id,)).fetchone()
        self.assertEqual(state, "hold")
        self.assertEqual(due, future_due)

    def test_ready_card_without_hold_does_not_keep_orphan_due(self):
        with patch.object(qs, "_ruya3_guard", return_value=_AllowGuard()), \
             patch.object(qs, "_ruya3_policy", return_value=[None, None, None]):
            first = qs.publish(self.c, self.vault, self.home, "run1", [self.proposal], self.refs, defer_display=True)
            old_id = first["ids"][0]
            self.c.execute("UPDATE cards SET state='ready', shown=NULL, due=? WHERE id=?", (time.time() + 3600, old_id))
            self.c.commit()
            old_snap = self.c.execute("SELECT snapshot FROM cards WHERE id=?", (old_id,)).fetchone()[0]

        (self.vault / "other.md").write_text("Unrelated update.\n", encoding="utf-8")
        with patch.object(qs, "_ruya3_guard", return_value=_SupersedeOldSnapGuard(old_snap)), \
             patch.object(qs, "_ruya3_policy", return_value=[None, None, None]), \
             patch("repeat_review.relation", return_value=(None, None)):
            second = qs.publish(self.c, self.vault, self.home, "run2", [self.proposal], self.refs, defer_display=True)

        new_id = second["ids"][0]
        state, due = self.c.execute("SELECT state, due FROM cards WHERE id=?", (new_id,)).fetchone()
        self.assertEqual(state, "ready")
        self.assertIsNone(due)


if __name__ == "__main__":
    unittest.main()
