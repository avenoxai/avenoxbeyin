"""Synthetic monthly review fixtures. No model, production state or vault access."""
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from contextlib import closing
from datetime import datetime, timedelta, timezone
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
        self.enterContext(patch.object(strategy.weekly.ozet, "motor", return_value=None))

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

    def test_same_day_signal_recommendation_follows_input_order(self):
        goals = [goal("2026-12-05"), goal("2026-12-05") | {"project": "beta", "id": "h"}]
        events = [event("error", "2026-12-10", goal="h", fact="Ölçüm hatası", source="beta.md"),
                  event("success", "2026-12-10", fact="Kontrol başarılı", source="alpha.md")]
        for ordered_goals in (goals, goals[::-1]):
            with self.subTest(first_goal=ordered_goals[0]["id"]):
                memory = report(dict(goals=ordered_goals, events=events))["memory"]
                self.assertEqual([r["fact"] for r in memory["signals"]], ["Ölçüm hatası", "Kontrol başarılı"])
                self.assertIn("Kontrol başarılı · alpha.md · 2026-12-10", memory["answer"])

    def test_signals_sort_by_date_then_interleaved_input_order(self):
        goals = [goal("2026-12-05"), goal("2026-12-05") | {"project": "beta", "id": "h"}]
        events = [event("error", "2026-12-12", fact="İlk hata"),
                  event("correction", "2026-12-12", goal="h", fact="Düzeltme"),
                  event("success", "2026-12-12", fact="Son kontrol"),
                  event("success", "2026-12-09", goal="h", fact="Önceki kontrol")]
        memory = report(dict(goals=goals, events=events))["memory"]
        self.assertEqual([r["fact"] for r in memory["signals"]],
                         ["Önceki kontrol", "İlk hata", "Düzeltme", "Son kontrol"])
        self.assertIn("Son kontrol", memory["answer"])
        for row in memory["signals"]:
            self.assertEqual(set(row), {"project", "fact", "ref", "kind"})

    def test_pattern_compares_the_whole_reference_before_the_date(self):
        left = "Notlar · Sera.md#L5"
        right = "Notlar · Kanal.md#L7"
        data = dict(goals=[goal(), goal() | {"project":"beta","id":"h"}],
                    patterns=[dict(id="pair",relation="Ortak ölçüm hatası")],
                    events=[event("error","2026-12-01",pattern="pair",source=left),
                            event("error","2026-12-02",pattern="pair",source=right,goal="h")])
        result = report(data)
        self.assertEqual(len(result["patterns"]), 1)
        for source in (left, right):
            self.assertIn(source, result["memory"]["answer"])
        data["events"][1]["source"] = left
        self.assertFalse(report(data)["patterns"])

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

    def test_turkish_dotted_i_lesson_keeps_latest_evidence(self):
        older = event("lesson", "2026-12-10", fact="ilk ölçümü tekrarla", source="old.md",
                      target="knowledge/old.md", checked_source="knowledge/index.md",
                      checked_at="2026-12-10", knowledge_match=False)
        newer = older | dict(date="2026-12-12", fact="İlk ölçümü tekrarla", source="new.md",
                             target="knowledge/new.md", checked_at="2026-12-13")
        for events in ([older, newer], [newer, older]):
            with self.subTest(first_date=events[0]["date"]):
                result = report(dict(goals=[goal()], events=events))
                self.assertEqual(result["lessons"], [dict(fact="İlk ölçümü tekrarla",
                                 target="knowledge/new.md", ref="new.md · 2026-12-12",
                                 date="2026-12-12", check="knowledge/index.md · 2026-12-13")])
                self.assertEqual(result["omitted_lessons"], 0)

    def test_turkish_dotted_i_duplicate_does_not_displace_another_lesson(self):
        base = event("lesson", "2026-12-10", target="knowledge/concepts/a.md",
                     checked_source="knowledge/index.md", checked_at="2026-12-16", knowledge_match=False)
        facts = ["Sonucu kaydet", "Örneği doğrula", "Süreyi ölç", "Kaynağı belirt",
                 "iş sırasını kaydet", "İş sırasını kaydet"]
        events = [base | dict(date=f"2026-12-{day}", fact=fact)
                  for day, fact in enumerate(facts, start=10)]
        result = report(dict(goals=[goal()], events=events))
        self.assertEqual([item["fact"] for item in result["lessons"]],
                         ["İş sırasını kaydet", "Kaynağı belirt", "Süreyi ölç", "Örneği doğrula", "Sonucu kaydet"])
        self.assertEqual(result["omitted_lessons"], 0)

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

    def trial(self, now, events):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        with closing(sqlite3.connect(home/"trial.db")) as db, db:
            db.executescript("""
                CREATE TABLE meta(k TEXT PRIMARY KEY,v TEXT);
                INSERT INTO meta VALUES ('version','"0.3.0"');
                CREATE TABLE delivery_log(at REAL,kind TEXT,data TEXT);
                CREATE TABLE cards(created REAL,body TEXT);
            """)
            db.execute("INSERT INTO cards VALUES (?, 'do-not-echo')", (now,))
            for at, kind, key, choice in events:
                detail = dict(id=key*16, choice=choice, note="do-not-echo")
                db.execute("INSERT INTO delivery_log VALUES (?,?,?)", (at, kind, json.dumps(detail)))
        return home

    def test_trial_read_only_aggregate(self):
        now = datetime(2026,12,11,12).timestamp()
        answers = [("a","beklet"), ("b","reddet"), ("c","duzenle"), ("a","uygula"), ("d","beklet")]
        events = [(now+i, "answer", key, choice) for i, (key, choice) in enumerate(answers)]
        events.append((now+10*86400, "answer", "e", "reddet"))
        for i, choice in enumerate(("yanlis", "faydali", "uygulandi")):
            events.append((now+i, "outcome", "a", choice))
        home = self.trial(now, events)
        path = home/"trial.db"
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

    def test_card_closures_replace_holds_without_counting_archived_feedback(self):
        now = datetime(2026,12,11,12).timestamp()
        home = self.trial(now, [(now,"answer",key,"beklet") for key in ("a","b","c")])
        path = home/"trial.db"
        with closing(sqlite3.connect(path)) as db, db:
            for key, choice, origin in (("a","reddet","card"), ("b","not","card"),
                                        ("d","reddet","legacy"), ("e","reddet","draft")):
                detail = dict(id=key*16, choice=choice, origin=origin, note="do-not-echo")
                db.execute("INSERT INTO delivery_log VALUES (?,'feedback',?)", (now,json.dumps(detail)))
        before = path.read_bytes()
        result = report({}, trial_home=home)
        metrics = result["memory"]["metrics"]["trial"]
        self.assertEqual((metrics["defer"],metrics["reject"],metrics["accept"]), (1,1,0))
        self.assertEqual(metrics["reject_with_reason"], 1)
        self.assertEqual(metrics["reject_pct"], 100)
        self.assertNotIn("do-not-echo", json.dumps(result))
        self.assertEqual(path.read_bytes(), before)

    def test_configured_timezone_decides_the_month(self):
        # 21:30 UTC on 30 November is already 1 December at UTC+3. No host timezone can match both.
        at = datetime(2026, 11, 30, 21, 30, tzinfo=timezone.utc)
        weeks = [dict(week("2026-11-30", "defer"), closed_at=at.isoformat())]
        home = self.trial(at.timestamp(), [(at.timestamp(), "answer", "a", "uygula"),
                                           (at.timestamp(), "outcome", "a", "faydali")])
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


if __name__ == "__main__":
    unittest.main()
