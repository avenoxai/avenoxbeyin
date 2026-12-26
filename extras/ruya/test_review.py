"""Integration policy tests. All inputs are fictional."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import review
import ruya
import task_audit
import weekly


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
        for number, day in ((1,5),(2,6),(3,7)):
            ask(f"d{number}",day,f"d{number}")
            ask(f"e{number}",8,f"e{number}")
            ask(f"f{number}",day,"tek")
            ask(f"g{number}",day,f"g{number}","assistant")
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

    def test_open_items_are_found_in_any_list_style_and_not_in_code(self):
        real = "- [ ] Gerçek iş"
        finished = [(f"{mark} {box} Sıradaki yayın\n{mark} [ ] Sıradaki sürüm",[2])
                    for mark in ("-","*","+","1.","12)") for box in ("[x]","[X]")]
        for text,lines in (
                *finished,
                ("```npm test``` ile dene\n"+real,[2]),
                ("```md\n```kod```\n- [ ] Örnek\n```\n"+real,[5]),
                ("````\n```\n- [ ] Örnek\n````\n"+real,[5]),
                ("~~~ a`b\n~~~ metin\n- [ ] Örnek\n~~~~\n"+real,[5]),
                # Code that opens on a list mark ends at its own end.
                ("1. ```bash\n   - [ ] Örnek\n   ```\n"+real,[4]),
                ("```md\n- ```\n- [ ] Örnek\n```\n"+real,[5]),
                ("- ```\n- npm i\n- ```\n"+real,[4]),
                ("1. ```bash\n   npm i\n2. Sonra\n"+real,[4]),
                ("- ~~~Eski~~~ kalktı\n"+real,[2]),
                ("- [ ] ```bash\n  - [ ] Örnek\n  ```\n"+real,[1,4])):
            with self.subTest(text=text):
                self.assertEqual([row["line"] for row in task_audit.inventory({"n":text})],lines)

    def test_sensitive(self):
        packet = dict(self.packet,notes={"a":"Herkese açık.\npassword=birdeneme"})
        with self.assertRaises(ValueError):
            review.prepare(self.view,packet)
        self.item.update(action="file:///deneme")
        self.assertTrue(review.prepare(self.view,self.packet)[0]["excluded"])

    def test_changed_packet_or_answer(self):
        result,rows,_ = review.prepare(self.view,self.packet)
        choice = dict(topic="Kol rengi",decision="accept",reason="İki düzeltme")
        answers = dict(review_id=result["review_id"],decisions=[choice])
        self.assertEqual(review.decisions_for(result,rows,answers)[0]["decision"],"accept")
        self.item.update(action="Bütün projelerde kullan.")
        changed,_,_ = review.prepare(self.view,self.packet)
        for found,given in ((changed,answers),(result,dict(answers,decisions=[]))):
            with self.assertRaises(ValueError):
                review.decisions_for(found,rows,given)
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


class ProjectReview(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root/"-Kule"
        self.project.mkdir()
        self.file = self.project/"demo.jsonl"
        self.start(patch.object(weekly.ozet,"motor",return_value=None))
        self.start(patch.object(weekly.ozet,"_motor_yeri",return_value=(None,None)))

    def start(self, mock):
        mock.start()
        self.addCleanup(mock.stop)

    def say(self, text, at, role="user"):
        with self.file.open("a",encoding="utf8") as out:
            out.write(json.dumps(dict(type=role,timestamp=at.isoformat(),message=dict(content=text)))+"\n")


class AutomaticReview(ProjectReview):
    def setUp(self):
        super().setUp()
        private = self.root/"private"
        self.folder = private/"weekly-2024-03-03"
        self.folder.mkdir(parents=True)
        self.config = self.root/"settings.json"
        self.settings = dict(version=ruya.VERSION, skill=str(Path(ruya.__file__).resolve().parent),
                             vault=str(self.root), state=str(self.root), auto_dir=str(self.root),
                             project=str(self.project), private=str(private), weekly=True, astra=True)
        self.configure()
        self.check = Mock()
        self.check.filter_messages.side_effect = lambda v,s,p,m:m
        self.check.guard.return_value = True
        self.start(patch.dict(os.environ,{"RUYA_CONFIG":str(self.config)}))
        self.start(patch.object(ruya,"_adapter",return_value=self.check))
        self.at = datetime(2024,3,3,12,tzinfo=timezone.utc)
        for days in (-6,-1,1):
            self.say(f"Test iletisi {days}",self.at+timedelta(days=days))
        self.state = private/"history"
        self.view = self.preview(self.at)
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
        self.save()

    def configure(self, **change):
        self.config.write_text(json.dumps(dict(self.settings,**change)),encoding="utf8")

    def save(self, version=ruya.VERSION):
        """The packet and the status file the runner writes beside it."""
        self.args.input.write_text(json.dumps(self.packet),encoding="utf8")
        summary = dict(packet_sha256=hashlib.sha256(self.args.input.read_bytes()).hexdigest(),
                       selected_messages=len(self.packet["automation"]["messages"]),selected_notes=1)
        status = dict(status="ok",version=version,mode="weekly",scheduled_for="2024-03-03",
                      period_end="2024-03-03",start=self.at.isoformat(),counts=summary)
        (self.folder/"status.json").write_text(json.dumps(status),encoding="utf8")

    def previous_packet(self, old):
        self.packet["automation"].update(version=old, settings=review.digest(dict(self.settings, version=old)))
        self.save(old)

    def preview(self, now=None):
        return weekly.preview(self.project,self.state,enabled=True,now=now)

    def history(self):
        return weekly.history(self.project,self.state,enabled=True)

    def invoke(self):
        return ruya.run(self.args)

    def refused(self, error=PermissionError):
        with self.assertRaises(error):
            self.invoke()

    def prepare_close(self):
        row = self.invoke()
        self.args.answers.write_text(json.dumps(dict(review_id=row["review_id"],decisions=[])),encoding="utf8")
        self.args.command="close"

    def test_fixed_window_and_only_reviewed_ids(self):
        self.prepare_close()
        result=self.invoke()
        self.assertEqual(result["messages"],1)
        self.assertEqual(result["through"],self.view["messages"][0]["at"])
        self.assertEqual([m["text"] for m in self.preview()["messages"]],["Test iletisi -1","Test iletisi 1"])
        self.refused(ValueError)

    def test_guard_rechecked_under_lock(self):
        self.prepare_close()
        self.check.guard.side_effect=[True,False]
        self.refused()
        self.assertFalse(self.history())

    def test_no_unguarded_prepare_or_stale_note_review_or_changed_chat_policy(self):
        with self.assertRaises(PermissionError):
            review.prepare(self.view,self.packet)
        self.check.guard.return_value=False
        self.refused()
        self.check.guard.return_value=True
        self.check.filter_messages.side_effect=lambda *args:[]
        self.refused()

    def test_previous_release_revalidates_all_settings_and_evidence(self):
        self.previous_packet("0.5.3")
        self.prepare_close()
        self.assertFalse(self.history())
        self.configure(expanded_astra=True)
        self.refused()
        self.configure()
        self.check.guard.return_value = False
        self.refused()
        self.assertFalse(self.history())
        self.check.guard.return_value = True
        self.assertEqual(self.invoke()["messages"], 1)

    def test_previous_packets_require_unchanged_chat_settings_and_status(self):
        path = self.folder/"status.json"
        stop = self.folder.parent/"DUR"
        for old in ("0.5.3", "0.5.4", "0.5.5", "0.5.6", "0.5.7"):
            with self.subTest(release=old):
                self.previous_packet(old)
                self.invoke()
                original = path.read_bytes()
                path.write_text(json.dumps(dict(json.loads(original),version=ruya.VERSION)), encoding="utf8")
                self.refused(ValueError)
                path.write_bytes(original)
                self.configure(version=old)
                self.refused()
                self.configure()
                stop.touch()
                self.refused()
                stop.unlink()
                raw = self.args.input.read_bytes()
                self.args.input.write_bytes(raw + b" ")
                self.refused(ValueError)
                self.args.input.write_bytes(raw)
                initial = self.file.read_bytes()
                self.file.write_bytes(initial.replace(b"Test", b"Other"))
                with self.assertRaisesRegex(ValueError, "Changed automatic review"):
                    self.invoke()
                self.file.write_bytes(initial)
                self.assertFalse(self.history())
        for other in ("0.5.2", "0.6.1"):
            self.previous_packet(other)
            self.refused()

    def test_only_a_grant_of_its_own_holds_the_packet(self):
        self.configure(chat=True,center=True)
        self.prepare_close()
        for change in (dict(weekly=False),dict(astra=False),dict(vault=str(self.project)),dict(trial=str(self.project))):
            with self.subTest(change=change):
                self.configure(chat=False,monthly=False,**change)
                self.refused()
                self.assertFalse(self.history())
        self.configure(chat=False,monthly=False,cli_sha256="1"*64)
        self.assertEqual(self.invoke()["messages"],1)

    def test_a_deferred_topic_is_decided_without_its_words_once_its_note_is_private(self):
        note = review.note_key("n1", self.packet["notes"]["n1"])
        before = self.at-timedelta(days=3)
        weekly.close(self.project,self.state,self.preview(before)["batch"],
                     [dict(topic="Kule rengi",kind="learning",decision="defer",reason="Örnek bekleniyor",source_ids=[note])],
                     note_ids=[note],enabled=True,confirmed=True,now=before)
        view = self.preview(self.at)
        self.packet["batch"] = view["batch"]
        self.packet["automation"].update(messages=[m["id"] for m in view["messages"]],chat_hash=review.digest(view["messages"]))
        self.save()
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
                self.refused(ValueError)
        self.assertEqual([(d["topic"],d["decision"]) for d in self.history()[-1]["decisions"]],
                         [("Kule rengi","reject")])
        self.assertRegex(*printed("preview","rejected"),"^Gizli konu ")

    def test_a_packet_is_checked_under_the_scope_it_was_chosen_in(self):
        for chosen,granted,opens in ((False,False,True),(False,True,True),(True,True,True),(True,False,False)):
            with self.subTest(chosen=chosen,granted=granted):
                self.check.renew.reset_mock()
                self.packet["automation"].update(expanded_astra=chosen)
                self.save()
                self.configure(expanded_astra=granted)
                if opens:
                    self.invoke()
                    self.assertEqual((self.check.EXPANDED,self.check.CHOSEN),(chosen,True))
                    self.check.renew.assert_called()
                else:
                    self.refused()

    def test_tampering_and_legacy_packet(self):
        self.args.input.write_text(json.dumps(self.packet)+" ",encoding="utf8")
        self.refused(ValueError)
        self.packet.pop("automation")
        self.args.input.write_text(json.dumps(self.packet),encoding="utf8")
        self.refused(ValueError)


class ManualReview(ProjectReview):
    """A review by hand, as in the README, held in a session of the reviewed project."""
    def setUp(self):
        super().setUp()
        self.start(patch.object(ruya,"_config",return_value=self.root/"absent.json"))
        self.say("Kule rengi sarı olsun",datetime.now(timezone.utc)-timedelta(days=2))

    def invoke(self, command, **files):
        for name,data in files.items():
            (self.root/(name+".json")).write_text(json.dumps(data),encoding="utf8")
        return ruya.run(SimpleNamespace(command=command,enable=True,allow_large=False,show_local=True,confirm=True,
                                        project=self.project,state=self.root/"history",
                                        input=self.root/"packet.json",answers=self.root/"answers.json"))

    def say_after(self, view, text, role="user", **gap):
        """A row stamped after the preview. Returns once that moment has passed."""
        at = datetime.fromisoformat(view["at"])+timedelta(**gap)
        self.say(text,at,role)
        while datetime.now(timezone.utc) <= at:
            pass

    def packet(self, view, **more):
        return dict(batch=view["batch"],notes={},audit=[],candidates=[dict(
            topic="Kule rengi",kind="learning",reason="Kullanıcı söyledi.",action="Nota ekle.",confidence="high",
            source_ids=[view["messages"][0]["id"]])],**more)

    def answers(self, row):
        return dict(review_id=row["review_id"],decisions=[dict(topic="Kule rengi",decision="accept",reason="Kullanıcı onayladı")])

    def test_the_users_answer_does_not_void_the_review_it_answers(self):
        view = self.invoke("preview")
        self.say_after(view,"Bir öneri var. Kabul mü?","assistant",milliseconds=1)
        row = self.invoke("review",packet=self.packet(view,at=view["at"]))
        self.say_after(view,"Kabul",milliseconds=2)
        # A packet without the time of its preview covers every message.
        with self.assertRaises(ValueError):
            self.invoke("review",packet=self.packet(view))
        closed = self.invoke("close",packet=self.packet(view,at=view["at"]),answers=self.answers(row))
        self.assertEqual(closed["messages"],1)
        self.assertEqual([m["text"] for m in self.invoke("preview")["messages"]],["Bir öneri var. Kabul mü?","Kabul"])

    def test_evidence_that_arrives_late_still_voids_it(self):
        view = self.invoke("preview")
        packet = self.packet(view,at=view["at"])
        row = self.invoke("review",packet=packet)
        self.say_after(view,"Vazgeçtim, mavi olsun",hours=-1)
        for command in ("review","close"):
            with self.assertRaises(ValueError):
                self.invoke(command,packet=packet,answers=self.answers(row))
        self.assertFalse(self.invoke("history"))

    def test_a_packet_scanned_before_the_last_closing_says_why_it_cannot_be_closed(self):
        old = self.invoke("preview")
        automatic = dict(batch=old["batch"],notes={},audit=[],candidates=[],automation=dict(at=old["at"]))
        self.say_after(old,"Kapı mavi olsun",microseconds=1)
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


if __name__ == "__main__":
    unittest.main()
