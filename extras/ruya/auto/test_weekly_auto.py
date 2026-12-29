"""Offline synthetic tests. No actual conversations, model or state."""
from copy import deepcopy
from datetime import timedelta, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, Mock

HERE=Path(__file__).resolve().parent
sys.path.extend([str(HERE),str(HERE.parents[1]/"ruya")])
import weekly_auto as w


def note(key,text):
    return dict(id=key,project="p777",date="2026-11-03",text=text)


def msg(key,text,session="session_fiction"):
    return dict(id=key,at="2026-11-06T15:00:00+00:00",text=text,session=session,role="user")


def candidate(kind="rule",refs=("m1","m2")):
    return dict(topic="Kule rengi",kind=kind,reason="İki ayrı oturumda istendi.",
                action="Projede sarı boyayı öner.",confidence="high",source_ids=list(refs))


def answer(*items,audit=None):
    return dict(candidates=list(items),audit=audit or [])


class WeeklyAuto(unittest.TestCase):
    def setUp(self):
        self.view=dict(project="private_project",batch="private_batch",accepted=[],pending=[],rejected=[],
                       messages=[msg("m1","Kule sarı olmalı."),msg("m2","Kuleyi sarıya boyayın.","s_two")])
        self.enterContext(patch.object(w.weekly.ozet, "motor", return_value=None))

    def test_review_no_state_or_metadata_disclosure(self):
        self.view["rejected"]=[dict(topic="unshared_topic",reason="sensitive_reason")]
        self.view["messages"][0]["private_field"]="private_value"
        n=note("n1","Depoda boya var.")
        n["file"]="internal_path"
        before=deepcopy(self.view)
        ask=Mock(return_value=answer(candidate()))
        with patch.object(w.weekly,"close",side_effect=AssertionError("no close")):
            packet,out=w.build(self.view,[n],ask)
        self.assertEqual(out["proposals"],[candidate()])
        self.assertEqual(self.view,before)
        self.assertEqual(w.review.prepare(self.view,packet)[0]["review_id"],out["review_id"])
        self.assertFalse(out["coverage"]["partial"])
        self.assertEqual(ask.call_count,1)
        prompt,schema=ask.call_args.args
        self.assertFalse(schema["additionalProperties"])
        for blocked in ("private_project","private_batch","unshared_topic","sensitive_reason",
                        "private_field","private_value","internal_path","session_fiction","s_two"):
            self.assertNotIn(blocked,prompt)

    def test_capped_retry(self):
        bad=answer(candidate(refs=["m1","invented"]))
        ask=Mock(side_effect=[bad,answer(candidate())])
        _,out=w.build(self.view,[],ask)
        self.assertEqual(out["coverage"]["attempts"],2)
        self.assertEqual(out["coverage"]["repair"],"unknown_evidence")
        self.assertNotIn("invented",ask.call_args.args[0])

    def test_never_approve_unseen_or_malformed(self):
        for bad in (
            answer(candidate(refs=["m1","none"])),answer(candidate(refs=["m1"])),
            answer(dict(candidate(),topic="**sarı**")), answer(dict(candidate(),action="email@invalid.test")),
            dict(answer(),decision="accept"),answer(dict(candidate(),source_ids=[["x"]])),
            answer(dict(candidate(),action="C:/Data/Deneme")),
        ):
            ask=Mock(return_value=bad)
            with self.assertRaisesRegex(ValueError,"weekly_review_failed"):
                w.build(self.view,[],ask)
            self.assertEqual(ask.call_count,2)

    def test_a_decided_topic_is_dropped_and_the_rest_of_the_report_stays(self):
        notes=[note("n1","- [ ] Kule boyasını iste.")]
        ident=w.task_audit.inventory({"n1":notes[0]["text"]})[0]["id"]
        audit=dict(id=ident,source_ids=["n1"],disposition="missing",topic="KULE rengi")
        for key in ("accepted","pending","rejected"):
            view=dict(self.view)
            view[key]=[candidate()]
            ask=Mock(return_value=answer(dict(candidate("open",["n1"]),topic="KULE rengi"),
                                         dict(candidate(),topic="Boya günü"),audit=[audit]))
            with self.subTest(key):
                _,out=w.build(view,notes,ask)
                self.assertEqual(ask.call_count,1)
                self.assertEqual([row["topic"] for row in out["proposals"]+out["open"]],["Boya günü"])
                self.assertEqual((out["audit"]["parked"],out["audit"]["missing"]),(1,0))

    def test_audit_uses_the_same_topic_as_the_open_proposal(self):
        notes = [note("n1", "- [ ] Kule boyasını iste.")]
        ident = w.task_audit.inventory({"n1": notes[0]["text"]})[0]["id"]
        audit = dict(id=ident, source_ids=["n1"], disposition="missing", topic="KULE RENGİ")
        proposal = candidate("open", ["n1"])
        for rejected in ([], [proposal]):
            with self.subTest(rejected=bool(rejected)):
                ask = Mock(return_value=answer(proposal, audit=[audit]))
                packet, out = w.build(dict(self.view, rejected=rejected), notes, ask)
                ask.assert_called_once()
                self.assertEqual(packet["audit"][0]["topic"], "" if rejected else "Kule rengi")
                self.assertEqual(out["audit"]["parked" if rejected else "missing"], 1)

        # A similar title does not allow a different source to stand in for the open task.
        ask = Mock(return_value=answer(candidate("open", ["m1"]), audit=[audit]))
        with self.assertRaisesRegex(ValueError, "missing_open_topic"):
            w.build(self.view, notes, ask)

    def test_no_model_or_closure_without_usable_evidence(self):
        filtered = [msg("m1", "password=mock_key"), msg("m2", "[private] veri")]
        assistant = [dict(msg("m1", "Kule bitti."), role="assistant")]
        for messages, notes, skipped in [
            (filtered, [note("n", "remote_allowed: false")], dict(messages_filtered=2, notes_filtered=1)),
            (assistant, [], dict(messages_assistant_only=1)),
            ([], [], {}),
        ]:
            ask = Mock(side_effect=AssertionError("no call"))
            meter = Mock()
            meter.measure.return_value = "empty"
            with self.subTest(skipped=skipped), patch.object(w.weekly, "close", side_effect=AssertionError):
                _, out = w.build(dict(self.view, messages=messages), notes, ask, jev=meter)
                coverage = out["coverage"]
                self.assertEqual(coverage["attempts"], 0)
                self.assertEqual(coverage["messages_used"], 0)
                self.assertEqual(coverage["skipped"], skipped)
                self.assertEqual(coverage["partial"], bool(skipped))
                self.assertEqual(coverage["evidence_dates"], {})
                self.assertEqual(coverage["jev"]["status"], "empty")
                ask.assert_not_called()

    def test_partial_chat_reports_gap_without_sending_excluded_data(self):
        self.view["messages"]=[msg("m1","password=mock_key")]
        notes=[note("n1","Sarı boya kaldı.")]
        ask=Mock(return_value=answer())
        _,out=w.build(self.view,notes,ask)
        self.assertIn("Sohbet kapsamı eksik",ask.call_args.args[0])
        self.assertNotIn("mock_key",ask.call_args.args[0])
        self.assertNotIn("messages_filtered",ask.call_args.args[0])
        self.assertTrue(out["coverage"]["chat_partial"])
        self.assertEqual(out["coverage"]["notes_used"],1)

    def test_budget_keeps_a_contiguous_suffix_of_valid_messages(self):
        self.view["messages"]=[msg("old","Sarı."),msg("middle","Mavi "*500+"olsun."),msg("new","Tamam.")]
        with patch.object(w,"MAX_PROMPT",max(5000,len(w._instructions())+700)+550):
            rows,_,_,scope=w._select(self.view,[])
        self.assertEqual([m["id"] for m in rows],["new"])
        self.assertEqual(scope["skipped"],{"messages_budget":2})

    def test_input_metadata(self):
        ask=Mock(return_value=answer())
        with self.assertRaises(ValueError):
            w.build(self.view,[note("m1","Deneme")],ask)
        self.assertFalse(ask.called)
        rows=[note("n1","- [ ] Fenerleri say\n\t- [ ] Kırık olanı ayır"),note("n2","Fener \x1b say")]
        self.assertEqual(w._select(self.view,rows)[3]["skipped"],{"notes_filtered":1})
        notes=[dict(note("n1","deneme"),date="date-unknown")]
        _,out=w.build(self.view,notes,ask)
        self.assertEqual(out["coverage"]["skipped"],{"notes_invalid":1})

    def test_clipped_evidence_cannot_be_cited(self):
        self.view["messages"]=[msg("m0","gizli_kisim "+"örnek "*800),*self.view["messages"]]
        ask=Mock(return_value=answer(candidate(refs=["m0","m2"])))
        with self.assertRaisesRegex(ValueError,"unknown_evidence"):
            w.build(self.view,[],ask)
        self.assertNotIn("gizli_kisim",ask.call_args.args[0])

    def test_prompt_budget(self):
        self.view["messages"]=[msg(f"m{i}","örnek "*400+"kurgu") for i in range(70)]
        ask=Mock(return_value=answer())
        notes=[note(f"n{i}","Not denemesi "*70+"ok") for i in range(100)]
        _,out=w.build(self.view,notes,ask)
        coverage=out["coverage"]
        self.assertLessEqual(len(ask.call_args.args[0]),w.MAX_PROMPT)
        self.assertTrue(coverage["partial"])
        self.assertGreater(coverage["messages_used"],0)
        self.assertGreater(coverage["notes_used"],0)
        self.assertIn('"m69"',ask.call_args.args[0])

    def test_open_item_recovery(self):
        notes=[note("n1","- [ ] Kule boyasını iste.")]
        ident=w.task_audit.inventory({"n1":notes[0]["text"]})[0]["id"]
        audit=dict(id=ident,source_ids=["n1"],disposition="missing",topic="Kule rengi")
        ask=Mock(side_effect=[answer(),answer(candidate("open",["n1"]),audit=[audit])])
        _,out=w.build(self.view,notes,ask)
        self.assertEqual(out["coverage"]["repair"],"incomplete_audit")
        self.assertEqual(out["audit"]["missing"],1)
        self.assertEqual(out["open"][0]["source_ids"],["n1"])

    def test_closure_uses_configured_day(self):
        notes=[dict(note("n1","- [ ] Boya al."),date="2026-12-20")]
        self.view["messages"]=[dict(msg("m1","Boyayı aldım."),at="2026-12-19T22:10:00Z")]
        ident=w.task_audit.inventory({"n1":notes[0]["text"]})[0]["id"]
        audit=dict(id=ident,source_ids=["n1","m1"],disposition="closed",topic="")
        ask=Mock(return_value=answer(audit=[audit]))
        _,out=w.build(self.view,notes,ask,tz=timezone(timedelta(hours=3)))
        self.assertEqual(out["coverage"]["evidence_dates"]["m1"],"2026-12-20")
        self.assertEqual(ask.call_count,1)
        with self.assertRaisesRegex(ValueError,"closure_chronology"):
            w.build(self.view,notes,ask,tz=timezone.utc)

    def test_no_silent_closure(self):
        notes=[note("n1","- [ ] Boya al.")]
        ident=w.task_audit.inventory({"n1":notes[0]["text"]})[0]["id"]
        audit=dict(id=ident,source_ids=["n1"],disposition="closed",topic="")
        with self.assertRaisesRegex(ValueError,"need_second_closing_source"):
            w.build(self.view,notes,Mock(return_value=answer(audit=[audit])))

    def test_failed_ask_is_not_retried(self):
        ask=Mock(side_effect=RuntimeError("offline"))
        with self.assertRaisesRegex(RuntimeError,"offline"):
            w.build(self.view,[],ask)
        self.assertEqual(ask.call_count,1)


if __name__=="__main__":
    unittest.main()
