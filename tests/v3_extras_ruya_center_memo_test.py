"""Regression and equivalence tests for call-local label memoization in ruya center._research()."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
RUYA_AUTO = REPO_ROOT / "extras" / "ruya" / "auto"
RUYA_ROOT = REPO_ROOT / "extras" / "ruya"
RUYA_RESEARCH = REPO_ROOT / "extras" / "ruya" / "research"
for _p in (RUYA_AUTO, RUYA_ROOT, RUYA_RESEARCH):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import center  # noqa: E402
import ozet  # noqa: E402


class _AllowShown:
    def __call__(self, refs, *texts):
        return True


def _empty_rows(pre_outcomes=None):
    return {
        "reports": [],
        "runs": [],
        "outcomes": list(pre_outcomes or []),
        "closed": [],
        "old": [],
        "reviews": [],
        "review_groups": [],
        "unverified": [],
        "defer": [],
        center.ACCEPT: [],
        center.REJECT: [],
        center.PENDING: [],
    }


def _build_trial(root, rng, *, num_cards=10, num_logs=40, samples=None):
    vault = root / "vault"
    trial = root / "trial"
    state = root / "state"
    vault.mkdir()
    trial.mkdir()
    state.mkdir()

    base_ts = 1_800_000_000.0
    if samples is None:
        samples = [
            "Uygulandı.",
            "Kaydedildi.",
            "İnceleme tamamlandı — şifre/ölçüm yok.",
            "Türkçe karakterler: ğüşıöç ĞÜŞİÖÇ",
            "Gerekçe özeti " + ("uzun " * 40),
            "Çok uzun " + ("x" * 3300),
            "sk-1234567890abcdef1234567890",
            "ghp_abcdefghijklmnopqrstuvwxyz123456",
            "TR33 0006 1005 1978 6457 8413 26",
            "+90 555 123 45 67",
            "05321234567",
            "banka hesabı bilgisi",
            "https://example.invalid/secret",
            "[[private/note]]",
            "A" * 150,
            "",
            None,
            12345,
            ["unexpected"],
        ]

    with closing(sqlite3.connect(trial / "trial.db")) as c, c:
        c.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)")
        c.execute("CREATE TABLE runs(id TEXT PRIMARY KEY, started REAL, status TEXT, summary TEXT)")
        c.execute("CREATE TABLE events(run TEXT, at REAL, event TEXT, data TEXT)")
        c.execute("CREATE TABLE delivery_log(at REAL, kind TEXT, data TEXT)")
        c.execute("CREATE TABLE cards(id TEXT PRIMARY KEY, created REAL, state TEXT, body TEXT, snapshot TEXT, due REAL)")

        meta = {
            "bind": [str(vault.resolve()), str(state.resolve())],
            "version": "3.45.3",
            "start": base_ts,
            "end": base_ts + 604800,
            "mode": "dry",
            "render_pending": 0,
            "interval_hours": 12,
            "continuous": False,
        }
        c.executemany("INSERT INTO meta VALUES(?,?)", [(k, json.dumps(v)) for k, v in meta.items()])
        c.execute(
            "INSERT INTO runs VALUES(?,?,?,?)",
            ("run-1", base_ts, "ok", json.dumps({"release": "3.45.3", "published": 1, "jev": 2, "jev_scored": 2})),
        )
        c.execute(
            "INSERT INTO events VALUES(?,?,?,?)",
            ("run-1", base_ts + 10, "model", json.dumps({"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 5})),
        )

        card_ids = []
        for i in range(num_cards):
            cid = f"{i:016x}"
            card_ids.append(cid)
            title = rng.choice(samples)
            st = rng.choice(["accepted", "rejected", "edited"])
            body = {"title": title, "refs": [{"path": "knowledge/note.md", "role": "Hedef"}]}
            c.execute("INSERT INTO cards VALUES(?,?,?,?,?,?)", (cid, base_ts + i * 5, st, json.dumps(body), "{}", None))

        for i in range(num_logs):
            cid = rng.choice(card_ids)
            kind = rng.choice(["answer", "outcome", "feedback"])
            note = rng.choice(samples)
            t = base_ts + 100 + i * 2
            if kind == "answer":
                data = {"id": cid, "note": note}
            elif kind == "outcome":
                data = {"id": cid, "choice": rng.choice(list(center.OUTCOMES)), "note": note}
            else:
                data = {"id": cid, "choice": rng.choice(["reddet", "not", "test", "kosullu", "kapsam"]), "origin": "card", "note": note}
            c.execute("INSERT INTO delivery_log VALUES(?,?,?)", (t, kind, json.dumps(data)))

    now = datetime.fromtimestamp(base_ts + 5000, tz=timezone.utc)
    return vault.resolve(), trial.resolve(), now


class ResearchLabelMemoTests(unittest.TestCase):
    def setUp(self):
        self._orig_engine = center._ENGINE
        center._ENGINE = str(REPO_ROOT)

    def tearDown(self):
        center._ENGINE = self._orig_engine

    def test_memo_hits_and_does_not_leak_across_calls(self):
        self.assertTrue(ozet.tam_suzgec())
        rng = random.Random(42)
        with tempfile.TemporaryDirectory() as td:
            vault, trial, now = _build_trial(
                Path(td),
                rng,
                num_cards=6,
                num_logs=30,
                samples=["Uygulandı.", "Kaydedildi."],
            )
            seen_calls = []
            orig_label = center._label

            def spy_label(value, limit=120):
                seen_calls.append((value, limit))
                return orig_label(value, limit)

            with patch.object(center, "_label", side_effect=spy_label):
                center._research(vault, trial, now, _empty_rows(), shown=_AllowShown())
                first_call_count = len(seen_calls)
                # At most 2 distinct strings x 2 limits (120 for card titles, 220 for log notes)
                self.assertLessEqual(first_call_count, 4)
                self.assertEqual(len(seen_calls), len(set(seen_calls)))

                # Second call must not reuse cached entries from the first call
                seen_calls.clear()
                center._research(vault, trial, now, _empty_rows(), shown=_AllowShown())
                self.assertEqual(len(seen_calls), first_call_count)

    def test_secrets_and_limits_handled_identically_on_120_randomized_runs(self):
        rng = random.Random(2026)
        orig_label = center._label

        for seed in range(120):
            with tempfile.TemporaryDirectory() as td:
                local_rng = random.Random(seed)
                vault, trial, now = _build_trial(Path(td), local_rng, num_cards=8, num_logs=30)
                pre = [f"pre-existing-{seed}"]

                rows_memo = _empty_rows(pre_outcomes=pre)
                res_memo = center._research(vault, trial, now, rows_memo, shown=_AllowShown())

                # Compare against unmemoized path by ensuring every secret/limit behaves identically
                rows_ref = _empty_rows(pre_outcomes=pre)
                with patch.object(center, "_label", side_effect=lambda v, lim=120: orig_label(v, lim)):
                    res_ref = center._research(vault, trial, now, rows_ref, shown=_AllowShown())

                self.assertEqual(res_memo, res_ref, f"mismatch at seed={seed}")
                self.assertEqual(rows_memo, rows_ref, f"rows mismatch at seed={seed}")
                # Pre-existing outcome must stay at the end (insert(0, ...) semantics)
                self.assertEqual(rows_memo["outcomes"][-1], pre[0])

                # Raw secret strings must never appear in any rendered row
                joined = json.dumps(rows_memo, ensure_ascii=False)
                for secret in (
                    "sk-1234567890abcdef1234567890",
                    "ghp_abcdefghijklmnopqrstuvwxyz123456",
                    "TR33 0006 1005 1978 6457 8413 26",
                    "+90 555 123 45 67",
                    "05321234567",
                    "banka hesabı bilgisi",
                    "https://example.invalid/secret",
                    "[[private/note]]",
                ):
                    self.assertNotIn(secret, joined, f"secret leaked at seed={seed}: {secret}")


if __name__ == "__main__":
    unittest.main()
