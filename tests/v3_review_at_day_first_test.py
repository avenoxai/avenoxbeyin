"""Regression tests for day-first and slash review_at dates in review_health."""
from datetime import date
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3 import MemoryStore
from beyin_v3_projections import review_health
from beyin_v3_sync import SyncEngine


class ReviewAtDayFirstTest(unittest.TestCase):
    def test_review_health_accepts_day_first_and_slash_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            state = root / "state"
            notes = vault / "notes"
            notes.mkdir(parents=True)
            state.mkdir(parents=True)

            (notes / "dot.md").write_text("---\nid: dot\nreview_at: 20.12.2026\n---\nIdea\n", encoding="utf-8")
            (notes / "dash.md").write_text("---\nid: dash\nreview_at: 10-12-2026\n---\nIdea\n", encoding="utf-8")
            (notes / "slash-dmy.md").write_text("---\nid: slash-dmy\nreview_at: 15/12/2026\n---\nIdea\n", encoding="utf-8")
            (notes / "slash-ymd.md").write_text("---\nid: slash-ymd\nreview_at: 2026/12/05\n---\nIdea\n", encoding="utf-8")
            (notes / "future.md").write_text("---\nid: future\nreview_at: 31.12.2999\n---\nIdea\n", encoding="utf-8")
            (notes / "month-first.md").write_text("---\nid: month-first\nreview_at: 12/31/2026\n---\nIdea\n", encoding="utf-8")
            (notes / "junk.md").write_text("---\nid: junk\nreview_at: 20.12.2026Tlater\n---\nIdea\n", encoding="utf-8")

            SyncEngine(vault, state).sync()
            result = review_health(MemoryStore(state, vault), today=date(2026, 12, 26))

            self.assertEqual(
                [(row["id"], row["review_at"], row["days_overdue"]) for row in result["due"]],
                [
                    ("slash-ymd", "2026-12-05", 21),
                    ("dash", "2026-12-10", 16),
                    ("slash-dmy", "2026-12-15", 11),
                    ("dot", "2026-12-20", 6),
                ],
            )
            self.assertEqual(
                [(row["id"], row["review_at"]) for row in result["invalid"]],
                [
                    ("junk", "20.12.2026Tlater"),
                    ("month-first", "12/31/2026"),
                ],
            )


if __name__ == "__main__":
    unittest.main()
