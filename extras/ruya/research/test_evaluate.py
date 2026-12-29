"""Read-only weekly evaluation against a populated synthetic trial."""
import hashlib
import json
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path

from evaluate import evaluate
from trial import TR, WEEK, slot_key, begin, db, init, local, save

FIRST, SECOND = "1" * 16, "2" * 16
RUN, GONE = "8" * 16, "9" * 16
WORDS, VECTOR, BOTH, WITHHELD = ("p_" + char * 32 for char in "abcd")
START = datetime(2026, 12, 16, 12, tzinfo=TR).timestamp()


class EvaluateTest(unittest.TestCase):
    def delivery(self, states, events):
        from evaluate import _delivery
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        init(home)
        with closing(db(home)) as conn, conn:
            for key, state in states.items():
                conn.execute("INSERT INTO cards VALUES(?,?,?,?,?,?,?,?,?)",
                             (key, key, START, state, "{}", "", None, None, RUN))
            for kind, key, choice, origin in events:
                data = dict(id=key, choice=choice, origin=origin, note="private-sentinel")
                conn.execute("INSERT INTO delivery_log VALUES(?,?,?)", (START, kind, json.dumps(data)))
            conn.execute("INSERT INTO delivery_log VALUES(?,?,?)", (START, "review_only", "{}"))
            report = _delivery(conn, home, START, START+1)
        self.assertEqual(report["log_counts"]["review_only"], 1)
        self.assertNotIn("private-sentinel", json.dumps(report))
        return report

    def test_delivery_separates_events_from_last_choice_and_archives(self):
        report = self.delivery({FIRST: "accepted", SECOND: "closed"}, [
            ("answer", FIRST, "beklet", ""), ("answer", FIRST, "uygula", ""),
            ("feedback", SECOND, "reddet", "card"),
            ("feedback", "3"*16, "reddet", "legacy"),
            ("feedback", "4"*16, "not", "draft"),
            ("outcome", FIRST, "uygulandi", ""), ("outcome", FIRST, "faydali", ""),
        ])
        self.assertEqual(report["decisions"], {"beklet": 1, "uygula": 1, "reddet": 1})
        self.assertEqual(report["latest_card_decisions"], {"answer:uygula": 1, "feedback:reddet": 1})
        self.assertEqual(report["archived_feedback"], {"legacy:reddet": 1, "draft:not": 1})
        self.assertEqual(report["outcomes"], {"uygulandi": 1, "faydali": 1})
        self.assertEqual(report["latest_card_outcomes"], {"faydali": 1})
        self.assertEqual(report["explicitly_acknowledged"], 2)

    def test_outcome_coverage_counts_each_action_decision_once(self):
        third, fourth = "3" * 16, "4" * 16
        report = self.delivery({FIRST: "accepted", SECOND: "edited", third: "rejected", fourth: "hold"}, [
            ("answer", FIRST, "beklet", ""), ("answer", FIRST, "uygula", ""),
            ("outcome", FIRST, "uygulandi", ""), ("outcome", FIRST, "yanlis", ""),
            ("answer", SECOND, "düzenle", ""), ("answer", third, "reddet", ""),
            ("outcome", third, "faydali", ""), ("answer", fourth, "beklet", ""),
            ("feedback", "5" * 16, "test", "draft"),
        ])
        self.assertEqual(report["outcome_coverage"],
                         {"action_cards": 2, "with_outcome": 1, "pending": 1, "ratio": 0.5})
        self.assertEqual(report["outcomes"], {"uygulandi": 1, "yanlis": 1, "faydali": 1})

    def test_no_action_decisions_leave_the_coverage_ratio_undefined(self):
        report = self.delivery({FIRST: "closed"}, [("feedback", FIRST, "not", "card")])
        self.assertEqual(report["outcome_coverage"],
                         {"action_cards": 0, "with_outcome": 0, "pending": 0, "ratio": None})

    def test_unknown_feedback_origin_stays_out_and_card_closures_keep_their_label(self):
        report = self.delivery({SECOND: "closed"}, [
            ("feedback", SECOND, "kapsam", "card"),
            ("feedback", "5"*16, "reddet", "Müşteri Şifre Arşivi"),
        ])
        self.assertEqual(report["decisions"], {"kapsam": 1})
        self.assertEqual(report["latest_card_decisions"], {"feedback:kapsam": 1})
        self.assertEqual(report["archived_feedback"], {})
        self.assertNotIn("Müşteri", json.dumps(report, ensure_ascii=False))

    def test_partial_and_full_aggregate_no_content_and_no_writes(self):
        with tempfile.TemporaryDirectory(prefix="ruya-review-") as folder:
            home = Path(folder).resolve()
            self.assertEqual(evaluate(home)["assessment"], "not_started")
            init(home)
            with closing(db(home)) as connection:
                begin(connection, home, now=START)
                day = local(START).date().isoformat()
                with connection:
                    connection.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)",
                                       (RUN, day, START + 1, START + 5, "ok", "{}"))
                    next_day = slot_key(START, 1)
                    connection.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)",
                                       (GONE, next_day, START + 172800, START + 172810, "ok", "{}"))
                    connection.execute("INSERT INTO events VALUES(?,?,?,?)",
                                       (START + 3, RUN, "model", json.dumps({"input_tokens": 123, "output_tokens": 17})))
                    for ident, state, kind in ((FIRST, "offered", "link"), (SECOND, "small", "skill")):
                        connection.execute("INSERT INTO cards VALUES(?,?,?,?,?,?,?,?,?)",
                                           (ident, ident, START + 1, state,
                                            json.dumps({"kind": kind, "title": "privacy-marker"}), "", None, None, RUN))
                        connection.execute("INSERT INTO delivery_log VALUES(?,?,?)",
                                           (START + 1, "published", json.dumps({"id": ident})))
                    for event, data in (
                        ("offered", {"ids": [FIRST]}),
                        ("answer", {"id": FIRST, "choice": "beklet", "note": "privacy-marker"}),
                        ("outcome", {"id": FIRST, "choice": "faydali", "note": "privacy-marker"}),
                        ("draft", {"id": SECOND}),
                    ):
                        connection.execute("INSERT INTO delivery_log VALUES(?,?,?)",
                                           (START + 5, event, json.dumps(data)))
                run = home / RUN
                run.mkdir()
                save(run / "selection.json", {"seed_ids": [BOTH], "blind_ids": [BOTH],
                                               "missed_areas": ["privacy-marker"]})
                save(run / "ranking.json", {"ids": [WORDS, VECTOR, BOTH, WITHHELD], "retry_ids": [VECTOR],
                    "report": {"lanes": {BOTH: {"text": [WORDS, BOTH], "semantic": {VECTOR: .9, BOTH: .8}}},
                               "jev": {"status": "on", "local_only": [WITHHELD],
                                       "http_requests": 1, "usage": {"input_tokens": 456}}}})
                save(run / "research.json", {"candidates": [
                        {"candidate_id": "c1", "status": "accepted", "kind": "link",
                         "source_ids": [WORDS, BOTH], "target_id": BOTH, "summary": "privacy-marker"},
                        {"candidate_id": "c2", "status": "rejected", "kind": "skill",
                         "source_ids": [VECTOR], "sufficiency": {"has_unresolved_counter": True}}],
                    "evidence_refs": {key: {"excerpt": "privacy-marker"} for key in (WORDS, VECTOR, BOTH)}})
                save(run / "checks.json", [{"id": "c1", "status": "ready"}])
            original = {p.relative_to(home): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in home.rglob("*") if p.is_file()}

            partial = evaluate(home, now=START + 10)
            self.assertEqual(partial["assessment"], "partial")
            self.assertEqual(partial["slots"], {"ok": 1, "future": 3})
            self.assertFalse(partial["runs"][0]["artifact_gaps"])
            self.assertEqual(partial["delivery"]["offered_to_conversation"], 1)
            self.assertEqual(partial["delivery"]["explicitly_acknowledged"], 1)
            self.assertIsNone(partial["delivery"]["actual_view_count"])
            self.assertEqual(partial["delivery"]["missing_draft_ids"], [SECOND])
            self.assertEqual(partial["explicit_usefulness_outcomes"], 1)
            self.assertEqual(partial["cost"]["provider_tokens"]["jev"]["input_tokens"], 456)
            rank = partial["runs"][0]["evidence"]["retrieval_overlap"]
            self.assertEqual(rank["text_only"]["cited_ids"], [WORDS])
            self.assertEqual(rank["semantic_only"]["shown_ids"], [VECTOR])
            self.assertEqual(rank["both"]["cited_ids"], [BOTH])
            self.assertEqual(partial["runs"][0]["evidence"]["follow_up"]["local_only_or_unavailable_to_jev"],
                             [WITHHELD])
            self.assertEqual(partial["runs"][0]["sampling"]["cited_blind_ids"], [BOTH])
            self.assertEqual(partial["runs"][0]["review"]["rejection_flags"], {"unresolved_counter": 1})
            self.assertNotIn("privacy-marker", json.dumps(partial))

            final = evaluate(home, now=START + WEEK)
            self.assertEqual(final["assessment"], "complete_window")
            self.assertFalse(final["partial"])
            self.assertEqual(final["slots"], {"ok": 2, "missing": 2})
            self.assertEqual(len(final["runs"][1]["artifact_gaps"]), 4)
            self.assertEqual(original, {p.relative_to(home): hashlib.sha256(p.read_bytes()).hexdigest()
                                        for p in home.rglob("*") if p.is_file()})


if __name__ == "__main__":
    unittest.main()
