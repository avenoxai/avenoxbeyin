"""Integration policy tests. All inputs are fictional."""
import unittest
from unittest.mock import patch
import review
import weekly
import task_audit


class Review(unittest.TestCase):
    def setUp(self):
        mask = patch.object(weekly.ozet, "motor", return_value=None)
        mask.start()
        self.addCleanup(mask.stop)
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

    def test_request_typed_again_on_three_days_makes_a_skill(self):
        def excluded(ids, kind="skill"):
            row = dict(self.item, kind=kind, topic="Durum özeti", source_ids=ids)
            return [r["code"] for r in review.check(self.view,[row],{})["excluded"]]
        def ask(key, day, session, role="user"):
            self.view["messages"].append(dict(id=key,session=session,text="nedir durum",role=role,
                                              at=f"2026-10-{day:02}T12:00:00+00:00"))
        for key, day in (("d1",5),("d2",6),("d3",7)):
            ask(key,day,"s"+key)
        for key in ("e1","e2","e3"):
            ask(key,8,"s"+key)
        for key, day in (("f1",5),("f2",6),("f3",7)):
            ask(key,day,"tek")
        for key, day in (("g1",5),("g2",6),("g3",7)):
            ask(key,day,"s"+key,"assistant")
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



class AutomaticReview(unittest.TestCase):
    def setUp(self):
        from datetime import datetime, timedelta, timezone
        import hashlib
        import json
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import Mock
        import ruya

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root/"-Kule"
        self.project.mkdir()
        private = self.root/"private"
        self.folder = private/"weekly-2024-03-03"
        self.folder.mkdir(parents=True)
        self.config = self.root/"settings.json"
        self.settings = dict(version=ruya.VERSION, skill=str(Path(ruya.__file__).resolve().parent),
                             vault=str(self.root), state=str(self.root), auto_dir=str(self.root),
                             project=str(self.project), private=str(private), weekly=True, astra=True)
        self.config.write_text(json.dumps(self.settings), encoding="utf8")
        self.check = Mock()
        self.check.filter_messages.side_effect = lambda v,s,p,m:m
        self.check.guard.return_value = True
        for mock in [patch.object(weekly.ozet,"motor",return_value=None),
                     patch.object(weekly.ozet,"_motor_yeri",return_value=(None,None)),
                     patch.dict(os.environ,{"RUYA_CONFIG":str(self.config)}),
                     patch.object(ruya,"_adapter",return_value=self.check)]:
            mock.start()
            self.addCleanup(mock.stop)
        self.at = datetime(2024,3,3,12,tzinfo=timezone.utc)
        self.file = self.project/"demo.jsonl"
        def message(days):
            return json.dumps(dict(type="user",timestamp=(self.at+timedelta(days=days)).isoformat(),
                                   message=dict(content=f"Test iletisi {days}"))) + "\n"
        self.file.write_text(message(-6)+message(-1)+message(1),encoding="utf8")
        self.state = private/"history"
        self.view = weekly.preview(self.project,self.state,enabled=True,now=self.at)
        message = self.view["messages"][0]
        article = dict(id="n1",project="p1",date="2024-03-03",text="Kule rengi seçildi.")
        meta = dict(version=ruya.VERSION, at=self.at.isoformat(), messages=[message["id"]],
                    chat_hash=review.digest([message]), notes=[article], mapping={"n1":{"chunk":"p1"}},
                    settings=review.settings_digest(self.settings))
        self.packet = dict(batch=self.view["batch"],notes={"n1":article["text"]},candidates=[],
                           audit=[], automation=meta)
        self.args = SimpleNamespace(command="review",input=self.folder/"packet.json",enable=True,
                                    allow_large=False,project=self.project,state=self.state,confirm=True,
                                    answers=self.folder/"choices.json")
        self.args.input.write_text(json.dumps(self.packet),encoding="utf8")
        summary=dict(packet_sha256=hashlib.sha256(self.args.input.read_bytes()).hexdigest(),
                     selected_messages=1,selected_notes=1)
        status=dict(status="ok",version=ruya.VERSION,mode="weekly",scheduled_for="2024-03-03",
                    period_end="2024-03-03",start=self.at.isoformat(),counts=summary)
        (self.folder/"status.json").write_text(json.dumps(status),encoding="utf8")
        self.invoke = lambda:ruya.run(self.args)

    def prepare_close(self):
        import json
        row = self.invoke()
        self.args.answers.write_text(json.dumps(dict(review_id=row["review_id"],decisions=[])),encoding="utf8")
        self.args.command="close"

    def test_fixed_window_and_only_reviewed_ids(self):
        self.prepare_close()
        result=self.invoke()
        self.assertEqual(result["messages"],1)
        self.assertEqual(result["through"],self.view["messages"][0]["at"])
        remaining=weekly.preview(self.project,self.state,enabled=True)
        self.assertEqual([m["text"] for m in remaining["messages"]],["Test iletisi -1","Test iletisi 1"])
        with self.assertRaises(ValueError):
            self.invoke()

    def test_guard_rechecked_under_lock(self):
        self.prepare_close()
        self.check.guard.side_effect=[True,False]
        with self.assertRaises(PermissionError):
            self.invoke()
        self.assertFalse(weekly.history(self.project,self.state,enabled=True))

    def test_no_unguarded_prepare_or_stale_note_review(self):
        with self.assertRaises(PermissionError):
            review.prepare(self.view,self.packet)
        self.check.guard.return_value=False
        with self.assertRaises(PermissionError):
            self.invoke()

    def previous_packet(self, old):
        meta = self.packet["automation"]
        meta.update(version=old, settings=review.digest(dict(self.settings, version=old)))
        self.resave(old)

    def resave(self, old=None):
        import hashlib
        import json
        old = old or self.settings["version"]
        self.args.input.write_text(json.dumps(self.packet), encoding="utf8")
        path = self.folder/"status.json"
        status = json.loads(path.read_text())
        status["counts"]["packet_sha256"] = hashlib.sha256(self.args.input.read_bytes()).hexdigest()
        status["version"] = old
        path.write_text(json.dumps(status), encoding="utf8")

    def test_previous_release_revalidates_all_settings_and_evidence(self):
        import json
        self.previous_packet("0.5.3")
        self.prepare_close()
        self.assertFalse(weekly.history(self.project,self.state,enabled=True))
        self.config.write_text(json.dumps(dict(self.settings, expanded_astra=True)), encoding="utf8")
        with self.assertRaises(PermissionError):
            self.invoke()
        self.config.write_text(json.dumps(self.settings), encoding="utf8")
        self.check.guard.return_value = False
        with self.assertRaises(PermissionError):
            self.invoke()
        self.assertFalse(weekly.history(self.project,self.state,enabled=True))
        self.check.guard.return_value = True
        self.assertEqual(self.invoke()["messages"], 1)

    def test_previous_packets_require_unchanged_chat_settings_and_status(self):
        import json
        for old in ("0.5.3", "0.5.4", "0.5.5", "0.5.6", "0.5.7"):
            with self.subTest(release=old):
                self.previous_packet(old)
                self.invoke()
                path = self.folder/"status.json"
                original = path.read_bytes()
                status = json.loads(original)
                status["version"] = self.settings["version"]
                path.write_text(json.dumps(status), encoding="utf8")
                with self.assertRaises(ValueError):
                    self.invoke()
                path.write_bytes(original)
                self.config.write_text(json.dumps(dict(self.settings,version=old)), encoding="utf8")
                with self.assertRaises(PermissionError):
                    self.invoke()
                self.config.write_text(json.dumps(self.settings), encoding="utf8")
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
                initial = self.file.read_bytes()
                self.file.write_bytes(initial.replace(b"Test", b"Other"))
                with self.assertRaisesRegex(ValueError, "Changed automatic review"):
                    self.invoke()
                self.file.write_bytes(initial)
                self.assertFalse(weekly.history(self.project,self.state,enabled=True))
        for other in ("0.5.2", "0.6.1"):
            self.previous_packet(other)
            with self.assertRaises(PermissionError):
                self.invoke()

    def test_revoked_settings(self):
        import json
        self.prepare_close()
        self.config.write_text(json.dumps(dict(self.settings,astra=False)),encoding="utf8")
        with self.assertRaises(PermissionError):
            self.invoke()
        self.assertFalse(weekly.history(self.project,self.state,enabled=True))

    def test_an_unrelated_grant_does_not_hold_the_packet(self):
        import json
        def settings(**change):
            self.config.write_text(json.dumps(dict(self.settings,**change)),encoding="utf8")
        settings(chat=True,center=True)
        self.prepare_close()
        settings(chat=False,monthly=False)
        for change in (dict(weekly=False),dict(astra=False),dict(vault=str(self.project)),dict(trial=str(self.project))):
            with self.subTest(change=change):
                settings(**change)
                with self.assertRaises(PermissionError):
                    self.invoke()
        settings(chat=False,monthly=False,cli_sha256="1"*64)
        self.assertEqual(self.invoke()["messages"],1)

    def test_a_deferred_topic_is_decided_without_its_words_once_its_note_is_private(self):
        import json
        from datetime import timedelta
        note = review.note_key("n1", self.packet["notes"]["n1"])
        early = weekly.preview(self.project,self.state,enabled=True,now=self.at-timedelta(days=3))
        weekly.close(self.project,self.state,early["batch"],
                     [dict(topic="Kule rengi",kind="learning",decision="defer",reason="Örnek bekleniyor",source_ids=[note])],
                     note_ids=[note],enabled=True,confirmed=True,now=self.at-timedelta(days=3))
        view = weekly.preview(self.project,self.state,enabled=True,now=self.at)
        self.packet["batch"] = view["batch"]
        self.packet["automation"].update(messages=[m["id"] for m in view["messages"]],chat_hash=review.digest(view["messages"]))
        self.resave()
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
            self.args.command = command
            found = self.invoke()
            self.assertNotIn("Kule",json.dumps(found,ensure_ascii=False))
            self.assertNotIn("Örnek bekleniyor",json.dumps(found,ensure_ascii=False))
            return [d["topic"] for d in (found[key] if key else found[-1]["decisions"])]
        self.assertEqual((printed("preview","pending"),printed("history",None)),([label],[label]))
        self.assertRegex(label,"^Gizli konu [0-9a-f]{12}$")
        self.args.command = "close"
        for topic,ident,closes in (("Kule rengi",open_row["review_id"],False),("Kule rengi",row["review_id"],False),
                                   (label,row["review_id"],True)):
            self.args.answers.write_text(json.dumps(dict(review_id=ident,decisions=[
                dict(topic=topic,decision="reject",reason="Artık gerekmiyor")])),encoding="utf8")
            if closes:
                self.assertNotIn("Kule",json.dumps(self.invoke(),ensure_ascii=False))
            else:
                with self.assertRaises(ValueError):
                    self.invoke()
        last = weekly.history(self.project,self.state,enabled=True)[-1]["decisions"]
        self.assertEqual([(d["topic"],d["decision"]) for d in last],[("Kule rengi","reject")])
        self.assertRegex(*printed("preview","rejected"),"^Gizli konu ")

    def test_a_deferred_note_topic_can_be_rejected_when_the_note_is_absent_from_the_next_packet(self):
        import json
        from datetime import timedelta
        note = review.note_key("n1", self.packet["notes"]["n1"])
        early = weekly.preview(self.project, self.state, enabled=True, now=self.at - timedelta(days=3))
        weekly.close(self.project, self.state, early["batch"],
                     [dict(topic="Kule rengi", kind="learning", decision="defer",
                           reason="Örnek bekleniyor", source_ids=[note])],
                     note_ids=[note], enabled=True, confirmed=True, now=self.at - timedelta(days=3))
        view = weekly.preview(self.project, self.state, enabled=True, now=self.at)
        self.packet["batch"] = view["batch"]
        self.packet["notes"] = {}
        self.packet["automation"].update(messages=[m["id"] for m in view["messages"]],
                                         chat_hash=review.digest(view["messages"]),
                                         notes=[], mapping={})
        self.resave()
        path = self.folder / "status.json"
        status = json.loads(path.read_text(encoding="utf8"))
        status["counts"]["selected_notes"] = 0
        path.write_text(json.dumps(status), encoding="utf8")
        self.check.survey.return_value.allows.return_value = False
        row = self.invoke()
        label, = row["decision_order"]
        self.assertRegex(label, "^Gizli konu [0-9a-f]{12}$")
        self.args.command = "close"
        self.args.answers.write_text(json.dumps(dict(review_id=row["review_id"], decisions=[
            dict(topic=label, decision="reject", reason="Artık gerekmiyor")])), encoding="utf8")
        self.invoke()
        last = weekly.history(self.project, self.state, enabled=True)[-1]["decisions"]
        self.assertEqual([(d["topic"], d["decision"]) for d in last], [("Kule rengi", "reject")])
        self.assertFalse(weekly.preview(self.project, self.state, enabled=True)["pending"])

    def test_a_packet_is_checked_under_the_scope_it_was_chosen_in(self):
        import json
        for chosen,granted,opens in ((False,False,True),(False,True,True),(True,True,True),(True,False,False)):
            with self.subTest(chosen=chosen,granted=granted):
                self.previous_packet(self.settings["version"])
                self.packet["automation"].update(settings=review.settings_digest(self.settings),expanded_astra=chosen)
                self.resave()
                self.config.write_text(json.dumps(dict(self.settings,expanded_astra=granted)),encoding="utf8")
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
        import json
        self.args.input.write_text(json.dumps(self.packet)+" ",encoding="utf8")
        with self.assertRaises(ValueError):
            self.invoke()
        self.packet.pop("automation")
        self.args.input.write_text(json.dumps(self.packet),encoding="utf8")
        with self.assertRaises(ValueError):
            self.invoke()


