from datetime import datetime, date
from pathlib import Path
from contextlib import nullcontext
from unittest.mock import MagicMock, patch
import json, unittest, tempfile, sys
sys.path.append(str(Path(__file__).resolve().parent))
import runner as r

ALLOWED=r.config.allowed

class Flow(unittest.TestCase):
    def setUp(self):
        context=tempfile.TemporaryDirectory()
        self.addCleanup(context.cleanup)
        self.dest=Path(context.name).resolve()
        for k,v in dict(PRIVATE=self.dest,PROJECT=self.dest/"unused",V3=self.dest/"no_trial").items():
            p=patch.object(r,k,v)
            p.start()
            self.addCleanup(p.stop)
        for field,value in (("FIRST",dict(weekly=date(2026,12,20),monthly=date(2027,1,1))),
                            ("TRIAL",self.dest/"unused")):
            p=patch.object(r,field,value)
            p.start()
            self.addCleanup(p.stop)
        opt=patch.object(r.config,"allowed",side_effect=lambda flag:flag in ("weekly","monthly","astra"))
        opt.start()
        self.addCleanup(opt.stop)
        self.now=datetime(2026,12,20,12,tzinfo=r.TZ)

    def test_boundaries(self):
        self.assertEqual(r.period("monthly",datetime(2027,1,1,12,30,tzinfo=r.TZ))[1],date(2026,12,31))
        self.assertEqual(r.period("weekly",self.now)[0],date(2026,12,20))
        self.assertEqual(r.period("weekly",self.now.replace(hour=11))[0],date(2026,12,13))
        self.assertEqual(r.period("monthly",datetime(2028,3,2,tzinfo=r.TZ))[1],date(2028,2,29))
        self.assertEqual(r.execute("monthly","run",self.now)["status"],"not_due")

    def test_center_view_needs_its_own_opt_in(self):
        # weekly, monthly and astra are allowed here; center is not.
        self.assertEqual(r.refresh(self.now), dict(status="disabled"))

    def test_a_broken_status_file_is_named_beside_the_error_type(self):
        import contextlib, io
        folder=self.dest/"weekly-2026-12-20"
        folder.mkdir()
        status=folder/"status.json"
        for data,error,reason in ((b"","JSONDecodeError","boş"),(b'{"status":\n"gizli-metin',"JSONDecodeError","(satır 2)"),
                                  (b'["gizli-metin"]',"ValueError","beklenen biçimde değil"),
                                  (b'{"a":'*100_000+b"1"+b"}"*100_000,"RecursionError","çok derin"),
                                  (b'{"status":"failed"}',"ValueError","attempt")):
            status.write_bytes(data)
            out=io.StringIO()
            with self.subTest(reason=reason), contextlib.redirect_stdout(out), \
                 patch.object(sys,"argv",["runner.py","run","weekly"]), patch.object(r.ozet,"tam_suzgec",return_value=True), \
                 patch.object(r.config,"SETTINGS",{"auto_dir":str(r.HERE)}), \
                 patch.object(r,"datetime",MagicMock(now=lambda tz:self.now)), \
                 patch.object(r,"run_review",side_effect=AssertionError("paid job")):
                self.assertEqual(r.main(),2)
            answer=json.loads(out.getvalue())
            self.assertEqual((answer["status"],answer["error"]),("error",error))
            self.assertTrue(answer["mesaj"].startswith(str(status)),answer)
            self.assertIn(reason,answer["mesaj"])
            self.assertNotIn("gizli-metin",out.getvalue())

    def test_only_a_plain_broken_file_lets_the_weekly_run_go_on_without_the_chat(self):
        def broken(cause):
            error=r.ozet.DosyaHatasi("iz okunamadı")
            error.__cause__=cause
            return error
        with patch.object(r,"snapshot",return_value=()), patch.object(r.notes_auto,"collect",return_value=([],{},{})):
            for cause in (RecursionError(),OSError(5,"I/O")):
                with patch.object(r.weekly,"preview",side_effect=broken(cause)), self.assertRaises(ValueError):
                    r.inputs("weekly",self.now.date(),self.now)
            for cause in (None,ValueError(),PermissionError(),FileNotFoundError()):
                with patch.object(r.weekly,"preview",side_effect=broken(cause)):
                    scope=r.inputs("weekly",self.now.date(),self.now)[-1]
                self.assertEqual(scope["chat_status"],type(cause or ValueError()).__name__)

    def test_a_too_deep_trace_keeps_its_cause(self):
        project,state=self.dest/"p",self.dest/"h"
        project.mkdir()
        key="weekly-"+r.weekly._digest(r.os.path.normcase(str(project)))[:24]
        trace=r.ozet.iz_yolu(state,key)
        trace.parent.mkdir(parents=True)
        for text,cause in (('{"a":'*100_000+"1"+"}"*100_000,RecursionError),("{",type(None))):
            trace.write_text(text)
            with self.assertRaises(r.ozet.DosyaHatasi) as raised:
                r.weekly._read(state,key)
            self.assertIsInstance(raised.exception.__cause__,cause)

    def test_the_answer_is_ascii_for_any_console(self):
        import contextlib, io
        for effect in (dict(side_effect=r.ozet.DosyaHatasi("ş bozuk")),dict(return_value=dict(status="ok",mesaj="ş"))):
            out=io.StringIO()
            with contextlib.redirect_stdout(out), patch.object(sys,"argv",["runner.py","status","weekly"]), \
                 patch.object(r.config,"SETTINGS",{"auto_dir":str(r.HERE)}), patch.object(r,"execute",**effect):
                r.main()
            self.assertTrue(out.getvalue().isascii(),out.getvalue())
            self.assertIn("ş",json.loads(out.getvalue())["mesaj"])

    def test_no_duplicate(self):
        with patch.object(r,"run_review",return_value={}) as fn:
            first=r.execute("weekly","run",self.now)
            self.assertEqual(first,r.execute("weekly","run",self.now))
            self.assertEqual(first["status"],"ok")
            self.assertEqual(fn.call_count,1)

    def test_view_retry_does_not_repeat_paid_job(self):
        with patch.object(r,"run_review",return_value={}) as job, \
             patch.object(r.config,"allowed",return_value=True), \
             patch.object(r,"refresh",side_effect=[RuntimeError("private"),dict(written=7)]) as view:
            self.assertEqual(r.execute("weekly","run",self.now)["status"],"ok")
            marker=r.load(self.dest/"center-status.json")
            self.assertEqual(marker["status"],"failed")
            self.assertNotIn("private",str(marker))
            self.assertEqual(r.execute("view","view",self.now)["written"],7)
            self.assertEqual(r.execute("weekly","run",self.now)["status"],"ok")
            self.assertEqual((job.call_count,view.call_count),(1,2))

    def test_failed_retry_cap(self):
        with patch.object(r,"run_review",side_effect=ValueError("Sensitive example")) as fn:
            for i in range(3):
                result=r.execute("weekly","run",self.now)
                self.assertEqual(result["status"],"failed")
                self.assertNotIn("Sensitive",str(result))
            self.assertEqual(fn.call_count,2)

    def test_stop(self):
        (self.dest/"DUR").touch()
        self.assertEqual(r.execute("weekly","run",self.now)["status"],"stopped")

    def test_each_grant_opens_only_its_own_call(self):
        def only(*grants):
            return patch.object(r.config,"allowed",side_effect=grants.__contains__)
        for mode,grants in (("weekly",("weekly",)),("weekly",("astra","monthly")),
                            ("monthly",("monthly",)),("monthly",("astra","weekly"))):
            with self.subTest(mode=mode,grants=grants),only(*grants), \
                 patch.object(r.sys,"argv",["runner.py","run",mode]), \
                 patch.object(r.config,"SETTINGS",{"auto_dir":str(r.HERE)}), \
                 patch.object(r.ozet,"tam_suzgec",return_value=True), \
                 patch.object(r,"execute",return_value={}) as execute,patch("builtins.print"):
                with self.assertRaises(PermissionError):self.example(mode)
                self.assertFalse((self.dest/"REPORT.md").exists())
                self.assertEqual(r.main(),2)
                execute.assert_not_called()
        for extra in ((),("weekly_jev",)):
            with self.subTest(jev=extra),only("weekly","astra",*extra), \
                 patch.object(r.weekly_jev,"_client",side_effect=ValueError) as client:
                self.example("weekly")
                self.assertEqual(client.called,bool(extra))

    def session(self,on):
        """The real modelio.Session without a program: what reached turn/start is in self.sent."""
        import contextlib
        self.sent=[]
        def ask(tid,call,events,i,prompt,schema):
            self.sent.append(prompt)
            return dict(candidates=[],audit=[]),{},tid
        stack=contextlib.ExitStack()
        for name,value in dict(remaining=lambda:50.0,_command=lambda:["fixture"],_ask=ask,
                               _connect=lambda p,cwd:("t",None,None)).items():
            stack.enter_context(patch.object(r.modelio,name,value))
        stack.enter_context(patch.object(r.modelio.subprocess,"Popen",return_value=MagicMock()))
        stack.enter_context(patch.object(r.config,"allowed",side_effect=on.__contains__))
        return stack

    def test_a_grant_withdrawn_during_the_last_source_check_stops_the_send(self):
        for mode in ("weekly","monthly"):
            for gone in (mode,"astra","DUR","expanded_astra"):
                with self.subTest(mode=mode,gone=gone):
                    on={"weekly","monthly","astra","expanded_astra"}
                    calls=[]
                    def sources(*args):
                        # 1: before the session opens, 2: as it opens, 3: right before the prompt leaves.
                        calls.append(1)
                        if len(calls)==3:
                            on.discard(gone)
                            if gone=="DUR":(self.dest/"DUR").touch()
                        return True
                    with self.session(on),patch.object(r.notes_auto,"EXPANDED",True), \
                         patch.object(r.notes_auto,"guard",side_effect=sources),self.assertRaises(RuntimeError):
                        self.example(mode,real=True,guarded=True)
                    self.assertEqual((len(calls),self.sent),(3,[]))
                    (self.dest/"DUR").unlink(missing_ok=True)

    def test_weekly_consent_is_asked_again_when_the_jev_request_leaves(self):
        class Client:
            def __init__(self):self.sent=[]
            def inspect_config(self,state):return dict(valid=True)
            def load_config(self,state):
                return dict(model="m",base_url="https://api.typesafe.ai",mode="on",provider="typesafe",features=["context"],
                            timeout=3,max_candidates=8,max_questions=8,max_input_chars=9000)
            def killed(self,state):return False
            def _environment(self,config):return dict(TYPESAFE_API_KEY="fiction")
            def _endpoint(self,base):return base+"/v1/systemone"
            def _bounded_transport(self,send,*args):return send(*args)
            def _transport(self,*args):
                self.sent.append(args)
                raise ValueError("offline")
        for gone in (None,"weekly","astra","weekly_jev","DUR"):
            with self.subTest(gone=gone):
                on={"weekly","astra","weekly_jev"}
                client=Client()
                def sources(*args):
                    # The worker's own scan of the citations. The user acts while it runs.
                    if self.sent:calls.append(1)
                    if len(calls)==2:
                        on.discard(gone)
                        if gone=="DUR":(self.dest/"DUR").touch()
                    return True
                calls=[]
                with self.session(on),patch.object(r.notes_auto,"guard",side_effect=sources), \
                     patch.object(r.weekly_jev,"_client",return_value=client):
                    try:self.example("weekly",real=True,guarded=True)
                    except PermissionError:pass
                self.assertEqual((len(calls)>=2,len(client.sent)),(True,int(gone is None)))
                (self.dest/"DUR").unlink(missing_ok=True)

    def test_switching_another_grant_does_not_discard_a_paid_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            cfg=dict({k:str(root/k) for k in ("vault","private","project","skill","state","trial","auto_dir")},
                     version=r.config.VERSION,research_dir=str(r.config.ROOT),weekly=True,astra=True,chat=True)
            file=root/"settings.json"
            file.write_text(json.dumps(cfg))
            with self.session({"weekly","astra"}),patch.object(r.config,"CONFIG",file), \
                 patch.object(r.config,"SETTINGS",dict(cfg)),patch.object(r.config,"allowed",ALLOWED):
                real=r.modelio._ask
                def ask(*args):
                    file.write_text(json.dumps(dict(cfg,chat=False)))  # while the answer is in flight
                    return real(*args)
                with patch.object(r.modelio,"_ask",ask):
                    self.example("weekly",real=True)
                self.assertEqual(len(self.sent),1)
                # The packet is bound to the vault and its folders. It closes under the grants of that day.
                meta=r.load(self.dest/"packet.json")["automation"]
                for change,same in ((dict(),True),(dict(chat=False,center=True),True),(dict(model="other",cli_sha256="new"),True),
                                    *((dict([(key,"other")]),False) for key in ("version","vault","state","project",
                                      "private","trial","skill","auto_dir","research_dir"))):
                    self.assertEqual(r.review.settings_digest(dict(cfg,**change))==meta["settings"],same,change)
                self.assertIs(meta["expanded_astra"],False)
                file.write_text(json.dumps(dict(cfg,weekly=False)))
                with self.assertRaises(PermissionError):self.example("weekly",real=True)
                self.assertEqual(len(self.sent),1)

    def test_only_a_change_in_the_scanned_chat_discards_a_paid_answer(self):
        def row(text,**gap):
            at=self.now+r.timedelta(**gap)
            return json.dumps(dict(type="user",timestamp=at.isoformat(),message=dict(content=text)))+"\n"
        later=row("Yarın hava nasıl?",minutes=6)
        cases=(("quiet",None,None,True),("later message","ask",later,True),("message without text","ask",row("",minutes=6),True),
               ("while scanning","scan",later,True),
               ("during every scan","every",later,True),("while a transcript is read","read",later,True),("new session","new",later,True),
               ("late arrival","ask",row("Vazgeçtim, cuma olsun.",hours=-3),False),("damaged row","ask","{\n",False))
        for name,when,line,kept in cases:
            with self.subTest(name),tempfile.TemporaryDirectory() as tmp:
                project=Path(tmp).resolve()/"-Bahce"
                project.mkdir()
                file=project/"demo.jsonl"
                file.write_text(row("Vana ölçümü her pazartesi yapılacak.",days=-2),encoding="utf8")
                for old in ("REPORT.md","packet.json"):(self.dest/old).unlink(missing_ok=True)
                def write():
                    with (project/"next.jsonl" if when=="new" else file).open("a",encoding="utf8") as out:out.write(line)
                real,scans=r.weekly.preview,[]
                def preview(*args,**kwargs):
                    found=real(*args,**kwargs)
                    scans.append(1)
                    if when=="every" or when=="scan" and len(scans)==1:write()
                    if when=="read" and 1<len(scans)<4:raise ValueError("Döküm güncelleniyor. Tekrar deneyin.")
                    return found
                reader=MagicMock(stats=[dict(seconds=3)])
                def ask(prompt,schema):
                    if when in ("ask","new","read"):write()
                    return dict(candidates=[dict(kind="learning",topic="Ölçüm günü",action="Takvimde göster.",
                                reason="Günü kesinleşti.",source_ids=["msg1"],confidence="high")],audit=[])
                reader.ask.side_effect=ask
                with patch.object(r,"PROJECT",project),patch.object(r.ozet,"motor",return_value=None), \
                     patch.object(r.notes_auto,"collect",return_value=([],{},dict(eligible_passages=0,undated_documents=0,source_read_errors=0))), \
                     patch.object(r.notes_auto,"filter_messages",side_effect=lambda v,s,p,rows:[dict(m) for m in rows]), \
                     patch.object(r.notes_auto,"guard",return_value=True),patch.object(r.weekly,"preview",side_effect=preview), \
                     patch.object(r.modelio,"Session",return_value=reader),patch.object(r,"sleep",create=True):
                    if kept:
                        self.assertEqual(r.run_review("weekly",date(2026,12,20),self.now,self.dest)["selected_messages"],1)
                    else:
                        with self.assertRaises(PermissionError):r.run_review("weekly",date(2026,12,20),self.now,self.dest)
                    self.assertEqual((self.dest/"REPORT.md").exists(),kept)
                    if kept:  # the packet can still be closed, and what came later is left for the next week
                        saved=r.load(self.dest/"packet.json")
                        self.assertEqual(real(project,self.dest/"history",enabled=True,now=self.now)["batch"],saved["batch"])

    def test_a_changed_batch_stays_refused_after_an_optional_reader_swallowed_the_first_refusal(self):
        # The Jev meter turns a refusal into "stopped" and the run goes on to its last look at the sources.
        with tempfile.TemporaryDirectory() as tmp:
            file=Path(tmp)/"demo.jsonl"
            file.write_text("{}\n",encoding="utf8")
            views=iter([dict(batch="scanned",messages=[],project="p",skipped_private=0,skipped_links=0,sessions=1)])
            answers=[]
            def build(view,notes,ask,jev,**_):
                file.write_text("{}\n{}\n",encoding="utf8")
                answers.extend(jev.guard() for _ in range(3))
                raise PermissionError("stop here")
            with patch.object(r,"PROJECT",Path(tmp).resolve()),patch.object(r.notes_auto,"collect",return_value=([],{},{})), \
                 patch.object(r.notes_auto,"filter_messages",return_value=[]),patch.object(r.notes_auto,"guard",return_value=True), \
                 patch.object(r.weekly,"preview",side_effect=lambda *a,**k:next(views,dict(batch="changed"))), \
                 patch.object(r.weekly_jev,"Meter",side_effect=lambda v,s,guard,**k:MagicMock(guard=guard)), \
                 patch.object(r.config,"permitted",return_value=True),patch.object(r.config,"allowed",return_value=r.notes_auto.EXPANDED), \
                 patch.object(r.weekly_auto,"build",side_effect=build),self.assertRaisesRegex(PermissionError,"stop here"):
                r.run_review("weekly",date(2026,12,20),self.now,self.dest)
            self.assertEqual(answers,[False]*3)

    def test_no_report_is_written_when_the_last_look_at_the_sources_says_no(self):
        for mode in ("weekly","monthly"):
            for change in (None,"source",mode,"DUR"):
                with self.subTest(mode=mode,change=change):
                    calls=[]
                    def sources(*args):
                        calls.append(1)
                        if len(calls)!=last:return True
                        on.discard(change)
                        if change=="DUR":(self.dest/"DUR").touch()
                        return change!="source"
                    for last in (0,None):
                        on={mode,"astra"}
                        if last is None:last=len(calls)  # the look right before the files are written
                        calls.clear()
                        for name in ("REPORT.md","packet.json"):(self.dest/name).unlink(missing_ok=True)
                        with self.session(on),patch.object(r.notes_auto,"guard",side_effect=sources):
                            if last and change:
                                with self.assertRaises(PermissionError):self.example(mode,guarded=True)
                            else:self.example(mode,guarded=True)
                        self.assertEqual((self.dest/"REPORT.md").exists(),not (last and change))
                        self.assertEqual((self.dest/"packet.json").exists(),mode=="weekly" and not (last and change))
                    (self.dest/"DUR").unlink(missing_ok=True)

    def test_a_source_that_changes_after_the_answer_leaves_no_report(self):
        fresh=[True]
        def render(report):
            fresh[0]=False
            return "text"
        with self.session({"monthly","astra"}),patch.object(r.strategy,"render",side_effect=render), \
             patch.object(r.notes_auto,"guard",side_effect=lambda *args:fresh[0]):
            with self.assertRaises(PermissionError):self.example("monthly",guarded=True)
        self.assertFalse((self.dest/"REPORT.md").exists())

    def test_a_packet_names_the_scope_its_notes_were_chosen_in(self):
        for wide in (False,True):
            with self.session({"weekly","astra"}|({"expanded_astra"} if wide else set())), \
                 patch.object(r.notes_auto,"EXPANDED",wide):
                self.example("weekly")
            self.assertIs(r.load(self.dest/"packet.json")["automation"]["expanded_astra"],wide)

    def example(self,mode,real=False,guarded=False,**coverage):
        monthly=mode=="monthly"
        note1="Kurgusal bahçede sulamayı iki bölgeye ayırmak gerekiyor."
        note2="Bahçenin ilk bölümünde vana denetimi tamamlandı."
        notes=[dict(id="n1",date="2026-12-03",project="p1",text=note1),
               dict(id="n2",date="2026-12-10",project="p1",text=note2)]
        mapping={"n1":{"path":"x.md"},"n2":{"path":"y.md"}}
        raw=[dict(id="a"*64,session="b"*20,role="user",at="2026-12-19T14:30:00+00:00",
                  text="İkinci vana için ölçüm tarihi 24 Aralık olarak kesinleşti. Takvime yazılmadı.")]
        view=dict(batch="c"*64,messages=[dict(raw[0],id="msg1")],rejected=[],accepted=[],pending=[],project="test")
        scope=dict(notes_scan=dict(eligible_passages=2,undated_documents=0,source_read_errors=0),
                   chat_status="ok",messages_seen=1,eligible_messages=1)
        scope.update(coverage)
        sample=(notes,mapping,None if monthly else view,[] if monthly else raw,None,scope)
        def ask(prompt,schema):
            if monthly:
                return dict(goals=[dict(id="aa",note="n2",target=note1)],
                            events=[dict(goal="aa",note="n1",kind="progress",fact=note2,pattern="")],patterns=[])
            return dict(candidates=[dict(kind="learning",topic="Ölçüm günü",action="Takvimde göster.",
                        reason="Tarihi kesinleşti.",source_ids=["msg1"],confidence="high")],audit=[])
        session=nullcontext()
        if not real:
            reader=MagicMock(stats=[dict(seconds=3)])
            reader.ask.side_effect=ask
            session=patch.object(r.modelio,"Session",return_value=reader)
        sources=nullcontext() if guarded else patch.object(r.notes_auto,"guard",return_value=True)
        with patch.object(r,"inputs",return_value=sample),sources,session:
            end=date(2026,12,31) if monthly else date(2026,12,20)
            counts=r.run_review(mode,end,self.now,self.dest)
            if not real:
                reader.ask.assert_called_once()
                self.prompt=reader.ask.call_args.args[0]
            self.assertTrue((self.dest/"REPORT.md").is_file())
            if not monthly:
                self.assertNotIn(raw[0]["text"],(self.dest/"packet.json").read_text("utf8"))
                if counts["proposals"] and not real:
                    saved=r.load(self.dest/"packet.json")
                    self.assertEqual(saved["candidates"][0]["source_ids"],["a"*64])
                    self.assertEqual(saved["automation"]["messages"],["a"*64])
                    self.assertEqual(counts["packet_sha256"],r.hashlib.sha256((self.dest/"packet.json").read_bytes()).hexdigest())
            else:
                self.assertGreaterEqual(counts["goals"],1)
            return counts

    def test_weekly(self): self.example("weekly")

    def test_weekly_names_each_gap_in_the_chat_scan(self):
        warning="Sohbet kapsamı eksik. Görünmeyen konuşmadan sonuç çıkarma."
        note="Sohbet kapsamı eksik. Seçim dışında kalan iletiler veya dökümler var."
        for gap in ({},dict(skipped_private=1),dict(skipped_links=1),dict(messages_seen=2)):
            with self.subTest(gap=gap):
                self.example("weekly",**gap)
                self.assertEqual(warning in self.prompt,bool(gap))
                self.assertEqual(note in (self.dest/"REPORT.md").read_text("utf8"),bool(gap))

    def test_local_comparison_needs_the_research_grant_and_its_own_flag(self):
        import embedding
        trial=self.dest/"trial"
        trial.mkdir()
        grants={"center"}
        with patch.object(r,"TRIAL",trial),patch.object(r.config,"allowed",side_effect=grants.__contains__), \
             patch.object(embedding,"EmbeddingIndex") as index,patch.object(r,"refresh",return_value={}) as view:
            with self.assertRaises(PermissionError):
                r.execute(None,"view",self.now,local_compare=True)
            grants.add("research")
            (trial/"DUR").touch()
            with self.assertRaises(PermissionError):
                r.execute(None,"view",self.now,local_compare=True)
            (trial/"DUR").unlink()
            r.execute(None,"view",self.now)
            index.assert_not_called()
            self.assertIsNone(view.call_args.args[1])
            r.execute(None,"view",self.now,local_compare=True)
            index.assert_called_once()
            self.assertIs(view.call_args.args[1],index.return_value.__enter__.return_value)

    def test_local_comparison_is_only_an_option_of_view(self):
        with patch.object(sys,"argv",["runner.py","status","weekly","--local-compare"]), \
             patch.object(sys,"stderr"),self.assertRaises(SystemExit):
            r.main()

    def test_late_weekly_report_distinguishes_note_and_chat_dates(self):
        self.now = datetime(2026,12,21,1,15,tzinfo=r.TZ)
        self.example("weekly")
        report = (self.dest/"REPORT.md").read_text("utf8")
        self.assertIn("Notlar için dönem sonu 2026-12-20", report)
        self.assertIn("Sohbet taraması " + self.now.isoformat(timespec="minutes"), report)
        self.assertEqual(r.load(self.dest/"packet.json")["automation"]["at"], self.now.isoformat())

    def test_notes_only_weekly_report_claims_no_chat_scan(self):
        self.now = datetime(2026,12,21,1,15,tzinfo=r.TZ)
        notes=[dict(id="n1",date="2026-12-03",project="p1",text="Kurgusal bahçede İğdır vanası denetlendi.")]
        view=dict(project="notes",batch="notes-only",messages=[],accepted=[],pending=[],rejected=[])
        scope=dict(notes_scan=dict(eligible_passages=1,undated_documents=0,source_read_errors=0),
                   chat_status="FileNotFoundError",messages_seen=0,eligible_messages=0)
        reader=MagicMock(stats=[dict(seconds=3)])
        reader.ask.return_value=dict(candidates=[],audit=[])
        with patch.object(r,"inputs",return_value=(notes,{"n1":{"path":"x.md"}},view,[],None,scope)), \
             patch.object(r.notes_auto,"guard",return_value=True), \
             patch.object(r.modelio,"Session",return_value=reader):
            counts=r.run_review("weekly",date(2026,12,20),self.now,self.dest)
        self.assertEqual((counts["audit_uncertain"], counts["audit_total"]), (0, 0))
        report=(self.dest/"REPORT.md").read_text("utf8")
        self.assertIn("Notlar için dönem sonu 2026-12-20.", report)
        self.assertIn("Sohbet kapsamı eksik.", report)
        self.assertIn("Sohbet kapsamı eksik", reader.ask.call_args.args[0])
        self.assertNotIn("FileNotFoundError", reader.ask.call_args.args[0])
        self.assertNotIn("Sohbet taraması", report)


    def test_weekly_report_uses_runner_timezone(self):
        # The fixture's 14:30 UTC message is already on the next day at UTC+10.
        for hours,day in ((10,"20"),(-5,"19")):
            with patch.object(r,"TZ",r.timezone(r.timedelta(hours=hours))):
                self.example("weekly")
                self.assertIn("msg1 (2026-12-"+day+")",(self.dest/"REPORT.md").read_text("utf8"))


    def test_monthly(self): self.example("monthly")

    def test_monthly_report_counts_decisions_in_the_runner_timezone(self):
        # Closed on 1 January 00:30 at UTC+3, still 31 December at UTC.
        closed=dict(project="P",batch="b",closed_at="2026-12-31T21:30:00+00:00",
                    decisions=[dict(topic="Vana",decision="accept",reason="Uygun")])
        (self.dest/"project").mkdir()
        with patch.object(r,"PROJECT",self.dest/"project"),patch.object(r.weekly,"history",return_value=[closed]):
            for hours,count in ((3,0),(0,1)):
                with patch.object(r,"TZ",r.timezone(r.timedelta(hours=hours))):
                    self.example("monthly")
                self.assertIn(f"Haftalık · {count} kapanış",(self.dest/"REPORT.md").read_text("utf8"))


if __name__=="__main__":
    if sys.argv[1:]==["--synthetic-astra"]:
        for mode in ("weekly","monthly"):
            case=Flow()
            case.setUp()
            try:
                print(mode,case.example(mode,True),flush=True)
            finally:
                case.doCleanups()
    else:
        unittest.main()
