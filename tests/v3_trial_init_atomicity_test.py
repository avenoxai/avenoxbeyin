"""Tests for atomic trial.init() creation and single-transaction schema setup."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

RUYA_RESEARCH = Path(__file__).resolve().parents[1] / "extras" / "ruya" / "research"


def _import_trial():
    if str(RUYA_RESEARCH) not in sys.path:
        sys.path.insert(0, str(RUYA_RESEARCH))
    import queue_store
    import trial
    return trial, queue_store


class TestTrialInitAtomicity(unittest.TestCase):
    def setUp(self):
        self.trial, self.queue_store = _import_trial()
        self.temp = tempfile.TemporaryDirectory(prefix="ruya-trial-init-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()

    def test_failed_queue_init_cleans_up_trial_db_for_retry(self):
        with patch.object(self.queue_store, "init", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.trial.init(self.home)

        self.assertFalse(
            (self.home / "trial.db").exists(),
            "Failed trial.init() must not leave a half-initialized trial.db behind",
        )
        # Subsequent init must succeed cleanly instead of raising 'already initialized'.
        self.trial.init(self.home)
        with closing(self.trial.db(self.home, "ro")) as c:
            self.assertEqual(self.trial.get(c, "version"), self.trial.VERSION)
            self.assertEqual(self.trial.get(c, "mode"), "quiet")
            tables = {row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"meta", "events", "runs", "decisions", "cards", "delivery_log", "delivery_snapshots"} <= tables)

    def test_concurrent_init_allows_exactly_one_winner(self):
        barrier = threading.Barrier(4)

        def attempt(_idx):
            barrier.wait(timeout=5)
            try:
                self.trial.init(self.home)
                return "ok"
            except RuntimeError as exc:
                return f"refused:{exc}"

        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(attempt, range(4)))

        self.assertEqual(outcomes.count("ok"), 1, f"Expected exactly one init winner: {outcomes}")
        self.assertEqual(
            [o for o in outcomes if o != "ok"],
            ["refused:already initialized"] * 3,
            f"Losers must report 'already initialized' instead of SQLite errors: {outcomes}",
        )
        with closing(self.trial.db(self.home, "ro")) as c:
            self.assertEqual(self.trial.get(c, "version"), self.trial.VERSION)

    def test_init_does_not_use_executescript(self):
        real_connect = sqlite3.connect
        used_executescript = []

        class _Proxy:
            def __init__(self, inner):
                self._inner = inner

            def executescript(self, sql):
                used_executescript.append(sql)
                return self._inner.executescript(sql)

            def __enter__(self):
                return self._inner.__enter__()

            def __exit__(self, *args):
                return self._inner.__exit__(*args)

            def __getattr__(self, name):
                return getattr(self._inner, name)

        with patch.object(self.trial.sqlite3, "connect", side_effect=lambda *a, **kw: _Proxy(real_connect(*a, **kw))):
            self.trial.init(self.home)

        self.assertEqual(used_executescript, [], "trial.init() must keep DDL and seed in one transaction without executescript()")


if __name__ == "__main__":
    unittest.main()
