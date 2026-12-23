"""Weekly measurement, offline fixtures only. No keys, vault, provider or disk state."""
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path.extend([str(HERE), str(HERE.parents[1] / "ruya")])
import weekly_auto
import weekly_jev as j


def msg(key, text, role="user"):
    return dict(id=key, text=text, role=role, session="local" + key,
                at="2026-11-02T09:30:00+00:00")


def response(*refs):
    return dict(candidates=[dict(topic="Kule", kind="learning", source_ids=list(refs),
                confidence="medium", reason="Yalnız Astra gerekçesi.", action="Boyayı kaydet.")],
                audit=[])


class FakeClient:
    def __init__(self):
        self.sent = []
        self.kill = False
        self.cfg = dict(model="jev-test", base_url="https://api.typesafe.ai", mode="shadow",
                        provider="typesafe", features=["context"], timeout=3, max_candidates=32,
                        max_questions=32, max_input_chars=32000)

    def inspect_config(self, state):
        return dict(self.cfg, valid=True)

    def load_config(self, state):
        return dict(self.cfg)

    def killed(self, state):
        return self.kill

    def _endpoint(self, base):
        return base + "/v1/systemone"

    def _environment(self, config):
        return {"TYPESAFE_API_KEY": "fiction"}

    def _bounded_transport(self, send, *args):
        return send(*args)

    def _transport(self, endpoint, body, key, timeout):
        self.sent.append(body)
        answers = {k: dict(type="noul", noul=0.30 if i == 0 else 0.29)
                   for i,k in enumerate(body["questions"])}
        return dict(answers=answers, usage=dict(input_tokens=12,output_tokens=4))

    def _nouls(self, raw, ids):
        return {key:raw["answers"][key]["noul"] for key in ids}


