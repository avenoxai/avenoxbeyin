"""Synthetic monthly review fixtures. No model, production state or vault access."""
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from contextlib import closing
from datetime import datetime
from pathlib import Path

if __package__:
    from . import strategy
else:
    import strategy


def report(data, **kwargs):
    return strategy.build_report(data, enabled=True, as_of="2026-12-16", **kwargs)


def goal(start="2026-12-01"):
    return {"id": "g", "project": "alpha", "target": "Deneme", "date": start, "source": "status.md#L2"}


def event(kind, day, **other):
    return dict(goal="g", kind=kind, date=day, fact="Örnek", source="example.md#L1") | other


def week(day, choice, project="P", topic="Deneme", **extra):
    return dict(project=project, batch=day, closed_at=day+"T12:00:00Z", through=None,
                decisions=[dict(topic=topic, decision=choice, reason="do-not-echo", **extra)])


class StrategyTests(unittest.TestCase):
    def setUp(self):
        isolated = patch.object(strategy.weekly.ozet, "motor", return_value=None)
        isolated.start()
        self.addCleanup(isolated.stop)

    def test_opt_in_before_access(self):
        for disabled in (False, None, 1, "yes"):
            with self.assertRaises(PermissionError):
                strategy.build_report(None, enabled=disabled, trial_home="unreachable")
        with self.assertRaises(ValueError):
            report({"messages": ["transcript"]})

    def test_no_claims_when_empty(self):
        result = report({})
        self.assertIsNone(result["memory"]["metrics"]["weekly"]["accept_pct"])
        self.assertIsNone(result["memory"]["metrics"]["trial"])
        self.assertEqual(strategy.render(result).count("\n## "), 5)
        self.assertIn("Kullanıcının yanıtı", strategy.render(result))

    def test_example(self):
        path = Path(__file__).with_name("monthly-example.json")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        result = report(data)
        self.assertEqual(len(result["trajectory"]), 2)
        self.assertEqual(len(result["patterns"]), 1)
        self.assertEqual(result["stalled"][0]["days"], 25)
        self.assertEqual(result["stalled"][0]["deferrals"], 2)
        self.assertEqual(len(result["lessons"]), 1)
        self.assertIn("daily/2026-12-07.md#L7", result["memory"]["answer"])
        data["goals"][1]["project"] = data["goals"][0]["project"]
        self.assertFalse(report(data)["patterns"])

    def test_strict_threshold_order_and_future(self):
        events = [event("progress", "2026-12-17", fact="future-marker")]
        self.assertFalse(report(dict(goals=[goal("2026-12-02")], events=events))["stalled"])
        data = dict(goals=[goal()], events=events)
        self.assertEqual(report(data)["stalled"][0]["days"], 15)
        self.assertNotIn("future-marker", strategy.render(report(data)))
        events.extend([event("defer","2026-12-05"), event("progress","2026-12-06")])
        self.assertFalse(report(data)["stalled"])
        events.append(event("defer","2026-12-07"))
        stalled = report(data)["stalled"][0]
        self.assertEqual(stalled["deferrals"], 1)
        self.assertFalse(stalled["frozen"])
        events.append(event("done","2026-12-07"))
        self.assertFalse(report(data)["stalled"])

    def test_previous_progress_carries_over(self):
        data = dict(goals=[goal("2026-10-10")], events=[event("progress","2026-11-30")])
        result = report(data)
        self.assertEqual(result["stalled"][0]["days"], 16)
        self.assertFalse(result["trajectory"][0]["progress"])
        data["events"].append(event("done","2026-11-30"))
        self.assertFalse(report(data)["trajectory"])
        data["events"].append(event("reopen","2026-12-10"))
        self.assertTrue(report(data)["trajectory"])
        self.assertFalse(report(data)["stalled"])

    def test_missing_evidence_and_unsupported_relation(self):
        data = dict(goals=[goal(), goal() | {"project":"beta","id":"h"}],
                    events=[event("problem","2026-12-01",pattern="pair"),
                            event("problem","2026-12-02",pattern="pair",goal="h"),
                            event("progress","2026-12-03",source=None)])
        result = report(data)
        self.assertFalse(result["patterns"])
        self.assertFalse(result["trajectory"][0]["progress"])
        self.assertEqual(len(result["uncertain"]), 2)
        self.assertFalse(any(item["id"] == "g" for item in result["stalled"]))

    def test_lesson_cap_absence_check_and_duplicate(self):
        base = event("lesson","2026-12-10",target="knowledge/concepts/a.md",
                     checked_source="knowledge/index.md", checked_at="2026-12-11", knowledge_match=False)
        events = [base | dict(fact=f"lesson-{i}") for i in range(7)]
        events.extend([events[0], base | dict(knowledge_match=True), base | dict(checked_at="2026-12-20")])
        result = report(dict(goals=[goal()], events=events))
        self.assertEqual(len(result["lessons"]), 5)
        self.assertEqual(result["omitted_lessons"], 2)
        self.assertEqual(len(result["uncertain"]), 1)

    def test_explicit_input_screen(self):
        for key, value in (("source", "../secret.md"), ("source", "D:/tmp/data.md"),
                           ("target", "[[link]]"), ("target", "mail@example.org"),
                           ("target", "password=sample"), ("target", "a\n# title")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                report(dict(goals=[goal() | {key:value}]))

    def test_weekly_latest_by_project_and_topic(self):
        weeks = [week("2026-12-10", "accept", topic="Deneme!"),
                 week("2026-12-09", "defer"), week("2026-12-10", "reject", "Q"),
                 week("2026-11-10", "reject", "R"), week("2026-12-17", "reject", "R"),
                 week("2026-12-11", "defer", topic="Başka")]
        result = report({"weeks": weeks})
        metrics = result["memory"]["metrics"]["weekly"]
        self.assertEqual(metrics["batches"], 4)
        self.assertEqual(metrics["accept_pct"], 50)
        self.assertEqual(metrics["reject_with_reason"], 1)
        self.assertEqual(metrics["defer"], 1)
        self.assertNotIn("do-not-echo", json.dumps(result))
        weeks.append(weeks[0])
        with self.assertRaises(ValueError):
            report({"weeks":weeks})

    def test_prior_deferred_items_separate_from_rates(self):
        weeks = [week("2026-11-15", "defer"), week("2026-11-16", "defer", "Q"),
                 week("2026-12-01", "accept")]
        metrics = report({"weeks": weeks})["memory"]["metrics"]["weekly"]
        self.assertEqual(metrics["batches"], 1)
        self.assertEqual(metrics["pending_earlier"], 1)
        self.assertEqual(metrics["accept_pct"], 100)
        self.assertEqual(metrics["defer"], 0)

    def test_trial_read_only_aggregate(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            path = home / "trial.db"
            now = datetime(2026,12,11,12).timestamp()
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript("""
                    CREATE TABLE meta(k TEXT PRIMARY KEY,v TEXT);
                    INSERT INTO meta VALUES ('version','"0.3.0"');
                    CREATE TABLE delivery_log(at REAL,kind TEXT,data TEXT);
                    CREATE TABLE cards(created REAL,body TEXT);
                """)
                db.execute("INSERT INTO cards VALUES (?, 'do-not-echo')",(now,))
                for idx, (key, answer) in enumerate([("a","beklet"), ("b","reddet"), ("c","duzenle"),
                                                      ("a","uygula"), ("d","beklet"), ("e","reddet")]):
                    at = now + idx + (10*86400 if key == "e" else 0)
                    detail = dict(id=key*16, choice=answer, note="do-not-echo")
                    db.execute("INSERT INTO delivery_log VALUES (?, 'answer', ?)",(at,json.dumps(detail)))
                for idx, choice in enumerate(("yanlis", "faydali", "uygulandi")):
                    detail = dict(id="a"*16, choice=choice, note="do-not-echo")
                    db.execute("INSERT INTO delivery_log VALUES (?, 'outcome', ?)",(now+idx,json.dumps(detail)))
            snapshot = path.read_bytes()
            result = report({}, trial_home=home)
            metrics = result["memory"]["metrics"]["trial"]
            self.assertEqual(metrics["created"], 1)
            self.assertEqual(metrics["outcomes"], {"faydali": 1})
            self.assertEqual(metrics["final"], 2)
            self.assertEqual(metrics["accept_pct"], 50)
            self.assertEqual(metrics["edit"], 1)
            self.assertEqual(metrics["defer"], 1)
            self.assertEqual(metrics["reject_with_reason"], 1)
            self.assertNotIn("do-not-echo", json.dumps(result))
            self.assertEqual(snapshot, path.read_bytes())
            self.assertEqual(list(home.iterdir()), [path])


if __name__ == "__main__":
    unittest.main()
