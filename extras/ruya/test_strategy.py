"""Synthetic monthly review and local overlap hints. No model, production state or vault access."""
import copy
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from overlap import suggest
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

    def trial(self, created, *rows):
        """A trial folder with one card and (time, kind, detail) log rows."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = Path(folder.name).resolve()
        with closing(sqlite3.connect(home / "trial.db")) as db, db:
            db.executescript("""
                CREATE TABLE meta(k TEXT PRIMARY KEY,v TEXT);
                INSERT INTO meta VALUES ('version','"0.3.0"');
                CREATE TABLE delivery_log(at REAL,kind TEXT,data TEXT);
                CREATE TABLE cards(created REAL,body TEXT);
            """)
            db.execute("INSERT INTO cards VALUES (?, 'do-not-echo')", (created,))
            db.executemany("INSERT INTO delivery_log VALUES (?,?,?)",
                           [(at, kind, json.dumps(dict(detail, note="do-not-echo"))) for at, kind, detail in rows])
        return home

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
        self.assertEqual([metrics[k] for k in ("batches", "accept_pct", "reject_with_reason", "defer")], [4, 50, 1, 1])
        self.assertNotIn("do-not-echo", json.dumps(result))
        weeks.append(weeks[0])
        with self.assertRaises(ValueError):
            report({"weeks":weeks})

    def test_prior_deferred_items_separate_from_rates(self):
        weeks = [week("2026-11-15", "defer"), week("2026-11-16", "defer", "Q"),
                 week("2026-12-01", "accept")]
        metrics = report({"weeks": weeks})["memory"]["metrics"]["weekly"]
        self.assertEqual([metrics[k] for k in ("batches", "pending_earlier", "accept_pct", "defer")], [1, 1, 100, 0])

    def test_trial_read_only_aggregate(self):
        now = datetime(2026,12,11,12).timestamp()
        answers = [("a","beklet"), ("b","reddet"), ("c","duzenle"), ("a","uygula"), ("d","beklet"), ("e","reddet")]
        home = self.trial(now, *((now + idx + (10*86400 if key == "e" else 0), "answer", dict(id=key*16, choice=choice))
                                 for idx, (key, choice) in enumerate(answers)),
                          *((now + idx, "outcome", dict(id="a"*16, choice=choice))
                            for idx, choice in enumerate(("yanlis", "faydali", "uygulandi"))))
        path = home / "trial.db"
        snapshot = path.read_bytes()
        result = report({}, trial_home=home)
        metrics = result["memory"]["metrics"]["trial"]
        expected = dict(created=1, outcomes={"faydali": 1}, final=2, accept_pct=50, edit=1, defer=1,
                        reject_with_reason=1)
        self.assertEqual({k: metrics[k] for k in expected}, expected)
        self.assertNotIn("do-not-echo", json.dumps(result))
        self.assertEqual(snapshot, path.read_bytes())
        self.assertEqual(list(home.iterdir()), [path])

    def test_configured_timezone_decides_the_month(self):
        # 21:30 UTC on 30 November is already 1 December at UTC+3. No host timezone can match both.
        at = datetime(2026, 11, 30, 21, 30, tzinfo=timezone.utc)
        weeks = [dict(week("2026-11-30", "defer"), closed_at=at.isoformat())]
        home = self.trial(at.timestamp(), *((at.timestamp(), kind, dict(id="a"*16, choice=choice))
                                            for kind, choice in (("answer", "uygula"), ("outcome", "faydali"))))
        for hours, as_of, counted, day in ((3, "2026-12-16", 1, "2026-12-01"), (0, "2026-12-16", 0, "2026-11-30"),
                                           (3, "2026-11-30", 0, None), (0, "2026-11-30", 1, "2026-11-30")):
            with self.subTest(hours=hours, as_of=as_of):
                metrics = strategy.build_report(dict(weeks=weeks), enabled=True, as_of=as_of, trial_home=home,
                                                tz=timezone(timedelta(hours=hours)))["memory"]["metrics"]
                weekly, trial = metrics["weekly"], metrics["trial"]
                self.assertEqual([weekly["batches"], weekly["defer"]], [counted]*2)
                self.assertEqual(weekly["pending_earlier"], int(as_of > "2026-12" and not counted))
                self.assertEqual([trial["created"], trial["accept"], len(trial["outcomes"])], [counted]*3)
                self.assertEqual(weekly["refs"], ["weekly.history · " + day] if day else [])
                self.assertEqual("trial.db/delivery_log · " + str(day) in trial["refs"], bool(counted))

    def test_today_follows_the_configured_timezone(self):
        # The two offsets are 26 hours apart, so their calendar days always differ.
        ends = [strategy.build_report({}, enabled=True, tz=timezone(timedelta(hours=h)))["end"] for h in (14, -12)]
        self.assertGreater(*ends)


class Overlap(unittest.TestCase):
    card = dict(target="Sera fan ayarı", reason="Bitki sıcakta kuruyor", action="Çatıdaki fan hızını yükselt")

    def test_stable_zero_based_indices_no_mutation_or_text(self):
        research = [self.card, dict(self.card, target="SERA FAN AYARI!")]
        weekly = [dict(topic="Sera fan ayarları", reason="Yapraklar sıcak",
                       action="Fan hızını düşür")]
        before = copy.deepcopy((research, weekly))
        result = suggest(research, weekly)
        self.assertEqual([(d["pair"], d["left"], d["right"]) for d in result],
                         [("research_research", 0, 1), ("research_weekly", 0, 0), ("research_weekly", 1, 0)])
        self.assertEqual(result[0]["reason"], "same_title")
        self.assertEqual(result[0]["containment_pct"], 100)
        self.assertEqual(before, (research, weekly))
        output = json.dumps(result, ensure_ascii=False).casefold()
        for term in ("sera", "fan", "yaprak", "bitki", "sıcak"):
            self.assertNotIn(term, output)

    def test_boilerplate_or_single_term_not_enough(self):
        generic = dict(target="Açık iş listesi", reason="Yeni proje kararı",
                       action="Yeni karar için öner")
        different = dict(topic="Sera için tohum", reason="Tohum seç", action="Teklif al")
        self.assertEqual(suggest([self.card, generic, generic], [different]), [])
        self.assertEqual(suggest([], [different, different]), [])

    def test_context_including_contradiction_needs_human_review(self):
        same = dict(topic="Sera serinletme", reason="Bitki sıcakta kuruyor",
                    action="Fan hızını azalt")
        rows = suggest([self.card], [same])
        self.assertEqual(rows[0]["reason"], "shared_context")
        self.assertEqual(rows[0]["shared_title"], 1)
        self.assertGreaterEqual(rows[0]["shared_terms"], 4)

    def test_validation_no_echo(self):
        for bad in ([dict(target="sensitive")], [self.card] * 101, "sensitive"):
            with self.assertRaises(ValueError) as caught:
                suggest(bad, [])
            self.assertNotIn("sensitive", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
