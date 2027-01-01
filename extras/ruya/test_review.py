"""Integration policy tests. All inputs are fictional."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import review
import ruya
import weekly
import task_audit
from test_weekly import Project


class Review(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(weekly.ozet, "motor", return_value=None))
        self.view = dict(batch="a",project="p",pending=[],rejected=[],messages=[
            dict(id="x",session="j",text="Kolu sarıya boya",role="user",at="2026-10-05T12:00:00+00:00"),
            dict(id="y",session="k",text="Kolu sarıya boya",role="user",at="2026-10-06T12:00:00+00:00"),
            dict(id="z",session="j",text="Hazır",role="assistant",at="2026-10-07T12:00:00+00:00")])
        self.item = dict(kind="rule",topic="Kol rengi",source_ids=["x","y"],confidence="high",
                         reason="İki oturumda istendi.",action="Proje kapsamında öner.")
        self.packet = dict(batch="a",notes={},candidates=[self.item])

    def test_rule(self):
        for bad in (["x"],["x","x"],["x","z"],["x","q"]):
            self.assertEqual(len(review.check(self.view,[dict(self.item,source_ids=bad)],{})["excluded"]),1)
        self.assertEqual(review.check(self.view,[self.item],{})["proposals"],[self.item])

    def test_session_and_note_copy_do_not_make_a_skill(self):
        for kind in ("merge","skill","link"):
            row = dict(self.item, kind=kind,source_ids=["x","n"])
            self.assertTrue(review.check(self.view,[row],{"n":"Kolu sarıya boya"})["excluded"])

    def test_turkish_dotted_i_does_not_make_a_copy_distinct_evidence(self):
        upper, lower = "İlk taslağı paylaş", "ilk taslağı paylaş"
        for message, note in ((upper,lower),(lower,upper)):
            self.view["messages"][0]["text"] = message
            for kind in ("merge","skill","link"):
                with self.subTest(message=message,kind=kind):
                    row = dict(self.item,kind=kind,topic="Taslak paylaşımı",source_ids=["x","n"])
                    result = review.check(self.view,[row],{"n":note})
                    self.assertEqual(result["excluded"],[dict(index=0,code="insufficient_evidence")])

    def test_distinct_turkish_note_texts_still_support_a_merge(self):
        row = dict(self.item,kind="merge",topic="Taslak paylaşımı",source_ids=["n1","n2"])
        notes = {"n1":"İlk taslağı paylaş","n2":"ilk taslağı paylaş"}
        self.assertEqual(review.check(self.view,[row],notes)["excluded"],
                         [dict(index=0,code="insufficient_evidence")])
        notes["n2"] = "İkinci taslağı paylaş"
        self.assertEqual(review.check(self.view,[row],notes)["proposals"],[row])

    def test_request_typed_again_on_three_days_makes_a_skill(self):
        def excluded(ids, kind="skill"):
            row = dict(self.item, kind=kind, topic="Durum özeti", source_ids=ids)
            return [r["code"] for r in review.check(self.view,[row],{})["excluded"]]
        def ask(key, day, session, role="user"):
            self.view["messages"].append(dict(id=key,session=session,text="nedir durum",role=role,
                                              at=f"2026-10-{day:02}T12:00:00+00:00"))
        for i in range(1, 4):
            ask(f"d{i}", 4+i, f"sd{i}")
            ask(f"e{i}", 8, f"se{i}")
            ask(f"f{i}", 4+i, "tek")
            ask(f"g{i}", 4+i, f"sg{i}", "assistant")
        self.assertEqual(excluded(["d1","d2","d3"]),[])
        self.assertEqual(excluded(["f1","f2","f3"]),[], "one session left open for days")
        for ids in (["d1","d2"],["e1","e2","e3"],["d1","d2","g3"],["g1","g2","g3"]):
            self.assertEqual(excluded(ids),["insufficient_evidence"], ids)
        self.assertEqual(excluded(["d1","d2","d3"],"link"),["insufficient_evidence"])

    def test_audit_and_open(self):
        notes = {"n":"Kayıt geldi.\n- [ ] Rüzgar yönünü kontrol et.\n- [x] Bitti."}
        tasks = task_audit.inventory(notes)
        self.assertEqual(len(tasks),1)
        entry = dict(id=tasks[0]["id"],disposition="missing",source_ids=["n"],topic="Rüzgar")
        packet = dict(self.packet, notes=notes, audit=[entry])
        with self.assertRaises(ValueError):
            review.prepare(self.view,packet)
        packet["candidates"]=[dict(self.item,kind="open",topic="Rüzgar",source_ids=["n"])]
        result,rows,keys = review.prepare(self.view,packet)
        self.assertEqual(rows[0]["source_ids"],list(keys))
        self.assertEqual(result["audit"]["missing"],1)
        for bad in ([],[entry,entry],[dict(entry,disposition="closed")],[dict(entry,source_ids=["z"])]):
            with self.assertRaises(ValueError):
                review.prepare(self.view,dict(packet,audit=bad))

    def lines(self, text):
        return [row["line"] for row in task_audit.inventory({"n":text})]

    def test_finished_items_are_not_open_in_any_list_style(self):
        for mark in ("-","*","+","1.","12)"):
            for box in ("[x]","[X]"):
                with self.subTest(mark=mark,box=box):
                    self.assertEqual(self.lines(f"{mark} {box} Sıradaki yayın\n{mark} [ ] Sıradaki sürüm"),[2])

    def test_inline_code_line_does_not_hide_later_items(self):
        self.assertEqual(self.lines("```npm test``` ile dene\n- [ ] Rüzgar yönünü kontrol et"),[2])
        for opener,inner,closer in (("```md","```kod```","```"),("````","```","````"),("~~~ a`b","~~~ metin","~~~~")):
            with self.subTest(opener=opener):
                self.assertEqual(self.lines(f"{opener}\n{inner}\n- [ ] Örnek\n{closer}\n- [ ] Gerçek iş"),[5])

    def test_fence_info_is_not_an_open_item(self):
        for prefix, expected in (("", [4]), ("- [ ] ", [1, 4]), ("- [x] ", [4])):
            with self.subTest(prefix=prefix):
                self.assertEqual(self.lines(f"{prefix}```todo\n   - [ ] Example\n```\n- [ ] Real"), expected)

    def test_code_that_opens_on_a_list_mark_ends_at_its_own_end(self):
        self.assertEqual(self.lines("1. ```bash\n   - [ ] Örnek\n   ```\n- [ ] Gerçek iş"),[4])
        self.assertEqual(self.lines("```md\n- ```\n- [ ] Örnek\n```\n- [ ] Gerçek iş"),[5])
        for before in ("- ```\n- npm i\n- ```\n","1. ```bash\n   npm i\n2. Sonra\n","- ~~~Eski~~~ kalktı\n"):
            with self.subTest(before=before):
                self.assertEqual(self.lines(before+"- [ ] Gerçek iş"),[before.count("\n")+1])
        self.assertEqual(self.lines("- [ ] ```bash\n  - [ ] Örnek\n  ```\n- [ ] Gerçek iş"),[1,4])

    def test_sensitive(self):
        packet = dict(self.packet,notes={"a":"Herkese açık.\npassword=birdeneme"})
        with self.assertRaises(ValueError):
            review.prepare(self.view,packet)
        self.item.update(action="file:///deneme")
        self.assertTrue(review.prepare(self.view,self.packet)[0]["excluded"])

    def test_a_task_indented_with_a_tab_keeps_the_packet(self):
        notes = {"n":"- [ ] Fenerleri say\n\t- [ ] Kırık olanı ayır\n"}
        self.assertEqual(review.safe_notes(dict(notes=notes)),notes)
        for mark in ("\0","\x1b"):
            with self.subTest(mark=mark), self.assertRaises(ValueError):
                review.safe_notes(dict(notes={"n":f"Fener {mark} say"}))

    def test_changed_packet_or_answer(self):
        result,rows,_ = review.prepare(self.view,self.packet)
        choice = dict(topic="Kol rengi",decision="accept",reason="İki düzeltme")
        answers = dict(review_id=result["review_id"],decisions=[choice])
        self.assertEqual(review.decisions_for(result,rows,answers)[0]["decision"],"accept")
        self.item.update(action="Bütün projelerde kullan.")
        changed,_,_ = review.prepare(self.view,self.packet)
        with self.assertRaises(ValueError):
            review.decisions_for(changed,rows,answers)
        with self.assertRaises(ValueError):
            review.decisions_for(result,rows,dict(answers,decisions=[]))
        with self.assertRaises(ValueError):
            review.prepare(self.view,dict(self.packet,batch="b"))

    def test_low_confidence(self):
        self.item.update(confidence="low")
        result,rows,_ = review.prepare(self.view,self.packet)
        for choice in ("accept","defer"):
            with self.assertRaises(ValueError):
                review.decisions_for(result,rows,dict(review_id=result["review_id"],decisions=[
                    dict(topic="Kol rengi",decision=choice,reason="Eksik kanıt")]))

    def test_duplicate_or_prior(self):
        self.view["rejected"]=[dict(topic="Kol Rengi!")]
        self.assertEqual(review.prepare(self.view,self.packet)[0]["excluded"][0]["code"],"duplicate_or_decided")


class CommandReview(Project):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(weekly.ozet, "_motor_yeri", return_value=(None, None)))
        self.state = self.state/"history"
        self.args = SimpleNamespace(command="review", enable=True, allow_large=False, confirm=True,
                                    project=self.proj, state=self.state)

    def invoke(self, command=None, **files):
        for name, data in files.items():
            getattr(self.args, name).write_text(json.dumps(data), encoding="utf8")
        if command:
            self.args.command = command
        return ruya.run(self.args)


class AutomaticReview(CommandReview):
    at = datetime(2024, 3, 3, 12, tzinfo=timezone.utc)

    def setUp(self):
        super().setUp()
        private = self.state.parent
        self.folder = private/"weekly-2024-03-03"
        self.folder.mkdir(parents=True)
        self.args.input = self.folder/"packet.json"
        self.args.answers = self.folder/"choices.json"
        self.config = self.root/"settings.json"
        self.settings = dict(version=ruya.VERSION, skill=str(Path(ruya.__file__).resolve().parent),
                             vault=str(self.root), state=str(self.root), auto_dir=str(self.root),
                             project=str(self.proj), private=str(private), weekly=True, astra=True)
        self.configure()
        self.check = Mock()
        self.check.filter_messages.side_effect = lambda v,s,p,m:m
        self.check.guard.return_value = True
        self.enterContext(patch.dict(os.environ, RUYA_CONFIG=str(self.config)))
        self.enterContext(patch.object(ruya, "_adapter", return_value=self.check))
        for days in (-6, -1, 1):
            self.add(f"Test iletisi {days}", age=-days)
        self.initial = self.view()
        message = self.initial["messages"][0]
        article = dict(id="n1", project="p1", date="2024-03-03", text="Kule rengi seçildi.")
        self.meta = dict(version=ruya.VERSION, at=self.at.isoformat(), messages=[message["id"]],
                         chat_hash=review.digest([message]), notes=[article], mapping={"n1":{"chunk":"p1"}},
                         settings=review.settings_digest(self.settings))
        self.packet = dict(batch=self.initial["batch"], notes={"n1":article["text"]},
                           candidates=[], audit=[], automation=self.meta)
        self.resave()

    def configure(self, **changes):
        self.config.write_text(json.dumps(self.settings | changes), encoding="utf8")

    def resave(self, version=None):
        raw = json.dumps(self.packet).encode()
        self.args.input.write_bytes(raw)
        counts = dict(packet_sha256=hashlib.sha256(raw).hexdigest(),
                      selected_messages=len(self.meta["messages"]), selected_notes=len(self.meta["notes"]))
        day = self.at.date().isoformat()
        status = dict(status="ok", version=version or self.meta["version"], mode="weekly",
                      scheduled_for=day, period_end=day, start=self.meta["at"], counts=counts)
        (self.folder/"status.json").write_text(json.dumps(status), encoding="utf8")

    def prepare_close(self):
        row = self.invoke()
        self.args.answers.write_text(json.dumps(dict(review_id=row["review_id"], decisions=[])), encoding="utf8")
        self.args.command = "close"

    def test_automatic_skill_keeps_the_scan_offset_through_close(self):
        for stamp in ("01T20:59", "01T21:01", "02T21:01"):
            self.add("Durumu özetle.", at=datetime.fromisoformat(f"2024-03-{stamp}:00Z"))
        view = self.view()
        selected = [m for m in view["messages"] if m["text"] == "Durumu özetle."]
        ids = [m["id"] for m in selected]
        self.meta.update(messages=ids, chat_hash=review.digest(selected))
        self.packet.update(batch=view["batch"], candidates=[dict(kind="skill", topic="Durum özeti",
                           source_ids=ids, reason="Üç ayrı günde istendi.", action="Özetle.", confidence="high")])
        self.resave()  # Only two days in UTC.
        self.assertTrue(self.invoke()["excluded"])
        self.meta["at"] = self.at.astimezone(timezone(timedelta(hours=3))).isoformat()
        self.resave()
        result = self.invoke()
        self.assertFalse(result["excluded"])
        answers = dict(review_id=result["review_id"], decisions=[
            dict(topic="Durum özeti", decision="accept", reason="Uygun")])
        self.assertEqual(self.invoke("close", answers=answers)["decisions"], 1)

    def test_fixed_window_and_only_reviewed_ids(self):
        self.prepare_close()
        result=self.invoke()
        self.assertEqual(result["messages"],1)
        self.assertEqual(result["through"],self.initial["messages"][0]["at"])
        remaining=weekly.preview(self.proj,self.state,enabled=True)
        self.assertEqual([m["text"] for m in remaining["messages"]],["Test iletisi -1","Test iletisi 1"])
        with self.assertRaises(ValueError):
            self.invoke()

    def test_a_packet_of_a_week_above_the_manual_limit_can_be_closed(self):
        with patch.object(weekly, "LIMIT", 1):
            self.prepare_close()
            self.assertEqual(self.invoke()["messages"], 1)

    def test_a_transcript_the_client_deleted_after_the_scan_does_not_hold_the_packet(self):
        self.add("Seçime girmeyen eski ileti", path=self.proj/"old.jsonl", age=5)
        self.packet["batch"] = self.view()["batch"]
        self.meta["scanned"] = [m["id"] for m in self.view()["messages"]]
        self.resave()
        (self.proj/"old.jsonl").unlink()
        self.prepare_close()
        self.assertEqual(self.invoke()["messages"], 1)
        self.assertEqual(self.history()[-1]["batch"], self.packet["batch"])  # the center closes the report by it

    def test_only_a_missing_transcript_is_forgiven(self):
        self.meta["scanned"] = [m["id"] for m in self.initial["messages"]]
        self.resave()
        kept = self.path.read_bytes()
        for path in (self.path, self.proj/"new.jsonl"):
            self.add("Geç gelen", path=path, age=2)
            with self.assertRaisesRegex(ValueError, "Changed automatic review"):
                self.invoke()
            path.unlink()
            self.path.write_bytes(kept)
        self.path.unlink()
        with self.assertRaises(PermissionError):  # the selected message itself is gone
            self.invoke()

    def test_guard_rechecked_under_lock(self):
        self.prepare_close()
        self.check.guard.side_effect=[True,False]
        with self.assertRaises(PermissionError):
            self.invoke()
        self.assertFalse(self.history())

    def test_no_unguarded_prepare_or_stale_note_review(self):
        with self.assertRaises(PermissionError):
            review.prepare(self.initial,self.packet)
        self.check.guard.return_value=False
        with self.assertRaises(PermissionError):
            self.invoke()

    def test_a_packet_that_covers_a_skipped_week_can_be_closed(self):
        self.add("Atlanan haftanın iletisi", age=10)
        since = (self.at - timedelta(days=14)).isoformat()
        view = self.view(since=since)
        self.assertEqual(len(view["messages"]), 3)
        self.packet["batch"] = view["batch"]
        self.meta["since"] = since
        self.resave()
        self.prepare_close()
        self.assertEqual(self.invoke()["messages"], 1)
        remaining = weekly.preview(self.proj, self.state, enabled=True)
        self.assertEqual([m["text"] for m in remaining["messages"]], ["Atlanan haftanın iletisi", "Test iletisi -1", "Test iletisi 1"])

    def previous_packet(self, old):
        self.meta.update(version=old, settings=review.digest(dict(self.settings, version=old)))
        self.resave()

    def test_previous_release_revalidates_all_settings_and_evidence(self):
        self.previous_packet("0.5.3")
        self.prepare_close()
        self.assertFalse(self.history())
        self.configure(expanded_astra=True)
        with self.assertRaises(PermissionError):
            self.invoke()
        self.configure()
        self.check.guard.return_value = False
        with self.assertRaises(PermissionError):
            self.invoke()
        self.assertFalse(self.history())
        self.check.guard.return_value = True
        self.assertEqual(self.invoke()["messages"], 1)

    def test_previous_packets_require_unchanged_chat_settings_and_status(self):
        for old in ("0.5.3", "0.5.4", "0.5.5", "0.5.6", "0.5.7"):
            with self.subTest(release=old):
                self.previous_packet(old)
                self.invoke()
                self.resave(ruya.VERSION)
                with self.assertRaises(ValueError):
                    self.invoke()
                self.resave()
                self.configure(version=old)
                with self.assertRaises(PermissionError):
                    self.invoke()
                self.configure()
                stop = self.folder.parent/"DUR"
                stop.touch()
                with self.assertRaises(PermissionError):
                    self.invoke()
                stop.unlink()
                raw = self.args.input.read_bytes()
                self.args.input.write_bytes(raw + b" ")
                with self.assertRaises(ValueError):
                    self.invoke()
                self.args.input.write_bytes(raw)
                initial = self.path.read_bytes()
                self.path.write_bytes(initial.replace(b"Test", b"Other"))
                with self.assertRaisesRegex(ValueError, "Changed automatic review"):
                    self.invoke()
                self.path.write_bytes(initial)
                self.assertFalse(self.history())
        for other in ("0.5.2", "0.6.1"):
            self.previous_packet(other)
            with self.assertRaises(PermissionError):
                self.invoke()

    def test_revoked_settings(self):
        self.prepare_close()
        self.configure(astra=False)
        with self.assertRaises(PermissionError):
            self.invoke()
        self.assertFalse(self.history())

    def test_an_unrelated_grant_does_not_hold_the_packet(self):
        self.configure(chat=True,center=True)
        self.prepare_close()
        self.configure(chat=False,monthly=False)
        for change in (dict(weekly=False),dict(astra=False),dict(vault=str(self.proj)),dict(trial=str(self.proj))):
            with self.subTest(change=change):
                self.configure(**change)
                with self.assertRaises(PermissionError):
                    self.invoke()
        self.configure(chat=False,monthly=False,cli_sha256="1"*64)
        self.assertEqual(self.invoke()["messages"],1)

    def defer_note(self, *, absent=False):
        note = review.note_key("n1", self.packet["notes"]["n1"])
        early = self.at - timedelta(days=3)
        view = weekly.preview(self.proj, self.state, enabled=True, now=early)
        decision = dict(topic="Kule rengi", kind="learning", decision="defer",
                        reason="Örnek bekleniyor", source_ids=[note])
        weekly.close(self.proj, self.state, view["batch"], [decision], note_ids=[note],
                     enabled=True, confirmed=True, now=early)
        view = self.view()
        self.packet["batch"] = view["batch"]
        self.meta.update(messages=[m["id"] for m in view["messages"]], chat_hash=review.digest(view["messages"]))
        if absent:
            self.packet["notes"] = {}
            self.meta.update(notes=[], mapping={})
        self.resave()

    def reject_hidden(self, row, previous=None):
        label, = row["decision_order"]
        self.assertRegex(label, "^Gizli konu [0-9a-f]{12}$")
        def reject(topic, ident):
            decision = dict(topic=topic, decision="reject", reason="Artık gerekmiyor")
            return self.invoke("close", answers=dict(review_id=ident, decisions=[decision]))
        if previous:
            for ident in (previous["review_id"], row["review_id"]):
                with self.assertRaises(ValueError):
                    reject("Kule rengi", ident)
        self.assertNotIn("Kule", json.dumps(reject(label, row["review_id"]), ensure_ascii=False))
        last = self.history()[-1]["decisions"]
        self.assertEqual([(d["topic"], d["decision"]) for d in last], [("Kule rengi", "reject")])

    def test_a_deferred_topic_is_decided_without_its_words_once_its_note_is_private(self):
        self.defer_note()
        allows = self.check.survey.return_value.allows
        allows.return_value = True
        open_row = self.invoke()
        self.assertEqual((open_row["pending"],open_row["decision_order"]),
                         ([dict(topic="Kule rengi",kind="learning")],["Kule rengi"]))
        self.assertEqual(allows.call_args.args,([dict(chunk="p1",text="Kule rengi seçildi.")],"Kule rengi","Örnek bekleniyor"))
        allows.return_value = False
        row = self.invoke()
        self.assertNotIn("Kule",json.dumps(row,ensure_ascii=False))
        label, = row["decision_order"]
        self.assertEqual(row["pending"],[dict(topic=label,kind="learning")])
        self.args.show_local = True
        def printed(command,key):
            found = self.invoke(command)
            self.assertNotIn("Kule",json.dumps(found,ensure_ascii=False))
            self.assertNotIn("Örnek bekleniyor",json.dumps(found,ensure_ascii=False))
            return [d["topic"] for d in (found[key] if key else found[-1]["decisions"])]
        self.assertEqual((printed("preview","pending"),printed("history",None)),([label],[label]))
        self.reject_hidden(row, open_row)
        self.assertRegex(*printed("preview","rejected"),"^Gizli konu ")

    def test_a_deferred_note_topic_can_be_rejected_when_the_note_is_absent_from_the_next_packet(self):
        self.defer_note(absent=True)
        self.check.survey.return_value.allows.return_value = False
        self.reject_hidden(self.invoke())
        self.assertFalse(weekly.preview(self.proj, self.state, enabled=True)["pending"])

    def test_a_packet_is_checked_under_the_scope_it_was_chosen_in(self):
        for chosen,granted,opens in ((False,False,True),(False,True,True),(True,True,True),(True,False,False)):
            with self.subTest(chosen=chosen,granted=granted):
                self.meta["expanded_astra"] = chosen
                self.resave()
                self.configure(expanded_astra=granted)
                if opens:
                    self.invoke()
                    self.assertEqual((self.check.EXPANDED,self.check.CHOSEN),(chosen,True))
                    self.check.renew.assert_called()
                else:
                    with self.assertRaises(PermissionError):
                        self.invoke()

    def test_changed_chat_policy(self):
        self.check.filter_messages.side_effect=lambda *args:[]
        with self.assertRaises(PermissionError):
            self.invoke()

    def test_tampering_and_legacy_packet(self):
        self.args.input.write_text(json.dumps(self.packet)+" ",encoding="utf8")
        with self.assertRaises(ValueError):
            self.invoke()
        self.packet.pop("automation")
        self.args.input.write_text(json.dumps(self.packet),encoding="utf8")
        with self.assertRaises(ValueError):
            self.invoke()


class ManualReview(CommandReview):
    """A review by hand, as in the README, held in a session of the reviewed project."""
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(ruya, "_config", return_value=self.root/"absent.json"))
        self.args.show_local = True
        self.args.input, self.args.answers = self.root/"packet.json", self.root/"answers.json"
        self.at = datetime.now(timezone.utc)
        self.add("Kule rengi sarı olsun", age=2)

    def say(self, text, view, role="user", **gap):
        stamp = datetime.fromisoformat(view["at"]) + timedelta(**gap)
        self.add(text, role, at=stamp)
        while datetime.now(timezone.utc) <= stamp:
            pass

    def packet(self, view, **more):
        return dict(batch=view["batch"],notes={},audit=[],candidates=[dict(
            topic="Kule rengi",kind="learning",reason="Kullanıcı söyledi.",action="Nota ekle.",confidence="high",
            source_ids=[view["messages"][0]["id"]])],**more)

    def answers(self, row):
        return dict(review_id=row["review_id"],decisions=[dict(topic="Kule rengi",decision="accept",reason="Kullanıcı onayladı")])

    def test_the_users_answer_does_not_void_the_review_it_answers(self):
        view = self.invoke("preview")
        self.say("Bir öneri var. Kabul mü?", view, "assistant", milliseconds=1)
        row = self.invoke("review",input=self.packet(view,at=view["at"]))
        self.say("Kabul", view, milliseconds=2)
        self.assertEqual(self.invoke("close",answers=self.answers(row))["messages"],1)
        self.assertEqual([m["text"] for m in self.invoke("preview")["messages"]],["Bir öneri var. Kabul mü?","Kabul"])

    def test_evidence_that_arrives_late_still_voids_it(self):
        view = self.invoke("preview")
        packet = self.packet(view,at=view["at"])
        row = self.invoke("review",input=packet)
        self.say("Vazgeçtim, mavi olsun", view, hours=-1)
        for command in ("review","close"):
            with self.assertRaises(ValueError):
                self.invoke(command,input=packet,answers=self.answers(row))
        self.assertFalse(self.invoke("history"))

    def test_a_packet_without_the_preview_time_covers_every_message(self):
        view = self.invoke("preview")
        self.say("Kabul", view, milliseconds=1)
        with self.assertRaises(ValueError):
            self.invoke("review",input=self.packet(view))

    def test_a_packet_scanned_before_the_last_closing_says_why_it_cannot_be_closed(self):
        old = self.invoke("preview")
        automatic = dict(batch=old["batch"],notes={},audit=[],candidates=[],automation=dict(at=old["at"]))
        self.say("Kapı mavi olsun", old, microseconds=1)
        new = self.invoke("preview")
        self.assertEqual(len(new["messages"]),2)
        row = self.invoke("review",input=self.packet(new,at=new["at"]))
        self.invoke("close",answers=self.answers(row))
        for packet in (automatic,self.packet(old,at=old["at"])):
            for command in ("review","close"):
                with self.assertRaises(ruya.Superseded):
                    self.invoke(command,input=packet)
        # The sentence is fixed: nothing from the packet or the error is printed.
        shown = subprocess.run([sys.executable,"-I","-B","-X","utf8",str(Path(ruya.__file__).resolve()),"review","--enable",
                                "--project",str(self.proj),"--state",str(self.state),
                                "--input",str(self.root/"packet.json")],capture_output=True,text=True,encoding="utf8",timeout=120)
        self.assertEqual((shown.returncode,shown.stdout),(1,""))
        self.assertIn("Paket artık kapatılamaz",shown.stderr)
        self.assertNotIn("Kule",shown.stderr)
        self.assertNotIn("Traceback",shown.stderr)