class WeeklyMeter(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.guard = Mock(return_value=True)
        self.opt = Mock(return_value=True)
        self.meter = j.Meter(Path("."), Path("."), self.guard, enabled=self.opt)
        self.view = dict(messages=[msg("msg1","Sarı boya."), msg("msg2","Asistan gizli.", "assistant"),
                                   msg("msg3","Kule sarı."), msg("msg4","password=fake")],
                         project="private", batch="batch", pending=[], rejected=[], accepted=[])
        self.notes = [dict(id="n1", date="2026-11-01", project="p1", text="Özel not gövdesi.")]
        self.ask = Mock(return_value=response("msg1","msg2","msg3","n1"))
        for mock in [patch.object(j,"_client", return_value=self.client),
                     patch.object(weekly_auto.weekly.ozet,"motor",return_value=None)]:
            mock.start()
            self.addCleanup(mock.stop)

    def run_week(self):
        packet,result = weekly_auto.build(self.view,self.notes,self.ask,jev=self.meter)
        self.assertNotIn("jev",packet)
        self.assertEqual(result["proposals"], self.ask.return_value["candidates"])
        return result["coverage"]["jev"]

    def test_separation(self):
        self.ask.side_effect = lambda *args: self.ask.return_value if not self.client.sent else self.fail("Jev first")
        info = self.run_week()
        body, = self.client.sent
        self.assertEqual(list(body["state"]["messages"].values()), ["Sarı boya.","Kule sarı."])
        for value in ("Özel not", "Asistan", "Astra", "password", "msg1", "msg2", "localmsg", "2026"):
            self.assertNotIn(value, json.dumps(body, ensure_ascii=False))
        self.assertEqual([info[k] for k in ("eligible","attempted","scored","failed","flagged",
                                            "astra","caught","missed","unmeasured")],
                         [2,2,2,0,1,2,1,1,0])
        self.assertEqual([info[k] for k in ("coverage","flag_rate","recall")], [1,0.5,0.5])
        self.assertEqual(info["usage"],dict(input_tokens=12, output_tokens=4))
        self.assertNotIn("Kule", json.dumps(info, ensure_ascii=False))

    def test_timeout_is_not_a_miss(self):
        self.client._transport = Mock(side_effect=TimeoutError("private diagnostic"))
        info = self.run_week()
        self.assertEqual((info["failed"],info["unmeasured"],info["missed"]), (2,2,0))
        self.assertIsNone(info["recall"])
        self.assertIsNone(info["flag_rate"])
        self.assertIn("ölçülemedi",j.render(info))
        self.assertNotIn("private diagnostic",str(info))

    def test_denied(self):
        for attr in ["provider","mode","base_url","features"]:
            with patch.dict(self.client.cfg, {attr:"off"}):
                self.assertEqual(self.run_week()["attempted"],0)
        self.opt.return_value=False
        self.assertEqual(self.run_week()["attempted"],0)
        self.opt.return_value=True
        self.guard.return_value=False
        self.assertEqual(self.run_week()["attempted"],0)
        self.assertFalse(self.client.sent)

    def test_kill_before_next_batch(self):
        self.client.cfg["max_questions"]=1
        send=self.client._transport
        def once(*args):
            self.client.kill=True
            return send(*args)
        self.client._transport = once
        result=self.run_week()
        self.assertEqual(len(self.client.sent),1)
        self.assertEqual(result["attempted"],1)
        self.assertEqual(result["unmeasured"],1)

    def test_default_off(self):
        self.meter = j.Meter(Path("."),Path("."),self.guard)
        self.assertEqual(self.run_week()["attempted"],0)
        self.assertFalse(self.client.sent)

    def test_empty(self):
        self.view["messages"]=[]
        self.ask.return_value=response("n1")
        info=self.run_week()
        self.assertEqual((info["eligible"],info["status"]), (0,"empty"))
        for field in ("coverage","flag_rate","recall"):
            self.assertIsNone(info[field])
        self.assertFalse(self.client.sent)


    def test_no_users_distinguishes_weekly_opt_in_without_reading_sources_or_client(self):
        with patch.object(j, "_client") as load:
            for messages in ([], [msg("m1", "Asistan", "assistant")]):
                self.assertEqual(j.compare(messages, [], None)["status"], "disabled")
                for permission, expected in [(True, "empty"), (False, "disabled"), (1, "disabled")]:
                    self.opt.return_value = permission
                    self.assertEqual(j.compare(messages, [], self.meter)["status"], expected)
            load.assert_not_called()
            self.guard.assert_not_called()

    def test_crlf_and_tamper(self):
        raw = (Path(weekly_auto.weekly.__file__).with_name("SKILL.md")
               .read_bytes().replace(b"\r\n",b"\n"))
        expected = weekly_auto._instructions()
        with patch.object(Path, "read_bytes", return_value=raw.replace(b"\n",b"\r\n")):
            self.assertEqual(weekly_auto._instructions(), expected)
        with patch.object(Path, "read_bytes", return_value=raw + b"changed"):
            with self.assertRaisesRegex(ValueError, "weekly_skill_changed"):
                weekly_auto._instructions()

    def test_same_minute_different_evidence(self):
        self.ask.return_value = response("msg3")
        info = self.run_week()
        self.assertEqual((info["astra"], info["caught"], info["missed"]),(1,0,1))

    def test_partial_and_freshness(self):
        self.client.cfg["max_questions"] = 1
        self.guard.side_effect = [True,True,True,False]
        info = self.run_week()
        self.assertEqual((info["attempted"],info["scored"],info["failed"]), (1,1,0))
        self.assertEqual((info["caught"],info["missed"],info["unmeasured"]), (1,0,1))
        self.assertEqual((info["coverage"],info["recall"]), (0.5,1))

    def test_malformed_and_over_budget(self):
        self.client._transport = Mock(return_value={"answers":{}})
        info = self.run_week()
        self.assertEqual((info["failed"],info["unmeasured"]), (2,2))
        self.client.cfg["max_input_chars"] = 10
        info = self.run_week()
        self.assertEqual((info["attempted"],info["unmeasured"]), (0,2))
        self.assertEqual(info["oversize"], 2)
        self.assertIn("istek sınırını aşan 2", j.render(info))
        self.client._transport.assert_called_once()

    def test_oversize_does_not_hide_or_split_other_messages(self):
        self.client.cfg["max_input_chars"] = 600
        info = j.compare([msg("a","A" * 1000), msg("b","B")], [], self.meter)
        self.assertEqual((info["status"],info["oversize"],info["scored"]), ("partial",1,1))
        self.assertEqual((info["eligible"],info["attempted"],info["failed"]), (2,1,0))
        self.assertEqual([r["state"]["messages"] for r in self.client.sent], [{"u0":"B"}])

    def test_oversize_in_middle_keeps_one_batch_and_correct_score_aliases(self):
        messages = [msg("a", "A"), msg("b", "B" * 2000), msg("c", "C")]
        body = j._body(self.client.cfg["model"], [("a", "A"), ("c", "C")])
        self.client.cfg["max_input_chars"] = len(json.dumps(body, ensure_ascii=False))
        with patch.object(j, "MAX_REQUESTS", 1):
            info = j.compare(messages, response("c")["candidates"], self.meter)
        self.assertEqual((info["oversize"], info["requests"], info["scored"]), (1, 1, 2))
        self.assertEqual((info["missed"], info["unmeasured"]), (1, 0))
        self.assertEqual([r["state"]["messages"] for r in self.client.sent], [{"u0":"A", "u1":"C"}])

    def test_oversize_is_counted_even_after_an_early_stop(self):
        self.client.cfg.update(max_questions=1, max_input_chars=600)
        self.guard.return_value = False
        messages = [msg("a","A"), msg("b","B"), msg("long","C" * 2000)]
        for order in (messages, messages[::-1]):
            info = j.compare(order, [], self.meter)
            self.assertEqual((info["status"], info["requests"], info["oversize"]), ("stopped", 0, 1))

    def test_caller_timeout_does_not_overlap_an_inflight_request(self):
        self.client.cfg["max_questions"] = 1
        for error in (ValueError("deadline_exceeded"), TimeoutError()):
            with self.subTest(error=type(error)):
                entered, release = threading.Event(), threading.Event()
                workers = []
                def blocked(*args):
                    entered.set()
                    release.wait(5)
                def timeout(send, *args):
                    worker = threading.Thread(target=send, args=args)
                    workers.append(worker)
                    worker.start()
                    entered.wait(5)
                    raise error
                self.client._transport = blocked
                self.client._bounded_transport = timeout
                try:
                    info = self.run_week()
                    self.assertTrue(entered.is_set())
                    self.assertEqual(len(workers), 1)
                    self.assertEqual((info["requests"], info["attempted"], info["failed"]), (1, 1, 1))
                    self.assertEqual((info["unmeasured"], info["missed"]), (2, 0))
                finally:
                    release.set()
                    for worker in workers:
                        worker.join(5)
                        self.assertFalse(worker.is_alive())

    def test_completed_failure_keeps_later_batches_eligible(self):
        self.client.cfg["max_questions"] = 1
        transport = self.client._transport
        def first_fails(*args):
            self.client._transport = transport
            raise ValueError("invalid_response")
        self.client._transport = first_fails
        info = self.run_week()
        self.assertEqual((info["status"], info["requests"], info["scored"]), ("partial", 2, 1))
        self.assertEqual((info["failed"], info["unmeasured"]), (1, 1))

    def test_send_rechecks_guard_and_permission(self):
        for check, values in [(self.guard, [True, False]), (self.guard, [True, 1]),
                              (self.guard, [True, ValueError()]), (self.opt, [True, True, False])]:
            with self.subTest(values=values):
                check.side_effect = values
                info = self.run_week()
                check.side_effect = None
                self.assertEqual((info["status"],info["requests"],info["attempted"]), ("stopped",0,0))
                self.assertFalse(self.client.sent)

    def test_send_rechecks_client_policy_and_destination(self):
        policy = self.client.inspect_config(None)
        with patch.object(self.client, "inspect_config", side_effect=[policy, dict(policy, mode="on")]):
            self.assertEqual(self.run_week()["status"], "stopped")
        with patch.object(self.client, "_bounded_transport",
                          side_effect=lambda send, target, *rest: send("https://example.invalid", *rest)):
            self.assertEqual(self.run_week()["status"], "stopped")
        with patch.dict(self.client.cfg, base_url="https://example.invalid"):
            self.assertEqual(self.run_week()["status"], "unavailable")
        self.assertFalse(self.client.sent)

    def test_expired_dispatch_cannot_be_claimed(self):
        gate = j._Dispatch(j.time.monotonic() - 1)
        with self.assertRaises(TimeoutError):
            gate.claim(True, 5)
        self.assertEqual(gate.close(), "cancelled")

    def test_request_cap(self):
        self.client.cfg["max_questions"] = 1
        with patch.object(j, "MAX_REQUESTS", 1):
            info = self.run_week()
        self.assertEqual((info["requests"], info["status"]), (1, "partial"))

    def test_caller_timeout_while_worker_validates_cancels_dispatch(self):
        entered, release = threading.Event(), threading.Event()
        worker = []
        def paused():
            entered.set()
            return release.wait(5)
        self.guard.side_effect = lambda: True if self.guard.call_count == 1 else paused()
        def timeout(send, *args):
            def run():
                try:
                    send(*args)
                except PermissionError:
                    pass
            worker.append(threading.Thread(target=run))
            worker[0].start()
            entered.wait(5)
            raise TimeoutError

        self.client._bounded_transport = timeout
        try:
            info = self.run_week()
            self.assertTrue(entered.is_set())
            self.assertEqual((info["status"],info["attempted"]), ("unavailable",0))
        finally:
            release.set()
            worker[0].join(5)
        self.assertFalse(worker[0].is_alive())
        self.assertFalse(self.client.sent)

    def test_late_worker_cannot_send(self):
        delayed = []
        def delay(send,*args):
            delayed.append((send,args))
            raise TimeoutError
        self.client._bounded_transport = delay
        info = self.run_week()
        self.assertEqual(info["status"],"unavailable")
        send,args = delayed[0]
        with self.assertRaises(PermissionError):
            send(*args)
        self.assertEqual(info["attempted"],0)
        self.guard.assert_called_once()
        self.assertFalse(self.client.sent)

    def test_timeout_after_one_batch_retains_partial_scores(self):
        self.client.cfg["max_questions"] = 1
        def timeout(send, *args):
            if self.client.sent:
                raise TimeoutError
            return send(*args)
        self.client._bounded_transport = timeout
        info = self.run_week()
        self.assertEqual((info["status"], info["requests"], info["scored"]), ("partial",1,1))
        self.assertEqual((info["failed"], info["unmeasured"]), (0,1))

    def test_bad_chronology(self):
        self.notes[0].update(date="2026-11-12",text="- [ ] Sarı boya al.")
        origin = weekly_auto.task_audit.inventory({"n1":self.notes[0]["text"]})[0]["id"]
        item=dict(id=origin,source_ids=["n1","msg1"],disposition="closed",topic="")
        self.ask.return_value=dict(candidates=[],audit=[item])
        with self.assertRaisesRegex(ValueError,"closure_chronology"):
            self.run_week()
        self.notes[0]["text"]="Sarı boya kaldırıldı."
        self.ask.return_value=response("msg1","n1")
        self.ask.return_value["candidates"][0]["kind"]="stale"
        with self.assertRaisesRegex(ValueError,"stale_chronology"):
            self.run_week()
        self.assertFalse(self.client.sent)
