"""Offline daily rehearsal with synthetic notes and scripted service replies."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import json
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import delivery
import engine
import modelio
import ranking
import queue_store
import research
import trial
from corpus import Corpus
from test_research import _candidate, _skill, _tool_req, _verdict, _revision


import os
RUNTIME = Path(os.environ["BEYIN_ENGINE_ROOT"])
PRIVATE = "yalnizyerelcanary"
COUNTER = "tuzlulukcanary"


class StubEmbedding:
    seen = []

    def __init__(self, directory, model):
        self.texts = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def refresh(self, texts):
        self.texts = texts
        self.seen.append("\n".join(texts.values()))
        return {"indexed": len(texts)}

    def search(self, query, limit, **kwargs):
        terms = set(query.casefold().split())
        return sorted(
            ((ident, len(terms.intersection(text.casefold().split())) / max(1, len(terms)))
             for ident, text in self.texts.items()),
            key=lambda row: (-row[1], row[0]),
        )[:limit]

    def search_batch(self, queries, limit, allowed_ids=None):
        return [self.search(query, limit, allowed_ids=allowed_ids) for query in queries]


def payload(prompt, label):
    return json.loads(re.search(
        rf"GÜVENİLMEYEN_VERİ_BAŞLANGIÇ:{label} ---\n(.*?)\n--- GÜVENİLMEYEN_VERİ_BİTİŞ",
        prompt, re.S,
    )[1])


def reply(field, values=(), requests=()):
    return dict(decision="tool_call" if requests else "finalize", summary="Kurgu deneme",
                tool_requests=list(requests), **{field: list(values)})


class DailyCycle(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="ruya-cycle-")
        self.addCleanup(work.cleanup)
        base = Path(work.name).resolve()
        self.vault, self.state, self.home = (base / name for name in ("vault", "state", "trial"))
        self.vault.mkdir()
        self.state.mkdir()
        self.memory = self.state / "memory.sqlite3"
        with closing(sqlite3.connect(self.memory)) as db, db:
            for table in ("records", "receipts"):
                db.execute(f"CREATE TABLE {table}(id TEXT PRIMARY KEY, payload TEXT)")
        self.note("KirmiziSera", "# Kırmızı sera\n\nKırmızı serada tatlı su ve düşük basınçla sabah sulaması yaprak yanığını durdurdu.")
        self.note("MaviSera", "# Mavi sera\n\nMavi serada tatlı su ile sabah düşük basınç uygulandı. Bir hafta yeni yanık görülmedi.")
        self.note("KuyuSuyu", f"# Kuyu suyu\n\n{COUNTER} Tuzlu kuyu suyuyla bu yöntem başarısız oldu ve yapraklarda tuz birikti.")
        self.note("Private", PRIVATE, remote_allowed=False)
        self.patches = [
            patch.object(engine.settings, 'allowed',return_value=True),
            patch.object(engine.settings, 'path', side_effect=dict(vault=self.vault, state=self.state, trial=self.home).__getitem__),
            patch.object(delivery, "_ENGINE", RUNTIME),
            patch.multiple(trial, VAULT=self.vault, STATE=self.state),
            patch.multiple(engine, HOME=self.home, VAULT=self.vault, STATE=self.state,
                           db=lambda: trial.db(self.home),
                           claim=lambda db: trial.claim(db, self.home),
                           gate=lambda db: trial.gate(db, self.home),
                           Corpus=lambda *a: Corpus(*a, engine_root=RUNTIME),
                           EmbeddingIndex=StubEmbedding),
            patch.object(ranking, "_get_client", return_value=self.jev()),
            patch.object(modelio, "remaining", return_value=100),
            patch.object(modelio, "_command", return_value=["offline-fixture"]),
            patch.object(modelio.subprocess, "Popen", side_effect=lambda *a, **kw: MagicMock()),
            patch.object(modelio, "_connect", side_effect=self.connect),
            patch.object(modelio, "_ask", side_effect=self.ask),
        ]
        for mock in self.patches:
            mock.start()
            self.addCleanup(mock.stop)
        trial.init(self.home)
        (self.home/'remote-identities.json').write_text('{}',encoding='utf-8')
        with closing(trial.db(self.home)) as db:
            trial.begin(db, self.home)
        self.scenario = "success"
        self.model_calls = []
        self.opened = []
        self.jev_calls = []
        self.seed = {}
        self.counter_id = None

    def note(self, name, body, **metadata):
        relative = "knowledge/" + name + ".md"
        file = self.vault / relative
        file.parent.mkdir(exist_ok=True)
        file.write_text(body, encoding="utf-8")
        record = dict(source=relative, source_sha256=sha256(file.read_bytes()).hexdigest(),
                      kind="note", visibility="internal", **metadata)
        with closing(sqlite3.connect(self.memory)) as db, db:
            db.execute("INSERT INTO records VALUES(?,?)", (name, json.dumps(record)))

    def jev(self):
        client = MagicMock()
        client.killed.return_value = False
        client.inspect_config.return_value = {"valid": True}
        client.load_config.return_value = dict(mode="on", timeout=3, features=["context"], provider="typesafe",
                                               base_url="https://api.typesafe.ai/v1/systemone")
        client._environment.return_value = {}
        client._endpoint.side_effect = lambda endpoint: endpoint
        client.packages.side_effect = lambda state, query, cards, **_: [cards]
        client._transport.side_effect = AssertionError("unexpected external transport")

        def evaluate(state, query, cards, *, source_guard, **kwargs):
            self.assertTrue(source_guard())
            self.assertNotIn(PRIVATE, query + json.dumps(cards))
            self.jev_calls.append((query, cards))
            return dict(http_requests=0,
                        facet_scores={0: {card["id"]: 0.12 for card in cards}})

        client.evaluate.side_effect = evaluate
        return client

    def connect(self, process, cwd):
        thread = "first" if not self.opened else "second"
        self.opened.append(thread)
        return thread, None, None

    def ask(self, thread, call, events, turn, prompt, schema):
        self.assertNotIn(PRIVATE, prompt)
        self.model_calls.append((thread, schema, prompt))
        step = sum(prev == thread for prev, _, _ in self.model_calls)
        if self.scenario == "interrupt":
            (self.home / "DUR").touch()
        if self.scenario == "malformed":
            return {"bogus": True}, {}, thread
        if self.scenario == "unfinished_independent":
            return reply("candidates", requests=[_tool_req("search", "Araştırma sürüyor", query=COUNTER)]), {}, thread
        if self.scenario in {"quiet", "interrupt"}:
            return reply("candidates"), {}, thread
        if schema is research.RESEARCH_TURN_SCHEMA:
            if step == 1:
                seed = payload(prompt, "SEED_KANITLARI")
                self.assertNotIn("Koşulsuz sera sulaması", prompt)
                if thread == "second":
                    result = reply("candidates")
                else:
                    self.seed = {row["text"].split()[0]: row["id"] for row in seed
                                 if "yaprak yanığını" in row["text"] or "yeni yanık" in row["text"]}
                    result = reply("candidates", self.proposals())
            else:
                self.fail(f"unexpected research step {thread}/{step}")
        elif schema is research.REVIEW_TURN_SCHEMA:
            self.assertEqual(thread, "second")
            if self.scenario == "unfinished_review":
                return reply("verdicts", [_verdict("researcher_a:dar", "approve", "Geçici görüş")],
                             [_tool_req("search", "Denetim sürüyor", query=COUNTER)]), {}, thread
            if step == 2:
                candidates = payload(prompt, "AKRAN_ADAYLARI")["candidates"]
                self.assertEqual(len(candidates), 2)
                result = reply("verdicts", requests=[_tool_req(
                    "search", "Tuzlu su istisnasını bul", query=COUNTER, limit=4
                ) | {"mode": "text"}])
            elif step == 3:
                hits = payload(prompt, "ARAC_YANITLARI")[0]["data"]["hits"]
                found = next(row for row in hits if COUNTER in row["text"])
                result = reply("verdicts", requests=[_tool_req(
                    "read", "Kuyu suyu kaydını doğrula", doc_id=found["doc_id"], start=1, limit=10
                )])
            else:
                citations = payload(prompt, "ARAC_YANITLARI")[0]["data"]["citations"]
                self.counter_id = next(row["id"] for row in citations if COUNTER in row["text"])
                result = reply("verdicts", [
                    _verdict("researcher_a:dar", "approve", "İki ayrı sera ve tatlı su kapsamı doğrulandı.",
                             counter_ids=[self.counter_id] if self.scenario == "revised" else []),
                    _verdict("researcher_a:genel", "reject", "Tuzlu kuyu suyu öneriyi geçersiz kılıyor.",
                             counter_ids=[self.counter_id]),
                ])
        elif schema is research.REVISION_TURN_SCHEMA:
            if self.scenario == "unfinished_revision":
                return reply("revisions", [_revision("researcher_a:genel", "withdraw", "Geçici görüş")],
                             [_tool_req("search", "Güncelleme sürüyor", query=COUNTER)]), {}, thread
            revisions = [_revision("researcher_a:genel", "withdraw", "Tuzlu kuyu suyu istisnası doğrulandı.")]
            if self.scenario == "revised":
                revisions.append(_revision("researcher_a:dar", "update", "Kapsamı değiştir.",
                                           action="Tuzlu suyla da test et."))
            result = reply("revisions", revisions)
        else:
            self.fail("unexpected model schema")
        return result, dict(inputTokens=100, outputTokens=20), thread

    def proposals(self):
        first, second = self.seed["Kırmızı"], self.seed["Mavi"]
        return [
            _candidate("dar", "skill", [first, second], target_id=second, success_ids=[first, second],
                       target="Tatlı suda sabah düşük basınçlı sera sulaması",
                       scope="Tatlı su kullanılan seralar",
                       action="Pilot serada sabah düşük basınçla sula.",
                       skill=_skill("Tatlı su kullanılıyor ve yaprak yanığı görülüyorsa",
                                    ["Suyu ölç.", "Sabah düşük basınçla sula."],
                                    "Tuzlu kuyu suyu kullanıldığında dur.",
                                    "Bir hafta sonra yeni yanık sayısını ölç.")),
            _candidate("genel", "link", [first, second], target_id=second,
                       target="Koşulsuz sera sulaması", action="Tüm seralarda aynı yöntemi uygula."),
        ]

    def rows(self, statement, args=()):
        with closing(trial.db(self.home)) as db:
            return [tuple(row) for row in db.execute(statement, args)]

    def json_for(self, summary, name):
        return json.loads((self.home / summary["run"] / (name + ".json")).read_text("utf-8"))

    def assert_empty_queue(self):
        self.assertEqual(self.rows("SELECT count(*) FROM cards"), [(0,)])
        self.assertEqual(self.rows("SELECT count(*) FROM decisions"), [(0,)])
        self.assertEqual(self.rows("SELECT count(*) FROM delivery_log"), [(0,)])
        self.assertFalse(delivery.take(self.vault, self.state, self.home, "codex"))
        self.assertEqual(list(self.home.glob("taslak/*/SKILL.md")), [])

    def test_a_withdrawn_continuous_grant_ends_research_after_the_first_week(self):
        with closing(trial.db(self.home)) as db, db:
            begin = trial.get(db, "start") - 8 * 86400
            for key, value in dict(start=begin, end=begin + trial.WEEK, continuous=True).items():
                trial.put(db, key, value)
        withdrawn = patch.object(engine.settings, "allowed", side_effect=lambda key: key != "continuous")
        with withdrawn:
            self.assertFalse(engine.remote_active())
            self.assertEqual(engine.cycle(), dict(status="not_due"))
        self.assertEqual(self.rows("SELECT count(*) FROM runs"), [(0,)])
        self.assertFalse(self.model_calls or self.jev_calls)
        self.assertTrue(engine.remote_active())
        self.assertEqual(engine.cycle()["status"], "ok")

    def test_a_grant_withdrawn_during_a_cycle_stops_the_next_model_turn(self):
        with closing(trial.db(self.home)) as db, db:
            begin = trial.get(db, "start") - 8 * 86400
            for key, value in dict(start=begin, end=begin + trial.WEEK, continuous=True).items():
                trial.put(db, key, value)
        for grant in ("astra", "research", "continuous"):
            with self.subTest(grant=grant):
                self.model_calls, self.opened = [], []
                with closing(trial.db(self.home)) as db, db:
                    db.execute("DELETE FROM runs")
                with patch.object(engine.settings, "allowed",
                                  side_effect=lambda key: key != grant or not self.model_calls):
                    self.assertEqual(engine.cycle()["status"], "blocked")
                self.assertEqual(len(self.model_calls), 1)
        self.assertEqual(self.rows("SELECT count(*) FROM cards"), [(0,)])

    def test_a_grant_withdrawn_during_the_last_source_check_stops_the_model_turn(self):
        import broker
        on = {"astra", "research", "center"}
        real = broker.Broker.guard

        def guard(service):
            if len(checks) == 1:  # The second look, right before the first prompt leaves.
                on.discard("research")
            checks.append(1)
            return real(service)
        checks = []
        with patch.object(broker.Broker, "guard", guard), \
                patch.object(engine.settings, "allowed", side_effect=on.__contains__):
            self.assertEqual(engine.cycle()["status"], "blocked")
        self.assertEqual((len(checks), self.model_calls), (2, []))

    def test_private_text_does_not_reach_the_local_embedding_worker(self):
        StubEmbedding.seen.clear()
        self.assertEqual(engine.cycle()["status"], "ok")
        self.assertEqual(len(StubEmbedding.seen), 1)
        self.assertIn(COUNTER, StubEmbedding.seen[0])
        self.assertNotIn(PRIVATE, StubEmbedding.seen[0])

    def test_the_embedding_worker_reads_only_what_a_prompt_could_show(self):
        phone, copied = "Bekçinin telefonu 0532 111 22 33 olarak yazıldı.", "Kiralama bedeli iki katına çıkarıldı."
        self.note("Ozel", "---\nvisibility: private\n---\n" + copied, title="x")
        for name in ("KirmiziSera", "MaviSera", "KuyuSuyu"):
            file = self.vault / "knowledge" / (name + ".md")
            text = file.read_text("utf-8") + "\n" + phone + "\n" + copied + "\n"
            with closing(sqlite3.connect(self.memory)) as db, db:
                db.execute("DELETE FROM records WHERE id=?", (name,))
            self.note(name, text)
        StubEmbedding.seen.clear()
        self.scenario = "quiet"
        queries = []
        with patch.object(StubEmbedding, "search_batch",
                          lambda worker, asked, limit, allowed_ids=None: queries.extend(asked) or [[] for _ in asked]):
            self.assertEqual(engine.cycle()["status"], "ok")
        for read, own in (("\n".join(StubEmbedding.seen), "düşük basınç"), ("\n".join(queries), "u")):
            self.assertIn(own, read)
            self.assertNotIn("0532", read)
            self.assertNotIn("Kiralama", read)

    def test_the_jev_request_asks_every_grant_of_its_cycle_last(self):
        for gone in ("research", "astra", "research_jev", "DUR"):
            with self.subTest(gone=gone), patch.object(engine.settings, "allowed", side_effect=lambda key: key != gone):
                self.assertEqual(engine.remote_active(), gone == "DUR")
        asked = []
        client = self.jev()
        client._transport.side_effect = lambda *a: self.fail("sent")
        client.killed.side_effect = lambda state: asked.append("switch") or False

        def active():
            asked.append("grants")
            return asked.count("grants") < 5

        def evaluate(state, query, cards, *, source_guard, transport, **kwargs):
            self.assertTrue(source_guard())
            with self.assertRaisesRegex(ValueError, "trial_not_active"):
                transport("https://api.typesafe.ai/v1/systemone", {}, "key", 3)
            return dict(http_requests=0)
        client.evaluate.side_effect = evaluate

        class Tools:
            def fresh_packet(self, ids):
                asked.append("sources")
                return [dict(id=ident) for ident in ids]
        versions = {key: ranking._digest(dict(id=key)) for key in "ab"}
        packet, cancelled, _ = ranking._score_packet(client, self.state, self.home, Tools(), {"valid": True}, active,
                                                     "q", [dict(id="c0")], {"c0": "b"}, versions, "a", 5)
        self.assertTrue(cancelled)
        self.assertEqual(packet["http_requests"], 0)
        self.assertEqual(asked[-3:], ["grants", "switch", "grants"])

    def test_research_runs_without_jev_when_only_jev_is_off(self):
        for grant in ("research", "research_jev"):
            with patch.object(engine.settings, "allowed", side_effect=lambda key: key != grant):
                self.assertFalse(engine.remote_active())
        with patch.object(engine.settings, "allowed", side_effect=lambda key: key != "research_jev"):
            self.assertEqual(engine.cycle()["status"], "ok")
        self.assertEqual(self.jev_calls, [])

    def test_jev_settings_are_read_again_right_before_the_request_leaves(self):
        class Tools:
            def __init__(self, change):
                self.change = change

            def fresh_packet(self, ids):  # The last source scan. The user acts while it runs.
                self.change()
                return [dict(id=ident) for ident in ids]

        def attempt(change):
            client = self.jev()
            client._transport.side_effect = lambda *a: self.wire.append(a) or {}
            client.inspect_config.side_effect = lambda state: dict(valid=True, context=self.context)
            client.killed.side_effect = lambda state: self.killed

            def evaluate(state, query, cards, *, source_guard, transport, **kwargs):
                if source_guard():
                    transport("https://api.typesafe.ai/v1/systemone", {}, "key", 3)
                return dict(http_requests=0)
            client.evaluate.side_effect = evaluate
            row = ranking._digest(dict(id="a")), ranking._digest(dict(id="b"))
            self.context, self.killed, self.wire = True, False, []
            try:
                packet, _, _ = ranking._score_packet(
                    client, self.state, self.home, Tools(change), dict(valid=True, context=True), lambda: True, "q",
                    [dict(id="c0")], {"c0": "b"}, {"a": row[0], "b": row[1]}, "a", 5)
                self.assertEqual(packet["http_requests"], len(self.wire))
            except ValueError as error:
                self.assertEqual(str(error), "configuration_changed")
            return len(self.wire)
        self.assertEqual(attempt(lambda: None), 1)
        self.assertEqual(attempt(lambda: setattr(self, "context", False)), 0)
        self.assertEqual(attempt(lambda: setattr(self, "killed", True)), 0)

    def test_the_continuous_grant_is_not_asked_for_in_the_first_week(self):
        with patch.object(engine.settings, "allowed", side_effect=lambda key: key != "continuous"):
            self.assertEqual(engine.cycle()["status"], "ok")

    def test_audited_skill_delivery_and_same_day_claim(self):
        summary = engine.cycle()
        self.assertEqual((summary.get("status"), summary.get("published")), ("ok", 1), summary)
        self.assertEqual((summary["candidates"], summary["rejected"], summary["tools"]), (2, 1, 2))
        self.assertTrue(self.jev_calls)
        self.assertGreater(summary["jev_scored"], 0)
        self.assertGreater(summary["blind"], 0)
        audit = self.json_for(summary, "research")
        independent = audit["independence"]
        self.assertTrue(independent["verified"])
        self.assertGreater(independent["peer_review_start_seq"], independent["researcher_b_independent_complete_seq"])
        self.assertEqual(self.opened, ["first", "second"])
        rejected, = audit["rejected"]
        self.assertEqual(rejected["counter_ids"], [self.counter_id])
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(self.rows("SELECT kind FROM decisions"), [("skill",)])
        (ident, state), = self.rows("SELECT id,state FROM cards")
        self.assertEqual(state, "ready")
        draft = (self.home / "taslak" / ident / "SKILL.md").read_text("utf-8")
        self.assertIn("status: draft", draft)
        self.assertIn("activation: manual", draft)
        self.assertIn("Pasif", draft)
        self.assertFalse(list(self.vault.rglob("SKILL.md")))
        page = (self.home / "INCELEME.md").read_text("utf-8")
        self.assertIn(ident, page)
        self.assertNotIn("Koşulsuz sera sulaması", page)
        self.assertIn(ident[:8], delivery.take(self.vault, self.state, self.home, "codex"))
        self.assertEqual(self.rows("SELECT state FROM cards"), [("offered",)])
        self.assertEqual(delivery.take(self.vault, self.state, self.home, "claude"), "")
        previous = (len(self.model_calls), len(self.jev_calls))
        self.assertEqual(engine.cycle(), {"status": "not_due"})
        self.assertEqual((len(self.model_calls), len(self.jev_calls)), previous)
        self.assertEqual(self.rows("SELECT status FROM runs"), [("ok",)])

    def test_open_cards_are_compared_before_new_cards_are_published(self):
        import semantic_review
        with patch.object(semantic_review, "review_open",
                          side_effect=lambda *a, **_: self.assertEqual(self.rows("SELECT * FROM cards"), [])) as triage:
            self.assertEqual(engine.cycle()["published"], 1)
        self.assertEqual(triage.call_args.args[1:4], (self.vault, self.state, self.home))
        self.assertIsInstance(triage.call_args.args[4], StubEmbedding)

    def test_failed_comparison_does_not_discard_the_finished_research(self):
        import semantic_review
        with patch.object(semantic_review, "_ruya3_guard", side_effect=FileNotFoundError("moved note")):
            summary = engine.cycle()
        self.assertEqual((summary["status"], summary.get("published")), ("ok", 1), summary)

    def test_quiet_day(self):
        self.scenario = "quiet"
        summary = engine.cycle()
        self.assertEqual((summary.get("status"), summary.get("published"), summary.get("candidates")),
                         ("ok", 0, 0), summary)
        self.assertEqual(self.opened, ["first", "second"])
        self.assertTrue(self.json_for(summary, "research")["independence"]["verified"])
        self.assertIn("İnceleme bekleyen güncel öneri yok.",
                      (self.home / "INCELEME.md").read_text("utf-8"))
        self.assert_empty_queue()

    def test_kill_after_first_model_reply(self):
        self.scenario = "interrupt"
        summary = engine.cycle()
        self.assertEqual(summary["status"], "blocked", summary)
        self.assertEqual(self.opened, ["first"])
        self.assertTrue(self.json_for(summary, "research")["scope"]["stopped_early"])
        self.assert_empty_queue()
        self.assertEqual(engine.cycle(), {"status": "not_due"})

    def test_bad_model_responses(self):
        self.scenario = "malformed"
        summary = engine.cycle()
        self.assertEqual((summary["status"], summary.get("reason")), ("error", "invalid_response"), summary)
        self.assertTrue(any(item["attempt"] == 3 for item in self.json_for(summary, "research")["errors"]))
        self.assert_empty_queue()
        self.assertEqual(engine.cycle(), {"status": "not_due"})

    def test_revision_cannot_inherit_peer_approval(self):
        self.scenario = "revised"
        summary = engine.cycle()
        self.assertEqual((summary.get("status"), summary.get("published"), summary.get("drafts")),
                         ("ok", 0, 1), summary)
        draft, = self.json_for(summary, "research")["drafts"]
        self.assertIn("fresh_peer_approval", draft["sufficiency"]["missing"])
        self.assert_empty_queue()

    def test_unfinished_independent_is_blocked(self):
        result = self.assert_unfinished("independent")
        self.assertEqual(self.opened, ["first"])
        self.assertFalse(result["independence"]["verified"])
        self.assertIsNone(result["independence"]["researcher_a_independent_complete_seq"])

    def test_unfinished_review_is_blocked(self):
        self.assert_unfinished("review", "peer_review")
        self.assertEqual(self.opened, ["first", "second"])

    def test_unfinished_revision_is_blocked(self):
        self.assert_unfinished("revision")

    def assert_unfinished(self, stage, expected_phase=None):
        self.scenario = "unfinished_" + stage
        summary = engine.cycle()
        self.assertEqual((summary["status"], summary.get("reason")), ("blocked", "research_incomplete"), summary)
        self.assert_empty_queue()
        (payload,), = self.rows("SELECT data FROM events WHERE event='phase_incomplete'")
        self.assertEqual(json.loads(payload)["phase"], expected_phase or stage)
        return self.json_for(summary, "research")

    def test_committed_delivery_recovers_after_page_write_interruption(self):
        write = queue_store.write

        def interrupt_page(path, text):
            if path.name == "INCELEME.md":
                raise OSError("synthetic review page interruption")
            return write(path, text)

        with patch.object(queue_store, "write", side_effect=interrupt_page):
            summary = engine.cycle()
        self.assertEqual(summary["status"], "error", summary)
        self.assertEqual(self.rows("SELECT state FROM cards"), [("ready",)])
        self.assertEqual(self.rows("SELECT kind FROM decisions"), [("skill",)])
        self.assertEqual(delivery.take(self.vault, self.state, self.home, "codex"), "")
        previous = (len(self.model_calls), len(self.jev_calls))
        self.assertEqual(engine.cycle(), {"status": "not_due"})
        self.assertEqual((len(self.model_calls), len(self.jev_calls)), previous)
        (ident,), = self.rows("SELECT id FROM cards")
        self.assertIn(ident, (self.home / "INCELEME.md").read_text("utf-8"))
        self.assertEqual(self.rows("SELECT count(*) FROM delivery_log WHERE kind='draft'"), [(1,)])
        self.assertIn(ident[:8], delivery.take(self.vault, self.state, self.home, "codex"))

    def test_delivery_transaction_rollback_leaves_no_files(self):
        with closing(trial.db(self.home)) as db, db:
            db.execute("""CREATE TRIGGER fixture_abort BEFORE INSERT ON decisions BEGIN
                          SELECT RAISE(ABORT, 'synthetic rollback'); END""")
        summary = engine.cycle()
        self.assertEqual((summary["status"], summary.get("error")), ("error", "IntegrityError"), summary)
        self.assert_empty_queue()
        page = self.home / "INCELEME.md"
        if page.exists():
            self.assertNotIn("Tatlı suda sabah", page.read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
