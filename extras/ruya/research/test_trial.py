"""Consent, the trial window, the gate before a model and the read-only evaluation. All data is synthetic."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import engine
import modelio
import ruya_settings as cfg
import trial
from evaluate import _delivery, evaluate

FIRST, SECOND = "1" * 16, "2" * 16
RUN, GONE = "8" * 16, "9" * 16
WORDS, VECTOR, BOTH, WITHHELD = ("p_" + char * 32 for char in "abcd")
START = datetime(2026, 12, 16, 12, tzinfo=trial.TR).timestamp()
TWO_DAYS = 172800


class Home(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()

    def open(self, name="trial"):
        """The database of a new trial."""
        home = self.home / name
        home.mkdir()
        trial.init(home)
        database = trial.db(home)
        self.addCleanup(database.close)
        return home, database


class Window(Home):
    def test_a_week_has_four_runs_two_days_apart(self):
        home, c = self.open()
        t = START + .5
        self.assertFalse(trial.gate(c, home, t))
        trial.begin(c, home, now=t)
        self.assertFalse(trial.gate(c, home, t - .1))
        self.assertTrue(trial.claim(c, home, t))
        self.assertFalse(trial.claim(c, home, t + 1))
        self.assertFalse(trial.gate(c, home, t + trial.WEEK))
        self.assertTrue(trial.gate(c, home, t + trial.WEEK - .001))
        self.assertIsNone(trial.claim(c, home, t + TWO_DAYS - .01))
        for i in range(1, 4):
            self.assertTrue(trial.claim(c, home, t + i * TWO_DAYS))
            self.assertIsNone(trial.claim(c, home, t + i * TWO_DAYS + 2))
        self.assertIsNone(trial.claim(c, home, t + trial.WEEK))
        self.assertIsNone(trial.claim(c, home, t + trial.WEEK - 1))
        self.assertEqual(c.execute("SELECT count(*) FROM runs").fetchone()[0], 4)
        (home / "DUR").touch()
        self.assertFalse(trial.gate(c, home, t + 5))
        with self.assertRaises(ValueError):
            trial.begin(c, home, now=t + 10)

    def test_opt_in_keeps_first_report_bounded(self):
        home, c = self.open()
        trial.begin(c, home, now=START, continuous=True)
        for i in (0, 1, 2, 3, 4, 9):
            stamp = START + i * TWO_DAYS
            self.assertTrue(trial.claim(c, home, stamp))
            self.assertIsNone(trial.claim(c, home, stamp + 1))
        self.assertEqual(c.execute("SELECT count(*) FROM runs").fetchone()[0], 6)
        self.assertEqual(len(evaluate(home, now=stamp)["runs"]), 4)
        (home / "DUR").touch()
        self.assertFalse(trial.gate(c, home, stamp + TWO_DAYS))

    def test_start_records_the_continuous_choice_and_never_changes_a_running_window(self):
        for chosen in (False, True):
            with self.subTest(chosen=chosen):
                home, c = self.open(str(chosen))
                grants = ("research", "astra") + (("continuous",) if chosen else ())
                with patch.object(trial, "db", lambda *a, real=trial.db: real(home)), \
                     patch.object(trial, "HOME", home), patch.object(trial.begin, "__defaults__", (home, 0, None)), \
                     patch("builtins.print"), patch.object(cfg, "allowed", side_effect=grants.__contains__):
                    trial.start()
                end = trial.get(c, "end")
                self.assertIs(trial.get(c, "continuous"), chosen)
                # Granting it later does not extend a window that began without it.
                with patch.object(cfg, "allowed", return_value=True):
                    self.assertEqual(bool(trial.claim(c, home, end + 60)), chosen)
                with c:
                    trial.put(c, "interval_hours", 12)
                self.assertFalse(trial.gate(c, home, end + 60))

    def test_a_trial_without_a_stored_interval_runs_twice_a_day_and_an_unknown_one_is_refused(self):
        home, c = self.open()
        trial.begin(c, home, now=START)
        with c:
            trial.put(c, "interval_hours", 0)
        with self.assertRaisesRegex(ValueError, "interval"):
            trial.claim(c, home, START)
        with c:
            c.execute("DELETE FROM meta WHERE k='interval_hours'")
        for i in range(14):
            self.assertTrue(trial.claim(c, home, START + i * 43200))
        self.assertIsNone(trial.claim(c, home, START + trial.WEEK))

    def test_a_trial_database_is_called_damaged_only_when_it_is(self):
        with patch.object(trial, "HOME", self.home):
            step = trial.problem(sqlite3.OperationalError("x"))
            self.assertIn("trial.db yok. Dosyayı yedeğinden", step)
            (self.home / "trial.db").write_bytes(b"x")
            for text in ("attempt to write a readonly database", "unable to open database file"):
                answer = trial.problem(sqlite3.OperationalError(text))
                self.assertIn("iznini", answer)
                self.assertNotIn("bozuk", answer)
            for text in ("file is not a database", "database disk image is malformed"):
                answer = trial.problem(sqlite3.DatabaseError(text))
                self.assertIn("bozuk", answer)
                self.assertIn("Onu başka yere taşıyın, sonra", answer)  # start refuses while the file is there


class Gate(Home):
    def test_budget(self):
        for left in (70, 69, 10, 1, 0):
            with patch.object(modelio, "remaining", return_value=left):
                self.assertEqual(modelio.Session("test", None)._allowed(), left)
        with patch.object(modelio, "remaining", return_value=None), \
             self.assertRaisesRegex(RuntimeError, "quota_guard"), modelio.Session("blocked", None):
            self.fail()

    def test_overlapping_lines(self):
        refs = {k: dict(doc_id="A", text=k, start=i, end=j)
                for k, i, j in [("a", 1, 2), ("b", 2, 2), ("c", 3, 4), ("d", 4, 8)]}
        for ids, count in ("ab", 1), ("dc", 1), ("ac", 2):
            self.assertEqual(engine.independent(refs, list(ids)), count)

    def test_existing_decision_and_independent_plan_conflict(self):
        refs = {i: dict(doc_id=i, path=i, start=1, end=1, text=i) for i in "abc"}
        card = dict(source_ids=["a", "b"], target_id="a", counter_ids=["c"], target="Panel",
                    action="Planı karşılaştır", kind="link")
        review = dict(verdict="recorded", supporting_ids=["a"], counter_ids=["c"])
        cand = dict(card=card, status="accepted", candidate_id="d", success_ids=[], reviews=[review],
                    sufficiency=dict(sufficient_for_card=True))
        def ready():
            return engine.eligible(dict(candidates=[cand]), refs)[0]
        self.assertFalse(ready())
        review.update(verdict="plan_conflict")
        self.assertEqual(ready()[0][1]["kind"], "conflict")
        # Two real successes would pass as a skill. A plan conflict is a reminder, never a method.
        for part, change in ((card, dict(action="https://example.invalid/")), (refs["c"], dict(derived=True)),
                             (review, dict(counter_ids=["a"])), (card, dict(kind="skill"))):
            with self.subTest(change=change), patch.dict(part, change), patch.dict(cand, success_ids=["a", "b"]):
                self.assertFalse(ready())
        cand["success_ids"] = ["a", "b"]
        self.assertTrue(ready())

    def test_separate_thread_stop_expiry_missing(self):
        home = self.home / "trial"
        with ThreadPoolExecutor(1) as pool, patch.object(cfg, "allowed", return_value=True), \
             patch.object(engine, "HOME", home), patch.object(engine, "gate", lambda c: trial.gate(c, home)):
            def active():
                return pool.submit(engine.remote_active).result(timeout=8)
            self.assertFalse(active())
            home, c = self.open()
            window = trial.begin(c, home)
            self.assertTrue(active())
            with patch("trial.time.time", return_value=window["end"]):
                self.assertFalse(active())
            (home / "DUR").touch()
            self.assertFalse(active())

    def test_cli_needs_astra_and_the_pinned_digest_and_accepts_a_bom_in_its_settings(self):
        cli = self.home / "cli"
        cli.write_bytes(b"fixture")
        (self.home / ".codex").mkdir()
        (self.home / ".codex/config.toml").write_bytes("[mcp_servers.demo]\nenabled = true\n".encode("utf-8-sig"))
        def command(allowed, digest):
            with patch.object(Path, "home", return_value=self.home), patch.object(modelio, "CLI", cli), \
                 patch.object(modelio.subprocess, "Popen", side_effect=AssertionError("started")), \
                 patch.object(cfg, "allowed", return_value=allowed), patch.object(cfg, "SETTINGS", digest):
                return modelio._command()
        with self.assertRaisesRegex(RuntimeError, "validate installed package"):
            command(False, {})
        with self.assertRaisesRegex(RuntimeError, "digest changed"):
            command(True, {"cli_sha256": "0" * 64})
        self.assertIn("mcp_servers.demo.enabled=false",
                      command(True, {"cli_sha256": hashlib.sha256(b"fixture").hexdigest()}))


class Consent(Home):
    """No grants from the repository, no implicit escalation or persistent consent."""
    def setUp(self):
        super().setUp()
        self.path = self.home / "local.json"
        self.settings = dict({k: str(self.home / k) for k in ("vault", "private", "project", "skill", "state", "trial",
                                                              "auto_dir")},
                             version=cfg.VERSION, research_dir=str(cfg.ROOT), astra=True)
        self.enterContext(patch.object(cfg, "CONFIG", self.path))

    def write(self, **change):
        self.path.write_text(json.dumps(dict(self.settings, **change)))

    def test_revoke_or_rebind(self):
        self.assertEqual(cfg.read(), {})
        self.write()
        with patch.object(cfg, "SETTINGS", cfg.read()):
            self.assertTrue(cfg.allowed("astra"))
            self.assertFalse(cfg.allowed("weekly_jev"))
            self.assertFalse(cfg.allowed("expanded_astra"))
            for change in (dict(astra=False), dict(private=self.settings["vault"]), dict(model="other"),
                           dict(cli_sha256="0" * 64), dict(vault=str(self.home / "other")),
                           dict(research_dir=str(self.home))):
                self.write(**change)
                self.assertFalse(cfg.allowed("astra"), change)
            # Another grant neither ends this one nor opens itself in a process that started without it.
            self.write(weekly_jev=True, chat=False)
            self.assertTrue(cfg.allowed("astra"))
            self.assertFalse(cfg.allowed("weekly_jev"))
            self.assertTrue(cfg.permitted("astra", stops=(self.home,)))
            self.assertFalse(cfg.permitted("astra", "weekly_jev", stops=(self.home,)))
            (self.home / "DUR").touch()
            self.assertFalse(cfg.permitted("astra", stops=(self.home,)))
            self.path.write_text("{")
            self.assertFalse(cfg.allowed("astra"))

    def test_only_literal_true_grants_and_private_storage_stays_out_of_git(self):
        for value in (1, "true", "yes", [True]):
            self.write(astra=value)
            with patch.object(cfg, "SETTINGS", cfg.read()):
                self.assertFalse(cfg.allowed("astra"), value)
        (self.home / "private/.git").mkdir(parents=True)
        self.write()
        with self.assertRaises(ValueError):
            cfg.read()

    def test_broken_settings_are_named_without_their_values(self):
        base = dict(version=cfg.VERSION, research_dir=str(cfg.ROOT))
        deep = b"[" * 15_000 + b"]" * 15_000  # Within the size limit. Newer Pythons may read it: still a wrong type.
        self.assertIn(f"{self.path} yok", cfg.missing())
        for data, reason in ((b"", "boş"), (b'{"version":\n"gizli-metin', "(satır 2)"), (deep, "değil"),
                             ('{"a": "gizli-metin ş"}'.encode("cp1254"), "UTF-8 değil"),
                             (b'["gizli-metin"]', "beklenen biçimde değil"),
                             (json.dumps(base).encode(), "'vault' alanı eksik"),
                             (json.dumps(dict(base, vault="gizli-metin")).encode(), "'vault'")):
            with self.subTest(reason=reason):
                self.path.write_bytes(data)
                with self.assertRaises(ValueError) as raised:
                    cfg.read()
                self.assertTrue(str(raised.exception).startswith(f"{self.path} "), raised.exception)
                self.assertIn(reason, str(raised.exception))
                self.assertNotIn("gizli-metin", str(raised.exception))
        self.path.unlink()
        self.path.mkdir()
        self.assertEqual(cfg.read(), {})
        self.assertIn("klasör", cfg.missing())

    def test_the_permission_is_read_after_the_sources(self):
        asked = []
        def answer(name, value):
            return lambda: asked.append(name) or value
        for source, permission, missing in ((True, True, ""), (False, True, "source"), (True, False, "permission"),
                                            (1, True, "source"), (True, 1, "permission"), (None, None, "source")):
            asked.clear()
            self.assertEqual(cfg.cleared(answer("source", source), answer("permission", permission)), missing)
            self.assertEqual(asked, ["source", "permission"][:1 + (source is True)])


class Evaluation(Home):
    def card(self, c, key, state, body="{}", at=START):
        c.execute("INSERT INTO cards VALUES(?,?,?,?,?,?,?,?,?)", (key, key, at, state, body, "", None, None, RUN))

    def log(self, c, at, kind, **data):
        c.execute("INSERT INTO delivery_log VALUES(?,?,?)", (at, kind, json.dumps(data)))

    def test_delivery_separates_events_from_last_choice_and_archives(self):
        home, c = self.open()
        with c:
            self.card(c, FIRST, "accepted")
            self.card(c, SECOND, "closed")
            for kind, key, choice, origin in (
                    ("answer", FIRST, "beklet", ""), ("answer", FIRST, "uygula", ""),
                    ("feedback", SECOND, "reddet", "card"), ("feedback", "3" * 16, "reddet", "legacy"),
                    ("feedback", "4" * 16, "not", "draft"), ("outcome", FIRST, "uygulandi", ""),
                    ("outcome", FIRST, "faydali", "")):
                self.log(c, START, kind, id=key, choice=choice, origin=origin, note="private-sentinel")
            self.log(c, START, "review_only")
        report = _delivery(c, home, START, START + 1)
        self.assertEqual(report["log_counts"]["review_only"], 1)
        self.assertEqual(report["decisions"], {"beklet": 1, "uygula": 1, "reddet": 1})
        self.assertEqual(report["latest_card_decisions"], {"answer:uygula": 1, "feedback:reddet": 1})
        self.assertEqual(report["archived_feedback"], {"legacy:reddet": 1, "draft:not": 1})
        self.assertEqual(report["outcomes"], {"uygulandi": 1, "faydali": 1})
        self.assertEqual(report["latest_card_outcomes"], {"faydali": 1})
        self.assertEqual(report["explicitly_acknowledged"], 2)
        self.assertNotIn("private-sentinel", json.dumps(report))

    def test_unknown_feedback_origin_stays_out_and_card_closures_keep_their_label(self):
        home, c = self.open()
        with c:
            self.card(c, SECOND, "closed")
            self.log(c, START, "feedback", id=SECOND, choice="kapsam", origin="card")
            self.log(c, START, "feedback", id="5" * 16, choice="reddet", origin="Müşteri Şifre Arşivi")
        report = _delivery(c, home, START, START + 1)
        self.assertEqual(report["decisions"], {"kapsam": 1})
        self.assertEqual(report["latest_card_decisions"], {"feedback:kapsam": 1})
        self.assertEqual(report["archived_feedback"], {})
        self.assertNotIn("Müşteri", json.dumps(report, ensure_ascii=False))

    def test_partial_and_full_aggregate_no_content_and_no_writes(self):
        self.assertEqual(evaluate(self.home)["assessment"], "not_started")
        home, c = self.open()
        trial.begin(c, home, now=START)
        with c:
            day, next_day = trial.local(START).date().isoformat(), trial.slot_key(START, 1)
            c.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)", (RUN, day, START + 1, START + 5, "ok", "{}"))
            c.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)",
                      (GONE, next_day, START + TWO_DAYS, START + TWO_DAYS + 10, "ok", "{}"))
            c.execute("INSERT INTO events VALUES(?,?,?,?)",
                      (START + 3, RUN, "model", json.dumps({"input_tokens": 123, "output_tokens": 17})))
            for key, state, kind in ((FIRST, "offered", "link"), (SECOND, "small", "skill")):
                self.card(c, key, state, json.dumps({"kind": kind, "title": "privacy-marker"}), START + 1)
                self.log(c, START + 1, "published", id=key)
            self.log(c, START + 5, "offered", ids=[FIRST])
            self.log(c, START + 5, "answer", id=FIRST, choice="beklet", note="privacy-marker")
            self.log(c, START + 5, "outcome", id=FIRST, choice="faydali", note="privacy-marker")
            self.log(c, START + 5, "draft", id=SECOND)
        c.close()
        run = home / RUN
        run.mkdir()
        trial.save(run / "selection.json", {"seed_ids": [BOTH], "blind_ids": [BOTH],
                                            "missed_areas": ["privacy-marker"]})
        trial.save(run / "ranking.json", {
            "ids": [WORDS, VECTOR, BOTH, WITHHELD], "retry_ids": [VECTOR],
            "report": {"lanes": {BOTH: {"text": [WORDS, BOTH], "semantic": {VECTOR: .9, BOTH: .8}}},
                       "jev": {"status": "on", "local_only": [WITHHELD], "http_requests": 1,
                               "usage": {"input_tokens": 456}}}})
        trial.save(run / "research.json", {
            "candidates": [
                {"candidate_id": "c1", "status": "accepted", "kind": "link", "source_ids": [WORDS, BOTH],
                 "target_id": BOTH, "summary": "privacy-marker"},
                {"candidate_id": "c2", "status": "rejected", "kind": "skill", "source_ids": [VECTOR],
                 "sufficiency": {"has_unresolved_counter": True}}],
            "evidence_refs": {key: {"excerpt": "privacy-marker"} for key in (WORDS, VECTOR, BOTH)}})
        trial.save(run / "checks.json", [{"id": "c1", "status": "ready"}])
        def files():
            return {p.relative_to(home): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in home.rglob("*") if p.is_file()}
        original = files()

        partial = evaluate(home, now=START + 10)
        self.assertEqual(partial["assessment"], "partial")
        self.assertEqual(partial["slots"], {"ok": 1, "future": 3})
        self.assertEqual(partial["delivery"]["offered_to_conversation"], 1)
        self.assertEqual(partial["delivery"]["explicitly_acknowledged"], 1)
        self.assertIsNone(partial["delivery"]["actual_view_count"])
        self.assertEqual(partial["delivery"]["missing_draft_ids"], [SECOND])
        self.assertEqual(partial["explicit_usefulness_outcomes"], 1)
        self.assertEqual(partial["cost"]["provider_tokens"]["jev"]["input_tokens"], 456)
        first = partial["runs"][0]
        self.assertFalse(first["artifact_gaps"])
        rank = first["evidence"]["retrieval_overlap"]
        self.assertEqual(rank["text_only"]["cited_ids"], [WORDS])
        self.assertEqual(rank["semantic_only"]["shown_ids"], [VECTOR])
        self.assertEqual(rank["both"]["cited_ids"], [BOTH])
        self.assertEqual(first["evidence"]["follow_up"]["local_only_or_unavailable_to_jev"], [WITHHELD])
        self.assertEqual(first["sampling"]["cited_blind_ids"], [BOTH])
        self.assertEqual(first["review"]["rejection_flags"], {"unresolved_counter": 1})
        self.assertNotIn("privacy-marker", json.dumps(partial))

        final = evaluate(home, now=START + trial.WEEK)
        self.assertEqual(final["assessment"], "complete_window")
        self.assertFalse(final["partial"])
        self.assertEqual(final["slots"], {"ok": 2, "missing": 2})
        self.assertEqual(len(final["runs"][1]["artifact_gaps"]), 4)
        self.assertEqual(files(), original)


if __name__ == "__main__":
    unittest.main()