class ManualReview(unittest.TestCase):
    """A review by hand, as in the README, held in a session of the reviewed project."""
    def setUp(self):
        from datetime import datetime, timedelta, timezone
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        import ruya
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root/"-Kule"
        self.project.mkdir()
        for mock in (patch.object(weekly.ozet,"motor",return_value=None),
                     patch.object(weekly.ozet,"_motor_yeri",return_value=(None,None)),
                     patch.object(ruya,"_config",return_value=self.root/"absent.json")):
            mock.start()
            self.addCleanup(mock.stop)
        self.now = lambda:datetime.now(timezone.utc)
        self.later = lambda stamp,**gap:datetime.fromisoformat(stamp)+timedelta(**gap)
        self.say("Kule rengi sarı olsun",self.now()-timedelta(days=2))
        def invoke(command,**files):
            for name,data in files.items():
                (self.root/(name+".json")).write_text(json.dumps(data),encoding="utf8")
            return ruya.run(SimpleNamespace(command=command,enable=True,allow_large=False,show_local=True,confirm=True,
                                            project=self.project,state=self.root/"history",
                                            input=self.root/"packet.json",answers=self.root/"answers.json"))
        self.invoke = invoke

    def say(self, text, at, role="user"):
        import json
        with (self.project/"demo.jsonl").open("a",encoding="utf8") as out:
            out.write(json.dumps(dict(type=role,timestamp=at.isoformat(),message=dict(content=text)))+"\n")

    def packet(self, view, **more):
        return dict(batch=view["batch"],notes={},audit=[],candidates=[dict(
            topic="Kule rengi",kind="learning",reason="Kullanıcı söyledi.",action="Nota ekle.",confidence="high",
            source_ids=[view["messages"][0]["id"]])],**more)

    def answers(self, row):
        return dict(review_id=row["review_id"],decisions=[dict(topic="Kule rengi",decision="accept",reason="Kullanıcı onayladı")])

    def test_the_users_answer_does_not_void_the_review_it_answers(self):
        view = self.invoke("preview")
        self.say("Bir öneri var. Kabul mü?",self.later(view["at"],milliseconds=1),"assistant")
        row = self.invoke("review",packet=self.packet(view,at=view["at"]))
        self.say("Kabul",self.later(view["at"],milliseconds=2))
        while self.now() <= self.later(view["at"],milliseconds=2):
            pass
        self.assertEqual(self.invoke("close",answers=self.answers(row))["messages"],1)
        self.assertEqual([m["text"] for m in self.invoke("preview")["messages"]],["Bir öneri var. Kabul mü?","Kabul"])

    def test_evidence_that_arrives_late_still_voids_it(self):
        view = self.invoke("preview")
        packet = self.packet(view,at=view["at"])
        row = self.invoke("review",packet=packet)
        self.say("Vazgeçtim, mavi olsun",self.later(view["at"],hours=-1))
        for command in ("review","close"):
            with self.assertRaises(ValueError):
                self.invoke(command,packet=packet,answers=self.answers(row))
        self.assertFalse(self.invoke("history"))

    def test_a_packet_without_the_preview_time_covers_every_message(self):
        view = self.invoke("preview")
        self.say("Kabul",self.later(view["at"],milliseconds=1))
        while self.now() <= self.later(view["at"],milliseconds=1):
            pass
        with self.assertRaises(ValueError):
            self.invoke("review",packet=self.packet(view))

    def test_a_packet_scanned_before_the_last_closing_says_why_it_cannot_be_closed(self):
        import json
        from pathlib import Path
        import subprocess
        import sys
        import ruya
        old = self.invoke("preview")
        automatic = dict(batch=old["batch"],notes={},audit=[],candidates=[],automation=dict(at=old["at"]))
        self.say("Kapı mavi olsun",self.later(old["at"],microseconds=1))
        while self.now() <= self.later(old["at"],microseconds=1):
            pass
        new = self.invoke("preview")
        self.assertEqual(len(new["messages"]),2)
        row = self.invoke("review",packet=self.packet(new,at=new["at"]))
        self.invoke("close",answers=self.answers(row))
        for packet in (automatic,self.packet(old,at=old["at"])):
            for command in ("review","close"):
                with self.assertRaises(ruya.Superseded):
                    self.invoke(command,packet=packet)
        # The sentence is fixed: nothing from the packet or the error is printed.
        shown = subprocess.run([sys.executable,"-I","-B","-X","utf8",str(Path(ruya.__file__).resolve()),"review","--enable",
                                "--project",str(self.project),"--state",str(self.root/"history"),
                                "--input",str(self.root/"packet.json")],capture_output=True,text=True,encoding="utf8",timeout=120)
        self.assertEqual((shown.returncode,shown.stdout),(1,""))
        self.assertIn("Paket artık kapatılamaz",shown.stderr)
        self.assertNotIn("Kule",shown.stderr)
        self.assertNotIn("Traceback",shown.stderr)
